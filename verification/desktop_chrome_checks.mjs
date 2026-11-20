import assert from "node:assert/strict";
import test from "node:test";
import { acquireInDesktopChrome, inspectChrome } from "../scripts/desktop-chrome.mjs";

const paper = { doi: "10.1234/demo.1", title: "Optical Imaging with Structured Light" };
const articleUrl = `https://publisher.example/doi/${paper.doi}`;
const resolverUrl = `https://doi.org/${paper.doi}`;
const existingWindow = { id: 101, app: "Chrome" };
const paperWindow = { id: 202, app: "Chrome" };
const item = { status: "needs_browser", item_key: "BCDE2345" };
const absent = { status: "not_in_zotero" };
const failed = { status: "failed" };
const savedPdf = "C:/Downloads/open-access-article.pdf";

function state({ title = paper.title, url = articleUrl, address = url, connector = true, content = "" } = {}) {
  return {
    window: { ...paperWindow, title: `${title} - Google Chrome` },
    accessibility: {
      tree: [
        "1 pane Browser",
        "  2 toolbar Toolbar ID: view_1000",
        `    3 text field Address and search bar${address ? ` Value: ${address.slice(8)}` : ""} ID: view_1012`,
        connector ? "    4 button Save to Zotero (Atypon Journals) ID: view_1009" : "    4 button Extensions",
        `  5 document ${title}${url ? ` Value: ${url}` : ""} ID: RootWebArea`,
        ...content.split("\n").filter(Boolean),
      ].join("\n"),
    },
  };
}

function mockDesktop(initialState = state(), zoteroResults = []) {
  const calls = { open: [], click: [], check: [], state: [], ping: 0 };
  let page = initialState;
  let launched = false;
  const sky = {
    async list_apps() {
      const windows = launched ? [existingWindow, page.window] : [existingWindow];
      return [{ id: "Chrome", displayName: "Google Chrome", windows }];
    },
    async get_window({ id, app }) {
      assert.equal(id, paperWindow.id);
      assert.equal(app, paperWindow.app);
      return paperWindow;
    },
    async get_window_state({ window }) {
      calls.state.push(window.id);
      assert.equal(window.id, paperWindow.id);
      return page;
    },
    async click({ window, element_index }) {
      calls.click.push([window.id, element_index]);
    },
  };
  const options = {
    pageWaitMs: 0,
    zoteroWaitMs: 0,
    async open(url) {
      calls.open.push(url);
      launched = true;
    },
    async checkZotero(doi) {
      calls.check.push(doi);
      assert.ok(zoteroResults.length, "Unexpected Zotero check");
      return zoteroResults.shift();
    },
    async ping() {
      calls.ping++;
      return true;
    },
  };
  return { sky, options, calls, setPage: value => { page = value; } };
}

test("recognizes the exact article and the native Connector button", async () => {
  const { sky, options, calls } = mockDesktop();
  assert.deepEqual(inspectChrome(state(), paper.doi, paper.title), { page: "article", connector: 4 });

  const result = await acquireInDesktopChrome(sky, paper, { ...options, inspectOnly: true });
  assert.equal(result.status, "article_ready");
  assert.equal(result.connector_visible, true);
  assert.deepEqual(calls.open, [resolverUrl]);
  assert.deepEqual(calls.state, [paperWindow.id]);
  assert.deepEqual(calls.click, []);
});

test("ignores an embedded hCaptcha in an article footer", () => {
  const body = Array.from({ length: 15 }, (_, index) => `    ${6 + index} text Article body`).join("\n");
  const footer = [
    "    21 document hCaptcha Value: https://hcaptcha.example/check ID: RootWebArea",
    "      22 heading Verify you are human",
  ].join("\n");
  for (const content of [`${body}\n${footer}`, footer]) {
    assert.deepEqual(inspectChrome(state({ content }), paper.doi, paper.title), { page: "article", connector: 4 });
  }
});

test("does not match partial DOI paths or Connector lookalikes inside the page", () => {
  assert.deepEqual(inspectChrome(state({ url: `${articleUrl}2` }), paper.doi, paper.title), {
    page: "unverified",
  });
  const fakeButton = "    6 button Save to Zotero (Atypon Journals) ID: view_1009";
  assert.deepEqual(inspectChrome(state({ connector: false, content: fakeButton }), paper.doi, paper.title), {
    page: "article", connector: null,
  });
});

test("matches a known title when the publisher's article URL has no DOI", () => {
  const article = state({ url: "https://publisher.example/science/article/pii/S123456789" });
  assert.deepEqual(inspectChrome(article, paper.doi), { page: "unconfirmed" });
  assert.deepEqual(inspectChrome(article, paper.doi, paper.title), { page: "article", connector: 4 });
});

test("reads the active Chrome document URL if the address bar omits it", () => {
  assert.deepEqual(inspectChrome(state({ address: null }), paper.doi), { page: "article", connector: 4 });
  const mismatch = state({ url: `${articleUrl}2`, address: articleUrl });
  assert.deepEqual(inspectChrome(mismatch, paper.doi, paper.title), { page: "unverified" });
});

test("allows the same-window download and requires PDF title verification when Chrome cannot confirm the URL", async () => {
  const hiddenUrl = state({ url: null });
  const { sky, options, calls } = mockDesktop(hiddenUrl);
  const result = await acquireInDesktopChrome(sky, paper, { ...options, libraryChecked: true });
  assert.equal(result.status, "needs_computer_use");
  assert.equal(result.window_id, paperWindow.id);
  assert.equal(result.verification_required, "pdf_title");
  assert.equal(result.title, paper.title);
  assert.deepEqual(calls.check, []);
  assert.deepEqual(calls.click, []);
  const inspect = await acquireInDesktopChrome(sky, paper, { ...options, inspectOnly: true, windowId: result.window_id });
  assert.equal(inspect.status, "page_unverified");
});

