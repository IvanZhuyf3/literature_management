import { execFile, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { join, parse } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

const runFile = promisify(execFile);
const repo = fileURLToPath(new URL("../", import.meta.url));
const challengeHeading = /^(just a moment|attention required|security verification|human verification|verify (that )?you are human|checking your browser|captcha\b|请稍候|安全验证|人机验证|请验证您是人类)/i;
const challengePrompt = /^(?:verify (?:that )?you are human|performing security verification|verifying (?:you are human|your browser)|checking your browser|complete the security check|请验证您是人类|正在进行安全验证)/i;
const unavailableHeading = /^(access denied|verify your identity|sign in|log in|permission denied|your connection is not private|this site can(?:’|')t be reached|启用 JavaScript|拒绝访问|登录|您的连接不是私密连接)/i;

function caption(window) {
  return window.title?.replace(/(?:^| - )Google Chrome(?: - .*)?$/, "").trim() || "";
}

function normalizeTitle(text = "") {
  return text.normalize("NFKD").toLowerCase().replace(/\p{M}/gu, "").replace(/[^\p{L}\p{N}]/gu, "");
}

function normalizeDoi(value) {
  const doi = value.trim().replace(/^(?:https?:\/\/(?:dx\.)?doi\.org\/|doi:\s*)/i, "");
  if (!/^10\.\d{4,9}\/[^\s<>]+$/.test(doi)) throw new Error("Provide a DOI for the paper.");
  return doi.toLowerCase();
}

function chromeUrl(value) {
  if (!value) return undefined;
  try {
    return new URL(value.includes("://") ? value : `https://${value}`).href;
  } catch {
    return undefined;
  }
}

function linkHasDoi(link, doi) {
  try {
    const url = new URL(link);
    if (url.protocol !== "https:" && url.protocol !== "http:") return false;
    const path = decodeURIComponent(url.pathname).toLowerCase();
    return [`/${doi}`, `/${doi}/`, `/${doi}.full`, `/${doi}/full`, `/${doi}/abstract`, `/${doi}.abstract`]
      .some(suffix => path.endsWith(suffix)) ||
      [...url.searchParams.values()].some(value => value.toLowerCase() === doi);
  } catch {
    return false;
  }
}

function hasDoiInLink(link) {
  try {
    const url = new URL(link);
    return /(?:^|\/)10\.\d{4,9}\/[^/]+/i.test(decodeURIComponent(url.pathname)) ||
      [...url.searchParams.values()].some(value => /^10\.\d{4,9}\/\S+/i.test(value));
  } catch {
    return false;
  }
}

/** Interpret desktop Chrome's native window state. Match the visible tab and browser toolbar. */
export function inspectChrome(state, doi, title = "") {
  const tree = state.accessibility?.tree || "";
  const windowTitle = caption(state.window);
  const address = chromeUrl(tree.match(/^\s*\d+ text field[^\n]*? Value: (.+?) ID: view_1012\s*$/m)?.[1]);
  const lines = tree.split("\n");
  const toolbar = lines.findIndex(line => /\btoolbar\b.*\bID: view_1000\s*$/.test(line));
  const toolbarIndent = toolbar < 0 ? 0 : lines[toolbar].match(/^\s*/)[0].length;
  const browserControls = [];
  for (const line of lines.slice(toolbar + 1)) {
    if (toolbar < 0 || line.match(/^\s*/)[0].length <= toolbarIndent) break;
    browserControls.push(line.trim());
  }
  const documents = lines.flatMap((line, index) => {
    const match = line.match(/^(\s*)\d+ document (.*?)(?: Value: (\S+))? ID: RootWebArea\s*$/);
    if (!match || match[2] !== windowTitle) return [];
    return [{ depth: match[1].length, url: chromeUrl(match[3]), index }];
  });
  const addressMatch = address && documents.find(doc => doc.url === address);
  const document = addressMatch || (documents.length === 1 ? documents[0] : undefined);
  const currentUrl = address || document?.url;
  const topOfPage = document ? lines.slice(document.index + 1, document.index + 14) : [];
  if (challengeHeading.test(windowTitle)) return { page: "challenge" };
  let embeddedDepth = null;
  for (const line of topOfPage) {
    const depth = line.match(/^\s*/)[0].length;
    if (depth <= document.depth) break;
    if (embeddedDepth !== null && depth > embeddedDepth) continue;
    embeddedDepth = /^\s*\d+ document\b/.test(line) ? depth : null;
    const label = line.trim().match(/^\d+ (?:heading|text|paragraph) (.*)$/)?.[1];
    if (label && challengePrompt.test(label)) return { page: "challenge" };
  }
  if (unavailableHeading.test(windowTitle) || (currentUrl && !/^https?:\/\//i.test(currentUrl))) return { page: "unavailable" };
  if (browserControls.some(line => /\bbutton\s+(?:Stop loading|停止加载)\b/.test(line)) ||
      /^https?:\/\/(?:www\.)?(?:dx\.)?doi\.org\//i.test(currentUrl || "")) {
    return { page: "loading" };
  }
  const expectedTitle = normalizeTitle(title);
  const titleMatches = expectedTitle.length >= 12 && normalizeTitle(windowTitle).includes(expectedTitle);
  const doiMatches = currentUrl && linkHasDoi(currentUrl, doi);
  if ([address, document?.url].some(url => url && hasDoiInLink(url) && !linkHasDoi(url, doi))) {
    return { page: "unverified" };
  }
  const activeDocument = document?.url && (!address || addressMatch);
  if (!activeDocument || !currentUrl.startsWith("https://") || (!doiMatches && !titleMatches)) {
    return { page: "unconfirmed" };
  }
  const matches = browserControls.flatMap(line => {
    const match = line.match(/^(\d+) button Save to Zotero \(([^)]+)\).*\bID: view_1009\s*$/);
    if (!match || /^(?:web\s?page|pdf|multiple|select items)\b/i.test(match[2])) return [];
    return [Number(match[1])];
  });
  return { page: "article", connector: matches.length === 1 ? matches[0] : null };
}

export async function openDesktopChrome(url, { chromePath, profileDirectory } = {}) {
  const windowsDrive = parse(homedir()).root;
  const chrome = chromePath || [
    join(windowsDrive, "Program Files"),
    join(windowsDrive, "Program Files (x86)"),
    join(homedir(), "AppData", "Local"),
  ].map(base => join(base, "Google", "Chrome", "Application", "chrome.exe")).find(existsSync);
  if (!chrome) throw new Error("Chrome was not found. Set chromePath to the desktop Chrome executable.");
  const args = ["--new-window"];
  if (profileDirectory) args.push(`--profile-directory=${profileDirectory}`);
  args.push(url);
  const child = spawn(chrome, args, { detached: true, stdio: "ignore", windowsHide: false });
  await new Promise((resolve, reject) => child.once("spawn", resolve).once("error", reject));
  child.unref();
}

async function probeZotero(doi) {
  const python = join(homedir(), "venvs", "literature_management", "Scripts", "python.exe");
  try {
    const { stdout } = await runFile(python, ["-X", "utf8", "-m", "lit", "attach", doi, "--json"], {
      cwd: repo, timeout: 6000, windowsHide: true,
    });
    return JSON.parse(stdout);
  } catch (error) {
    try { return JSON.parse(error.stdout); } catch { return { status: "failed" }; }
  }
}

async function zoteroRunning() {
  try {
    const response = await fetch("http://127.0.0.1:23119/connector/ping", {
      redirect: "error", signal: AbortSignal.timeout(2000),
    });
    return response.ok && /Zotero is running/i.test(await response.text());
  } catch {
    return false;
  }
}

async function chromeWindows(sky) {
  const apps = (await sky.list_apps()).filter(app => app.displayName === "Google Chrome" || app.id === "Chrome");
  return apps.flatMap(app => app.windows);
}

/** Run the Windows Chrome stage after direct sources and the Sci-Hub handoff. */
export async function acquireInDesktopChrome(sky, paper, options = {}) {
  const {
    title = paper.title, windowId, chromePath, profileDirectory, inspectOnly = false,
    libraryChecked = false, verifiedMissing = false, afterConnector = false,
    pageWaitMs = 18000, zoteroWaitMs = 10000, pollMs = 750,
    open = openDesktopChrome, checkZotero = probeZotero, ping = zoteroRunning,
  } = options;
  const doi = normalizeDoi(paper.doi);
  const result = { doi, url: `https://doi.org/${doi.split("/").map(encodeURIComponent).join("/")}` };
  if (title) result.title = title;
  if (paper.pdf_path) result.pdf_path = paper.pdf_path;
  const report = (status, extra) => ({ ...result, status, ...extra });
  const getNextStep = () => paper.pdf_path ? "attach_saved_pdf" : "needs_computer_use";
  const reportPage = (page) => {
    if (page === "challenge") return report("needs_human", { page });
    if (page !== "unconfirmed" || inspectOnly) return report("page_unverified", { page });
    if (paper.pdf_path) {
      return report(paper.metadata_status === "present" && paper.item_key ? "attach_saved_pdf" : "metadata_pending", { page });
    }
    return report("needs_computer_use", { page, verification_required: "pdf_title" });
  };

  if (["already_has", "attached"].includes(paper.status)) return report(paper.status);
  if (!sky?.list_apps || !sky.get_window || !sky.get_window_state || !sky.click) return report("desktop_tool_unavailable");
  if (afterConnector && windowId == null) throw new Error("Resuming a Connector attempt requires its windowId.");
  const original = await chromeWindows(sky);
  const deadline = Date.now() + pageWaitMs;
  let candidate;
  if (windowId == null) {
    const seen = new Set(original.map(window => window.id));
    await open(result.url, { chromePath, profileDirectory });
    do {
      const added = (await chromeWindows(sky)).filter(window => !seen.has(window.id));
      if (added.length > 1) return report("chrome_window_ambiguous");
      [candidate] = added;
      if (candidate || Date.now() >= deadline) break;
      await delay(pollMs);
    } while (true);
  } else {
    candidate = original.find(window => window.id === windowId);
  }
  if (!candidate) return report("chrome_window_unavailable");
  result.window_id = candidate.id;
  let window;

  if (!afterConnector) {
    // Let Chrome finish the initial navigation and let automatic challenges pass on their own.
    while (!caption(candidate) || /^(?:new tab|about:blank|新标签页)$/i.test(caption(candidate)) || challengeHeading.test(caption(candidate))) {
      if (Date.now() >= deadline) {
        return challengeHeading.test(caption(candidate))
          ? report("needs_human", { page: "challenge" })
          : report("page_unverified", { page: "loading" });
      }
      await delay(pollMs);
      candidate = (await chromeWindows(sky)).find(window => window.id === result.window_id);
      if (!candidate) return report("chrome_window_unavailable");
    }
    window = await sky.get_window({ id: candidate.id, app: candidate.app });
    let observation;
    do {
      const state = await sky.get_window_state({ window, include_text: true, include_screenshot: false });
      window = state.window;
      observation = inspectChrome(state, doi, title);
      if (["article", "unconfirmed", "unavailable", "unverified"].includes(observation.page) || Date.now() >= deadline) break;
      await delay(pollMs);
    } while (true);
    if (observation.page !== "article") return reportPage(observation.page);
    if (inspectOnly) return report("article_ready", { connector_visible: observation.connector !== null });
    const before = await checkZotero(doi);
    if (before.status === "already_has") return report("already_has", { zotero: before });
    if (before.item_key && ["needs_browser", "attachment_pending"].includes(before.status)) {
      return report(getNextStep(), { zotero: before });
    }
    if (before.status === "failed" && paper.metadata_status === "present" && paper.item_key) {
      return report(getNextStep(), { zotero: before });
    }
    const manuallyChecked = verifiedMissing && before.metadata_status === "unavailable";
    if (!(libraryChecked && (before.status === "not_in_zotero" || manuallyChecked))) {
      return report("needs_zotero_check", { zotero: before });
    }
    if (!await ping()) return report("zotero_not_running");

    // Recheck the active page and control after the Zotero preflight.
    const current = await sky.get_window_state({ window, include_text: true, include_screenshot: false });
    window = current.window;
    const ready = inspectChrome(current, doi, title);
    if (ready.page !== "article") return reportPage(ready.page);
    if (ready.connector === null) return report(paper.pdf_path ? "metadata_pending" : "needs_computer_use", { connector: "unavailable" });
    try {
      await sky.click({ window, element_index: ready.connector });
    } catch {
      return report("connector_unverified", { connector: "input_outcome_unknown" });
    }
  }

  const zoteroDeadline = Date.now() + zoteroWaitMs;
  let after;
  do {
    after = await checkZotero(doi);
    if (after.status === "already_has") return report("already_has", { zotero: after });
    if (after.status === "failed" || Date.now() >= zoteroDeadline) break;
    await delay(pollMs);
  } while (true);
  if (after.item_key && ["needs_browser", "attachment_pending"].includes(after.status)) {
    return report(getNextStep(), { zotero: after });
  }
  if (after.status === "not_in_zotero") return report(paper.pdf_path ? "metadata_pending" : "needs_computer_use", { zotero: after });
  return report("connector_unverified", { zotero: after });
}
