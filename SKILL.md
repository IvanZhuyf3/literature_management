---
name: literature-skill
description: |
  跟踪作者新论文、收藏 Zotero 文献、生成保留英文术语的中文论文简报并推荐研究者。支持按题名、DOI、作者或集合查看已有文献，从公开渠道取得 PDF，并生成 DOI 二维码。
---

# Literature Skill

在本仓库根目录执行命令。Windows 用 `run.bat`，已激活项目 Python 环境时用 `python -m lit`。Agent 优先使用 `--json`。

## 追踪与入库

- 用 `watch list` 查关注列表，`watch add author <目录>` 登记 `people/<目录>/profile.json` 中的作者。
- 用 `watch run [订阅ID]` 刷新候选，`inbox list` 查看标题、DOI 和命中依据。根据用户选择调用 `inbox save <候选ID>` 或 `inbox dismiss <候选ID>`。
- 用户明确要求收藏已知论文时用 `library add <DOI或链接>`，有需要时加 `--collection`。提交失败与已在库分别报告。
- 每日论文简报和研究者推荐按 [定时任务](docs/automation.md) 执行，处理来源覆盖、摘要缺失与推送确认。

## 使用已有文献

- `library find <关键词>` 查文献，`library show <DOI或条目键>` 查书目和附件。用 `library audit` 做只读检查。
- `research brief <问题>` 按问题整理题名和摘要，可用 `--output <新路径>` 写 Markdown。引用保留 DOI 或条目 key，并区分题名信息和摘要证据。
- `library fetch <DOI、条目键或 arXiv ID>` 从公开来源取得 PDF。命令返回 `found` 和本地 `path` 才表示成功。用户要求挂载文件时用 `library attach <DOI或条目键> <PDF路径>`。
- 用 `library qr <DOI或条目键>` 生成二维码。

环境和 Zotero 配置见 [README](README.md)。