test("a challenge still blocks the download handoff when the browser URL is unavailable", async () => {
  const challenge = state({ url: null, content: "    6 heading Verify you are human" });
  const { sky, options, calls } = mockDesktop(challenge);
  const result = await acquireInDesktopChrome(sky, paper, options);
  assert.equal(result.status, "needs_human");
  assert.deepEqual(calls.check, []);
  assert.deepEqual(calls.click, []);
});

test("waits on an active CAPTCHA and resumes in the same window once the article is visible", async () => {
  const challenge = state({ content: "    6 heading Verify you are human" });
  const { sky, options, calls, setPage } = mockDesktop(challenge, [absent, item]);

  const blocked = await acquireInDesktopChrome(sky, paper, { ...options, libraryChecked: true });
  assert.equal(blocked.status, "needs_human");
  assert.equal(blocked.window_id, paperWindow.id);
  assert.deepEqual(calls.check, []);
  assert.deepEqual(calls.click, []);

  setPage(state());
  const resumed = await acquireInDesktopChrome(sky, paper, {
    ...options, windowId: blocked.window_id, libraryChecked: true,
  });
  assert.equal(resumed.status, "needs_computer_use");
  assert.deepEqual(resumed.zotero, item);
  assert.deepEqual(calls.open, [resolverUrl]);
  assert.deepEqual(calls.click, [[paperWindow.id, 4]]);
});

test("waits on a visible Chrome challenge caption before capturing page state", async () => {
  const { sky, options, calls } = mockDesktop(state({ title: "Just a moment..." }));
  const result = await acquireInDesktopChrome(sky, paper, { ...options, libraryChecked: true });
  assert.equal(result.status, "needs_human");
  assert.equal(result.window_id, paperWindow.id);
  assert.deepEqual(calls.state, []);
  assert.deepEqual(calls.click, []);
});

test("avoids duplicate saves when a matching item exists or Zotero cannot be checked", async () => {
  for (const [before, expected] of [[item, "needs_computer_use"], [failed, "needs_zotero_check"]]) {
    const { sky, options, calls } = mockDesktop(state(), [before]);
    const result = await acquireInDesktopChrome(sky, paper, { ...options, libraryChecked: true });
    assert.equal(result.status, expected);
    assert.equal(result.window_id, paperWindow.id);
    assert.equal(calls.ping, 0);
    assert.deepEqual(calls.click, []);
  }
});

test("uses a manual DOI check only when the Zotero library API is unavailable", async () => {
  const unavailable = { status: "failed", metadata_status: "unavailable" };
  const confirmed = mockDesktop(state(), [unavailable, unavailable]);
  const result = await acquireInDesktopChrome(confirmed.sky, paper, {
    ...confirmed.options, libraryChecked: true, verifiedMissing: true,
  });
  assert.equal(result.status, "connector_unverified");
  assert.deepEqual(confirmed.calls.click, [[paperWindow.id, 4]]);

  const ambiguous = mockDesktop(state(), [failed]);
  const blocked = await acquireInDesktopChrome(ambiguous.sky, paper, {
    ...ambiguous.options, libraryChecked: true, verifiedMissing: true,
  });
  assert.equal(blocked.status, "needs_zotero_check");
  assert.deepEqual(ambiguous.calls.click, []);
});

test("hands off a previously saved OA PDF for attachment to the matching item", async () => {
  for (const [checks, expectedClicks] of [[[item], []], [[absent, item], [[paperWindow.id, 4]]]]) {
    const { sky, options, calls } = mockDesktop(state(), checks);
    const result = await acquireInDesktopChrome(sky, { ...paper, pdf_path: savedPdf }, {
      ...options, libraryChecked: true,
    });
    assert.equal(result.status, "attach_saved_pdf");
    assert.equal(result.pdf_path, savedPdf);
    assert.deepEqual(result.zotero, item);
    assert.deepEqual(calls.click, expectedClicks);
  }
});

test("rechecks an accepted Connector attempt for the verified attachment without clicking again", async () => {
  const attached = { status: "already_has", item_key: item.item_key, pdf_path: "C:/Zotero/paper.pdf" };
  const { sky, options, calls } = mockDesktop(state(), [absent, failed, attached]);
  const unconfirmed = await acquireInDesktopChrome(sky, paper, { ...options, libraryChecked: true });
  assert.equal(unconfirmed.status, "connector_unverified");

  const confirmed = await acquireInDesktopChrome(sky, paper, {
    ...options, windowId: unconfirmed.window_id, afterConnector: true,
  });
  assert.equal(confirmed.status, "already_has");
  assert.deepEqual(confirmed.zotero, attached);
  assert.deepEqual(calls.open, [resolverUrl]);
  assert.deepEqual(calls.click, [[paperWindow.id, 4]]);
});

test("hands off to desktop Computer Use when the Connector control is unavailable", async () => {
  const { sky, options, calls } = mockDesktop(state({ connector: false }), [absent]);
  const result = await acquireInDesktopChrome(sky, paper, { ...options, libraryChecked: true });
  assert.equal(result.status, "needs_computer_use");
  assert.equal(result.connector, "unavailable");
  assert.equal(result.window_id, paperWindow.id);
  assert.deepEqual(calls.click, []);
});

test("handles an unavailable desktop Computer Use tool without launching Chrome", async () => {
  const { options, calls } = mockDesktop();
  const result = await acquireInDesktopChrome(undefined, paper, options);
  assert.equal(result.status, "desktop_tool_unavailable");
  assert.deepEqual(calls.open, []);
  assert.deepEqual(calls.check, []);
});
