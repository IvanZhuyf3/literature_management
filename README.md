# Literature Management

学术文献一站式工具：**注册元数据** → **下载 PDF** → **挂载到 Zotero** → **解析全文** → **生成消化报告**。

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

先按 DOI 检查目标 Zotero 库。已有主文 PDF 时直接复用，缺条目时打开论文页面，通过 Zotero Connector 保存。Zotero 桌面端需要保持打开。使用工具栏或该浏览器已验证的扩展快捷键，完成后核对条目和附件。无浏览器任务可以使用 `lit import` 注册元数据。

1. `lit quick` 尝试 Crossref 提供的全文链接、arXiv 和 OpenAlex 的 OA 链接。配置 `OPENALEX_API_KEY` 后也可取 OpenAlex 托管 PDF。Unpaywall 作为可选的 OA 查询回退。
2. 直连未找到可用 PDF 时，默认返回 `Sci-Hub`、`Computer Use` 两个待办阶段。CLI 报告顺序和 DOI，由宿主判断哪些渠道可执行。旧 Sci-Hub CDP 实现不再由 `quick` 启动。
3. 使用隔离的宿主浏览器，操作当前会话有权访问的出版商页面。下载完成后把本次取得的文件路径交给 `lit attach --pdf`。遇到身份验证或无法访问时保留状态，方便后续补齐。

批处理可对 collection 运行 `quick --json`，再按各条的状态继续。`attached` 和 `already_has` 表示确认了附件。`attachment_pending` 保留有待同步的附件或已下载文件，`needs_browser` 表示仍需浏览器取得 PDF。逐家出版商维护的接口已退出正常运行流程，相关源码保留用于追溯。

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
├── references/             # 架构文档（25 篇）
├── debug/                  # 调试/批量脚本
├── config.yaml.example     # 配置模板
├── requirements.txt
└── setup.bat               # 一键安装
```

## 前置要求

- **Windows** 启动脚本和 **Python 3.12**。浏览器获取可使用 Agent 所连接的隔离浏览器。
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
