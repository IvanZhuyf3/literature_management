---
name: literature-skill
description: |
  跟踪作者新论文，审阅候选并收藏到 Zotero。按作者、题名、DOI 或集合查看已有文献，用题名和摘要生成带出处的研究简报。也支持核验并挂载已有 PDF、生成 DOI 二维码。触发示例：追踪作者、看看新论文、收藏这篇文献、找我库里的论文、按问题整理文献。
---

# Literature Skill

本文件所在目录是项目根目录。Windows 使用 `run.bat`；在项目 Python 环境里也可用 `python -m lit`。Agent 优先用 `--json`，按结构化结果判断下一步。

## 作者追踪与候选审阅

1. 用 `watch list --json` 查看订阅。已有 `people/<名称>/profile.json` 时，可用 `watch add author <名称> --json` 登记。
2. 用 `watch run [订阅ID] --json` 刷新。`new_candidates` 是本次首次见到的候选，`runs` 是逐订阅结果，`partial` 或 `failed` 需要保留并报告原因。
3. 用 `inbox list --json` 查看待审候选。向用户展示题名、DOI、命中依据和候选 `id`。按明确的收藏指令执行 `inbox save <候选ID> [--collection <集合>] --json`。
4. 用户选择略过时执行 `inbox dismiss <候选ID> --json`。该决定保存在本地收件箱。

## 使用已有文献

- 用户提供 DOI 或论文链接并要求收藏时，使用 `library add <输入> [--collection <集合>] --json`。
- 找库内文献用 `library find <词> [--collection <集合>] --json`。用 `library show <DOI或条目键> --json` 查看单篇书目和附件。
- 整理研究问题用 `research brief <问题> [--collection <集合>] --json`。写 Markdown 可传 `--output <新路径>`。引用时保留 DOI 或条目键，区分摘要摘录、题名信息和没有证据的内容。
- 用户明确要求取得公开 PDF 时，用 `library fetch <DOI、条目键或 arXiv ID> --json`。只把 `found` 和对应的本地 `path` 算作成功，区分 `not_found` 与 `failed`。若用户限定试跑此命令，按命令结果报告。
- 文献库只读检查用 `library audit [--collection <集合>] --json`。
- 用户指定本地 PDF 时用 `library attach <DOI或条目键> <PDF路径> --json`。二维码用 `library qr <DOI或条目键> [--output-dir <目录>] --json`。

正常的追踪、收藏和简报可以用现有的书目及摘要完成。公开全文通过独立的 `fetch` 步骤取得，带墙渠道预留后续接口。连接 Zotero 或查询来源失败时，保留错误及对应订阅或候选，和空结果分别报告。配置与状态路径见 [README](README.md)。
