"""Shared result and PDF checks for open-access aggregators."""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import requests

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OpenAccessResult:
    pdf_path: Path | None = None
    source: str | None = None
    version: str | None = None
    landing_urls: tuple[str, ...] = ()
    lookup_succeeded: bool = False


def web_url(value: object) -> str | None:
    """Accept web links supplied by an aggregator, excluding embedded credentials."""
    if not isinstance(value, str) or not value.strip():
        return None
    url = value.strip()
    try:
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and parts.hostname and parts.username is None:
            return url
    except ValueError:
        pass
    return None


def download_directory(config: dict) -> Path:
    configured_path = (config.get("download") or {}).get("temp_dir")
    if configured_path:
        return Path(os.path.expandvars(configured_path)).expanduser()
    return Path.home() / "Downloads" / "literature-agent"


def download_pdf(
    url: str,
    doi: str,
    out_dir: Path,
    source: str,
    *,
    api_key: str = "",
    user_agent: str = "LiteratureSkill/1.0",
) -> Path | None:
    """Download and validate a candidate before writing it to the working directory."""
    headers = {"Accept": "application/pdf", "User-Agent": user_agent}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    staging_path = None
    try:
        response = requests.get(url, headers=headers, timeout=(5, 30))
        if response.status_code != 200:
            logger.debug("%s PDF request returned HTTP %s", source, response.status_code)
            return None
        content = response.content
        trailer = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*\Z", content[-4096:])
        if not content.startswith(b"%PDF-") or not trailer or int(trailer[1]) >= len(content):
            logger.debug("%s rejected an incomplete or invalid PDF", source)
            return None

        out_dir.mkdir(parents=True, exist_ok=True)
        safe_doi = re.sub(r'[^\w.-]', '_', doi)[:60]
        with NamedTemporaryFile(
            dir=out_dir, prefix=f"{source}_{safe_doi}_", suffix=".part", delete=False
        ) as handle:
            staging_path = Path(handle.name)
            handle.write(content)
        return staging_path.replace(staging_path.with_suffix(".pdf"))
    except (requests.RequestException, OSError) as exc:
        logger.debug("%s PDF transfer failed (%s)", source, type(exc).__name__)
        if staging_path:
            try:
                staging_path.unlink(missing_ok=True)
            except OSError:
                logger.debug("%s could not clean up the incomplete transfer", source)
        return None
