"""Resolve explicit arXiv identifiers to official PDF downloads."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import unquote, urlsplit

from lit.core.config import load as get_config
from lit.core.crossref import _strip_doi_prefix
from lit.download.open_access import download_directory, download_pdf

ARXIV_DOI_PREFIX = "10.48550/arxiv."
_IDENTIFIER = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z][a-z0-9.-]*/\d{7})(?:v[1-9]\d*)?", re.ASCII)
_ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}


def arxiv_id(reference: str | None) -> str | None:
    """Read an arXiv ID from its common bare, DOI, and arXiv URL forms."""
    value = (reference or "").strip().casefold()
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme in {"http", "https"}:
        if parsed.username is not None:
            return None
        path = unquote(parsed.path).lstrip("/")
        if parsed.hostname in _ARXIV_HOSTS:
            section, _, path = path.partition("/")
            if section not in {"abs", "pdf", "html"}:
                return None
            value = path.removesuffix(".pdf") if section == "pdf" else path
        elif parsed.hostname in {"doi.org", "dx.doi.org"}:
            value = path
        else:
            return None

    value = _strip_doi_prefix(value).removeprefix(ARXIV_DOI_PREFIX).removeprefix("arxiv:").strip()
    return value if _IDENTIFIER.fullmatch(value) else None


def try_preprint(
    doi: str,
    *,
    output_dir: Path | None = None,
    accept_pdf: Callable[[Path], bool] | None = None,
) -> Path | None:
    """Download an explicitly identified arXiv preprint from arXiv itself."""
    identifier = arxiv_id(doi)
    if not identifier:
        return None
    if output_dir is None:
        output_dir = download_directory(get_config(optional=True))
    return download_pdf(
        f"https://arxiv.org/pdf/{identifier}", f"{ARXIV_DOI_PREFIX}{identifier}",
        output_dir, "arxiv", accept_pdf=accept_pdf,
    )
