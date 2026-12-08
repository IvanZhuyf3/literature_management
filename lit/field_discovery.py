"""Discover researchers from highly cited papers within fields and publication years."""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Iterable
from itertools import zip_longest
from typing import Protocol
from urllib.parse import quote

import requests

from lit import watch
from lit.core import config


_API = "https://api.openalex.org"
_SOURCE = "OpenAlex"
_SEEDS_PER_PROFILE = 8
_SEED_BATCH = 10
_MIN_TOPIC_SCORE = 0.5
_TOPIC_LIMIT = 3
_MAX_EXPLICIT_TOPICS = 4
_BUCKET_SIZE = 20
_CANDIDATE_LIMIT = 20
_PAPER_EVIDENCE_LIMIT = 12
_AUTHOR_ID = re.compile(r"(?:https?://openalex\.org/)?(A[1-9]\d*)", re.I)
_TOPIC_ID = re.compile(r"(?:https?://openalex\.org/)?(T[1-9]\d*)", re.I)
_WORK_ID = re.compile(r"(?:https?://openalex\.org/)?(W[1-9]\d*)", re.I)
_ORCID = re.compile(r"(?:https?://orcid\.org/)?(\d{4}-\d{4}-\d{4}-\d{3}[\dX])", re.I)
_FIELDS = "id,doi,display_name,type,is_retracted,publication_year,cited_by_count,primary_topic,authorships," \
    "citation_normalized_percentile,is_authors_truncated"


class SourceUnavailable(RuntimeError):
    """An OpenAlex source request failed without exposing authentication details."""

    def __init__(self, message: str, *, stop: bool = False):
        super().__init__(message)
        self.stop = stop


class FieldSource(Protocol):
    def seed_works(self, dois: list[str]) -> list[dict]: ...

    def topic(self, topic_id: str) -> dict: ...

    def top_works(self, topic: dict, year: int, limit: int) -> list[dict]: ...


