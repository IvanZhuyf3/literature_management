"""
lit/cli.py — 单一 CLI 入口。

用法:
    lit scholar <URL>             抓取 Scholar → 注册 Zotero（无 PDF）
    lit import <DOI/URL>          仅注册到 Zotero（不下载）
    lit import <image_path>       图片 OCR → 注册 Zotero（不下载）
    lit quick <DOI|collection>    查询开放获取来源并挂载找到的 PDF
    lit attach <DOI|collection>   返回待浏览的论文链接
    lit attach <DOI> --pdf FILE   挂载已下载的本地 PDF
    lit verify-pdf <DOI> --pdf FILE --title TITLE   只读核验 PDF 标题
    lit pdf <DOI>                 查本地 PDF 路径
    lit parse <pdf_path>          MinerU 解析 PDF → Markdown
    lit digest <collection>       生成消化报告
    lit maintain [--collection X] [--fix] [--dry-run]  文件库健康检查与清理
    lit qr <DOI>                  生成 QR 码
    lit track <author>            检测作者新论文

架构:
    import_ref.run()       → 仅加 ref 到 Zotero
    quick_download.run()   → 快速下载 PDF（不碰 Zotero）
    attach.run_single()    → 向浏览器交接或挂载明确指定的本地文件
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from contextlib import nullcontext, redirect_stdout
from pathlib import Path

from rich.console import Console

console = Console()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lit",
        description="Literature Skill — 论文管理工具",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # ── scholar ──
    p = sub.add_parser("scholar", help="抓取 Scholar Profile 并注册到 Zotero")
    p.add_argument("url", help="Google Scholar profile URL")
    p.add_argument("--max-papers", type=int, default=None, help="限制篇数（测试用）")
    p.add_argument("--scrape-only", action="store_true", help="仅抓取，不注册")

    # ── import (仅注册，不下载) ──
    p = sub.add_parser("import", help="仅注册到 Zotero（不下载 PDF）")
    p.add_argument("source", help="DOI, URL, 或图片路径")

    # ── quick (开放获取) ──
    p = sub.add_parser(
        "quick",
        help="开放获取来源的快速下载 — 单篇 DOI 或批量 collection",
    )
    p.add_argument(
        "target",
        help="DOI（单篇）或 Zotero collection 名（批量）",
    )
    p.add_argument("--parent", default="People", help="父文件夹名（默认 People）")
    p.add_argument("--limit", type=int, default=None, help="限制篇数（仅批量）")
    p.add_argument("--json", action="store_true", help="输出机器可读的 JSON")

    # ── attach (浏览器交接或本地 PDF) ──
    p = sub.add_parser(
        "attach",
        help="查看待在浏览器获取的论文，或挂载指定的本地 PDF",
    )
    p.add_argument(
        "target",
        help="DOI（单篇）或 Zotero collection 名（批量）",
    )
    p.add_argument("--parent", default="People", help="父文件夹名（默认 People）")
    p.add_argument("--limit", type=int, default=None, help="最多返回的待处理篇数（仅批量）")
    p.add_argument("--pdf", type=Path, help="已下载的本地 PDF 路径（仅单篇）")
    p.add_argument("--item-key", help="目标 Zotero 条目 key（仅单篇，校验 DOI）")
    p.add_argument("--json", action="store_true", help="输出机器可读的 JSON")

    # ── verify-pdf ──
    p = sub.add_parser("verify-pdf", help="只读核验本地 PDF 与可信论文标题")
    p.add_argument("doi", help="目标论文 DOI")
    p.add_argument("--pdf", type=Path, required=True, help="本次下载的 PDF 路径")
    p.add_argument("--title", required=True, help="来自可信论文元数据的标题")
    p.add_argument("--json", action="store_true", help="输出机器可读的 JSON")

    # ── parse ──
    p = sub.add_parser("parse", help="MinerU 解析 PDF → Markdown（可选带 bibliography）")
    p.add_argument("pdf_path", help="PDF 文件路径")
    p.add_argument("-o", "--output", help="输出文件路径（默认 stdout）")
    p.add_argument("--item-key", help="Zotero item key，自动拉 bibliography 加到文件头")

    # ── digest ──
    p = sub.add_parser("digest", help="读 Zotero collection → 生成消化报告模板")
    p.add_argument("collection", help="Zotero collection name")
    p.add_argument("--parent", default="People")
    p.add_argument("-o", "--output", help="自定义输出路径")

    # ── maintain ──
    p = sub.add_parser("maintain", help="Zotero 文件库健康检查与清理")
    p.add_argument("--collection", default=None, help="仅检查某 collection (如 'Ji-Xin Cheng')")
    p.add_argument("--fix", action="store_true", help="执行修复（删孤儿目录 + ghost 条目）")
    p.add_argument("--dry-run", action="store_true", help="配合 --fix：只预览不执行")

    # ── qr ──
    p = sub.add_parser("qr", help="生成 DOI QR 码")
    p.add_argument("doi", help="DOI")

    # ── pdf (仅查本地) ──
    p = sub.add_parser("pdf", help="按 DOI 查本地 PDF 路径")
    p.add_argument("doi", help="DOI（精确匹配）")

    # ── track ──
    p = sub.add_parser("track", help="检测作者最新论文并导入 Zotero")
    p.add_argument("author", help="people/ 下的作者目录名 (如 Ji-Xin_Cheng)")
    p.add_argument("--download", action="store_true", help="注册论文并尝试开放获取 PDF")

    # ── discover-s2 ──
    p = sub.add_parser("discover-s2", help="通过 DOI 反查发现所有 S2 author ID + 审计新论文")
    p.add_argument("author", help="people/ 下的作者目录名 (如 Ji-Xin_Cheng)")
    p.add_argument("--save", action="store_true", help="将发现的 ID 写入 profile.json")
    p.add_argument("--download", action="store_true", help="注册论文并尝试开放获取 PDF（含 --save）")

    # ── stop (停止批量任务) ──
    p = sub.add_parser("stop", help="停止正在运行的批量下载")
    p.add_argument("--force", "-f", action="store_true", help="强制杀进程树（taskkill /F /T）")

    # ── build-affiliations ──
    p = sub.add_parser("build-affiliations", help="从 Zotero 论文自动构建年度 affiliation 数据库")
    p.add_argument("author", help="people/ 下的作者目录名")
    p.add_argument("--sample", type=int, default=3, help="每年采样数 (默认 3)")
    p.add_argument("--save", action="store_true", help="保存到 profile.json")

    return parser


def _is_doi(target: str) -> bool:
    """判断参数是 DOI 还是 collection 名。"""
    # skill-base 根目录的 url_parser 有 is_doi
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from url_parser import is_doi
    return is_doi(target)


def _print_attachment_result(result: dict) -> None:
    """Show how to continue an individual attachment request."""
    status = result["status"]
    doi = result["doi"]
    if status == "needs_browser":
        console.print(f"待在浏览器获取 {doi}  {result['url']}", markup=False)
        for url in result.get("landing_urls") or ():
            if url != result["url"]:
                console.print(f"  {url}", markup=False)
    elif status == "attachment_pending":
        if result.get("att_key"):
            console.print(f"Zotero 附件待确认  {doi}", markup=False)
        elif result.get("metadata_status") == "missing":
            console.print(f"PDF 已保存，待登记 Zotero 条目  {doi}", markup=False)
        else:
            console.print(f"PDF 待挂载  {doi}", markup=False)
    elif status == "not_in_zotero":
        console.print(f"Zotero 中找不到 {doi}，请先保存论文。", markup=False)
    elif status == "already_has":
        pdf_path = result.get("pdf_path") or result.get("att_key") or doi
        console.print(f"✓ Zotero 已有 PDF  {pdf_path}", markup=False)
    elif status == "attached":
        console.print(f"✓ 已挂载到 Zotero  {result['att_key']}", markup=False)
    else:
        console.print(f"处理 {doi} 失败。{result.get('error', '')}", markup=False)
    if status in ("needs_browser", "attachment_pending") and (pending_sources := result.get("pending_sources")):
        console.print(f"待处理渠道  {' → '.join(pending_sources)}", markup=False)
    if status in ("needs_browser", "attachment_pending") and result.get("error"):
        console.print(result["error"], markup=False)
    if status in ("attachment_pending", "failed") and result.get("pdf_path"):
        console.print(f"本地文件  {result['pdf_path']}", markup=False)


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "scholar":
        from lit.discover.scholar import run
        run(args.url, max_papers=args.max_papers, scrape_only=args.scrape_only)

    elif args.command == "import":
        from lit.discover.import_ref import run as import_run

        result = import_run(args.source)
        if result.get("item_key"):
            console.print(
                f"[green]✓ Registered:[/green] {result['item_key']}"
            )
            console.print(
                f"[dim]Run `lit quick {result.get('doi', '<DOI>')}` to download PDF[/dim]"
            )

    elif args.command == "quick":
        from lit.batch.quick import run as batch_run, run_single

        single = _is_doi(args.target)
        with redirect_stdout(sys.stderr) if args.json else nullcontext():
            if single:
                result = run_single(args.target)
            else:
                result = batch_run(args.target, parent=args.parent, limit=args.limit)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        elif single:
            _print_attachment_result(result)
        else:
            if result.get("error"):
                console.print(result["error"], markup=False)
            for item in result.get("results", ()):
                if item["status"] not in ("attached", "already_has"):
                    _print_attachment_result(item)
        if result.get("status") in ("failed", "not_in_zotero"):
            sys.exit(1)

    elif args.command == "attach":
        from lit.batch.attach import run as batch_run, run_single

        single = _is_doi(args.target)
        if not single and (args.pdf is not None or args.item_key is not None):
            parser.error("attach --pdf and --item-key require a single DOI")
        if args.limit is not None and (single or args.limit < 1):
            parser.error("attach --limit requires a positive number and a collection")

        with redirect_stdout(sys.stderr) if args.json else nullcontext():
            if single:
                result = run_single(args.target, args.item_key, pdf_path=args.pdf)
            else:
                result = batch_run(args.target, parent=args.parent, limit=args.limit)

        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        elif single:
            _print_attachment_result(result)
        else:
            if result.get("error"):
                console.print(result["error"], markup=False)
            for item in result["results"]:
                _print_attachment_result(item)
            console.print(
                f"已检查 {result['total']} 篇，已有 PDF {result['already_have']} 篇，"
                f"待处理 {len(result['results'])} 篇，跳过 {result['skipped_no_doi']} 篇无 DOI 记录。"
            )
        if result["status"] in ("failed", "not_in_zotero"):
            sys.exit(1)

    elif args.command == "verify-pdf":
        from lit.core.pdf_identity import verify_pdf

        doi = args.doi.strip()
        title = args.title.strip()
        path = args.pdf
        try:
            path = path.expanduser().absolute()
            error = (
                verify_pdf(path, doi, title, require_title=True)
                if _is_doi(doi)
                else "Provide a DOI to verify the PDF."
            )
        except (OSError, RuntimeError, ValueError) as exc:
            error = str(exc) or "The PDF could not be opened and read."
        result = {"doi": doi, "pdf_path": str(path), "title": title, "status": "verified"}
        if error:
            result.update(status="failed", error=error)

        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        elif error:
            console.print(error, markup=False)
        else:
            console.print(f"✓ PDF 标题已核验  {path}", markup=False)
        if error:
            sys.exit(1)

    elif args.command == "parse":
        from lit.digest.parser import run
        from lit.core.zotero import fetch_item, item_to_meta
        metadata = None
        if args.item_key:
            item = fetch_item(args.item_key)
            if item:
                metadata = item_to_meta(item)
        run(args.pdf_path, output=args.output, metadata=metadata)

    elif args.command == "digest":
        from lit.digest.template import run
        run(args.collection, parent=args.parent, output=args.output)

    elif args.command == "maintain":
        from lit.maintain import run
        run(collection=args.collection, fix=args.fix, dry_run=args.dry_run)

    elif args.command == "qr":
        from generate_qr import generate_qr as _qr
        out_dir = str(Path(__file__).resolve().parent.parent / "download" / "temp")
        out = _qr(args.doi, out_dir)
        print(f"  QR code: {out}")

    elif args.command == "pdf":
        from lit.core.zotero import resolve_local_pdf

        pdf_path = resolve_local_pdf(args.doi)
        if pdf_path:
            print(pdf_path)
        else:
            console.print("[red]本地未找到[/red]")
            console.print(
                f"[dim]运行 `lit quick {args.doi}` 下载[/dim]"
            )
            sys.exit(1)

    elif args.command == "track":
        from lit.discover.tracker import find_new_papers
        from lit.discover.import_ref import run as import_run
        from lit.batch.quick import run_single as quick_single

        new = find_new_papers(args.author)
        if not new:
            console.print("[green]没有新论文[/green]")
            return

        console.print(f"\n[bold]发现 {len(new)} 篇新论文:[/bold]")
        for p in new:
            console.print(f"  [{p['source']}] {p['doi']}")

        if args.download:
            for p in new:
                console.print(f"\n[dim]处理 {p['doi']}...[/dim]")
                result = import_run(p["doi"])
                if not result.get("item_key"):
                    console.print(f"  [yellow]⚠ 注册失败: {p['doi']}[/yellow]")
                    continue

                qr = quick_single(result.get("doi") or p["doi"], item_key=result["item_key"])
                _print_attachment_result(qr)
        else:
            console.print("\n使用 --download 注册文献并尝试开放获取 PDF。")

    elif args.command == "discover-s2":
        from lit.discover.tracker import discover_s2_ids, audit_new_papers

        save = args.save or args.download
        discover_s2_ids(args.author, save=save)

        if save:
            new_papers = audit_new_papers(args.author)
            if new_papers and args.download:
                from lit.discover.import_ref import run as import_run
                from lit.batch.quick import run_single as quick_single

                console.print(f"\n[bold]━━━ 下载 {len(new_papers)} 篇新论文 ━━━[/bold]")
                ok = 0
                pending = 0
                for i, p in enumerate(new_papers):
                    doi = p["doi"]
                    title = (p.get("title") or "")[:50]
                    console.print(f"\n  [{i+1}/{len(new_papers)}] {doi}")
                    console.print(f"  [dim]{title}[/dim]")

                    result = import_run(doi)
                    if not result.get("item_key"):
                        console.print(f"    [yellow]⚠ import failed[/yellow]")
                        continue

                    qr = quick_single(result.get("doi") or doi, item_key=result["item_key"])
                    _print_attachment_result(qr)
                    if qr["status"] in ("attached", "already_has"):
                        ok += 1
                    elif qr["status"] in ("needs_browser", "attachment_pending"):
                        pending += 1

                failed = len(new_papers) - ok - pending
                console.print(f"\n已有 PDF {ok} 篇，待处理 {pending} 篇，失败 {failed} 篇。")

    elif args.command == "stop":
        from lit.batch.common import _pid_file, _stop_file, _clear_pid, _clear_stop_file
        import subprocess as _sp

        if not _pid_file.exists():
            console.print("[yellow]No batch PID file found — nothing to stop.[/yellow]")
            return

        try:
            pid = int(_pid_file.read_text(encoding="utf-8").strip())
        except ValueError:
            console.print("[red]Invalid PID file.[/red]")
            _clear_pid()
            return

        console.print(f"  Stopping batch process (PID {pid})...")

        if args.force:
            # Force kill entire process tree (Windows: taskkill /F /T)
            _sp.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True)
            _clear_pid()
            _clear_stop_file()
            console.print(f"  [red]Force killed PID {pid} and all children.[/red]")
        else:
            # Graceful: create sentinel file, batch loop will detect and stop
            _stop_file.write_text("stop", encoding="utf-8")
            console.print(
                f"  [green]✓ Stop signal sent (sentinel file).[/green]\n"
                f"  [dim]Process will stop after current paper finishes.[/dim]\n"
                f"  [dim]Use `lit stop --force` if it doesn't stop within a minute.[/dim]"
            )

    elif args.command == "build-affiliations":
        from lit.discover.tracker import build_affiliations
        result = build_affiliations(args.author, sample_per_year=args.sample)

        if args.save and result:
            import json as _json
            profile_path = Path(__file__).resolve().parent.parent / "people" / args.author / "profile.json"
            with open(profile_path, "r", encoding="utf-8") as f:
                profile = _json.load(f)

            # Save year-by-year history
            profile["affiliation_history"] = {
                year: [a["name"] for a in affils]
                for year, affils in result.items()
            }
            # Also update flat known_affiliations
            all_affs = set()
            for year_affils in result.values():
                for a in year_affils:
                    all_affs.add(a["name"])
            profile["known_affiliations"] = sorted(all_affs)

            with open(profile_path, "w", encoding="utf-8") as f:
                _json.dump(profile, f, indent=2, ensure_ascii=False)
            console.print(f"\n[green]✓ Saved affiliation_history + known_affiliations to profile.json[/green]")


if __name__ == "__main__":
    main()
