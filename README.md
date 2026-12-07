# Literature Management

以 Zotero 为主库的个人文献追踪助手。订阅作者，审阅论文候选，明确选择后收藏到 Zotero，再用题名和摘要生成带出处的研究简报。命令行和 JSON 输出独立于 Agent 平台。

## 快速开始

在 Windows 首次运行 `setup.bat`，然后在仓库根目录运行以下命令。Python 环境由 `uv` 管理，默认安装到 `%USERPROFILE%\venvs\literature_management`。

```bat
run.bat watch add author Delong_Zhang
run.bat watch run author:Delong_Zhang --limit 10 --json
run.bat inbox list
run.bat inbox save <候选ID> --collection "People/Delong Zhang" --authorize
run.bat research brief "stimulated Raman imaging" --collection "People/Delong Zhang"
```

把示例中的候选 ID 和目标集合换成实际结果。不传 `--collection` 时，入库不指定集合。已激活项目环境时可用 `python -m lit` 替代 `run.bat`。各子命令支持 `--help` 和 `--json`。

## 命令

| 命令 | 用途 |
| --- | --- |
| `lit watch add author <档案目录>` | 订阅 `people/` 下的现有作者档案 |
| `lit watch list` | 查看订阅及上次运行状态 |
| `lit watch run [订阅ID] [--limit N]` | 刷新一个订阅或全部订阅，只报告首次发现的候选 |
| `lit inbox list [--status pending/saved/dismissed/all] [--watch ID]` | 查看待审候选和命中依据，默认显示待审 |
| `lit inbox save <候选ID> [--collection 集合]` | 明确收藏候选，按需归入指定的现有集合 |
| `lit inbox dismiss <候选ID>` | 在此项目的收件箱中忽略候选 |
| `lit library find [检索词] [--collection 集合]` | 查找 Zotero 文献 |
| `lit library show <DOI或条目键>` | 查看书目、摘要和附件 |
| `lit library add <DOI或链接> [--collection 集合]` | 绕过候选收件箱，明确收藏已知论文 |
| `lit library fetch <DOI、条目键或 arXiv ID> [--output-dir 目录]` | 从公开 OA 或 arXiv 取得经过核验的本地 PDF |
| `lit library attach <DOI或条目键> <PDF路径>` | 核验并挂载一个已有的本地 PDF |
| `lit library qr <DOI或条目键> [--output-dir 目录]` | 生成 DOI 二维码，默认写到当前目录 |
| `lit library audit [--collection 集合]` | 只读检查书目数据 |
| `lit research brief <问题> [--collection 集合] [--limit N] [--output 文件]` | 用 Zotero 的题名和摘要做可回查的阅读清单，可另写 Markdown |

集合可以用 Zotero key、唯一名称或完整集合路径指定。`inbox save` 成功后记录 Zotero 条目键，重跑时可复用条目。收件箱的处理状态只存在项目本地，不使用 Zotero 标签。库内去重仍由 Zotero 和现有插件处理。

## 配置与状态

- 作者订阅读取现有 `people/<档案目录>/profile.json` 中的 Semantic Scholar ID。可通过 `SEMANTIC_SCHOLAR_API_KEY` 或 `config.yaml` 提供 API key。初次运行会在有界扫描范围内列出最多指定数量的候选，启动已有订阅后会保留候选和处理结果。`partial` 表示本轮只完成了部分查询或达到了来源扫描上限，`failed` 表示查询失败。两者都应与成功但无新增分开处理。
- 订阅、候选和命中依据写入本机 SQLite。Windows 默认用 `%LOCALAPPDATA%\literature_management\state.sqlite3`，其他平台用 `~/.literature_management/state.sqlite3`。`LIT_STATE_PATH` 可指定另一文件，适合试跑和验证。
- Zotero 连接可通过 `config.yaml.example` 配置。默认读取桌面端目标库。桌面 API 未开启时，命令报告查询不可用。使用 `inbox save` 或 `library add` 时，`--authorize` 会在实际需要写入时请 Zotero 10 弹出授权窗口。也可通过 `LIT_ZOTERO_LOCAL_API_KEY` 提供已有授权。配置 `zotero.backend: web` 可明确使用 Web API 做书目操作，已有文件的挂载使用本地 API。[Zotero 本地 API](https://www.zotero.org/support/dev/web_api/v3/local_api)
- `scripts/track_all.sh` 调用同一份已配置订阅，便于接上原定时任务。有新候选或需要关注的状态时才输出报告。运行订阅只更新本地候选，入库用 `inbox save`。

## 模块边界

`lit/watch.py` 查询文献来源，`lit/inbox.py` 保存候选和处理状态，`lit/library.py` 管理 Zotero 读写，`lit/research.py` 用已经取得的书目做简报。简报会区分题名匹配和摘要摘录，输出 DOI 或 Zotero 条目键。指定 `--output` 时会创建新文件。

## 获取开放全文

```bat
run.bat library fetch 10.1371/journal.pmed.0020124 --json
run.bat library fetch 1706.03762 --json
run.bat library attach <DOI或条目键> <已保存的PDF路径>
```

`fetch` 显式调用 `lit/fulltext.py` 的公开来源。传 DOI 或 arXiv ID 时可独立于 Zotero 运行。传条目键时从 Zotero 取 DOI、题名和链接核验。直接输入 DOI 时可给出已确认的 `--title`，需要补充题名时程序会按同一 DOI 查 Crossref。`found` 返回已核验文件和来源，`not_found` 表示当前公开渠道没有可用副本，`failed` 表示查询或文件核验失败。默认保存到 `Downloads/literature-agent`，可通过配置或 `--output-dir` 覆盖。同一目录下已核验的文件可以复用。得到 PDF 后按需运行 `library attach`，挂载仍使用单独授权的本地 Zotero 写入。

OA 查询使用 OpenAlex，并可在配置联系邮箱后尝试 Unpaywall。OpenAlex key 可通过 `OPENALEX_API_KEY` 提供，Unpaywall 邮箱可通过 `UNPAYWALL_EMAIL` 提供。日常追踪和入库只操作书目与候选。带墙渠道保留扩展位置，当前未配置来源。

领域追踪、种子论文追踪、Deep Research 和 RAG 在后续迭代加入。现有作者档案与历史研究笔记沿用原位置。

## 开发与验证

```bat
python -m unittest verification.management_flow_checks verification.fulltext_provider_checks
```

旧的逐出版商适配器和浏览器下载链已退役。旧验证脚本和资料保留，复跑时使用它们对应的历史版本，见 [验证说明](verification/README.md)。新 CLI 的测试使用独立 SQLite 和受控的 Zotero 接口，不写入真实文献库。
