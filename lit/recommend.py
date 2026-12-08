"""Recommend an unfollowed researcher and preserve the pending evidence report."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from datetime import date
from html import unescape
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import requests

from lit import field_discovery, field_identity, inbox, watch
from lit.core import config, s2_client
from lit.core.crossref import fetch_metadata
from lit.research import _markdown


_SOURCE = "Semantic Scholar"
_API = "https://api.semanticscholar.org/graph/v1"
_FIELDS = "paperId,externalIds,title,year,citationCount,authors"
_PAGE_SIZE = 100
_PAGE_LIMIT = 12
_CANDIDATE_LIMIT = 3
_IDENTITY_LIMIT = 12
_FIELD_YEAR_COUNT = 5
_SEED_PAPERS_PER_PROFILE = 5
_YEAR_COUNT = 10
_PAPERS_PER_YEAR = 5
_CROSSREF_LIMIT = 4
_AUTHOR_ID = re.compile(r"[0-9]+")
_PAPER_ID = re.compile(r"[0-9A-Za-z_-]+")
_ABSTRACT_TAGS = re.compile(r"</?(?:jats:)?(?:abstract|title|p|sec|italic|bold|sup|sub|i|b|em|strong|br)\b[^>]*>", re.I)
_TABLE = """
CREATE TABLE IF NOT EXISTS researcher_recommendations (
    author_id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('pending', 'acknowledged')),
    payload TEXT NOT NULL,
    acknowledged_at TEXT
)
"""
_ONE_PENDING = """
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_researcher_recommendation
ON researcher_recommendations (status) WHERE status = 'pending'
"""


class IncompleteScan(RuntimeError):
    """The bounded scan could not establish a complete author bibliography."""


class SourceUnavailable(RuntimeError):
    """The source could not complete a request during the current run."""


class ResearcherSource(Protocol):
    def papers(self, author_id: str) -> list[dict]: ...

    def abstracts(self, paper_ids: list[str]) -> dict[str, str | None]: ...

    def alternate_abstracts(self, papers: list[dict]) -> dict[str, str]: ...


class SemanticScholarSource:
    """Get compact author bibliographies, then request just the selected abstracts."""

    def __init__(self):
        settings = config.load(optional=True).get("semantic_scholar") or {}
        api_key = os.getenv("SEMANTIC_SCHOLAR_API_KEY") or settings.get("api_key")
        self.headers = {"x-api-key": api_key} if api_key else {}

    def _get_json(self, endpoint: str, *, params: dict, body: dict | None = None):
        try:
            options = {"headers": self.headers, "timeout": (5, 15), "params": params}
            response = s2_client.get(_API + endpoint, **options) if body is None else s2_client.post(
                _API + endpoint, json=body, **options,
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else type(exc).__name__
            if status == 404 and endpoint.startswith("/author/"):
                raise IncompleteScan(f"Semantic Scholar has no bibliography at {endpoint.removeprefix('/author/').removesuffix('/papers')}.") from exc
            raise SourceUnavailable(f"Semantic Scholar request failed ({status}).") from exc
        except ValueError as exc:
            raise SourceUnavailable("Semantic Scholar returned invalid JSON.") from exc

    def papers(self, author_id: str) -> list[dict]:
        papers = []
        offset = 0
        endpoint = f"/author/{quote(author_id, safe='')}/papers"
        for _ in range(_PAGE_LIMIT):
            payload = self._get_json(endpoint, params={"fields": _FIELDS, "limit": _PAGE_SIZE, "offset": offset})
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise IncompleteScan(f"Invalid bibliography response for author {author_id}.")
            if any(not isinstance(paper, dict) or not _paper_id(paper) for paper in payload["data"]):
                raise IncompleteScan(f"Unidentified bibliography record for author {author_id}.")
            papers.extend(payload["data"])
            following = payload.get("next")
            if following is None:
                return papers
            if type(following) is not int or not offset < following <= offset + len(payload["data"]):
                raise IncompleteScan(f"Invalid bibliography pagination for author {author_id}.")
            offset = following
        raise IncompleteScan(f"Bibliography scan reached the page limit for author {author_id}.")

    def abstracts(self, paper_ids: list[str]) -> dict[str, str | None]:
        if not paper_ids:
            return {}
        payload = self._get_json("/paper/batch", params={"fields": "paperId,abstract"}, body={"ids": paper_ids})
        if not isinstance(payload, list) or len(payload) != len(paper_ids):
            raise SourceUnavailable("Semantic Scholar returned an incomplete abstract batch.")
        abstracts = {}
        for identifier, record in zip(paper_ids, payload):
            if record is None:
                continue
            if not isinstance(record, dict) or record.get("paperId") != identifier:
                raise SourceUnavailable("Semantic Scholar returned an unexpected paper in the abstract batch.")
            abstracts[identifier] = record.get("abstract")
        return abstracts

    def alternate_abstracts(self, papers: list[dict]) -> dict[str, str]:
        abstracts = {}
        for paper in [paper for paper in papers if paper["doi"]][:_CROSSREF_LIMIT]:
            metadata = fetch_metadata(paper["doi"]) or {}
            abstract = metadata.get("abstract")
            if watch._doi(metadata.get("doi")) != paper["doi"] or not isinstance(abstract, str):
                continue
            text = " ".join(unescape(_ABSTRACT_TAGS.sub(" ", abstract)).split())
            if text:
                abstracts[paper["paper_id"]] = text
        return abstracts


def _prepare_state(connection) -> None:
    connection.execute(_TABLE)
    connection.execute(_ONE_PENDING)


def _outbox(path: str | Path | None) -> tuple[dict | None, set[str], set[str]]:
    with inbox._connect(path) as connection:
        _prepare_state(connection)
        pending = connection.execute("SELECT payload FROM researcher_recommendations WHERE status = 'pending'").fetchone()
        history = connection.execute(
            "SELECT author_id, json_extract(payload, '$.researcher.openalex_id') AS openalex_id "
            "FROM researcher_recommendations",
        ).fetchall()
        known_ids = {row["author_id"] for row in history}
        openalex_ids = {row["openalex_id"] for row in history if row["openalex_id"]}
        return (json.loads(pending["payload"]) if pending else None), known_ids, openalex_ids


def _publish(report: dict, path: str | Path | None) -> dict:
    with inbox._connect(path) as connection:
        _prepare_state(connection)
        connection.execute("BEGIN IMMEDIATE")
        openalex_id = report["researcher"].get("openalex_id")
        if openalex_id and connection.execute(
            "SELECT 1 FROM researcher_recommendations WHERE status = 'acknowledged' "
            "AND json_extract(payload, '$.researcher.openalex_id') = ?", (openalex_id,),
        ).fetchone():
            return {"status": "no_match", "reason": "The selected researcher was already acknowledged by another run."}
        connection.execute(
            "INSERT INTO researcher_recommendations (author_id, status, payload) VALUES (?, 'pending', ?) "
            "ON CONFLICT DO NOTHING",
            (report["researcher"]["author_id"], json.dumps(report, ensure_ascii=False)),
        )
        row = connection.execute("SELECT payload FROM researcher_recommendations WHERE status = 'pending'").fetchone()
        if row is not None:
            return json.loads(row["payload"])
    return {"status": "no_match", "reason": "The selected researcher was already acknowledged by another run."}


def acknowledge_recommendation(author_id: str, *, path: str | Path | None = None) -> bool:
    """Acknowledge an author in the outbox, idempotently, after delivery is prepared."""
    author_id = author_id.strip().removeprefix("s2:")
    if not _AUTHOR_ID.fullmatch(author_id):
        return False
    with inbox._connect(path) as connection:
        _prepare_state(connection)
        row = connection.execute(
            "UPDATE researcher_recommendations SET status = 'acknowledged', "
            "acknowledged_at = COALESCE(acknowledged_at, ?) WHERE author_id = ? RETURNING author_id",
            (inbox._timestamp(), author_id),
        ).fetchone()
        return row is not None


def _paper_id(paper: dict) -> str:
    identifier = paper.get("paperId")
    return identifier if isinstance(identifier, str) and _PAPER_ID.fullmatch(identifier) else ""


def _paper_reference(paper: dict) -> dict:
    identifier = _paper_id(paper)
    external_ids = paper.get("externalIds")
    doi = watch._doi(external_ids.get("DOI")) if isinstance(external_ids, dict) else ""
    title = paper.get("title")
    return {
        "paper_id": identifier, "doi": doi or None,
        "title": title.strip() if isinstance(title, str) else "", "year": paper.get("year"),
        "url": f"https://www.semanticscholar.org/paper/{quote(identifier, safe='')}",
        "source": _SOURCE,
    }


def _paper_key(reference: dict) -> str:
    return f"doi:{reference['doi']}" if reference["doi"] else f"s2:{reference['paper_id']}"


def _followed_authors(path: str | Path | None) -> dict[str, set[str]]:
    followed = defaultdict(set)
    for entry in watch.list_watches(path=path):
        if entry["kind"] != "author":
            continue
        profile_name = entry["profile_name"]
        profile = watch._load_profile(profile_name)
        identifiers = watch._author_ids(profile)
        if primary := profile.get("s2_author_id"):
            identifiers.append(str(primary).strip())
        for identifier in identifiers:
            if not _AUTHOR_ID.fullmatch(identifier):
                raise ValueError(f"Invalid Semantic Scholar author ID in profile {profile_name}.")
            followed[identifier].add(profile_name)
    return dict(followed)


def _seed_profiles(
    source: ResearcherSource, followed: dict[str, set[str]], first_year: int, last_year: int,
) -> tuple[dict[str, list[str]], int, list[str]]:
    samples = defaultdict(dict)
    scanned = 0
    warnings = []
    for followed_id, profiles in sorted(followed.items()):
        try:
            papers = source.papers(followed_id)
        except (IncompleteScan, SourceUnavailable) as exc:
            names = ", ".join(sorted(profiles))
            warnings.append(f"The scan for {names} (Semantic Scholar {followed_id}) was incomplete. {exc}")
            continue
        scanned += 1
        for paper in papers:
            reference = _paper_reference(paper)
            doi, year = reference["doi"], reference["year"]
            if not doi or type(year) is not int or not first_year <= year <= last_year:
                continue
            authors = paper.get("authors")
            if not isinstance(authors, list) or not any(
                isinstance(author, dict) and author.get("authorId") == followed_id for author in authors
            ):
                continue
            citations = paper.get("citationCount")
            strength = (year, citations if type(citations) is int else 0)
            for profile in profiles:
                samples[profile][doi] = max(strength, samples[profile].get(doi, strength))
    profile_dois = {
        profile: sorted(works, key=lambda doi: (-works[doi][0], -works[doi][1], doi))[:_SEED_PAPERS_PER_PROFILE]
        for profile, works in sorted(samples.items())
    }
    return profile_dois, scanned, warnings


def _evidence(source: ResearcherSource, author: dict, first_year: int, last_year: int) -> dict:
    indexed = {}
    undated = set()
    for paper in source.papers(author["author_id"]):
        reference = _paper_reference(paper)
        identity = _paper_key(reference)
        year = reference["year"]
        if type(year) is not int:
            undated.add(identity)
            continue
        if not first_year <= year <= last_year:
            continue
        citations = paper.get("citationCount")
        if type(citations) is not int or citations < 0:
            raise IncompleteScan(f"Missing citation count for paper {reference['paper_id']}.")
        reference["citation_count"] = citations
        current = indexed.get(identity)
        if current is None or (-citations, reference["paper_id"]) < (-current["citation_count"], current["paper_id"]):
            indexed[identity] = reference

    by_year = defaultdict(list)
    for reference in indexed.values():
        by_year[reference["year"]].append(reference)
    years = []
    for year in range(last_year, first_year - 1, -1):
        ordered = sorted(by_year[year], key=lambda paper: (
            -paper["citation_count"], paper["title"].casefold(), paper["paper_id"],
        ))
        years.append({"year": year, "indexed_paper_count": len(ordered), "papers": ordered[:_PAPERS_PER_YEAR]})

    selected = [paper for year in years for paper in year["papers"]]
    abstracts = source.abstracts([paper["paper_id"] for paper in selected])
    for paper in selected:
        abstract = abstracts.get(paper["paper_id"])
        paper["abstract"] = abstract.strip() if isinstance(abstract, str) and abstract.strip() else None
        paper["abstract_source"] = _SOURCE if paper["abstract"] else None
    evidence = {
        "years": years, "selected_paper_count": len(selected),
        "target_paper_count": _YEAR_COUNT * _PAPERS_PER_YEAR, "undated_paper_count": len(undated - indexed.keys()),
    }
    _measure_evidence(evidence)
    return evidence


def _measure_evidence(evidence: dict) -> None:
    abstract_count = 0
    for year in evidence["years"]:
        papers = year["papers"]
        for paper in papers:
            paper["abstract_status"] = "available" if paper["abstract"] else "missing"
            abstract_count += bool(paper["abstract"])
        year["status"] = (
            "no_indexed_papers" if not papers else
            "complete" if len(papers) == _PAPERS_PER_YEAR and all(paper["abstract"] for paper in papers) else "partial"
        )
    evidence["abstract_count"] = abstract_count
    evidence["evidence_status"] = (
        "complete" if abstract_count == evidence["target_paper_count"] and not evidence["undated_paper_count"] else "partial"
    )


def build_recommendation(
    *, path: str | Path | None = None, today: date | None = None, source: ResearcherSource | None = None,
    topics: list[str] | None = None, field_source: field_discovery.FieldSource | None = None,
    identity_source: field_identity.PaperSource | None = None,
) -> dict:
    """Recommend a researcher from recent high-citation work in the selected fields."""
    requested = topics
    if requested is None:
        settings = config.load(optional=True).get("recommendation") or {}
        requested = settings.get("topics", [])
    if not isinstance(requested, list) or any(not isinstance(topic, str) or not topic.strip() for topic in requested):
        raise ValueError("Provide nonempty recommendation topics as a list of strings.")
    requested = list(dict.fromkeys(topic.strip() for topic in requested))

    pending, shown, shown_openalex = _outbox(path)
    if pending is not None:
        if topics and requested != pending.get("requested_topics", []):
            return {
                "status": "pending",
                "reason": "A recommendation is awaiting acknowledgment. Read it without --topic.",
                "author_id": pending["researcher"]["author_id"],
            }
        return pending

    last_year = (today or date.today()).year - 1
    first_year = last_year - _YEAR_COUNT + 1
    field_start = last_year - _FIELD_YEAR_COUNT + 1
    try:
        followed = _followed_authors(path)
        if not followed and not requested:
            return {"status": "no_watches", "reason": "No author watches are configured."}
        if source is None:
            source = SemanticScholarSource()
        profile_dois, scanned, reasons = _seed_profiles(source, followed, field_start, last_year) if not requested else ({}, 0, [])
        coverage = {"scanned": scanned, "total": len(followed) if not requested else 0}
        if not profile_dois and not requested:
            status = "partial" if reasons else "no_match"
            return {
                "status": status, "reason": "No recent, verified DOI seed papers were available to infer topics.",
                "source": _SOURCE, "discovery_coverage": coverage, "coverage_warnings": reasons,
            }
        discovery = field_discovery.rank_candidates(
            profile_dois=profile_dois, topics=requested, first_year=field_start, last_year=last_year, source=field_source,
        )
    except (IncompleteScan, SourceUnavailable, OSError, ValueError) as exc:
        return {"status": "partial", "reason": str(exc), "source": _SOURCE}

    reasons.extend(discovery.get("coverage_warnings", []))
    context = {
        "source": _SOURCE, "discovery_source": "OpenAlex", "discovery_strategy": "field",
        "requested_topics": requested, "topics": discovery.get("topics", []),
        "field_start_year": field_start, "field_end_year": last_year,
        "discovery_coverage": coverage, "field_coverage": discovery.get("coverage", {}),
        "coverage_warnings": reasons,
    }
    ranked = [candidate for candidate in discovery.get("candidates", []) if candidate["author_id"] not in shown_openalex]
    if not ranked:
        status = "partial" if discovery["status"] == "partial" or reasons else "no_match"
        return {"status": status, "reason": "No unshown researcher was found in the sampled field records.", **context}

    if identity_source is None:
        identity_source = field_identity.SemanticScholarIdentitySource(headers=getattr(source, "headers", None))
    checked_authors = 0
    unverified = 0
    excluded = set(followed) | shown
    for candidate in ranked[:_IDENTITY_LIMIT]:
        if checked_authors == _CANDIDATE_LIMIT:
            break
        try:
            identity = field_identity.resolve_identity(candidate, followed_ids=followed, source=identity_source)
        except field_identity.IdentitySourceUnavailable as exc:
            reasons.append(str(exc))
            break
        if identity is None:
            unverified += 1
            continue
        author_id = identity["author_id"]
        if author_id in excluded:
            continue
        excluded.add(author_id)
        checked_authors += 1
        author = {
            **candidate, "author_id": author_id, "openalex_id": candidate["author_id"],
            "semantic_scholar_url": f"https://www.semanticscholar.org/author/{author_id}",
            "identity_evidence": identity["evidence"], "coauthorship": [
                {**match, "followed_profiles": sorted(followed[match["author_id"]])}
                for match in identity["followed_coauthorship"]
            ],
        }
        try:
            evidence = _evidence(source, author, first_year, last_year)
            missing = [paper for year in evidence["years"] for paper in year["papers"] if not paper["abstract"]]
            alternate = source.alternate_abstracts(missing) if missing else {}
            for paper in missing:
                if abstract := alternate.get(paper["paper_id"]):
                    paper["abstract"], paper["abstract_source"] = abstract, "Crossref"
            _measure_evidence(evidence)
        except IncompleteScan as exc:
            reasons.append(str(exc))
            continue
        except SourceUnavailable as exc:
            reasons.append(str(exc))
            break
        if evidence["abstract_count"]:
            if unverified:
                reasons.append(f"Higher-ranked candidates skipped after inconclusive cross-index identity checks: {unverified}.")
            return _publish({
                "status": "recommended", "researcher": author, **context,
                "as_of": inbox._timestamp(), "start_year": first_year, "end_year": last_year,
                "evaluated_researcher_count": checked_authors, **evidence,
            }, path)
        reasons.append(f"No abstracts available for the ranked papers of Semantic Scholar author {author_id}.")
    if unverified:
        reasons.append(f"Cross-index identity could not be verified for {unverified} researchers.")
    return {
        "status": "partial" if reasons or checked_authors else "no_match",
        "reason": "No new researcher could be verified with ranked abstract evidence.", **context,
    }


def render_recommendation(report: dict) -> str:
    """Render the exact ranked coverage and clearly label unavailable abstracts."""
    if report["status"] != "recommended":
        return "\n\n".join(_markdown(message) for message in (report["reason"], *report.get("coverage_warnings", []))) + "\n"
    author = report["researcher"]
    lines = [
        f"# {_markdown(author['name'])}", "",
        f"[{_SOURCE} author {author['author_id']}]({author.get('semantic_scholar_url', author['url'])})", "",
        f"{report['abstract_count']} abstracts for {report['selected_paper_count']} ranked papers "
        f"out of a target of {report['target_paper_count']}. "
        f"{_SOURCE} citation counts were retrieved on {report['as_of']}.", "",
    ]
    if report["undated_paper_count"]:
        lines.extend([f"{report['undated_paper_count']} indexed papers had no publication year.", ""])
    coverage = report.get("discovery_coverage")
    if coverage and coverage["scanned"] < coverage["total"]:
        lines.extend([f"Completed {coverage['scanned']} of {coverage['total']} followed author scans.", ""])
    for reason in report["coverage_warnings"]:
        lines.extend([_markdown(reason), ""])
    if report.get("discovery_strategy") == "field":
        topics = ", ".join(_markdown(topic["label"]) for topic in report["topics"])
        lines.extend([
            "## Field evidence", "",
            f"[OpenAlex author {author['openalex_id']}]({author['url']})",
            f"Topics in {report['field_start_year']}–{report['field_end_year']}: {topics}.", "",
        ])
        for paper in author["field_papers"][:5]:
            lines.append(
                f"- [{_markdown(paper['title'] or 'Untitled indexed paper')}]({paper['url']}) "
                f"({paper['year']}, {paper['citation_count']} OpenAlex citations)"
            )
        lines.append("")
        if author["coauthorship"]:
            lines.extend(["## Coauthorship on sampled papers", ""])
            for match in author["coauthorship"]:
                profiles = ", ".join(_markdown(profile) for profile in match["followed_profiles"])
                lines.append(f"- {profiles} · {len(match['dois'])} shared papers")
            lines.append("")
    elif author.get("shared_papers"):
        # An earlier recommendation may still be pending in the outbox.
        lines.extend(["## Coauthorship evidence", ""])
        for paper in author["shared_papers"]:
            lines.append(f"- [{_markdown(paper['title'] or 'Untitled indexed paper')}]({paper['url']}) ({paper['year']})")
        lines.append("")
    for year in report["years"]:
        lines.extend([f"## {year['year']}", ""])
        if not year["papers"]:
            lines.extend(["No indexed papers for this year.", ""])
            continue
        for rank, paper in enumerate(year["papers"], start=1):
            title = _markdown(paper["title"] or "Untitled indexed paper")
            doi = ""
            if paper["doi"]:
                doi_url = f"https://doi.org/{quote(paper['doi'], safe='/')}"
                doi = f" · [DOI {_markdown(paper['doi'])}]({doi_url})"
            lines.extend([
                f"{rank}. [{title}]({paper['url']}) · {paper['citation_count']} citations{doi}", "",
                f"   > {_markdown(paper['abstract'])} ({paper['abstract_source']})" if paper["abstract"]
                else "   Abstract unavailable from the sources checked.", "",
            ])
    return "\n".join(lines)
