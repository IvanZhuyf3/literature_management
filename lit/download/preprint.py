"""
lit/download/preprint.py — arXiv 预印本直连下载。

arXiv 无反爬，URL 可预测，纯 HTTP 秒级下载。
bioRxiv/medRxiv 有 Cloudflare 保护，纯 HTTP 会被 403，需要走 attach（CDP adapter）。
ChemRxiv 无可预测 PDF URL 模式，同理走 attach。

Usage:
    from lit.download.preprint import try_preprint
    pdf_path = try_preprint("10.48550/arXiv.2603.25534")
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import requests

from lit.core.config import load as get_config
from lit.download.open_access import download_directory

logger = logging.getLogger(__name__)

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)


def try_preprint(
    doi: str,
    year: str | int | None = None,
) -> Path | None:
    """Download a preprint PDF from arXiv.

    Only arXiv DOIs (10.48550/arXiv.*) are supported here.
    Other preprint servers (bioRxiv, medRxiv, ChemRxiv) have
    anti-bot protection or unpredictable URLs — they need the
    CDP adapter via ``lit attach``.

    Args:
        doi:  DOI string (e.g. "10.48550/arXiv.2603.25534").
        year: Publication year (unused).

    Returns:
        Path to downloaded PDF, or None.
    """
    if not doi or not doi.strip():
        return None

    doi = doi.strip()

    # Determine PDF URL based on DOI prefix
    pdf_urls = _get_pdf_urls(doi)
    if not pdf_urls:
        return None

    for url in pdf_urls:
        logger.info("Preprint: trying %s", url[:80])
        pdf_path = _download_pdf(url, doi)
        if pdf_path:
            return pdf_path

    logger.info("Preprint: no accessible PDF for %s", doi)
    return None


def _get_pdf_urls(doi: str) -> list[str]:
    """Construct candidate PDF URLs from DOI prefix.

    Only arXiv is supported — its PDFs are served without anti-bot protection.
    bioRxiv/medRxiv/ChemRxiv all have Cloudflare or unpredictable URLs;
    they fall through to attach (CDP adapter).
    """
    urls = []

    # arXiv DOIs: 10.48550/arXiv.2401.12345
    if doi.casefold().startswith("10.48550/arxiv."):
        arxiv_id = doi[len("10.48550/arXiv."):]
        urls.append(f"https://arxiv.org/pdf/{arxiv_id}.pdf")

    return urls


def _download_pdf(url: str, doi: str) -> Path | None:
    """Download a PDF from URL, verify it's a real PDF."""
    out_dir = download_directory(get_config(optional=True))

    headers = {
        "User-Agent": _BROWSER_UA,
        "Accept": "application/pdf",
    }

    try:
        resp = requests.get(url, headers=headers, timeout=30, allow_redirects=True)
        if resp.status_code != 200:
            logger.debug("Preprint: %s returned %d", url[:60], resp.status_code)
            return None

        content = resp.content
        if len(content) < 10240:
            logger.debug("Preprint: too small (%d bytes)", len(content))
            return None

        if content[:4] != b"%PDF":
            logger.debug("Preprint: not a PDF (header: %r)", content[:8])
            return None

        out_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r'[\\/:*?"<>|]', "_", doi)[:60]
        out_path = out_dir / f"preprint_{safe}.pdf"
        out_path.write_bytes(content)
        logger.info("Preprint: saved to %s", out_path)
        return out_path

    except Exception as e:
        logger.debug("Preprint: download failed: %s", e)
        return None
