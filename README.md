# Literature Management

以 Zotero 为主库的个人文献助手。订阅作者、审阅候选、自动收录新论文，并按已有关注列表发现研究者。

## 快速开始

在 Windows 首次运行 `setup.bat`。它通过 `uv` 在 `%USERPROFILE%\venvs\literature_management` 建立 Python 3.12 环境。以后从仓库根目录运行 `run.bat`，或在项目环境中调用 `python -m lit`。

```bat
run.bat watch add author Delong_Zhang
run.bat watch list --json
run.bat watch daily --dry-run --json
run.bat library check-write --json
```

自动入库的前提、两条任务的短提示词和推送规则见 [定时任务](docs/automation.md)。

## 常用命令

| 命令 | 用途 |
| --- | --- |
| `watch add author <档案目录>` / `watch list` | 登记或查看 `people/` 中的作者订阅 |
| `watch run [订阅ID] [--limit N]` | 发现候选，更新本地收件箱 |
| `watch daily [--dry-run]` / `watch daily-ack <DOI> …` | 自动入库并返回待推送论文，确认已整理的简报 |
| `watch recommend [--topic 领域] [--summary 或 --year YYYY]` / `watch recommend-ack <author_id>` | 领域高被引研究者推荐、逐年摘要证据和推送确认 |
| `inbox list [--status 状态] [--watch ID]` | 查看候选和命中依据 |
| `inbox save <候选ID> [--collection 集合]` / `inbox dismiss <候选ID>` | 收藏或忽略候选 |
| `library find [检索词] [--collection 集合]` / `library show <DOI或条目键>` | 查看本地 Zotero 文献 |
| `library add <DOI或链接> [--collection 集合]` | 手动登记一篇已知文献 |
| `library check-write` / `library audit [--collection 集合]` | 检查云端写权限，或审计本地书目 |
| `library fetch <DOI、条目键或 arXiv ID> [--output-dir 目录]` | 从 OA 或 arXiv 取得并核验 PDF |
| `library attach <DOI或条目键> <PDF路径>` / `library qr <DOI或条目键>` | 核验并挂载本地 PDF，或生成 DOI 二维码 |
| `research brief <问题> [--collection 集合] [--output 文件]` | 根据本地 Zotero 的题名与摘要生成带出处的阅读简报 |

子命令以 `run.bat` 或 `python -m lit` 开头，支持 `--help` 和 `--json`。Zotero 集合可用 key、唯一名称或完整路径指定。定时入库写到配置的库，书目入库和状态管理不添加标签。

## Zotero 与文献来源

日常查询、审计和基于书目的研究使用桌面 Local API。在 Zotero 的高级设置中启用本地 API，并在执行读命令时保持 Zotero 开启。入库的最后一次 DOI 查重、创建、集合更新和提交后的确认使用 Zotero Web API。云端入库结果返回条目 key，同步到桌面后可在本地查询到。显式的 `library attach` 是独立的本地文件操作，需要已授权的桌面 key `LIT_ZOTERO_LOCAL_API_KEY`。[Zotero API 文档](https://www.zotero.org/support/dev/web_api/v3/basics) · [本地 API](https://www.zotero.org/support/dev/web_api/v3/local_api)

配置模板为 `config.yaml.example`。Windows 用户配置文件是 `%LOCALAPPDATA%\literature_management\config.yaml`，其他平台为 `~/.literature_management/config.yaml`。用户配置覆盖仓库内配置，凭据环境变量优先。将 `zotero.library_type`、`zotero.library_id` 设为目标库。写权限可用 `library check-write --json` 检查。

作者订阅使用档案中的 Semantic Scholar ID。档案中的 `zotero_collection_path` 为每日入库和已匹配该作者的 `inbox save` 指定 Zotero 集合完整路径。可通过 `SEMANTIC_SCHOLAR_API_KEY` 提供查询额度。关注、候选和待推送记录默认保存在 Windows 的 `%LOCALAPPDATA%\literature_management\state.sqlite3`，其他平台用 `~/.literature_management/state.sqlite3`。可用 `LIT_STATE_PATH` 指定路径。试验使用独立 SQLite。

研究者推荐用 OpenAlex 从关注作者近期论文提取细分主题，也可用 `--topic` 或配置 `recommendation.topics` 手动指定。只有身份经多篇 DOI 核验的研究者才参与推荐。最近十个完整年度的逐年引用前五和摘要证据使用 Semantic Scholar。

公开 PDF 获取是显式操作。`library fetch` 使用 OpenAlex、可选的 Unpaywall 和 arXiv，按 DOI、可信题名或 arXiv 标识核验。结果分别为 `found`、`not_found` 和 `failed`。默认下载到 `Downloads/literature-agent`，配置支持 `OPENALEX_API_KEY`、`UNPAYWALL_EMAIL` 和 `--output-dir`。

## 开发

模块边界见 [AGENTS.md](AGENTS.md)，Agent 调用方式见 [SKILL.md](SKILL.md)，验证命令见 [验证说明](verification/README.md)。
