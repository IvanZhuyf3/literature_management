# Literature Management

以 Zotero 为主库，支持作者追踪、候选收件箱、明确入库和基于书目的研究简报。`lit/cli.py` 是正式命令入口，`SKILL.md` 描述 Agent 如何调用，`README.md` 记录配置和用法。

## 代码边界

| 文件 | 职责 |
| --- | --- |
| `lit/watch.py` | 读取现有作者档案和文献来源，更新候选及来源查询结果 |
| `lit/inbox.py` | 持久化订阅、候选、命中依据和处理决定 |
| `lit/library.py` | 面向单一配置目标库，查询、登记、归入集合和只读检查。附件只接受显式给定的本地文件 |
| `lit/core/zotero_local.py` | 桌面 API 的目标库、权限及附件协议 |
| `lit/research.py` | 从已读取的 Zotero 条目匹配题名和摘要，输出有 DOI 或条目键的简报 |
| `lit/fulltext.py` | 独立的全文接口，`library fetch` 显式使用 OA 和 arXiv，未提供实现时返回 `not_configured` |
| `scripts/track_all.py` | 由定时任务使用的订阅运行入口，根据候选和来源状态报告结果 |

处理顺序为 `watch run` → SQLite 候选 → `inbox save` → Zotero。订阅轮询只更新本地状态，写入 Zotero 由明确的收藏或挂载动作触发。`research brief` 读取 Zotero 书目和摘要。重复的候选只报告一次，库内去重由用户已经使用的 Zotero 插件负责。阅读与收藏操作不使用 Zotero 标签。

## 开发

- 保持 Python 3.12 与 `uv`，在 Windows 用 `setup.bat` 安装，`run.bat` 激活 `%USERPROFILE%\venvs\literature_management`。通过 Bash 启动 Python 时设置 `PYTHONIOENCODING=utf-8`。
- `lit/core/config.py` 解析 `config.yaml`，配置模板在 `config.yaml.example`。环境和数据路径使用可移植路径。
- `LIT_STATE_PATH` 可将状态指向测试用的独立数据库。正式 SQLite 保存在本机，`people/` 下的作者档案和历史笔记沿用现有目录。
- 保存候选前查当前目标库。服务不可用与查无结果分别处理。成功后才记录 `saved`。集合匹配歧义时用集合 key 或完整路径消除歧义。
- 可重试的订阅运行应保留已有候选，区分完整、部分和失败。本轮新增只计首次记录的候选。
- 正常 CLI 无需启动浏览器。`library fetch` 只找公开来源，候选经 DOI、题名或 arXiv 标识核验后才成为本地文件。旧逐出版商和浏览器下载器可在 Git 历史查阅。
- 运行 `python -m unittest verification.management_flow_checks verification.fulltext_provider_checks` 验证新版 CLI、SQLite、Zotero 和公开全文边界。将回归和试运行结果留给用户复核。在逻辑工作单元完成后提交。

## 后续设计参考

- [作者追踪历史](references/tracking-architecture.md) 记录旧 S2、Crossref、OpenAlex 的作者识别和审计方式。
- [消化工作流](references/digest-workflow.md) 和[单篇阅读格式](references/paper-digest-workflow.md) 记录已有笔记的结构。
- 领域追踪和种子论文追踪可复用候选与来源状态。全文解析、Deep Research 和 RAG 后续接入研究侧。
