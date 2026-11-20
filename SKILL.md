---
name: literature-skill
description: |
  用 Zotero 管理个人论文。处理 DOI、论文链接和截图引用，优先从直连和开放获取渠道取得 PDF，再按需用桌面 Chrome 的 Zotero Connector 或 Computer Use 补齐条目和全文。支持附件核验、批量补 PDF、作者追踪、全文解析、文献消化和 DOI 二维码。触发示例：下载论文、收藏论文、图片引用、更新 digest、download paper、save to Zotero、extract citations from image。
---

# Literature Skill

Zotero 保存条目、附件和 collection。CLI 可以独立运行，浏览器操作由具备相应能力的 Agent 接手。以本文件所在目录为项目根目录。Windows 首次运行 `setup.bat`，再使用 `run.bat <命令>`。以下示例使用已配置 Python 环境中的 `python -m lit`。

## 单篇获取

1. **尝试直连和 OA。** 运行 `python -m lit quick <DOI> --json`。Zotero 已有核验通过的主文时直接复用。其余情况依次尝试 Crossref 全文链接、arXiv 和 OpenAlex OA 候选，OpenAlex 查询失败时可用已配置的 Unpaywall 回退。CLI 核验 PDF 可读性及身份。已有登记条目时尝试挂载，尚无条目时保留已核验 PDF 的 `pdf_path`，再进入 Connector 阶段。
2. **读取 Sci-Hub 待办。** `quick` 仅在直连未取得可核验 PDF 且确认论文发表于 2020 年及以前时，把 `Sci-Hub` 排在 `Zotero Connector` 和 `Computer Use` 前。2021 年及以后或年份无法确认时直接进入后续渠道。对已核验过的条目省去 Connector 登记。手动取得的文件先用可信题名和 DOI 核验，再按文件挂载流程处理。
3. **在桌面 Chrome 使用 Zotero Connector。** 保持 Zotero 桌面端开启，在目标库按 DOI 查重，确认目标 collection。Codex Windows 按下节调用桌面 Chrome 适配器。Connector 已取得且 Zotero 已核验附件时结束获取。已有直连阶段保留的 PDF 时，继续用该文件挂载。无浏览器的元数据任务可用 `python -m lit import <DOI或URL>`。
4. **在同一桌面 Chrome 窗口用 Computer Use 补全文。** 在当前会话有访问权的出版商或机构页面，从题名附近文字、按钮可访问名称或提示文字定位主文 PDF。能读取页面 URL 和题名时先核对。也可在另一个已验证的 OA 落地页继续，优先复用原窗口。点击网页下载控件前，先记录当前下载列表。点击后页面可能留在原处并开始下载，也可能打开 PDF 阅读器或新标签。如果打开阅读器，定位阅读器工具栏 `Download`，下载原始副本。两条分支都以 Chrome 下载记录中的本次已完成文件为准，核对本地位置和文件身份。需要用户验证或桌面工具停止时保留窗口、DOI 和原因。
5. **挂载本次取得的文件。** 对直连阶段保留的 PDF 或本次桌面 Chrome 下载，运行 `python -m lit attach <DOI> --pdf "<本地路径>" --json`。已知条目 key 时可加 `--item-key <key>`，CLI 会核对它与 DOI 是否匹配。保留待挂载文件和错误信息，供重试或在 Zotero 中手动添加。逐家出版商维护的适配器已退出论文获取流程。

## Codex Windows 桌面 Chrome 交接

