# Literature Management

个人论文管理工具。先获取全文，再按需登记 Zotero 条目、挂载 PDF、解析全文和生成消化报告。

用于个人 Zotero 文献管理。CLI 可独立使用，支持浏览器操作的 Agent 可以接手资料入库和 PDF 获取。

## 快速开始

```bat
setup.bat
run.bat quick 10.1126/sciadv.adi2181 --json
run.bat attach 10.1126/sciadv.adi2181 --pdf "paper.pdf" --json
```

Windows 启动脚本使用 `uv` 管理 Python 3.12。虚拟环境在 `%USERPROFILE%\venvs\literature_management`。已激活 Python 环境时也可以用 `python -m lit`。

## 命令一览

| 命令 | 用途 |
|------|------|
| `lit import <DOI/URL/图片>` | 注册论文到 Zotero（不下载 PDF） |
| `lit quick <DOI/collection> --json` | 尝试直连全文，核验 PDF，返回文件、挂载结果或待处理渠道 |
| `lit attach <DOI/collection> --json` | 检查 Zotero 缺口，返回浏览器待获取条目和 DOI 链接 |
| `lit attach <DOI> --pdf <path> --json` | 核验本次下载的主文 PDF 并挂载到对应条目 |
| `lit verify-pdf <DOI> --pdf <path> --title <题名> --json` | 核验本地 PDF 内的题名和 DOI，独立于 Zotero |
| `lit scholar <Scholar_URL>` | 批量抓取学者所有论文 → 注册到 Zotero |
| `lit pdf <DOI>` | 查找本地 PDF 路径 |
| `lit parse <pdf>` | MinerU API 解析 PDF → Markdown |
| `lit digest <collection>` | 生成文献消化模板 |
| `lit discover-s2 <author>` | S2 profile 发现 + 全量审计 |
| `lit track <author>` | 增量检测作者新论文 |
| `lit build-affiliations <author>` | 构建年度 affiliation 数据库（OpenAlex） |
| `lit maintain` | 文件库健康检查 |
| `lit qr <DOI>` | 生成 QR 码 |

## 论文获取

1. **直连和 OA。** 先运行 `lit quick <DOI> --json`。已有核验通过的 Zotero 附件时直接复用，否则尝试 Crossref 全文链接、arXiv 和 OpenAlex。配置 `OPENALEX_API_KEY` 后也可取 OpenAlex 托管 PDF。OpenAlex 查询失败时可用 Unpaywall 回退。若 Zotero 条目尚未登记，`quick` 保留已核验的文件路径，待后续挂载。
2. **Sci-Hub 待办。** 直连未取得 PDF，且能够确认论文发表于 2020 年及以前时，`pending_sources` 将 `Sci-Hub` 排在 `Zotero Connector` 和 `Computer Use` 前。2021 年及以后、年份无法确认或日期在截止线两侧时直接进入后续渠道。已有核验过的条目时省去 Connector。Sci-Hub 为待办阶段，手动取得的 PDF 仍须检查题名和 DOI。
3. **桌面 Chrome Connector。** 保持 Zotero 桌面端打开，在目标库按 DOI 查重，然后使用装有 Zotero Connector 的桌面 Chrome。候选页面和文章身份核对后，适配器可点击 Chrome 工具栏中的条目保存按钮。已有条目时复用。直连阶段已保留文件时，保存完条目后先确认 Connector 是否已附带 PDF，其余情况用 `lit attach <DOI> --pdf <path> --json` 挂载保留的文件。
4. **桌面 Computer Use。** 仍缺 PDF 时，在同一个桌面 Chrome 窗口用当前会话的访问权限下载主文。网页按钮可能直接产生下载，也可能打开 PDF 阅读器。按实际结果继续，从 Chrome 下载记录确认新文件。如果交接返回 `verification_required: "pdf_title"`，先用 `lit verify-pdf <DOI> --pdf <path> --title "<可信题名>" --json` 检查文件内的题名，确认后再用 `lit attach --pdf` 挂载。

批处理可对 collection 运行 `quick --json`，再按各条的状态继续。`attached` 和 `already_has` 表示确认了附件。`attachment_pending` 保留有待同步的附件或已下载文件，`needs_browser` 表示仍需浏览器取得 PDF。逐家出版商维护的接口已退出正常运行流程，相关源码保留用于追溯。

## Codex Windows 桌面 Chrome

