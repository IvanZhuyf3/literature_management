#!/usr/bin/env python
"""
Daily tracker: run find_new_papers for all tracked authors SEQUENTIALLY.
Cron script-only (no_agent=True): stdout = delivered verbatim, empty = SILENT.

Output contract:
  - Auto-register high-confidence papers and try open access downloads.
  - Report high-confidence papers requiring browser access, Zotero sync, or review.
  - Report low-confidence papers for review. Be silent when no follow-up is needed.

Usage: python scripts/track_all.py
"""
import sys
import os
from contextlib import redirect_stdout
from io import StringIO

os.environ.setdefault("PYTHONIOENCODING", "utf-8")

# Ensure parent dir (containing lit/) is on path
_HERE = os.path.dirname(os.path.abspath(__file__))
_PARENT = os.path.dirname(_HERE)
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)

# Suppress rich console output (cron context)
import lit.discover.tracker as tr

# Redirect tracker's console to suppress debug logs
tr.console.file = StringIO()

# Dynamically scan people/ for all tracked authors
from pathlib import Path
people_dir = Path(__file__).resolve().parent.parent / "people"
AUTHORS = sorted(
    d.name
    for d in people_dir.iterdir()
    if d.is_dir() and (d / "profile.json").exists()
)

high_papers = {}   # author -> [papers]
low_papers = {}    # author -> [papers]

for author in AUTHORS:
    try:
        new = tr.find_new_papers(author)
        if not new:
            continue
        for p in new:
            bucket = low_papers if p.get("confidence") == "low" else high_papers
            bucket.setdefault(author, []).append(p)
    except Exception:
        # Errors are silent — retry next tick
        pass

pending_papers = {}

# Auto-process high-confidence papers; keep stdout for follow-up notifications.
if high_papers:
    from lit.discover.import_ref import run as import_run
    from lit.batch.quick import run_single as quick_single

    with redirect_stdout(sys.stderr):
        for author, papers in high_papers.items():
            for p in papers:
                doi = p["doi"]
                try:
                    result = import_run(doi)
                    if result.get("item_key"):
                        outcome = quick_single(result.get("doi") or doi, item_key=result["item_key"])
                    else:
                        outcome = {"doi": doi, "status": "not_in_zotero"}
                except (Exception, SystemExit) as exc:
                    outcome = {"doi": doi, "status": "failed", "error": str(exc)}

                if outcome["status"] not in ("attached", "already_has"):
                    pending_papers.setdefault(author, []).append(outcome)

lines = []
if pending_papers:
    lines.append("Papers awaiting follow-up")
    for author, papers in pending_papers.items():
        lines.append(f"\n【{author.replace('_', ' ')}】")
        for p in papers:
            status = p["status"]
            doi = p["doi"]
            if status == "needs_browser":
                urls = p.get("landing_urls") or (p["url"],)
                lines.append(f"  Browser access needed for {doi}  {', '.join(urls)}")
                if sources := p.get("pending_sources"):
                    lines.append(f"    Pending sources  {' → '.join(sources)}")
            elif status == "attachment_pending":
                lines.append(f"  Verify or attach the Zotero PDF for {doi}")
                for detail in (p.get("error"), p.get("pdf_path")):
                    if detail:
                        lines.append(f"    {detail}")
            elif status == "not_in_zotero":
                lines.append(f"  Check Zotero registration for {doi}")
            else:
                lines.append(f"  PDF acquisition failed for {doi}  {p.get('error', '')}")

if low_papers:
    lines.append("\n⚠️ Low-confidence papers need review")
    for author, papers in low_papers.items():
        name = author.replace("_", " ")
        lines.append(f"\n【{name}】{len(papers)} suspicious:")
        for p in papers:
            doi = p["doi"]
            src = p["source"]
            lines.append(f"  [{src}] {doi}")
        lines.append("  (CrossRef affiliation does not match known_affiliations)")

if lines:
    print("\n".join(lines).lstrip())
