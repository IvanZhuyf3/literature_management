# 验证记录

`python -m unittest verification.management_flow_checks verification.fulltext_provider_checks` 验证新版入口。测试使用隔离收件箱和受控的 Zotero、公开全文请求。真实公开全文与 Zotero 检查结果另存为验证日志。

早期 OA、浏览器、Sci-Hub 与定时脚本的验收记录及夹具保留原位。`acquisition_handoff_checks.py`、`desktop_chrome_checks.mjs` 和 `scihub_legacy_layout_checks.py` 对应历史版本 `2ef5807`，复现这些旧测试时请用该版本的源码和环境。`acquisition_tracker_launcher_checks.sh` 检查调度脚本的 Python 与 UTF-8 参数，仍可单独运行。
