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

from lit import inbox, watch
from lit.core import config, s2_client
from lit.core.crossref import fetch_metadata
from lit.research import _markdown


_SOURCE = "Semantic Scholar"
_API = "https://api.semanticscholar.org/graph/v1"
_FIELDS = "paperId,externalIds,title,year,citationCount,authors"
_PAGE_SIZE = 100
_PAGE_LIMIT = 12
_CANDIDATE_LIMIT = 3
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


def _outbox(path: str | Path | None) -> tuple[dict | None, set[str]]:
    with inbox._connect(path) as connection:
        _prepare_state(connection)
        pending = connection.execute("SELECT payload FROM researcher_recommendations WHERE status = 'pending'").fetchone()
        known_ids = {row["author_id"] for row in connection.execute("SELECT author_id FROM researcher_recommendations")}
        return (json.loads(pending["payload"]) if pending else None), known_ids


def _publish(report: dict, path: str | Path | None) -> dict:
    with inbox._connect(path) as connection:
        _prepare_state(connection)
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


def _rank_researchers(
    source: ResearcherSource, followed: dict[str, set[str]], excluded: set[str], first_year: int, last_year: int,
) -> tuple[list[dict], int, list[str]]:
    candidates = {}
    scanned = 0
    warnings = []
    for followed_id, profiles in sorted(followed.items()):
        try:
            papers = [
                paper for paper in source.papers(followed_id)
                if type(paper.get("year")) is int and first_year <= paper["year"] <= last_year
            ]
            for paper in papers:
                if not isinstance(paper.get("authors"), list):
                    raise IncompleteScan(f"Missing coauthorship on paper {_paper_id(paper)}.")
        except (IncompleteScan, SourceUnavailable) as exc:
            names = ", ".join(sorted(profiles))
            warnings.append(f"The scan for {names} (Semantic Scholar {followed_id}) was incomplete. {exc}")
            continue
        scanned += 1
        for paper in papers:
            reference = _paper_reference(paper)
            for coauthor in paper["authors"]:
                if not isinstance(coauthor, dict):
                    continue
                author_id = coauthor.get("authorId")
                name = coauthor.get("name")
                if not isinstance(author_id, str) or not _AUTHOR_ID.fullmatch(author_id) or author_id in excluded:
                    continue
                if not isinstance(name, str) or not name.strip():
                    continue
                candidate = candidates.setdefault(author_id, {"name": name.strip(), "profiles": set(), "papers": {}})
                candidate["profiles"].update(profiles)
                candidate["papers"].setdefault(_paper_key(reference), reference)

    ranked = []
    for author_id, candidate in candidates.items():
        papers = sorted(candidate["papers"].values(), key=lambda paper: (-paper["year"], paper["paper_id"]))
        if len(papers) >= 2:
            ranked.append({
                "author_id": author_id, "name": candidate["name"], "source": _SOURCE,
                "url": f"https://www.semanticscholar.org/author/{author_id}",
                "shared_paper_count": len(papers), "followed_profiles": sorted(candidate["profiles"]),
                "shared_papers": papers,
            })
    ranked.sort(key=lambda author: (
        -len(author["followed_profiles"]), -author["shared_paper_count"],
        -author["shared_papers"][0]["year"], author["author_id"],
    ))
    return ranked, scanned, warnings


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
) -> dict:
    """Reuse an unacknowledged report or produce one from recurring coauthorship."""
    pending, shown = _outbox(path)
    if pending is not None:
        return pending

    last_year = (today or date.today()).year - 1
    first_year = last_year - _YEAR_COUNT + 1
    try:
        followed = _followed_authors(path)
        if not followed:
            return {"status": "no_watches", "reason": "No author watches are configured."}
        if source is None:
            source = SemanticScholarSource()
        ranked, scanned, discovery_warnings = _rank_researchers(source, followed, shown | followed.keys(), first_year, last_year)
    except (IncompleteScan, SourceUnavailable, OSError, ValueError) as exc:
        return {"status": "partial", "reason": str(exc), "source": _SOURCE}
    coverage = {"scanned": scanned, "total": len(followed)}
    if not ranked:
        if discovery_warnings:
            reason = "No recommendation could be established from the completed author scans."
            return {"status": "partial", "reason": reason, "source": _SOURCE,
                    "discovery_coverage": coverage, "coverage_warnings": discovery_warnings}
        return {"status": "no_match", "reason": "No unshown researcher has two indexed shared papers in the period."}

    reasons = discovery_warnings.copy()
    best = None
    checked_authors = 0
    for author in ranked[:_CANDIDATE_LIMIT]:
        try:
            evidence = _evidence(source, author, first_year, last_year)
        except IncompleteScan as exc:
            reasons.append(str(exc))
            continue
        except SourceUnavailable as exc:
            reasons.append(str(exc))
            break
        checked_authors += 1
        if evidence["evidence_status"] == "complete":
            best = author, evidence
            break
        if best is None or evidence["abstract_count"] > best[1]["abstract_count"]:
            best = author, evidence
    if best is not None:
        author, evidence = best
        missing = [paper for year in evidence["years"] for paper in year["papers"] if not paper["abstract"]]
        alternate = source.alternate_abstracts(missing) if missing else {}
        for paper in missing:
            if abstract := alternate.get(paper["paper_id"]):
                paper["abstract"], paper["abstract_source"] = abstract, "Crossref"
        _measure_evidence(evidence)
        if evidence["abstract_count"]:
            return _publish({
                "status": "recommended", "researcher": author, "source": _SOURCE,
                "as_of": inbox._timestamp(), "start_year": first_year, "end_year": last_year,
                "discovery_coverage": coverage,
                "evaluated_researcher_count": checked_authors, "coverage_warnings": reasons, **evidence,
            }, path)
        reasons.append("No abstracts available for the selected ranked papers.")
    return {"status": "partial", "reason": "No researcher had enough verified abstract evidence for a recommendation.",
            "source": _SOURCE, "discovery_coverage": coverage, "coverage_warnings": reasons}


def render_recommendation(report: dict) -> str:
    """Render the exact ranked coverage and clearly label unavailable abstracts."""
    if report["status"] != "recommended":
        return "\n\n".join(_markdown(message) for message in (report["reason"], *report.get("coverage_warnings", []))) + "\n"
    author = report["researcher"]
    lines = [
        f"# {_markdown(author['name'])}", "",
        f"[{_SOURCE} author {author['author_id']}]({author['url']})", "",
        f"{author['shared_paper_count']} shared papers with followed researchers in "
        f"{report['start_year']}–{report['end_year']}.", "",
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
