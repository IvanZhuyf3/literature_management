"""
lit/batch/common.py — 批量开放获取下载的 collection 和停止机制。

批量下载需要：
  1. 找到 Zotero collection
  2. 遍历条目，筛选出缺 PDF 的
  3. 逐篇下载 → 挂载

停止机制：
  - `lit stop` 写入停止信号，当前论文处理完成后退出
  - PID 文件在 batch_download() 进入和退出时自动维护
"""

from __future__ import annotations

import os
import signal
from pathlib import Path
from typing import Callable

from rich.console import Console

from lit.core import zotero as zot
from lit.core.config import has_web_credentials, skill_base
from lit.core.pdf_identity import verify_pdf
from lit.core.zotero_local import LocalZotero, ZoteroLocalError, ZoteroLocalUnavailable

console = Console(stderr=True)

# ── 停止信号 ──────────────────────────────────────────────────────────
_stop_requested = False
_pid_file = skill_base() / ".batch.pid"
_stop_file = skill_base() / ".batch.stop"  # sentinel: lit stop creates this


def _check_stop_file() -> bool:
    """检查是否存在停止 sentinel 文件（lit stop 创建）。"""
    return _stop_file.exists()


def _clear_stop_file():
    """清除停止 sentinel 文件。"""
    try:
        _stop_file.unlink(missing_ok=True)
    except Exception:
        pass


def _signal_handler(signum, frame):
    """SIGINT handler — Ctrl+C 在终端里有效。"""
    global _stop_requested
    _stop_requested = True
    console.print(
        f"\n  [yellow bold]⚠ Stop requested"
        f" ({signal.Signals(signum).name}) — finishing current paper, then exiting.[/yellow bold]"
    )


def _write_pid():
    """写入当前进程 PID 到 .batch.pid，供 `lit stop` 使用。"""
    _pid_file.write_text(str(os.getpid()), encoding="utf-8")


def _clear_pid():
    """清除 PID 文件。"""
    try:
        _pid_file.unlink(missing_ok=True)
    except Exception:
        pass


def is_batch_running() -> bool:
    """检查是否有批量任务正在运行（PID 文件存在且进程活着）。"""
    if not _pid_file.exists():
        return False
    try:
        pid = int(_pid_file.read_text(encoding="utf-8").strip())
        os.kill(pid, 0)  # signal 0 = check if process exists
        return True
    except (ProcessLookupError, ValueError, OSError):
        # Process dead or invalid PID — clean up stale file
        _clear_pid()
        return False


def collect_missing(
    collection: str,
    parent: str = "People",
) -> tuple[list[dict], dict]:
    """遍历 collection，返回缺 PDF 的条目列表。

    Returns:
        (to_process, stats)
        to_process: [{key, doi, title}, ...]
        stats: {already_have, skipped_no_doi, total}
    """
    stats: dict = {
        "collection": collection,
        "status": "ok",
        "skipped_no_doi": 0,
        "already_have": 0,
        "total": 0,
        "attached": 0,
        "failed": 0,
        "pending": 0,
        "results": [],
    }
    try:
        local = LocalZotero.from_config()
        collection_key = local.find_collection(collection, parent)
        all_items = local.collection_items(collection_key) if collection_key else []
    except ZoteroLocalUnavailable as exc:
        if not has_web_credentials():
            return [], {**stats, "status": "failed", "error": str(exc)}
        local = None
        try:
            collection_key = zot.find_collection(collection, parent)
            all_items = zot.collection_items(collection_key) if collection_key else []
        except Exception as error:
            return [], {**stats, "status": "failed", "error": f"Zotero Web API lookup failed ({type(error).__name__})."}
    except ZoteroLocalError as exc:
        return [], {**stats, "status": "failed", "error": str(exc)}
    if not collection_key:
        return [], {**stats, "status": "failed", "error": f"Collection '{parent}/{collection}' not found."}
    stats["collection_key"] = collection_key

    parents: dict[str, dict] = {}
    for item in all_items:
        d = item.get("data", {})
        key = item.get("key")
        itype = d.get("itemType", "")
        if itype not in ("attachment", "note", "annotation") and not d.get("deleted"):
            parents[key] = d

    console.print(f"    Parents: {len(parents)}")

    to_process: list[dict] = []
    for key, d in parents.items():
        doi = (d.get("DOI") or "").strip()
        if not doi:
            stats["skipped_no_doi"] += 1
            continue
        title = d.get("title") or ""
        try:
            pdf_path = local.resolve_local_pdf(key) if local else None
        except ZoteroLocalError:
            pdf_path = None
        if pdf_path and not verify_pdf(Path(pdf_path), doi, title):
            stats["already_have"] += 1
            continue
        to_process.append({
            "key": key,
            "doi": doi,
            "title": title,
        })

    stats["total"] = len(to_process)
    console.print(f"  Already have PDF: {stats['already_have']}")
    console.print(f"  Skipped (no DOI): {stats['skipped_no_doi']}")
    console.print(f"  Missing PDF:      {stats['total']}")

    return to_process, stats


def batch_download(
    papers: list[dict],
    stats: dict,
    run_single: Callable[..., dict],
    limit: int | None = None,
) -> dict:
    """Run the same verified single-paper workflow for a collection."""

    global _stop_requested

    # ── 注册信号处理器 + 写 PID + 清除旧 stop sentinel ──
    _stop_requested = False
    _clear_stop_file()
    _write_pid()
    old_handler = signal.signal(signal.SIGINT, _signal_handler)
    stats.setdefault("results", [])
    for counter in ("attached", "already_have", "failed", "pending"):
        stats.setdefault(counter, 0)

    try:
        for i, paper in enumerate(papers):
            # ── 检查停止信号（sentinel file + signal flag）──
            if _stop_requested or _check_stop_file():
                console.print(
                    f"\n  [yellow]Stopped at [{i + 1}/{stats['total']}]. "
                    f"{len(papers) - i} papers remaining.[/yellow]"
                )
                break

            if limit is not None and i >= limit:
                console.print(
                    f"\n  [yellow]Reached limit ({limit}), stopping.[/yellow]"
                )
                break

            console.print(f"\n  [{i + 1}/{stats['total']}] {paper['title']}")
            doi = paper["doi"]
            try:
                result = run_single(doi, item_key=paper["key"])
            except Exception as exc:
                result = {"status": "failed", "doi": doi, "item_key": paper["key"], "error": str(exc)[:200]}
            status = result["status"]
            counter = {"already_has": "already_have", "attached": "attached", "failed": "failed"}.get(status, "pending")
            stats[counter] += 1
            stats["results"].append(result)
            console.print(f"    {status}  {doi}", markup=False)

    finally:
        stopped = _stop_requested or _check_stop_file()
        signal.signal(signal.SIGINT, old_handler)
        _clear_pid()
        _clear_stop_file()

    stopped_note = " (stopped)" if stopped else ""
    console.print(
        f"\n  [bold]Summary:{stopped_note}[/bold] "
        f"✓ {stats['attached']} attached, "
        f"{stats['pending']} pending, ✗ {stats['failed']} failed, "
        f"⊘ {stats['skipped_no_doi']} no DOI"
    )
    stats["status"] = "stopped" if stopped else "failed" if stats["failed"] else "ok"
    return stats
