# Literature Management

`lit/cli.py` 是正式命令入口。环境和日常用法见 [README](README.md)，Agent 调用规则见 [SKILL](SKILL.md)。

## 定时任务文档

- [关注作者论文简报](docs/automation.md#关注作者论文简报)
- [研究者推荐](docs/automation.md#研究者推荐)

两条任务的设置、周期、短 prompt、证据格式和推送确认规则均在该文档。

## 代码边界

| 模块 | 职责 |
| --- | --- |
| `lit/watch.py` 与 `lit/core/s2_client.py` | 读取作者档案，查询并限速访问 Semantic Scholar |
| `lit/inbox.py` | 持久化订阅、候选、命中依据和处理决定 |
| `lit/daily.py` | 发现近期 DOI，排队、自动入库、重试和确认待推送论文 |
| `lit/field_discovery.py` | 从关注作者论文提取 OpenAlex 主题，采样领域高被引论文并排序作者 |
| `lit/field_identity.py` | 通过一致的论文 DOI 和作者名核验 OpenAlex 与 Semantic Scholar 的候选身份 |
| `lit/recommend.py` | 排除已关注和已推送身份，保存逐年 Top 5 摘要证据和推送状态 |
| `lit/library.py` | 普通读走 Local API。入库查重、同步版本校验、创建、集合更新和确认走 Web API |
| `lit/research.py` | 按问题整理 Zotero 题名和摘要，保留 DOI 或条目 key |
| `lit/fulltext.py` | 接入公开 OA 和 arXiv，验证本地 PDF 身份 |

## 开发

- 用 `uv` 管理 Python 3.12。Windows 通过 `setup.bat` 安装到 `%USERPROFILE%\venvs\literature_management`，通过 `run.bat` 执行。使用 Bash 时设置 `PYTHONIOENCODING=utf-8`。
- 定时任务使用相同的关注列表和状态文件。测试用 `LIT_STATE_PATH` 或依赖注入隔离真实状态和 Zotero。
- 作者档案可用 `zotero_collection_path` 指定每日入库的集合完整路径。已明确配置的集合全部需要确认归属。
- 用户面向的文献介绍以中文组织，专业术语、原题名和缩写保留英文。同一内容讲一次。
- 按来源状态区分无结果、部分覆盖和失败。摘要缺失时保留排名、出处和缺失说明。用户明确表示略过的候选不参与自动入库。
- 每次写入的结果用 Web API 确认 DOI 和条目 key。重试从查重开始，SQLite 只有在确认成功后才记为入库。公开全文和挂载是显式的独立操作。
- 运行 [回归验证](verification/README.md)，保留结果和复现资料，按逻辑工作单元提交。
