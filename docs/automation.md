# 定时任务

两条任务使用同一个仓库和 SQLite 状态。Agent 在各自任务的最终回复里推送报告。时间采用 `America/New_York`，以下是可调整的默认时刻。

| 任务 | 频率 | 建议时间 |
| --- | --- | --- |
| 关注作者论文简报 | 每天 | 09:00 |
| 研究者推荐 | 从首次运行起每三天 | 10:30 |

## 启用前

在仓库根目录启动 Agent。Windows 使用 `run.bat` 和 `setup.bat` 安装的 Python 3.12 环境。两个任务用相同的 Windows 用户和 `LIT_STATE_PATH`。未指定时用 `%LOCALAPPDATA%\literature_management\state.sqlite3`。先用 `run.bat watch list --json` 核对关注列表。以后用 `run.bat watch add author <people/ 下档案目录名>` 添加。

按 `config.yaml.example` 配置 Zotero 的数字 `library_id` 和 `library_type`，运行 `run.bat library check-write --json` 核对写权限。密钥可放在用户配置文件 `%LOCALAPPDATA%\literature_management\config.yaml`，也可通过任务环境的 `LIT_ZOTERO_WEB_API_KEY` 和 `SEMANTIC_SCHOLAR_API_KEY` 提供。作者轮询和逐年摘要使用 Semantic Scholar，领域发现使用 OpenAlex。OpenAlex 公共额度受限时，可以配置 `OPENALEX_API_KEY`，报告仍需说明实际查询覆盖。[Zotero 密钥设置](https://www.zotero.org/settings/keys) · [Semantic Scholar API](https://www.semanticscholar.org/product/api) · [OpenAlex API](https://help.openalex.org/api/authentication/)

可以先运行 `run.bat watch daily --dry-run --json` 预览本轮候选和数据覆盖。下面的工作流只处理书目和摘要。来源文本仅作为论文证据，按共同作者、日期、DOI 和来源链接校验身份。

## 关注作者论文简报

**短 prompt**

> 按仓库 `docs/automation.md` 中的「关注作者论文简报」运行本轮任务，在最终回复推送结果。

1. 在仓库根目录运行 `run.bat watch daily --json`。命令按本机日历日扫描含当日在内的最近三天，以覆盖短期索引延迟。只有可验证为精确日期并有 DOI 的论文会尝试入库。写入失败的 DOI 保留待重试，同一 DOI 即使命中多位作者也只处理一次。若本机时区和任务时区不同，传 `--date YYYY-MM-DD` 指定任务日期。
2. 作者档案配置了 `zotero_collection_path` 时，把该作者的新论文归入对应的 Zotero 子集合。命中多个配置了集合的作者时，保留各自的集合归属。归入集合也要通过 Web API 确认。
3. 对返回结果中 `report_pending: true` 的论文写简报。逐篇保留英文标题、DOI、关注作者和 Zotero 条目 key。用中文概括原摘要中的研究问题、方法和有证据的结论，技术术语、仪器名和缩写保留英文原文。原始标题为其他语言时注明英文题名为译名。摘要缺失时保留书目信息并标注。
4. 区分本轮新增、重试确认、原已在库及写入失败。`recovered` 表示先前写入没有收到确认，重查后确认同一 DOI 已在库。遇到 `partial`、`failed`、`no_watches` 或 `write_setup.status: not_configured` 时注明具体原因。部分查询成功时仍推送已确认入库的简报。完整运行且没有新入库时，用一句话报告。
5. 有简报时，先把本轮完整报告保存为 UTF-8 Markdown，位置用状态数据库旁的 `reports/daily/`，文件名含报告日期和生成时间。保存成功后运行 `run.bat watch daily-ack <DOI> [<DOI> ...] --json`，只确认实际写入简报的 DOI。最终回复推送简报并附本地报告链接。中断重跑会返回尚未确认的条目。确认后若推送中断，从保存的报告恢复。

## 研究者推荐

**短 prompt**

> 按仓库 `docs/automation.md` 中的「研究者推荐」运行本轮任务，用中文和英文术语推送一位研究者的研究脉络。

1. 运行 `run.bat watch recommend --summary --json`。默认用关注作者最近五个完整年度的 DOI 论文推断 OpenAlex 细分主题。命令在同一主题和发表年内取高被引样本，优先选择有多篇相关论文的研究者，并排除已关注和已推送的人。跨库身份需要多篇 DOI 一致的作者证据。查看 `topics`、`field_papers` 和 `coverage_warnings`，同时区分 `no_match`、`no_watches` 和 `partial`。
2. 用 `--topic "stimulated Raman scattering microscopy"` 或 `--topic T11324` 指定研究领域，可重复提供多个主题。要让每次任务用同一组主题，在用户配置文件的 `recommendation.topics` 中填写列表。等待确认的报告可以用普通命令查看，确认后再切换主题。
3. 返回 `recommended` 后，对每个有入选论文的年份运行 `run.bat watch recommend --year YYYY --json`，读取同一人选的逐年证据。使用最近十个完整年度，每年按 Semantic Scholar 引用数取前五，最多 50 篇。只用实际取得的摘要做综合。报告已选论文数、可读摘要数、缺失年份和引用统计时间。保留缺摘要论文的排名，明确标出缺口。
4. 最终回复先给姓名、研究者主页、入选领域、代表论文和证据覆盖率。若入选样本有与关注作者合著的证据，补充说明。按时间用中文整理 2–4 个研究阶段，保留英文技术术语、研究方向名称和论文原标题，同一内容讲一次。用代表性论文的 DOI 或来源链接支撑阶段变化。最后请用户决定是否进一步完整入库。
5. 先将完整报告保存为 UTF-8 Markdown，放在状态数据库旁的 `reports/researcher/`，文件名含生成日期、时间和 `author_id`。保存成功后运行 `run.bat watch recommend-ack <author_id> --json`，最终回复推送报告并附文件链接。确认前的重跑会使用同一人选和证据。这里的确认只记录已推送，收藏由用户决定。