class OpenAlexSource:
    """Fetch first pages only, with separately scoped metadata and work queries."""

    def __init__(self):
        settings = config.load(optional=True).get("openalex") or {}
        key = (os.getenv("OPENALEX_API_KEY") or str(settings.get("api_key") or "")).strip()
        self.headers = {"Authorization": f"Bearer {key}"} if key else {}

    def _get(self, route: str, params: dict):
        try:
            response = requests.get(
                _API + route, headers=self.headers, params=params, timeout=(5, 15), allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise SourceUnavailable(f"OpenAlex request failed ({type(exc).__name__}).") from None
        status = response.status_code
        if status != 200:
            error = f"OpenAlex returned HTTP {status}."
            if status in {401, 403, 429}:
                error += " Check the configured OpenAlex API key and request budget."
            raise SourceUnavailable(error, stop=status in {401, 403, 429})
        try:
            payload = response.json()
        except ValueError:
            raise SourceUnavailable("OpenAlex returned invalid JSON.") from None
        if not isinstance(payload, dict):
            raise SourceUnavailable("OpenAlex returned an invalid response.")
        meta = payload.get("meta")
        if isinstance(meta, dict) and meta.get("timed_out") is True:
            raise SourceUnavailable("OpenAlex returned incomplete results after its search timed out.")
        return payload

    def _works(self, params: dict) -> list[dict]:
        results = self._get("/works", params).get("results")
        if not isinstance(results, list) or any(not isinstance(record, dict) for record in results):
            raise SourceUnavailable("OpenAlex returned an invalid works response.")
        return results

    def seed_works(self, dois: list[str]) -> list[dict]:
        return self._works({
            "filter": "doi:" + "|".join(f"https://doi.org/{quote(doi, safe='/')}" for doi in dois),
            "select": "doi,primary_topic", "per_page": len(dois),
        })

    def topic(self, topic_id: str) -> dict:
        return self._get(f"/topics/{topic_id}", {"select": "id,display_name"})

    def top_works(self, topic: dict, year: int, limit: int) -> list[dict]:
        params = {
            "filter": f"publication_year:{year},type:article|review,is_retracted:false",
            "sort": "cited_by_count:desc", "per_page": limit, "select": _FIELDS,
        }
        if topic["id"]:
            params["filter"] += f",primary_topic.id:{topic['id']}"
        else:
            params["search.title_and_abstract"] = topic["label"]
        return self._works(params)


def _identifier(value: object, pattern: re.Pattern) -> str:
    match = pattern.fullmatch(value.strip()) if isinstance(value, str) else None
    return match[1].upper() if match else ""


def _text(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _topic(id_: str | None, label: str, kind: str) -> dict:
    return {"id": id_, "label": label, "kind": kind, "followed_profiles": [], "seed_dois": []}


def _manual_topics(values: list[str], source: FieldSource, warnings: list[str]) -> list[dict]:
    if len(values) > _MAX_EXPLICIT_TOPICS:
        raise ValueError(f"Specify at most {_MAX_EXPLICIT_TOPICS} field topics.")
    found = {}
    for value in values:
        label = _text(value)
        if not label or len(label) > 200:
            raise ValueError("Specify a short field search or an OpenAlex topic ID.")
        identifier = _identifier(label, _TOPIC_ID)
        key = identifier or label.casefold()
        if key in found:
            continue
        if identifier:
            try:
                record = source.topic(identifier)
                name = _text(record.get("display_name"))
                if _identifier(record.get("id"), _TOPIC_ID) != identifier or not name:
                    raise SourceUnavailable("OpenAlex did not confirm the requested topic.")
            except SourceUnavailable as exc:
                warnings.append(f"{identifier}: {exc}")
                if exc.stop:
                    raise
                continue
            found[key] = _topic(identifier, name, "manual_topic")
        else:
            found[key] = _topic(None, label, "manual_text")
    return list(found.values())


def _infer_topics(profile_dois: dict[str, list[str]], source: FieldSource, warnings: list[str], coverage: dict) -> list[dict]:
    sample = {
        name: list(dict.fromkeys(filter(None, (watch._doi(doi) for doi in dois))))[:_SEEDS_PER_PROFILE]
        for name, dois in sorted(profile_dois.items())
    }
    requested = list(dict.fromkeys(doi for batch in zip_longest(*sample.values()) for doi in batch if doi))
    coverage["seed_dois_requested"] = len(requested)
    classified = {}
    for start in range(0, len(requested), _SEED_BATCH):
        batch = requested[start:start + _SEED_BATCH]
        try:
            records = source.seed_works(batch)
        except SourceUnavailable as exc:
            warnings.append(f"Followed-paper topic lookup: {exc}")
            if exc.stop:
                raise
            continue
        for work in records:
            doi = watch._doi(work.get("doi"))
            primary = work.get("primary_topic")
            if doi not in batch or not isinstance(primary, dict):
                continue
            identifier = _identifier(primary.get("id"), _TOPIC_ID)
            label = _text(primary.get("display_name"))
            score = primary.get("score")
            if identifier and label and type(score) in {int, float} and _MIN_TOPIC_SCORE <= score <= 1:
                previous = classified.get(doi)
                if previous is None or (-score, identifier, label) < (-previous[2], previous[0], previous[1]):
                    classified[doi] = (identifier, label, score)
    coverage["seed_dois_classified"] = len(classified)
    coverage["seed_profiles_classified"] = sum(any(doi in classified for doi in dois) for dois in sample.values())
    if not classified:
        return []

    support = {}
    weights = defaultdict(float)
    for name, dois in sample.items():
        usable = [doi for doi in dois if doi in classified]
        per_topic = defaultdict(list)
        for doi in usable:
            identifier, label, _ = classified[doi]
            details = support.setdefault(identifier, _topic(identifier, label, "followed_primary_topic"))
            if doi not in details["seed_dois"]:
                details["seed_dois"].append(doi)
            per_topic[identifier].append(doi)
        for identifier, related in per_topic.items():
            support[identifier]["followed_profiles"].append(name)
            weights[identifier] += len(related) / len(usable)
    ranked = sorted(
        (topic for topic in support.values() if len(topic["seed_dois"]) >= 2),
        key=lambda topic: (-len(topic["followed_profiles"]), -weights[topic["id"]], topic["id"]),
    )
    return ranked[:_TOPIC_LIMIT]


def _percentile(record: dict) -> float | None:
    percentile = record.get("citation_normalized_percentile")
    value = percentile.get("value") if isinstance(percentile, dict) else None
    return value if type(value) in {float, int} and 0 <= value <= 1 else None


def _ranked_works(records: list[dict], topic: dict, year: int, coverage: dict) -> list[dict]:
    selected = {}
    for work in records:
        primary = work.get("primary_topic")
        primary_id = _identifier(primary.get("id"), _TOPIC_ID) if isinstance(primary, dict) else ""
        citations = work.get("cited_by_count")
        if (work.get("publication_year") != year or work.get("is_retracted") is True
                or work.get("type") not in (None, "article", "review")
                or topic["id"] and primary_id != topic["id"]
                or type(citations) is not int or citations < 1):
            continue
        doi = watch._doi(work.get("doi"))
        work_id = _identifier(work.get("id"), _WORK_ID)
        identity = doi or work_id
        if not identity:
            continue
        current = selected.get(identity)
        if current is None or (-citations, work_id) < (-current["cited_by_count"], _identifier(current.get("id"), _WORK_ID)):
            selected[identity] = work
    ordered = sorted(selected.items(), key=lambda entry: (-entry[1]["cited_by_count"], entry[0]))[:_BUCKET_SIZE]
    evidence = []
    for rank, (_, work) in enumerate(ordered, 1):
        doi = watch._doi(work.get("doi"))
        if not doi:
            coverage["work_results_missing_doi"] += 1
            continue
        title = _text(work.get("display_name"))
        authorships = work.get("authorships")
        if not title or not isinstance(authorships, list) or not authorships:
            coverage["work_results_missing_title_or_authors"] += 1
            continue
        coverage["work_results_truncated_authors"] += work.get("is_authors_truncated") is True
        evidence.append({
            "doi": doi, "work_id": _identifier(work.get("id"), _WORK_ID) or None,
            "title": title, "year": year, "citation_count": work["cited_by_count"],
            "citation_percentile": _percentile(work), "citation_rank": rank,
            "topic_id": topic["id"], "topic_label": topic["label"],
            "url": f"https://doi.org/{quote(doi, safe='/')}", "authorships": authorships,
        })
    return evidence


def _paper_order(paper: dict) -> tuple:
    percentile = paper["citation_percentile"]
    return (paper["citation_rank"], -(percentile if percentile is not None else -1), -paper["year"], paper["doi"])


def _authors(works: Iterable[dict]) -> list[dict]:
    candidates = {}
    for work in works:
        for authorship in work["authorships"]:
            author = authorship.get("author") if isinstance(authorship, dict) else None
            if not isinstance(author, dict) or author.get("type") in ("organization", "software-agent"):
                continue
            identifier = _identifier(author.get("id"), _AUTHOR_ID)
            name = _text(author.get("display_name"))
            if not identifier or not name:
                continue
            position = authorship.get("author_position")
            roles = [position] if position in ("first", "middle", "last") else []
            if authorship.get("is_corresponding") is True:
                roles.append("corresponding")
            candidate = candidates.setdefault(identifier, {"names": defaultdict(int), "aliases": set(), "orcids": set(), "papers": {}})
            candidate["names"][name] += 1
            if raw_name := _text(authorship.get("raw_author_name")):
                candidate["aliases"].add(raw_name)
            if orcid := _identifier(author.get("orcid"), _ORCID):
                candidate["orcids"].add(orcid)
            candidate["papers"].setdefault(work["doi"], {
                **{key: value for key, value in work.items() if key != "authorships"},
                "role": " and ".join(roles) or "unreported",
            })

    ranked = []
    for identifier, candidate in candidates.items():
        papers = sorted(candidate["papers"].values(), key=_paper_order)
        if len(papers) < 2:
            continue
        topics = len({paper["topic_id"] or paper["topic_label"].casefold() for paper in papers})
        years = len({paper["year"] for paper in papers})
        names = sorted(candidate["names"], key=lambda name: (-candidate["names"][name], name.casefold(), name))
        # Each work earns points from its own topic-year citation rank. Cap the
        # contribution at four distinct works so volume does not dominate.
        score = sum(_BUCKET_SIZE + 1 - paper["citation_rank"] for paper in papers[:4])
        orcids = sorted(candidate["orcids"])
        ranked.append({
            "author_id": identifier, "name": names[0], "aliases": sorted(set(names[1:]) | (candidate["aliases"] - {names[0]})),
            "orcid": f"https://orcid.org/{orcids[0]}" if len(orcids) == 1 else None,
            "url": f"https://openalex.org/{identifier}", "source": _SOURCE,
            "field_papers": papers[:_PAPER_EVIDENCE_LIMIT],
            "field_paper_count": len(papers), "field_topic_count": topics, "field_year_count": years,
            "field_score": score,
            "selection_reason": "Repeated authorship on highly cited papers, ranked within each field and publication year.",
        })
    ranked.sort(key=lambda entry: (
        -entry["field_score"], -entry["field_year_count"], -entry["field_topic_count"],
        -entry["field_paper_count"], entry["author_id"],
    ))
    return ranked[:_CANDIDATE_LIMIT]


def rank_candidates(
    *, profile_dois: dict[str, list[str]], topics: list[str], first_year: int, last_year: int,
    source: FieldSource | None = None,
) -> dict:
    """Rank researchers on two or more DOI-identified papers from bounded field samples."""
    if not 1 <= last_year - first_year + 1 <= 10:
        raise ValueError("Provide between one and ten publication years for field discovery.")
    source = source if source is not None else OpenAlexSource()
    warnings = []
    coverage = {
        "seed_profiles": len(profile_dois), "seed_profiles_classified": 0,
        "seed_dois_requested": 0, "seed_dois_classified": 0,
        "topic_years_requested": 0, "topic_years_completed": 0, "works_per_topic_year_limit": _BUCKET_SIZE,
        "work_results_missing_doi": 0, "work_results_missing_title_or_authors": 0,
        "work_results_truncated_authors": 0, "unique_doi_works": 0,
    }
    try:
        resolved = (_manual_topics(topics, source, warnings) if topics else
                    _infer_topics(profile_dois, source, warnings, coverage))
    except SourceUnavailable:
        resolved = []
    if not resolved and not topics and not warnings:
        warnings.append("No repeated, high-confidence OpenAlex topic was found in the followed-paper sample.")

    coverage["topic_years_requested"] = len(resolved) * (last_year - first_year + 1)
    works = {}
    for topic in resolved:
        for year in range(last_year, first_year - 1, -1):
            try:
                records = source.top_works(topic, year, _BUCKET_SIZE)
            except SourceUnavailable as exc:
                warnings.append(f"{topic['label']} ({year}): {exc}")
                if exc.stop:
                    break
                continue
            coverage["topic_years_completed"] += 1
            for work in _ranked_works(records, topic, year, coverage):
                stored = works.get(work["doi"])
                if stored is None or _paper_order(work) < _paper_order(stored):
                    works[work["doi"]] = work
        else:
            continue
        break
    coverage["unique_doi_works"] = len(works)
    if coverage["work_results_truncated_authors"]:
        warnings.append("OpenAlex truncated the author list of some sampled works.")
    candidates = _authors(works.values())
    status = "partial" if warnings else "ok" if candidates else "no_match"
    return {
        "status": status, "topics": resolved, "candidates": candidates,
        "coverage": coverage, "coverage_warnings": warnings,
    }
