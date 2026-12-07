"""Discover candidates for author watches without changing Zotero or profiles."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, unquote

import requests

from lit import inbox
from lit.core import config, s2_client
from lit.core.crossref import _strip_doi_prefix


_DOI = re.compile(r"10\.[0-9]{4,9}/\S+", re.IGNORECASE)
_S2_PAGE_SIZE = 100
_S2_MAX_PAGES = 5


def _load_profile(profile_name: str) -> dict:
    if not profile_name or profile_name in {".", ".."} or any(c in profile_name for c in "/\\:"):
        raise ValueError("Provide a profile directory name from people/.")
    path = config.skill_base() / "people" / profile_name / "profile.json"
    with path.open(encoding="utf-8") as source:
        profile = json.load(source)
    if not isinstance(profile, dict):
        raise ValueError(f"Invalid author profile: {profile_name}")
    return profile


def add_author(profile_name: str, *, path: str | Path | None = None) -> dict:
    profile = _load_profile(profile_name)
    _author_ids(profile)
    watch_id = f"author:{profile_name}"
    with inbox._connect(path) as connection:
        connection.execute(
            "INSERT INTO watches (id, kind, profile_name, name) VALUES (?, 'author', ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name",
            (watch_id, profile_name, profile.get("name") or profile_name),
        )
        row = connection.execute("SELECT * FROM watches WHERE id = ?", (watch_id,)).fetchone()
        return dict(row)


def list_watches(*, path: str | Path | None = None) -> list[dict]:
    with inbox._connect(path) as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM watches ORDER BY name, id")]


def _author_ids(profile: dict) -> list[str]:
    author_ids = profile.get("s2_ids") or [profile.get("s2_author_id")]
    if not isinstance(author_ids, list):
        raise ValueError("Semantic Scholar author IDs must be a list.")
    author_ids = list(dict.fromkeys(str(identifier).strip() for identifier in author_ids if identifier))
    author_ids = [identifier for identifier in author_ids if identifier]
    if not author_ids:
        raise ValueError("No Semantic Scholar author ID is configured for this profile.")
    return author_ids


def _author_papers(author_id: str, headers: dict, papers: list[dict]) -> str | None:
    url = f"https://api.semanticscholar.org/graph/v1/author/{quote(author_id, safe='')}/papers"
    offset = 0
    for _ in range(_S2_MAX_PAGES):
        try:
            response = s2_client.get(url, headers=headers, timeout=(5, 15), params={
                "fields": "externalIds,title,abstract,year,publicationDate,url",
                "limit": _S2_PAGE_SIZE,
                "offset": offset,
            })
            response.raise_for_status()
            data = response.json()
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else type(exc).__name__
            raise RuntimeError(f"Semantic Scholar author {author_id} request failed ({status}).") from exc
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise RuntimeError(f"Semantic Scholar author {author_id} returned an invalid result.")
        for paper in data["data"]:
            if not isinstance(paper, dict):
                continue
            external_ids = paper.get("externalIds")
            papers.append({
                "doi": external_ids.get("DOI") if isinstance(external_ids, dict) else None,
                "title": paper.get("title"),
                "abstract": paper.get("abstract"),
                "year": paper.get("year"),
                "url": paper.get("url"),
                "publication_date": paper.get("publicationDate"),
                "source": "Semantic Scholar",
                "reason": f"Listed on Semantic Scholar author profile {author_id}.",
            })

        next_offset = data.get("next")
        if next_offset is None:
            return None
        if not isinstance(next_offset, int) or next_offset <= offset:
            raise RuntimeError(f"Semantic Scholar author {author_id} returned invalid pagination.")
        offset = next_offset
    return f"Semantic Scholar author {author_id} reached the per-profile page limit."


def _fetch_author_papers(profile: dict) -> tuple[list[dict], str | None]:
    author_ids = _author_ids(profile)
    settings = config.load(optional=True).get("semantic_scholar") or {}
    api_key = os.getenv("SEMANTIC_SCHOLAR_API_KEY") or settings.get("api_key", "")
    headers = {"x-api-key": api_key} if api_key else {}
    papers = []
    warnings = []
    finished = 0
    for author_id in author_ids:
        try:
            if warning := _author_papers(author_id, headers, papers):
                warnings.append(warning)
            finished += 1
        except RuntimeError as exc:
            warnings.append(str(exc))

    coverage_error = " ".join(warnings) or None
    if not finished and not papers:
        raise RuntimeError(coverage_error or "Semantic Scholar was unavailable.")

    return papers, coverage_error


def _fetch_author(profile: dict, limit: int) -> tuple[list[dict], str | None]:
    papers, coverage_error = _fetch_author_papers(profile)
    papers.sort(key=lambda p: (str(p.get("year") or ""), str(p.get("publication_date") or "")), reverse=True)
    # The limit counts papers, so overlap across author profiles does not consume it.
    selected_dois = set()
    selected_papers = []
    for paper in papers:
        doi = _doi(paper.get("doi"))
        if doi and (doi in selected_dois or len(selected_dois) < limit):
            selected_dois.add(doi)
            selected_papers.append(paper)
    return selected_papers, coverage_error


def _doi(value: object) -> str:
    if not isinstance(value, str):
        return ""
    doi = _strip_doi_prefix(unquote(value).lower()).strip()
    return doi if _DOI.fullmatch(doi) else ""


def _record_candidates(connection, watch_id: str, papers: list[dict], now: str) -> list[str]:
    found_ids = []
    for paper in papers:
        doi = _doi(paper.get("doi"))
        if not doi:
            continue
        candidate_id = f"doi:{doi}"
        source = paper.get("source") or "Author watch"
        title = paper.get("title") or ""
        year = paper.get("year")
        url = paper.get("url")
        created = connection.execute(
            "INSERT INTO candidates (id, doi, title, year, url, source, first_seen) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
            (candidate_id, doi, title, year, url, source, now),
        ).rowcount
        if created:
            found_ids.append(candidate_id)
        else:
            connection.execute(
                "UPDATE candidates SET title = COALESCE(NULLIF(title, ''), ?), "
                "year = COALESCE(year, ?), url = COALESCE(url, ?) WHERE id = ?",
                (title, year, url, candidate_id),
            )
        connection.execute(
            "INSERT INTO candidate_matches (candidate_id, watch_id, source, reason) VALUES (?, ?, ?, ?) "
            "ON CONFLICT DO NOTHING",
            (candidate_id, watch_id, source, paper.get("reason") or "Matched this author watch."),
        )
    return found_ids


def _record_run(watch_id: str, papers: list[dict], status: str, error: str | None, path: str | Path | None) -> list[str]:
    """Save candidates and the outcome of their watch in one transaction."""
    now = inbox._timestamp()
    with inbox._connect(path) as connection:
        found_ids = _record_candidates(connection, watch_id, papers, now)
        connection.execute(
            "UPDATE watches SET last_run = ?, last_status = ?, last_error = ? WHERE id = ?",
            (now, status, error, watch_id),
        )
    return found_ids


def run(
    watch_id: str | None = None, *, path: str | Path | None = None,
    fetch: Callable[[dict, int], list[dict]] | None = None, limit: int = 50,
) -> dict:
    """Run one or all watches and report only first-seen candidates as new."""
    if not 1 <= limit <= 500:
        raise ValueError("Watch limit must be between 1 and 500 papers.")
    watches = list_watches(path=path)
    if watch_id is not None:
        watches = [watch for watch in watches if watch["id"] == watch_id]
        if not watches:
            raise ValueError(f"Unknown watch: {watch_id}")

    runs = []
    new_ids = []
    for watch in watches:
        error = None
        status = "ok"
        try:
            profile = _load_profile(watch["profile_name"])
            if fetch is None:
                papers, error = _fetch_author(profile, limit)
                if error:
                    status = "partial"
            else:
                papers = fetch(profile, limit)
            if not isinstance(papers, list) or any(not isinstance(paper, dict) for paper in papers):
                raise ValueError("Invalid author watch result.")
        except Exception as exc:
            papers = []
            status = "failed"
            error = str(exc) or type(exc).__name__

        added = _record_run(watch["id"], papers, status, error, path)
        new_ids.extend(added)
        runs.append({"watch_id": watch["id"], "status": status, "error": error, "new_count": len(added)})

    states = {record["status"] for record in runs}
    overall = "failed" if states == {"failed"} else "partial" if states - {"ok"} else "ok"
    return {
        "status": overall,
        "runs": runs,
        "new_candidates": [inbox.get_candidate(candidate_id, path=path) for candidate_id in new_ids],
    }
