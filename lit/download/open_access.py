"""Shared result and PDF checks for open-access aggregators."""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

import requests

from lit.core.config import USER_ROOT

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OpenAccessResult:
    pdf_path: Path | None = None
    source: str | None = None
    version: str | None = None
    landing_urls: tuple[str, ...] = ()
    lookup_succeeded: bool = False
    lookup_error: str | None = None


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
    return USER_ROOT / "Downloads" / "literature-agent"


def download_pdf(
    url: str,
    doi: str,
    out_dir: Path,
    source: str,
    *,
    accept_pdf: Callable[[Path], bool] | None = None,
) -> Path | None:
    """Transfer a candidate into staging and publish it only after validation."""
    safe_doi = re.sub(r"[^\w.-]", "_", doi)[:30]
    digest = sha256(doi.casefold().encode("utf-8")).hexdigest()[:24]
    prefix = f"{source}_{safe_doi}_{digest}_"
    staging_path = None
    reserved_path = None
    try:
        if accept_pdf:
            for candidate in out_dir.glob(f"{prefix}*.pdf"):
                if candidate.is_file() and accept_pdf(candidate):
                    return candidate

        headers = {"Accept": "application/pdf", "User-Agent": "LiteratureSkill/1.0"}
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
        with NamedTemporaryFile(
            dir=out_dir, prefix=prefix, suffix=".part", delete=False
        ) as handle:
            staging_path = Path(handle.name)
            handle.write(content)
        if accept_pdf and not accept_pdf(staging_path):
            return None
        with NamedTemporaryFile(dir=out_dir, prefix=prefix, suffix=".pdf", delete=False) as handle:
            reserved_path = Path(handle.name)
        pdf_path = staging_path.replace(reserved_path)
        reserved_path = None
        return pdf_path
    except (requests.RequestException, OSError) as exc:
        logger.debug("%s PDF transfer failed (%s)", source, type(exc).__name__)
        return None
    finally:
        for temporary_path in (staging_path, reserved_path):
            if temporary_path:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    logger.debug("%s could not clean up the incomplete transfer", source)
