"""Match a topical OpenAlex author to a Semantic Scholar author by shared DOI records."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Protocol

import requests

from lit.core import s2_client
from lit.watch import _doi


_S2_BATCH = "https://api.semanticscholar.org/graph/v1/paper/batch"
_MAX_PAPERS = 8
_MIN_WORKS = 2
_S2_AUTHOR_ID = re.compile(r"[0-9]+")
_OPENALEX_ID = re.compile(r"(?:https://openalex\.org/)?(A[0-9]+)")
_NAME_WORD = re.compile(r"[^\W\d_]+")
_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}


class IdentitySourceUnavailable(RuntimeError):
    """Semantic Scholar could not return trustworthy batch metadata."""


class PaperSource(Protocol):
    def papers(self, dois: list[str]) -> list[dict | None]: ...


class SemanticScholarIdentitySource:
    """Read the Semantic Scholar bylines associated with exact DOI requests."""

    def __init__(self, headers: Mapping[str, str] | None = None):
        self.headers = dict(headers or {})

    def papers(self, dois: list[str]) -> list[dict | None]:
        if len(dois) > _MAX_PAPERS:
            raise ValueError(f"At most {_MAX_PAPERS} DOI records can be checked for one author.")
        if not dois:
            return []
        try:
            response = s2_client.post(
                _S2_BATCH, headers=self.headers, timeout=(5, 15),
                params={"fields": "paperId,externalIds,authors"},
                json={"ids": [f"DOI:{doi}" for doi in dois]},
            )
            response.raise_for_status()
            records = response.json()
        except requests.RequestException as exc:
            detail = exc.response.status_code if exc.response is not None else type(exc).__name__
            raise IdentitySourceUnavailable(f"Semantic Scholar DOI batch failed ({detail}).") from exc
        except ValueError as exc:
            raise IdentitySourceUnavailable("Semantic Scholar DOI batch was not valid JSON.") from exc
        if not isinstance(records, list) or len(records) != len(dois) or any(
            record is not None and not isinstance(record, dict) for record in records
        ):
            raise IdentitySourceUnavailable("Semantic Scholar DOI batch returned an incomplete response.")
        return records


def _name_words(value: str) -> tuple[str, ...]:
    folded = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(character for character in folded if not unicodedata.combining(character))
    if "," in plain:
        family, given = plain.split(",", maxsplit=1)
        if set(_NAME_WORD.findall(given)) - _SUFFIXES:
            plain = f"{given} {family}"
    words = _NAME_WORD.findall(plain)
    while len(words) > 1 and words[-1] in _SUFFIXES:
        words.pop()
    return tuple(words)


def _compatible_names(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    if not left or not right:
        return False
    if left == right:
        return True
    if len(left) < 2 or len(right) < 2 or left[-1] != right[-1]:
        return False
    if "".join(left[:-1]) == "".join(right[:-1]):
        return True
    return all(
        a == b or (min(len(a), len(b)) == 1 and a[0] == b[0])
        for a, b in zip(left[:-1], right[:-1])
    )


def _field_works(candidate: Mapping) -> dict[str, Mapping]:
    by_doi = {}
    for item in candidate.get("field_papers") or ():
        if isinstance(item, Mapping) and (doi := _doi(item.get("doi"))):
            by_doi.setdefault(doi, item)
            if len(by_doi) == _MAX_PAPERS:
                break
    return by_doi


def _s2_author_id(value: object) -> str:
    return value if isinstance(value, str) and _S2_AUTHOR_ID.fullmatch(value) else ""


def resolve_identity(
    candidate: Mapping, *, followed_ids: Iterable[str] = (), source: PaperSource | None = None,
) -> dict | None:
    """Return one S2 identity only when distinct works support it without ambiguity."""
    label = candidate.get("name")
    identifier = candidate.get("openalex_id") or candidate.get("author_id")
    openalex_match = _OPENALEX_ID.fullmatch(identifier) if isinstance(identifier, str) else None
    if not isinstance(label, str) or not openalex_match:
        return None
    aliases = candidate.get("aliases") or candidate.get("name_aliases") or ()
    if isinstance(aliases, str):
        aliases = (aliases,)
    elif not isinstance(aliases, (list, tuple)):
        aliases = ()
    names = {words for name in (label, *aliases) if isinstance(name, str) and (words := _name_words(name))}
    works = _field_works(candidate)
    if not names or len(works) < _MIN_WORKS:
        return None

    paper_source = source if source is not None else SemanticScholarIdentitySource()
    records = {}
    for record in paper_source.papers(list(works)):
        if not isinstance(record, Mapping) or not isinstance(record.get("externalIds"), Mapping):
            continue
        doi = _doi(record["externalIds"].get("DOI"))
        if doi not in works:
            continue
        if doi in records and records[doi] != record:
            return None
        records[doi] = record

    followed = {_s2_author_id(identifier) for identifier in followed_ids} - {""}
    matches = defaultdict(list)
    cited_paper_ids = set()
    for doi, work in works.items():
        record = records.get(doi)
        if not record:
            continue
        paper_id = record.get("paperId")
        byline = record.get("authors")
        if not isinstance(paper_id, str) or not paper_id.strip() or not isinstance(byline, list):
            continue
        compatible = {}
        coauthors = set()
        for author in byline:
            if not isinstance(author, Mapping):
                continue
            author_id = _s2_author_id(author.get("authorId"))
            name = author.get("name")
            if author_id in followed:
                coauthors.add(author_id)
            if isinstance(name, str):
                name_words = _name_words(name)
                if any(_compatible_names(expected, name_words) for expected in names):
                    compatible[author_id] = name

        if len(compatible) > 1:
            return None
        if not compatible or "" in compatible:
            continue
        author_id, name = next(iter(compatible.items()))
        if paper_id in cited_paper_ids:
            return None
        cited_paper_ids.add(paper_id)
        matches[author_id].append({
            "doi": doi,
            "openalex_work_id": work.get("work_id") or work.get("openalex_work_id") or work.get("id"),
            "openalex_work_url": work.get("url"),
            "semantic_scholar_paper_id": paper_id,
            "matched_name": name,
            "followed_author_ids": sorted(coauthors - {author_id}),
        })

    if len(matches) != 1:
        return None
    author_id, evidence = next(iter(matches.items()))
    if len(evidence) < _MIN_WORKS:
        return None

    coauthored_dois = defaultdict(set)
    for item in evidence:
        for followed_id in item["followed_author_ids"]:
            coauthored_dois[followed_id].add(item["doi"])
    s2_name = max((item["matched_name"] for item in evidence), key=lambda name: (len("".join(_name_words(name))), name))
    return {
        "author_id": author_id, "name": label.strip(), "semantic_scholar_name": s2_name,
        "openalex_author_id": openalex_match[1], "evidence": evidence,
        "followed_author_ids": sorted(coauthored_dois),
        "followed_coauthorship": [
            {"author_id": followed_id, "dois": sorted(dois)} for followed_id, dois in sorted(coauthored_dois.items())
        ],
    }
