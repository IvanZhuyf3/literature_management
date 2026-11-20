"""
lit/download/crossref_tdm.py — Crossref TDM link extraction.

Query Crossref /works/{doi}, extract PDF links from the `link[]` array.
Download the first accessible PDF.

No API key needed. Polite pool benefits from mailto in User-Agent.

Usage:
    from lit.download.crossref_tdm import try_crossref_tdm
    pdf_path = try_crossref_tdm("10.1038/s41586-021-03819-2")
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import requests

from lit.core.config import load as get_config
from lit.download.open_access import download_directory, download_pdf, web_url

logger = logging.getLogger(__name__)

_CROSSREF_API = "https://api.crossref.org/works"
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)


def _publication_years(message: dict) -> tuple[int, ...]:
    """Collect Crossref publication years in print, online, then issue order."""
    years = []
    for field in ("published-print", "published-online", "issued", "published"):
        date = message.get(field)
        if not isinstance(date, dict):
            continue
        parts = date.get("date-parts")
        if not isinstance(parts, list):
            continue
        for date_parts in parts:
            if isinstance(date_parts, list) and date_parts:
                value = date_parts[0]
                if isinstance(value, int) and 1000 <= value <= 2999:
                    years.append(value)
    return tuple(dict.fromkeys(years))


def try_crossref_tdm(
    doi: str,
    year: str | int | None = None,
    *,
    accept_pdf: Callable[[Path], bool] | None = None,
    report_title: Callable[[str], None] | None = None,
    report_publication_years: Callable[[tuple[int, ...]], None] | None = None,
) -> Path | None:
    """Query Crossref for TDM (full-text) PDF links and download.

    Args:
        doi:  DOI string.
        year: Publication year (unused — no year gate for Crossref TDM).

    Returns:
        Path to downloaded PDF, or None.
    """
    if not doi or not doi.strip():
        return None

    doi = doi.strip()
    url = f"{_CROSSREF_API}/{quote(doi, safe='/')}"
    headers = {"User-Agent": _BROWSER_UA}

    try:
        resp = requests.get(url, headers=headers, timeout=15)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        logger.warning("Crossref TDM: API query failed for %s: %s", doi, e)
        return None

    message = data.get("message", {})
    response_doi = message.get("DOI")
    if isinstance(response_doi, str) and response_doi.strip().casefold() == doi.casefold():
        titles = message.get("title") or []
        if report_title and titles and isinstance(titles[0], str):
            report_title(titles[0])
        if report_publication_years:
            report_publication_years(_publication_years(message))
    links = message.get("link") or []

    if not links:
        logger.info("Crossref TDM: no links for %s", doi)
        return None

    # Filter for PDF links — some Crossref entries use "unspecified" content-type
    # but the URL ends in .pdf or points to a PDF resource
    pdf_links = []
    for link in links:
        ct = (link.get("content-type") or "").lower()
        link_url = link.get("URL") or ""
        if "pdf" in ct or link_url.lower().endswith(".pdf"):
            pdf_links.append(link)

    # Sort: vor first, then others
    pdf_links.sort(
        key=lambda l: 0 if l.get("intended-application") == "vor" else 1
    )

    for link in pdf_links:
        pdf_url = web_url(link.get("URL"))
        if not pdf_url:
            continue

        logger.info("Crossref TDM: trying %s", pdf_url[:80])
        pdf_path = _download_pdf(pdf_url, doi)
        if pdf_path and (not accept_pdf or accept_pdf(pdf_path)):
            return pdf_path

    logger.info("Crossref TDM: no accessible PDF for %s", doi)
    return None


def _download_pdf(url: str, doi: str) -> Path | None:
    """Download a PDF from URL, verify it's a real PDF."""
    out_dir = download_directory(get_config(optional=True))
    return download_pdf(url, doi, out_dir, "crossref", user_agent=_BROWSER_UA)
