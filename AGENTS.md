# Literature Management

在当前仓库中维护代码，按逻辑单元提交。CLI 和 Agent 浏览器能力独立，Windows 在 `%USERPROFILE%\venvs\literature_management` 使用 `uv` 管理的 Python 3.12。

## 文档导航

| 文件 | 什么时候看 |
|------|-----------|
| `SKILL.md` | 用法、各子命令、故障排查 |
| `references/architecture.md` | 旧版下载架构和适配器历史 |
| `references/legacy.md` | 旧版入口参考（`main.py`, `zot.py`, `people.py`） |
| `README.md` | 当前论文获取、配置与启动 |
| `references/digest-workflow.md` | Scholar digest 填充方法论 + 增量消化工作流 |
| `references/paper-digest-workflow.md` | Paper digest 单篇精读工作流 |
| `references/people-guide.md` | 人机合作流程详细说明 |

## 主入口：`python -m lit <command>`

```bash
# 注册（不下载 PDF）
python -m lit scholar <URL> [--max-papers N] [--scrape-only]
python -m lit import <DOI_or_URL_or_image_path>

# 直连获取与结构化待办
python -m lit quick <DOI|collection> [--parent People] [--limit N] [--json]

# 浏览器交接和 PDF 挂载
python -m lit attach <DOI|collection> [--parent People] [--limit N] [--json]
python -m lit attach <DOI> --pdf <path> [--item-key <key>] [--json]
python -m lit verify-pdf <DOI> --pdf <path> --title <trusted-title> [--json]

# 查本地 PDF 路径
python -m lit pdf <DOI>

# 其他
python -m lit parse <pdf_path> [--output <md>] [--item-key <key>]
python -m lit digest <collection_name>
python -m lit maintain [--collection X] [--fix] [--dry-run]
python -m lit qr <DOI>
python -m lit track <author> [--download]
```

## 获取架构

获取顺序是直连和 OA → Sci-Hub 待办 → 桌面 Chrome 的 Zotero Connector → 同一 Chrome 窗口里的桌面 Computer Use。已有核验过的 Zotero 附件时直接复用。尚无 Zotero 条目也会先尝试 OA，找到的 PDF 留待登记后挂载。CLI 的 `import` 仍用于没有 Connector 的元数据导入。

- `lit/batch/quick.py` 编排直连下载、PDF 身份核验和挂载。`lit/download/quick_download.py` 串联 Crossref TDM、arXiv、OpenAlex 和 Unpaywall。OpenAlex 托管文件使用可选的 `OPENALEX_API_KEY`。直连未取得文件时，仅当同 DOI 的 Zotero 或 Crossref 出版日期表明论文早于 2021 年，`pending_sources` 才在 `Zotero Connector` 和 `Computer Use` 前列出 Sci-Hub。年份缺失或日期在截止线两侧时跳过此待办。已确认条目时跳过 Connector。
- `scripts/desktop-chrome.mjs` 提供 `acquireInDesktopChrome(sky, paper, options)`。Codex Windows 在 `node_repl` 加载 `@oai/sky` 和此绝对文件 URL 模块。可用 `inspectOnly` 检查页面和 Connector，`windowId` 重用原窗口。适配器从地址栏或活动文档读取 URL，必要时用可信题名核对页面。页面身份无法确认时返回 `needs_computer_use` 和 `verification_required: "pdf_title"`。在同窗下载后用 `lit verify-pdf` 按可信题名校验，再进入挂载流程。已有文件的 `attach_saved_pdf` 交给 `lit attach --pdf`。
- `lit/batch/attach.py` 返回浏览器交接，或验证并挂载 `--pdf` 指定的文件。`lit/core/pdf_identity.py` 检查文件与 DOI、标题。`lit/core/zotero_local.py` 校验目标 Zotero 库和本地附件文件。附件记录缺少文件时保留待处理状态。
- `lit/batch/common.py` 为 `quick` 遍历 collection 并调用单篇流程，继承 `lit stop` 的停止信号。`lit/cli.py` 的 JSON 输出提供逐篇状态和下一步所需数据。
- `lit/download/engine.py`、旧 Sci-Hub CDP 实现及 `publisher/` 是历史实现。正常入口通过宿主浏览器交接获取 PDF。原 `start_browser.bat` 和 `python main.py` 的下载入口已退役。
- 发现、元数据和精读继续使用 Zotero。原 Web API 操作在 `lit/core/zotero.py`。文档文件名的 DOI 转换在 `format_doi_filename()`。

## 开发约定

- 在 Windows 使用 `setup.bat` 安装依赖，`run.bat` 从项目虚拟环境运行。经 Bash 执行 Python 时设置 `PYTHONIOENCODING=utf-8`。
- `lit/core/config.py` 加载配置，`config.yaml.example` 记录可选项。凭据通过环境变量或本机配置提供。
- 桌面 Computer Use 按页面现有访问权限获取全文，分别检查直接下载和进入 PDF 阅读器两条分支。CLI 接手本次完成的本地文件，挂载前检查条目和文件身份。

## 关键 Gotchas

- `lit.core.zotero.delete_item()`：必须先 `fetch` item 拿 version info 再删（pyzotero 要求）
- Zotero Desktop API 返回 403 时，先核对桌面端是否开启本地 API。写入使用单独授权的 `LIT_ZOTERO_LOCAL_API_KEY`。
- `libraryChecked` 只在核对目标库后设置。Local API 无法查询时，仅在运行中的 Zotero 目标库手动按 DOI 确认无条目后设置 `verifiedMissing`。人机验证交给用户在原窗口完成，用原 `windowId` 恢复。Connector 已点击后用 `afterConnector` 和原 `windowId` 轮询，避免重复点击。
- Connector 保存以及 `--pdf` 挂载都以对应条目和有实际文件的附件为完成条件。

## TODO / Ideas（未排期）

### 被引链接图（Citation Map）

**状态：设计阶段，plan 见 `../Deep_research/plan.md` Phase 1B**

S2 API 直接提供引用关系 + context，不需要自己 parse 全文。两个方向：
- ref（引用了谁）= 死数据，永久缓存
- fwd（被谁引用）= 活数据，TTL 30 天

CLI：`lit cite ref|fwd|ctx <DOI>`，输出带 `in_zotero` 标记。
模块：`lit/cite/{s2_client,cache,cli}.py`。

### Line-Addressable Evidence Chunks

> 来源：[scholaraio](https://github.com/ZimoLiao/scholaraio) `services/chunks.py`

**问题**：`lit search` 命中返回论文级粒度，不知道证据在 full.md 哪个位置。deep research 的来源标注也只能到 `[full: Cheng2015]`，不能到行。

**设计**：parse 完成后自动建 chunk index。

- 按 markdown heading 分节（MinerU 输出已有结构化 heading）
- 段落合并到 ~4800 字符，保留原始 1-indexed `start_line`/`end_line`
- FTS5 `snippet()` 返回高亮片段 + section_title + 行号范围
- `content_hash` 做增量 reindex（只重建改动的 chunk）

```python
@dataclass(frozen=True)
class PaperChunk:
    paper_id: str       # DOI
    section_title: str  # e.g. "Methods"
    seq: int            # chunk 序号
    start_line: int     # ← full.md 的原始行号
    end_line: int
    text: str
    content_hash: str
```

`lit search` 返回格式升级：命中从 `{doi, title, snippet}` → `{doi, title, section, start_line, end_line, snippet}`。

**不需要 vector DB**——纯 FTS5 over chunks，BM25 即可。vector 是另一个 feature，不耦合。
