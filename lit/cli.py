"""Command-line interface for the literature workspace."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from urllib.parse import unquote


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("请提供大于零的整数")
    return number


def _command(subcommands, name, handler, help_text):
    command = subcommands.add_parser(name, help=help_text, description=help_text)
    command.add_argument("--json", action="store_true", help="输出 JSON")
    command.set_defaults(handler=handler)
    return command


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lit", description="个人文献追踪与研究资料整理")
    groups = parser.add_subparsers(dest="group", required=True)

    watches = groups.add_parser("watch", help="配置和运行追踪").add_subparsers(dest="action", required=True)
    watch_types = watches.add_parser("add", help="添加订阅").add_subparsers(dest="watch_type", required=True)
    add_author = _command(watch_types, "author", _add_author, "订阅现有作者档案")
    add_author.add_argument("profile", help="people/ 下的作者档案目录名")
    _command(watches, "list", _list_watches, "列出已配置的订阅")
    run_watch = _command(watches, "run", _run_watch, "刷新订阅并记录新候选")
    run_watch.add_argument("watch_id", nargs="?", help="订阅 ID，省略时刷新全部")
    run_watch.add_argument("--limit", type=_positive_int, default=50, help="每个作者档案本次查询上限")
    daily = _command(watches, "daily", _watch_daily, "自动收藏关注作者的新论文并返回待推送资料")
    daily.add_argument("--date", help="运行日期 YYYY-MM-DD，默认使用本机日期")
    daily.add_argument("--dry-run", action="store_true", help="预览候选，不写入 Zotero 或改变候选状态")
    daily_ack = _command(watches, "daily-ack", _watch_daily_ack, "确认已整理进简报的论文")
    daily_ack.add_argument("dois", metavar="DOI", nargs="+", help="简报中已整理的 DOI")
    recommend = _command(watches, "recommend", _watch_recommend, "准备一位研究者的推荐与摘要证据")
    recommend.add_argument("--topic", action="append", metavar="主题", help="指定领域关键词或 OpenAlex Topic ID，可重复")
    view = recommend.add_mutually_exclusive_group()
    view.add_argument("--summary", action="store_true", help="仅输出推荐资料与逐年覆盖率")
    view.add_argument("--year", type=int, help="仅输出指定年份的入选论文及摘要")
    recommend_ack = _command(watches, "recommend-ack", _watch_recommend_ack, "确认已整理的研究者推荐")
    recommend_ack.add_argument("author_id", help="推荐结果中的 Semantic Scholar author_id")

    candidates = groups.add_parser("inbox", help="查看和处理候选文献").add_subparsers(dest="action", required=True)
    tray = _command(candidates, "list", _list_candidates, "列出候选及其命中依据")
    tray.add_argument("--status", choices=("pending", "saved", "dismissed", "all"), default="pending")
    tray.add_argument("--watch", help="按订阅 ID 筛选")
    save = _command(candidates, "save", _save_candidate, "收藏明确选中的候选")
    save.add_argument("candidate_id", help="候选 ID")
    save.add_argument("--collection", help="Zotero 集合 key、名称或完整路径")
    dismiss = _command(candidates, "dismiss", _dismiss_candidate, "将候选标为已忽略")
    dismiss.add_argument("candidate_id", help="候选 ID")

    library = groups.add_parser("library", help="查看和整理 Zotero 文献").add_subparsers(dest="action", required=True)
    find = _command(library, "find", _library_find, "按 DOI、题名或作者查询 Zotero")
    find.add_argument("query", nargs="?", help="检索词，省略时列出条目")
    find.add_argument("--collection", help="限制在指定集合")
    find.add_argument("--limit", type=_positive_int, default=20)
    show = _command(library, "show", _library_show, "查看单篇文献及附件")
    show.add_argument("paper", help="DOI 或 Zotero 条目 key")
    add = _command(library, "add", _library_add, "按 DOI 或链接直接收藏")
    add.add_argument("source", help="DOI 或论文网页链接")
    add.add_argument("--collection", help="Zotero 集合 key、名称或完整路径")
    _command(library, "check-write", _library_check_write, "检查目标库的 Web API 写权限，仅读取凭据权限")
    fetch = _command(library, "fetch", _library_fetch, "从 OA 或 arXiv 取得并核验 PDF")
    fetch.add_argument("paper", help="DOI、Zotero 条目 key 或 arXiv 标识")
    fetch.add_argument("--title", help="直接查询时提供已知的可信题名")
    fetch.add_argument("--output-dir", type=Path, help="保存核验通过的 PDF 到指定目录")
    attach = _command(library, "attach", _library_attach, "核验并挂载给定的本地 PDF")
    attach.add_argument("paper", help="DOI 或 Zotero 条目 key")
    attach.add_argument("file", type=Path, help="本地 PDF 路径")
    qr = _command(library, "qr", _library_qr, "生成论文 DOI 二维码")
    qr.add_argument("paper", help="DOI 或 Zotero 条目 key")
    qr.add_argument("--output-dir", type=Path, default=Path.cwd(), help="输出目录，默认为当前目录")
    audit = _command(library, "audit", _library_audit, "只读检查 Zotero 书目")
    audit.add_argument("--collection", help="限制在指定集合")

    research = groups.add_parser("research", help="用已有文献整理研究资料").add_subparsers(dest="action", required=True)
    brief = _command(research, "brief", _research_brief, "用题名与摘要生成带出处的简报")
    brief.add_argument("question", help="研究问题或检索词")
    brief.add_argument("--collection", help="作为证据来源的 Zotero 集合")
    brief.add_argument("--limit", type=_positive_int, default=10, help="简报最多呈现几篇文献")
    brief.add_argument("--output", type=Path, help="另存一份 Markdown，已有文件不覆盖")
    return parser


def _add_author(args):
    from lit import watch

    return {"status": "ok", **watch.add_author(args.profile)}


def _list_watches(_args):
    from lit import watch

    return {"status": "ok", "watches": watch.list_watches()}


def _run_watch(args):
    from lit import watch

    return watch.run(args.watch_id, limit=args.limit)


def _watch_daily(args):
    from lit import daily

    return daily.run(date=args.date, dry_run=args.dry_run)


def _watch_daily_ack(args):
    from lit import daily

    return daily.acknowledge(args.dois)


def _watch_recommend(args):
    from lit import recommend

    result = recommend.build_recommendation(topics=args.topic)
    if result.get("status") != "recommended":
        return result
    researcher = result["researcher"]
    evidence_fields = {"shared_papers", "field_papers", "identity_evidence", "coauthorship"}
    identity = {key: value for key, value in researcher.items() if key not in evidence_fields}
    if args.year is not None:
        years = [year for year in result["years"] if year["year"] == args.year]
        if not years:
            raise ValueError(f"推荐资料不包含 {args.year} 年。")
        return {**result, "researcher": identity, "years": years}
    if args.summary:
        years = []
        for year in result["years"]:
            papers = year["papers"]
            coverage = {key: value for key, value in year.items() if key != "papers"}
            coverage["paper_count"] = len(papers)
            coverage["abstract_count"] = sum(bool(paper.get("abstract")) for paper in papers)
            years.append(coverage)
        for key in evidence_fields & researcher.keys():
            identity[key] = researcher[key][:5]
        return {**result, "researcher": identity, "years": years}
    return result


def _watch_recommend_ack(args):
    from lit import recommend

    if not recommend.acknowledge_recommendation(args.author_id):
        return {"status": "not_found", "error": "找不到这位研究者的待确认推荐。"}
    return {"status": "ok", "author_id": args.author_id}


def _list_candidates(args):
    from lit import inbox

    filters = None if args.status == "all" else args.status
    return {"status": "ok", "candidates": inbox.list_candidates(status=filters, watch_id=args.watch)}


def _save_candidate(args):
    from lit import daily, inbox, watch
    from lit.library import Library, LibraryError

    candidate = inbox.get_candidate(args.candidate_id)
    if candidate is None:
        raise ValueError(f"找不到候选 {args.candidate_id}")
    matched_watches = set(candidate["watch_ids"])
    collection_paths = [
        daily.collection_path(watch._load_profile(entry["profile_name"]))
        for entry in watch.list_watches() if entry["id"] in matched_watches and entry["kind"] == "author"
    ]
    destinations = list(dict.fromkeys(path for path in [*collection_paths, args.collection] if path))
    library = Library()
    primary, *additional = destinations or [None]
    result = library.save(candidate, collection=primary)
    item_key = result["item_key"]
    for path in additional:
        membership = library.save(candidate, collection=path)
        if membership["item_key"] != item_key:
            raise LibraryError("Zotero returned different items while assigning the candidate's collections.")
    saved = inbox.mark_saved(args.candidate_id, item_key=item_key)
    return {"status": "saved", "candidate": saved, "item_key": item_key,
            "library": result, "collection_paths": destinations}


def _dismiss_candidate(args):
    from lit import inbox

    candidate = inbox.dismiss(args.candidate_id)
    if candidate is None:
        raise ValueError(f"找不到候选 {args.candidate_id}")
    return {"status": "dismissed", "candidate": candidate}


def _library_find(args):
    from lit.library import Library

    results = Library().list_papers(collection=args.collection, query=args.query, limit=args.limit)
    return {"status": "ok", "papers": results}


def _library_show(args):
    from lit.library import Library

    return {"status": "ok", "paper": Library().show(args.paper)}


def _library_add(args):
    from lit.library import Library

    return Library().save(args.source, collection=args.collection)


def _library_check_write(_args):
    from lit.library import Library

    return Library().check_write_access()


def _library_fetch(args):
    from lit.fulltext import FullTextRequest, OpenFullTextProvider, acquire_full_text
    from lit.library import Library, _doi_from_reference

    reference = args.paper.strip()
    if re.fullmatch(r"[a-zA-Z0-9]{8}", reference):
        paper = Library().show(reference)
        request = FullTextRequest(
            doi=paper.get("doi") or None,
            title=paper.get("title") or args.title or "",
            url=paper.get("url") or None,
        )
    else:
        request = FullTextRequest(doi=_doi_from_reference(reference) or None, title=args.title or "", url=reference)
    result = acquire_full_text(request, OpenFullTextProvider(args.output_dir))
    return {
        "status": result.status, "reference": reference, "doi": request.doi,
        "path": str(result.path) if result.path else None, "source": result.source, "error": result.error,
    }


def _library_attach(args):
    from lit.library import Library

    return Library().attach_pdf(args.paper, args.file)


def _library_qr(args):
    from generate_qr import generate_qr
    from lit.core.crossref import _strip_doi_prefix

    doi = _strip_doi_prefix(unquote(args.paper.strip())).casefold()
    if not re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        from lit.library import Library

        doi = Library().show(args.paper).get("doi")
    if not doi:
        raise ValueError("该文献没有 DOI")
    return {"status": "ok", "doi": doi, "path": generate_qr(doi, str(args.output_dir.expanduser()))}


def _library_audit(args):
    from lit.library import Library

    return {"status": "ok", **Library().audit(collection=args.collection)}


def _research_brief(args):
    from lit.library import Library
    from lit.research import build_brief, render_brief

    if not args.question.strip():
        raise ValueError("请提供研究问题或检索词")
    papers = Library().list_papers(collection=args.collection)
    result = {"status": "ok", "collection": args.collection, **build_brief(args.question, papers, limit=args.limit)}
    if args.output:
        path = args.output.expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(render_brief(result))
        result["output_path"] = str(path)
    return result


def _print_result(args, result):
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif result.get("error"):
        print(result["error"], file=sys.stderr)
    elif args.group == "research":
        from lit.research import render_brief

        if result.get("output_path"):
            print(result["output_path"])
        else:
            print(render_brief(result), end="")
    elif args.group == "watch" and args.action == "run":
        for run in result["runs"]:
            print(f"{run['watch_id']}  {run['status']}  新候选 {run['new_count']}")
            if run.get("error"):
                print(f"  {run['error']}")
        _print_rows(result["new_candidates"], "本次没有首次发现的候选。")
    elif args.group == "watch" and args.action == "daily":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif (args.group == "watch" and args.action == "recommend" and result["status"] == "recommended"
          and not args.summary and args.year is None):
        from lit.recommend import render_recommendation

        print(render_recommendation(result), end="")
    elif "watches" in result:
        _print_rows(result["watches"], "尚未配置作者订阅。")
    elif "candidates" in result:
        _print_rows(result["candidates"], "没有符合条件的候选。")
    elif "papers" in result:
        _print_rows(result["papers"], "没有符合条件的文献。")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


def _print_rows(rows, empty_message):
    if not rows:
        print(empty_message)
    for row in rows:
        reference = row.get("id") or row.get("item_key") or row.get("doi") or ""
        title = row.get("title") or row.get("name") or ""
        print(f"{reference}  {title}".strip())
        if row.get("last_status"):
            print(f"  最近运行 {row['last_status']}")
        for reason in row.get("reasons", []):
            print(f"  {reason['reason']}")


def main(argv=None) -> int:
    from lit.library import LibraryError, LibraryNotFound, LibraryUnavailable

    args = build_parser().parse_args(argv)
    try:
        with redirect_stdout(sys.stderr) if args.json else nullcontext():
            result = args.handler(args)
    except LibraryUnavailable as exc:
        result = {"status": "unavailable", "error": str(exc)}
    except LibraryNotFound as exc:
        result = {"status": "not_found", "error": str(exc)}
    except (LibraryError, ValueError, KeyError, OSError, sqlite3.Error) as exc:
        result = {"status": "failed", "error": str(exc)}
    _print_result(args, result)
    return int(result.get("status") in {"failed", "unavailable", "partial", "not_found", "not_configured", "no_watches", "pending"})
