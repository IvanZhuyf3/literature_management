# 验证

在项目 Python 3.12 环境中执行。

```bat
python -m unittest discover -s verification -p "*_checks.py" -v
```

回归使用隔离 SQLite、受控文献源和模拟 Zotero 服务，覆盖日常读取、Web 写入确认、每日论文及研究者推荐。公开来源与本机 Zotero 的只读试跑结果随本地验证日志保留。
