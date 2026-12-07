"""Explicit full-text providers, including public OA and arXiv copies."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import unquote, urlsplit

from lit.core.crossref import _strip_doi_prefix, fetch_metadata
from lit.core.pdf_identity import verify_pdf
from lit.download.openalex import try_openalex
from lit.download.preprint import ARXIV_DOI_PREFIX, arxiv_id, try_preprint
from lit.download.unpaywall import try_unpaywall_with_details

_DOI = re.compile(r"10\.\d{4,9}/\S+", re.ASCII)
_ARXIV_VERSION = re.compile(r"v\d+$")


@dataclass(frozen=True)
class FullTextRequest:
    doi: str | None = None
    title: str = ""
    url: str | None = None


@dataclass(frozen=True)
class FullTextResult:
    status: Literal["not_configured", "found", "not_found", "failed"]
    path: Path | None = None
    source: str | None = None
    error: str | None = None


class FullTextProvider(Protocol):
    def acquire(self, request: FullTextRequest) -> FullTextResult: ...


def _doi_from(reference: str | None) -> str:
    value = (reference or "").strip().casefold()
    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    if parsed.scheme in {"http", "https"}:
        if parsed.hostname not in {"doi.org", "dx.doi.org"} or parsed.username is not None:
            return ""
        value = unquote(parsed.path).lstrip("/")
    value = _strip_doi_prefix(value)
    return value if _DOI.fullmatch(value) else ""


class OpenFullTextProvider:
    """Download only public repository or OA copies and verify paper identity."""

    def __init__(self, output_dir: Path | None = None):
        self.output_dir = Path(output_dir).expanduser() if output_dir is not None else None

    def acquire(self, request: FullTextRequest) -> FullTextResult:
        doi = _doi_from(request.doi) or _doi_from(request.url)
        arxiv = arxiv_id(request.doi) or arxiv_id(request.url)
        journal_doi = bool(doi) and not doi.startswith(ARXIV_DOI_PREFIX)
        if not doi and not arxiv:
            return FullTextResult(status="not_found")

        target = doi if journal_doi or not arxiv else f"{ARXIV_DOI_PREFIX}{arxiv}"
        verification_error = None
        trusted_title = request.title.strip()
        lookup_title = journal_doi and not trusted_title

        def accept_pdf(path: Path) -> bool:
            nonlocal verification_error, trusted_title, lookup_title
            error = verify_pdf(path, target, trusted_title, exact_title_fallback=True)
            if error and lookup_title:
                lookup_title = False
                metadata = fetch_metadata(target) or {}
                reported_doi, reported_title = metadata.get("doi"), metadata.get("title")
                if (
                    isinstance(reported_doi, str) and _doi_from(reported_doi) == target
                    and isinstance(reported_title, str)
                ):
                    trusted_title = reported_title.strip()
                    if trusted_title:
                        error = verify_pdf(path, target, trusted_title, exact_title_fallback=True)
            if error:
                verification_error = error
            return error is None

        download_options = {"output_dir": self.output_dir, "accept_pdf": accept_pdf}
        if arxiv and not journal_doi:
            path = try_preprint(arxiv, **download_options)
            if path:
                return FullTextResult("found", path.resolve(), "arXiv")

        # OA indexes store the work under the unversioned arXiv DOI.
        oa_doi = _ARXIV_VERSION.sub("", target) if arxiv and not journal_doi else target
        oa = try_openalex(oa_doi, **download_options)
        lookup_error = oa.lookup_error
        if not oa.pdf_path:
            oa = try_unpaywall_with_details(oa_doi, **download_options)
            lookup_error = oa.lookup_error or (None if oa.lookup_succeeded else lookup_error)
        if oa.pdf_path:
            return FullTextResult("found", oa.pdf_path.resolve(), oa.source)

        if arxiv and journal_doi and trusted_title:
            path = try_preprint(arxiv, **download_options)
            if path:
                return FullTextResult("found", path.resolve(), "arXiv")

        error = verification_error or lookup_error
        return FullTextResult("failed", error=error) if error else FullTextResult("not_found")


def acquire_full_text(
    request: FullTextRequest, provider: FullTextProvider | None = None,
) -> FullTextResult:
    """Use an explicitly supplied provider when one is available."""
    if provider is None:
        return FullTextResult(status="not_configured")
    return provider.acquire(request)
