"""Check that a downloaded PDF is readable and belongs to the requested article."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from urllib.parse import unquote

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from lit.core.crossref import _strip_doi_prefix

_DOI = re.compile(r"\b10\.\d{4,9}/[-._;()/:a-z0-9]+", re.I)
_SUPPLEMENT = re.compile(r"\b(?:supplementary|supporting) (?:information|materials?)\b")
_ARXIV_PREFIX = "10.48550/arxiv."
_ARXIV_REFERENCE = r"([0-9]{4}\.[0-9]{4,5}|[a-z][a-z0-9.-]*/[0-9]{7})(?:v([0-9]+))?"
_ARXIV_ID = re.compile(r"\barxiv:\s*" + _ARXIV_REFERENCE + r"\b", re.I)
_BODY_START = re.compile(r"(?im)^\s*(?:abstract|introduction|references|bibliography)\b[^\S\n]*[:.]?\s*")
_LABELLED_DOI = re.compile(r"(?im)^\s*(?:doi\s*:\s*|https?://(?:dx\.)?doi\.org/)(10\.\d{4,9}/[-._;()/:a-z0-9]+)")


def _normalize_text(value: str) -> str:
    value = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", value)
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(character for character in value if not unicodedata.combining(character))
    return " ".join(re.findall(r"\w+", value))


def _normalize_doi(value: str) -> str:
    return _strip_doi_prefix(unquote(value).casefold()).rstrip(".,;)")


def _matches_exact_title(front_page: str, metadata_title: str, expected: str) -> bool:
    if _normalize_text(metadata_title).replace(" ", "") == expected:
        return True

    # A printed title can occupy several contiguous lines.
    lines = [_normalize_text(line).replace(" ", "") for line in front_page.splitlines()]
    for start in range(len(lines)):
        candidate = ""
        for line in lines[start:]:
            candidate += line
            if not expected.startswith(candidate):
                break
            if candidate == expected:
                return True
    return False


def _front_suggests_supplement(normalized_text: str, target_title: str) -> bool:
    title_position = normalized_text.find(target_title) if target_title else -1
    first_text = normalized_text[:min(240, title_position if title_position > 0 else 240)]
    match = _SUPPLEMENT.search(first_text) if title_position > 0 else _SUPPLEMENT.match(first_text)
    return bool(match)


def verify_pdf(
    path: Path, doi: str, title: str = "", *, require_title: bool = False,
    exact_title_fallback: bool = False,
) -> str | None:
    """Return an explanation if the first pages cannot verify the main PDF."""
    if require_title and not any(character.isalnum() for character in title):
        return "Provide a trusted paper title to verify the PDF."

    target_title = _normalize_text(title)
    # A line-end hyphen can be part of a compound word or just PDF word wrapping.
    title_characters = target_title.replace(" ", "")
    exact_title = require_title or exact_title_fallback
    layout_front = ""
    title_matches = False
    try:
        with Path(path).open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                return "The file has no PDF header."
            stream.seek(0)
            reader = PdfReader(stream)
            if not reader.pages:
                return "The PDF has no pages."
            metadata = reader.metadata
            metadata_title = str(metadata.title or "") if metadata else ""
            metadata_doi = str(metadata.get("/DOI") or metadata.get("/doi") or "") if metadata else ""
            leading_pages = [page.extract_text() or "" for page in reader.pages[:2]]
            front_pages = [_BODY_START.split(page, maxsplit=1)[0][:2500] for page in leading_pages]
            if exact_title and title_characters:
                title_matches = _matches_exact_title(front_pages[0], metadata_title, title_characters)
                if not title_matches:
                    # Publisher files can store body text before the title in their draw order.
                    try:
                        layout = reader.pages[0].extract_text(extraction_mode="layout") or ""
                    except (PdfReadError, ValueError, TypeError, KeyError, NotImplementedError):
                        layout = ""
                    header = _BODY_START.split(layout, maxsplit=1)[0][:2500]
                    layout_front = "\n".join(header.splitlines()[:35])
                    title_matches = _matches_exact_title(layout_front, "", title_characters)
    except (OSError, PdfReadError, ValueError, TypeError, KeyError, NotImplementedError):
        return "The PDF could not be opened and read."

    normalized_text = _normalize_text("\n".join(front_pages))
    if (
        _SUPPLEMENT.search(_normalize_text(metadata_title))
        or _front_suggests_supplement(normalized_text, target_title)
        or _front_suggests_supplement(_normalize_text(layout_front), target_title)
    ):
        return "The PDF appears to contain supplementary material."

    if not exact_title:
        title_matches = len(target_title) >= 12 and (
            title_characters == _normalize_text(metadata_title).replace(" ", "")
            or title_characters in normalized_text.replace(" ", "")
        )
    target_doi = _normalize_doi(doi)
    if target_doi:
        explicit_dois = {_normalize_doi(value) for value in _LABELLED_DOI.findall(front_pages[0] + "\n" + layout_front)}
        if metadata_doi:
            explicit_dois.add(_normalize_doi(metadata_doi))

        arxiv_matches = False
        if target_doi.startswith(_ARXIV_PREFIX):
            expected = re.fullmatch(_ARXIV_REFERENCE, target_doi.removeprefix(_ARXIV_PREFIX))
            if expected:
                recorded = _ARXIV_ID.findall(leading_pages[0].casefold())
                for value in explicit_dois:
                    if value.startswith(_ARXIV_PREFIX):
                        reference = re.fullmatch(_ARXIV_REFERENCE, value.removeprefix(_ARXIV_PREFIX))
                        if reference:
                            recorded.append((reference[1], reference[2]))
                if recorded:
                    arxiv_matches = any(
                        value == expected[1] and (not expected[2] or not version or expected[2] == version)
                        for value, version in recorded
                    )
                    if not arxiv_matches:
                        return "The document identifies itself with a different arXiv identifier or version."

        if explicit_dois and target_doi not in explicit_dois and not (
            arxiv_matches
            or not target_doi.startswith(_ARXIV_PREFIX)
            and title_matches and all(value.startswith(_ARXIV_PREFIX) for value in explicit_dois)
        ):
            return "The document identifies itself with a different DOI."

        if not require_title:
            doi_matches = {_normalize_doi(value) for page in front_pages for value in _DOI.findall(page)}
            doi_matches.update(explicit_dois)
            if target_doi in doi_matches or arxiv_matches:
                return None

    if title_matches:
        return None
    if require_title:
        return "The PDF title could not be matched to the trusted paper title."
    return "The PDF could not be matched to the target DOI or title. Review the local file before attaching."