在 Codex 的 `node_repl` 中加载 `@oai/sky` 和 [桌面 Chrome 适配器](scripts/desktop-chrome.mjs)。把 `quick --json` 的单篇结果作为 `paper`。例如，先检查可用页面和 Connector 按钮。

```js
const { sky } = await import("@oai/sky");
const { pathToFileURL } = await import("node:url");
const { acquireInDesktopChrome } = await import(
  pathToFileURL(String.raw`<仓库的绝对路径>\scripts\desktop-chrome.mjs`).href
);
const browserStep = await acquireInDesktopChrome(sky, paper, { inspectOnly: true });
```

脚本从 Chrome 地址栏或活动文档读取 URL。URL 没有 DOI 时，使用 `quick` 返回的 Zotero 或 Crossref 题名核对页面，也可以传入核对过的 `title`。页面身份无法确认时，可以转入同窗下载，待 PDF 题名核验后再入库。Chrome 显示验证码、访问错误或其它 DOI 时分别暂停或报错。Windows Computer Use 停止时，保留原窗口与已有文件供后续处理。

`profileDirectory` 可指定装有 Connector 的 Chrome 配置。使用 `windowId` 复用返回的 `window_id`。遇到人机验证，交接给用户在原窗口完成，之后用同一个 `windowId` 恢复。`libraryChecked: true` 表示已检查目标 Zotero 库。仅当本地 API 无法查询且已在运行中的 Zotero 目标库手工确认 DOI 不存在时，才加 `verifiedMissing: true`。Connector 已点击、正在等待结果时，用 `afterConnector: true` 和原 `windowId` 检查结果。完整状态说明见 [SKILL.md](SKILL.md)。

## 论文追踪系统

基于 Semantic Scholar + OpenAlex + CrossRef 三源：

```
lit discover-s2 <author> --save      # 发现 S2 profile + DOI 反查 + 全量审计
lit track <author>                   # 增量检测新论文（置信度分层）
lit build-affiliations <author>      # OpenAlex 年度 institution 数据
```

- **S2** 负责论文发现（profile-scoped）
- **OpenAlex** 负责 institution 数据（batch 查询，~90% 覆盖率）
- **CrossRef** 做 fallback
- **DOI 是唯一稳定 key**：查重、注册、下载全程用 DOI

## Zotero 同步

新获取流程通过 Zotero 10 的 Local API 查询当前库与附件，沿用 Zotero 自身的同步设置。在 Zotero 的高级设置启用本地 API 后可读库。程序上传需要单独授权并设置 `LIT_ZOTERO_LOCAL_API_KEY`，也可在 Zotero 中手动附加待挂载文件。现有依赖 Zotero Web API 的导入和追踪仍使用 `config.yaml`，可从 `config.yaml.example` 复制模板。[Zotero Local API](https://www.zotero.org/support/dev/web_api/v3/local_api)

## 项目结构

```
├── lit/                    # 主包
│   ├── cli.py              # CLI 入口
│   ├── core/               # 配置、Zotero 本地 API、论文 PDF 核验
│   ├── batch/              # 直连获取、浏览器交接、挂载
│   ├── download/           # Crossref、arXiv、OpenAlex、Unpaywall
│   ├── discover/           # Scholar 抓取、import、tracker
│   ├── digest/             # 文献消化模板 + 解析
│   └── maintain.py         # 健康检查
├── publisher/              # 已退役的出版商适配器
├── scripts/desktop-chrome.mjs  # Windows 桌面 Chrome 的 Zotero Connector 交接
├── references/             # 架构文档（25 篇）
├── debug/                  # 调试/批量脚本
├── config.yaml.example     # 配置模板
├── requirements.txt
└── setup.bat               # 一键安装
```

## 前置要求

- **Windows** 启动脚本和 **Python 3.12**。Codex 的浏览器阶段使用带 Connector 的桌面 Chrome 和 Windows Computer Use。
- **Zotero 10** 桌面端、本地 API 与浏览器 Connector。机构期刊沿用浏览器已有访问权限。
- **MinerU** API token（PDF 解析用，[mineru.net](https://mineru.net) 免费注册）

## 配置

需要自定义时，编辑 `config.yaml`。

```yaml
zotero:
  library_id: "0"
  library_type: "user"

download:
  temp_dir: "%USERPROFILE%/Downloads/literature-agent"
```

## 开发

单目录开发，此目录即唯一工作目录：

```bash
git add -A && git commit -m "描述" && git push origin main
```

详见 `AGENTS.md`（开发约定）、`references/`（架构文档）、`SKILL.md`（完整 skill 定义）。

## License

Personal use.
