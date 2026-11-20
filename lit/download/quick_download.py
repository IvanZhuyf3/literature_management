"""Try direct paper downloads before handing off to browser sources."""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from rich.console import Console

from lit.core.crossref import _strip_doi_prefix
from lit.download.crossref_tdm import try_crossref_tdm
from lit.download.open_access import OpenAccessResult
from lit.download.openalex import try_openalex
from lit.download.preprint import try_preprint
from lit.download.unpaywall import try_unpaywall_with_details

logger = logging.getLogger(__name__)
console = Console(stderr=True)

CONNECTOR_STAGE = "Zotero Connector"
BROWSER_HANDOFF_STAGES = (CONNECTOR_STAGE, "Computer Use")
_SCI_HUB_BEFORE_YEAR = 2021

_METHODS: tuple[tuple[str, Callable[..., Path | None]], ...] = (
    ("Crossref TDM", try_crossref_tdm),
    ("arXiv", try_preprint),
)


@dataclass(frozen=True)
class QuickDownloadResult:
    pdf_path: Path | None = None
    source: str | None = None
    landing_urls: tuple[str, ...] = ()
    version: str | None = None
    doi_url: str | None = None
    pending_sources: tuple[str, ...] = ()
    publication_year: int | None = None
    publication_year_status: str = "unknown"


def _date_years(value: str | int | None) -> list[int]:
    """Read publication years from a verified item's date or explicit year."""
    if isinstance(value, (str, int)):
        return [int(year) for year in re.findall(r"(?<![0-9])[12][0-9]{3}(?![0-9])", str(value))]
    return []


def _publication_year(years: list[int]) -> tuple[int | None, str]:
    if not years:
        return None, "unknown"
    if min(years) < _SCI_HUB_BEFORE_YEAR <= max(years):
        return None, "conflicting"
    return years[0], "known"


def run(doi: str, year: str | int | None = None) -> Path | None:
    """Return the local PDF path for existing path-only callers."""
    return run_with_details(doi, year).pdf_path


def _retrieve_oa(doi: str, accept_pdf: Callable[[Path], bool] | None) -> OpenAccessResult:
    for name, lookup in (("OpenAlex", try_openalex), ("Unpaywall", try_unpaywall_with_details)):
        console.print(f"[dim]  quick_download: trying {name}...[/dim]")
        try:
            result = lookup(doi, accept_pdf=accept_pdf) if accept_pdf else lookup(doi)
        except Exception as exc:
            logger.warning("quick_download: %s failed (%s)", name, type(exc).__name__)
            continue
        if result.lookup_succeeded or result.pdf_path:
            return result
    return OpenAccessResult()


def run_with_details(
    doi: str,
    year: str | int | None = None,
    *,
    accept_pdf: Callable[[Path], bool] | None = None,
    report_title: Callable[[str], None] | None = None,
) -> QuickDownloadResult:
    """Return a downloaded PDF or the ordered sources for a browser handoff."""
    doi = _strip_doi_prefix(doi)
    if not doi:
        return QuickDownloadResult()
    doi_url = f"https://doi.org/{quote(doi, safe='/')}"
    years = _date_years(year)

    for name, download in _METHODS:
        console.print(f"[dim]  quick_download: trying {name}...[/dim]")
        try:
            if download is try_crossref_tdm:
                pdf_path = download(
                    doi, year=year, accept_pdf=accept_pdf, report_title=report_title,
                    report_publication_years=years.extend,
                )
            else:
                pdf_path = download(doi, year=year)
        except Exception as exc:
            logger.warning("quick_download: %s failed (%s)", name, type(exc).__name__)
            continue
        if pdf_path and (not accept_pdf or accept_pdf(pdf_path)):
            console.print(f"[green]  ✓ {name}: {pdf_path.name}[/green]")
            publication_year, publication_year_status = _publication_year(years)
            return QuickDownloadResult(
                pdf_path, name, doi_url=doi_url, publication_year=publication_year,
                publication_year_status=publication_year_status,
            )

    result = _retrieve_oa(doi, accept_pdf)
    publication_year, publication_year_status = _publication_year(years)
    if result.pdf_path:
        console.print(f"[green]  ✓ {result.source}: {result.pdf_path.name}[/green]")
        return QuickDownloadResult(
            pdf_path=result.pdf_path,
            source=result.source,
            landing_urls=result.landing_urls,
            version=result.version,
            doi_url=doi_url,
            publication_year=publication_year,
            publication_year_status=publication_year_status,
        )

    eligible = publication_year is not None and publication_year < _SCI_HUB_BEFORE_YEAR
    return QuickDownloadResult(
        landing_urls=result.landing_urls,
        doi_url=doi_url,
        pending_sources=("Sci-Hub", *BROWSER_HANDOFF_STAGES) if eligible else BROWSER_HANDOFF_STAGES,
        publication_year=publication_year,
        publication_year_status=publication_year_status,
    )