在 `node_repl` 中从 `@oai/sky` 加载 `sky`，按 [README](README.md#codex-windows-桌面-chrome) 的示例从绝对文件 URL 导入 `scripts/desktop-chrome.mjs`，调用 `acquireInDesktopChrome(sky, paper, options)`。`paper` 可以是 `quick --json` 的单篇结果。传入 `title` 作为 DOI 不出现在页面 URL 时的身份依据，使用 Crossref 或已核对的论文题名。默认定位新打开的桌面 Chrome 窗口。对于安装 Connector 的其他 Chrome 配置，可指定 `profileDirectory`。

| 情况 | 调用与处理 |
|------|-----------|
| 首次检查页面 | `inspectOnly: true` 只导航或检查页面身份和 Connector 可见性。`article_ready` 返回 `window_id` 和 `connector_visible`。 |
| 人机验证 | `needs_human` 时让用户在当前窗口处理。之后把返回的 `window_id` 作为 `windowId` 重新调用，继续检查同一页面。 |
| 页面身份无法确认 | `needs_computer_use` 加 `verification_required: "pdf_title"` 时，在同一窗口尝试下载。文件下载完成后执行 `python -m lit verify-pdf <DOI> --pdf "<路径>" --title "<可信题名>" --json`。优先使用交接返回的 `title`，也可按目标 DOI 从 Zotero 或 Crossref 获取题名。`verified` 后才挂载。 |
| 准备点击 Connector | 先核对实际保存目标和 Zotero 条目，再传 `libraryChecked: true`。本地 API 无法查询时，只有在运行中的 Zotero 目标库手工按 DOI 确认无条目后，才同时传 `verifiedMissing: true`。 |
| Connector 已点击 | 轮询附件或检查结果时使用 `afterConnector: true` 和原 `windowId`，该调用只轮询 Zotero。结果依旧未验证时先在 Zotero 界面检查。 |
| Connector 结果 | `already_has` 表示验证通过。`attach_saved_pdf` 交给 `lit attach --pdf`，直接使用此前保留的 `pdf_path`。`needs_computer_use` 交给同一窗口的桌面 Computer Use。`needs_zotero_check`、`metadata_pending` 或 `connector_unverified` 提示先核对 Zotero。 |

## 批量获取

```text
python -m lit quick "collection 名" --json
python -m lit attach "collection 名" --json
```

两个批量命令可用 `--parent <名称>` 指定父 collection（默认 `People`），用 `--limit <篇数>` 小批运行。`quick` 逐条获取，在 `results` 中报告结果。`attach` 不带 `--pdf` 时只列出未解决条目，便于继续浏览器获取或确认同步。已有 `quick --json` 的待处理条目时，直接按其 `results` 继续即可。`--pdf` 和 `--item-key` 仅用于单篇。

在同一仓库一次运行一个 `quick` 批量任务，停止信号和 PID 文件由批次共用。`python -m lit stop` 会在当前论文处理完毕后停止批次。前台也可用 `Ctrl+C` 请求停止。Windows 的 `python -m lit stop --force` 会强制终止该批次进程树。

## CLI 结果

`--json` 将结构化结果写到标准输出，诊断信息走标准错误。单篇结果含 `doi`、`item_key`、`att_key`、`url` 和 `status`。适用时也会报告 `pdf_path`、`source`、`version`、`landing_urls`、`pending_sources` 或 `error`。`quick` 的 `metadata_status` 区分目标 Zotero 条目已确认（`present`）、已确认缺失（`missing`）或无法核实（`unavailable`）。`publication_year_status` 区分已知年份（`known`）、未知（`unknown`）、日期在 2021 年截止线两侧（`conflicting`）。批次的 `results` 保存逐条状态。批次状态可为 `ok`、`failed`，`quick` 还可返回 `stopped`。`ok` 说明批处理正常结束，待处理项须按逐条状态继续。

| 单篇状态 | 后续处理 |
|---------|---------|
| `attached` / `already_has` | Zotero 已挂载或已有 PDF。 |
| `not_in_zotero` | `attach` 中出现时，核对目标库并用 Connector 或 `lit import` 保存条目。 |
| `needs_browser` | 按 `pending_sources` 和候选链接继续，或保留待办。 |
| `attachment_pending` | 已保留 PDF 时，根据 `metadata_status` 和 `pending_sources` 登记条目并挂载。现有附件待同步时查看 `att_key` 和 `error`。 |
| `failed` | 读 `error` 并保留已有文件。 |

## Zotero 和其他命令

在 Zotero 的高级设置启用本地 API 读取。程序通过 Zotero 10 写入附件需要授权并设置 `LIT_ZOTERO_LOCAL_API_KEY`。如果本地 API 拒绝访问，先在桌面端确认目标库状态。`lit import`、作者追踪等现有 Web API 流程使用 `config.yaml` 中的 Zotero 配置。DOI 用于去重，传入条目 key 时仍核对 DOI。OCR 和 Crossref 匹配需要复查，`crossref_score` 小于 30 时尤其如此。安装、OA 配置和同步说明见 [README](README.md)。

```text
python -m lit import <DOI、URL 或图片路径>
python -m lit scholar <Scholar_URL>
python -m lit pdf <DOI>
python -m lit parse <pdf> [--item-key <key>]
python -m lit digest <collection>
python -m lit maintain [--collection X] [--fix]
python -m lit qr <DOI>
python -m lit discover-s2 <author> [--save|--download]
python -m lit track <author> [--download]
python -m lit build-affiliations <author> [--save] [--sample N]
```

## 工作流程

| 用户意图 | 命令编排 |
|---------|---------|
| 下载这篇论文 | 按单篇流程尝试直连和 OA，按需登记 Zotero 和补全文。 |
| 只加进 Zotero | 用 Connector 保存，或用 `lit import <DOI>` 注册元数据。 |
| 帮我填满这个库的 PDF | `lit quick <collection> --json`，再处理需要浏览器或挂载的条目。 |
| 收集某学者所有论文 | `lit scholar <URL>` → 清洗 → 批量获取 PDF → `lit digest`。 |
| **追踪新论文** | `lit discover-s2 <author> --save` → `lit track <author>` → `lit build-affiliations <author> --save` → **汇报轨迹 + 主动索要 bio page 手动补缺**（详见 `references/tracking-architecture.md`） |
| **降噪清理 collection** | `debug/collection_audit.py`（OpenAlex 逐篇审计）→ `debug/remove_from_collections.py`（移除假阳性，item 留库）→ 用户在 Unfiled 复查 |
| **"更新 digest"** | 读已有 digest.md → diff Zotero 找新论文 → 逐篇深读 → 手术式更新（详见 `references/digest-workflow.md`） |
| **"精读这篇论文"** | `lit parse <pdf>` → 深读全文 → paper digest（详见 `references/paper-digest-workflow.md`） |
| 图片 OCR 导入 | `lit import <image_path>` → 核对 DOI → 单篇获取流程。 |
| **"读读吸收一下"** | 加入 Zotero → **提炼可执行改进**（见下方原则），不是输出思想总结 |

### 内容吸收 ≠ 思想总结

当用户分享文章/综述让你"读一读、吸收一下"时，**不要只输出思想总结和要点概括**。用户自己会读原文——他需要的是 agent 从外部视角提炼的增量价值：

1. **从"这能怎么改进我们现有的工具和流程"角度提炼可执行操作**
2. 每条建议必须具体到：改哪个文件的哪个部分、新增什么字段/规则/步骤
3. 区分"值得现在动手"和"记到 draft 以后看"
4. 用户筛选后，agent 立即执行获批的改动（增量 append，保持原有信息）

教训（2026-06-25）：AI4Research 综述分享后，agent 先输出了纯思想总结（六层架构、核心论点），被用户纠正"别光总结思想，想一想可以提炼出哪些可执行操作的"。

## 人机合作流程（大型学者）

**分阶段执行，人在中间清洗数据**：

### Phase 1：Agent — 建文件夹 + 注册条目

```bash
python -m lit scholar "SCHOLAR_URL"
```

### Phase 2：用户手动清洗数据

在 Zotero `People/<学者名>` 文件夹中修元数据、删不相关、去重、补遗漏。

### Phase 3：Agent — 补 PDF + 解析 + 消化

先按批量获取流程补主文 PDF，处理待获取或挂载的条目，再解析和生成 digest。

```text
python -m lit quick "学者名" --json
python -m lit parse <pdf> --item-key <key>
python -m lit digest "学者名"
```

### 为什么不一把走完？

Scholar 数据很脏（截断作者名、专利/会议混入、重复），人机合作把清洗放中间，agent 只负责机械重复的工作。

### Phase 2 补充：SI DOI 清洗（Agent 可在注册后自动做）

Scholar→CrossRef 匹配经常给论文配上**补充材料 DOI**（`.s001`, `.s012` 等），这些 DOI 指向 SI 文件不是正文，下载永远失败且污染去重。

清洗逻辑（注册后、下载前执行）：

1. 扫 collection 找 DOI 匹配 `\.s\d{2,3}$` 的条目
2. 去掉后缀得到 base DOI
3. 如果 base DOI 已在 collection 中（正式版已注册）→ **删除** SI 条目（重复）
4. 如果 base DOI 不在但 CrossRef 验证有效 → **修改** DOI 为 base DOI（去掉后缀）
5. 如果 base DOI 在 CrossRef 也无效 → 删除条目

实测（Zhiwei Huang, 235 篇）：11 个 SI DOI，其中 6 个 base 已存在（删 SI 条目），3 个 base 有效（改 DOI），2 个 base 重复（删多余条目）。

## 参考文档

| 文档 | 内容 |
|------|------|
| [README](README.md) | 当前获取架构、安装、配置和基本命令 |
| [作者文献收集](references/people-guide.md) | 人机合作流程 |
| [增量 digest](references/digest-workflow.md) | Scholar digest 填充和增量消化 |
| [逐篇精读](references/paper-digest-workflow.md) | 单篇精读与消化 |
| [MinerU](references/mineru-api.md) | PDF 解析 API |
| [作者追踪](references/tracking-architecture.md) | S2、Crossref 和 OpenAlex，置信度分层、collection 审计与 Zotero 重合率验证 |
| [OpenAlex](references/openalex-exploration.md) | OpenAlex 与 S2 对比、作者机构数据 |
| [S2 profile 发现](references/s2-discovery.md) | DOI 反查和 Unicode 连字符归一化 |
| [S2 批量注册](references/s2-batch-registration.md) | S2 DOI → Crossref 元数据 → Zotero 注册 |
| [Zotero 存储审计](references/zotero-storage-audit.md) | 文件库健康检查 |
| [旧版架构](references/architecture.md) · [旧入口](references/legacy.md) | 历史出版商适配器和旧版运行方式 |

2026-06-26 的旧链路测试中，Garth Simpson 的 170 篇缺口有 160 篇由当时的 `quick` 获取（94%），旧 `attach` 补齐 8 篇，合计 168/170（98.8%）。样本来自 1995–2026 年的化学和非线性光学论文，主要命中源是 Crossref TDM。

## 开发

此仓库是日常维护目录。按 [AGENTS.md](AGENTS.md) 的约定更新代码和文档，在 Git 中保存逻辑独立的变更。
