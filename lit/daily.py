"""Discover recent watched papers, save their Zotero records, and queue digest entries."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import date as CalendarDate, timedelta
from html import unescape
from pathlib import Path

from lit import inbox, watch
from lit.core import config
from lit.library import Library, LibraryError, LibraryUnavailable


_WINDOW_DAYS = 3
_WRITE_TIMEOUT = 30
_MARKUP = re.compile(r"</?(?:jats:[\w-]+|p|br|em|strong|span|i|b|sub|sup)\b[^>]*>", re.I)
_UNCONFIRMED_ROUTE = (
    "EXISTS (SELECT 1 FROM daily_collection_routes r WHERE r.doi = d.doi AND r.item_key IS NULL)"
)
AuthorSource = Callable[[dict], tuple[list[dict], str | None]]


class _SaveNoLongerPending(RuntimeError):
    """Daily state changed while the intent was committed."""


def _publication_date(value: object) -> CalendarDate | None:
    if isinstance(value, str):
        try:
            parsed = CalendarDate.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.isoformat() == value else None
    return value if type(value) is CalendarDate else None


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(unescape(_MARKUP.sub(" ", value)).split()) or None


def collection_path(profile: dict) -> str | None:
    """Read an explicitly opted-in author collection path."""
    value = profile.get("zotero_collection_path")
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not all(part.strip() for part in value.split("/")):
        raise ValueError("Set zotero_collection_path to a valid Zotero collection path.")
    return "/".join(part.strip() for part in value.split("/"))


def _discover(subscriptions, fetch: AuthorSource, start: CalendarDate, end: CalendarDate):
    discoveries = []
    for subscription in subscriptions:
        record = {
            "watch_id": subscription["id"], "name": subscription["name"], "status": "ok", "error": None,
            "matched_count": 0, "skipped_no_doi": 0, "skipped_no_date": 0, "skipped_outside_window": 0,
        }
        selected = []
        try:
            profile = watch._load_profile(subscription["profile_name"])
            record["zotero_collection_path"] = collection_path(profile)
            papers, warning = fetch(profile)
            if not isinstance(papers, list) or any(not isinstance(paper, dict) for paper in papers):
                raise ValueError("Invalid author source result.")
        except (OSError, RuntimeError, ValueError) as exc:
            record.update(status="failed", error=str(exc) or type(exc).__name__)
        else:
            if warning:
                record.update(status="partial", error=warning)
            for paper in papers:
                doi = watch._doi(paper.get("doi"))
                publication = _publication_date(paper.get("publication_date"))
                if not doi:
                    record["skipped_no_doi"] += 1
                elif publication is None:
                    record["skipped_no_date"] += 1
                elif not start <= publication <= end:
                    record["skipped_outside_window"] += 1
                else:
                    selected.append({
                        **paper, "doi": doi, "publication_date": publication.isoformat(),
                        "year": publication.year, "title": _text(paper.get("title")),
                        "abstract": _text(paper.get("abstract")), "source": paper.get("source") or "Author watch",
                    })
            record["matched_count"] = len({paper["doi"] for paper in selected})
        discoveries.append((record, selected))
    return discoveries


def _stage(discoveries, start: str, end: str, path: str | Path | None) -> None:
    now = inbox._timestamp()
    with inbox._connect(path, timeout=_WRITE_TIMEOUT) as connection:
        for record, papers in discoveries:
            watch._record_candidates(connection, record["watch_id"], papers, now)
            connection.execute(
                "UPDATE watches SET last_run = ?, last_status = ?, last_error = ? WHERE id = ?",
                (now, record["status"], record["error"], record["watch_id"]),
            )
            for paper in papers:
                connection.execute(
                    "INSERT INTO daily_papers (doi, title, abstract, source, abstract_source, publication_date) "
                    "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(doi) DO UPDATE SET "
                    "title = COALESCE(daily_papers.title, excluded.title), "
                    "abstract = COALESCE(daily_papers.abstract, excluded.abstract), "
                    "abstract_source = COALESCE(daily_papers.abstract_source, excluded.abstract_source), "
                    "publication_date = MIN(daily_papers.publication_date, excluded.publication_date) "
                    "WHERE daily_papers.status = 'pending'",
                    (paper["doi"], paper["title"], paper["abstract"], paper["source"],
                     paper["source"] if paper["abstract"] else None, paper["publication_date"]),
                )
        for record, _ in discoveries:
            if "zotero_collection_path" not in record:
                continue
            destination = record["zotero_collection_path"]
            if destination is None:
                connection.execute(
                    "DELETE FROM daily_collection_routes WHERE watch_id = ? AND doi IN "
                    "(SELECT doi FROM daily_papers WHERE publication_date <= ?)",
                    (record["watch_id"], end),
                )
            else:
                connection.execute(
                    "INSERT INTO daily_collection_routes (doi, watch_id, collection_path) "
                    "SELECT DISTINCT d.doi, m.watch_id, ? FROM daily_papers d "
                    "JOIN candidates c ON c.doi = d.doi JOIN candidate_matches m ON m.candidate_id = c.id "
                    "WHERE m.watch_id = ? AND c.status != 'dismissed' AND d.publication_date <= ? "
                    f"AND (d.status = 'pending' OR d.publication_date >= ? OR {_UNCONFIRMED_ROUTE}) "
                    "ON CONFLICT(doi, watch_id) DO UPDATE SET collection_path = excluded.collection_path, item_key = NULL "
                    "WHERE daily_collection_routes.collection_path != excluded.collection_path",
                    (destination, record["watch_id"], end, start),
                )


def _routes(connection, doi: str) -> dict[str, bool]:
    return {
        route["collection_path"]: bool(route["confirmed"])
        for route in connection.execute(
            "SELECT collection_path, MIN(item_key IS NOT NULL) AS confirmed "
            "FROM daily_collection_routes WHERE doi = ? GROUP BY collection_path ORDER BY collection_path", (doi,),
        )
    }


def _matches(connection, doi: str):
    return connection.execute(
        "SELECT DISTINCT w.id, w.name FROM candidate_matches m "
        "JOIN candidates c ON c.id = m.candidate_id JOIN watches w ON w.id = m.watch_id "
        "WHERE c.doi = ? ORDER BY w.name, w.id", (doi,),
    ).fetchall()


def _paper(connection, row, *, status: str | None = None) -> dict:
    result = dict(row)
    matches = _matches(connection, result["doi"])
    result["status"] = status or row["status"]
    result["watch_ids"] = [match["id"] for match in matches]
    result["followed_authors"] = list(dict.fromkeys(match["name"] for match in matches))
    routes = _routes(connection, result["doi"])
    result["collection_paths"] = list(routes)
    result["collection_paths_pending"] = [destination for destination, verified in routes.items() if not verified]
    result["report_pending"] = (
        result.pop("acknowledged_at") is None and row["status"] == "created" and all(routes.values())
    )
    if status is None and row["status"] == "created" and connection.execute(
        "SELECT 1 FROM daily_write_attempts WHERE doi = ? AND recovered = 1", (result["doi"],),
    ).fetchone():
        result["status"] = "recovered"
    return result


def _pending_row(connection, doi: str):
    return connection.execute(
        "SELECT d.* FROM daily_papers d JOIN candidates c ON c.doi = d.doi "
        f"WHERE d.doi = ? AND c.status != 'dismissed' AND (d.status = 'pending' OR {_UNCONFIRMED_ROUTE})", (doi,),
    ).fetchone()


def _note_write_attempt(connection, doi: str) -> None:
    inserted = connection.execute(
        "INSERT INTO daily_write_attempts (doi, started_at) VALUES (?, ?) ON CONFLICT(doi) DO NOTHING",
        (doi, inbox._timestamp()),
    ).rowcount
    if inserted:
        # Persist the intent before the remote POST. Its library-version guard still
        # protects the snapshot while another local runner can acquire this lock.
        connection.commit()
        connection.execute("BEGIN IMMEDIATE")
        if _pending_row(connection, doi) is None:
            raise _SaveNoLongerPending()


def _save_pending(doi: str, library: Library | None, setup_error: str | None, path: str | Path | None) -> dict | None:
    with inbox._connect(path, timeout=_WRITE_TIMEOUT) as connection:
        # Keep the final pending check and Zotero write serial across daily workers.
        connection.execute("BEGIN IMMEDIATE")
        row = _pending_row(connection, doi)
        if row is None:
            return None
        routes = _routes(connection, doi)
        saved_key = None
        confirmed_create = row["item_key"] if row["status"] == "pending" else None
        confirmed_collections = {}

        def before_create() -> None:
            if saved_key or row["item_key"]:
                raise LibraryError("Zotero could not recheck the previously confirmed DOI before collection routing.")
            _note_write_attempt(connection, doi)
            if _routes(connection, doi) != routes:
                raise _SaveNoLongerPending()

        destination = None
        try:
            if library is None:
                raise LibraryUnavailable(setup_error)
            for destination in routes or (None,):
                saved = library.save(doi, collection=destination, before_create=before_create)
                if (not isinstance(saved, dict) or saved.get("status") not in {"created", "existing"}
                        or not saved.get("item_key") or watch._doi(saved.get("doi")) != doi
                        or (saved_key is not None and saved["item_key"] != saved_key)):
                    raise LibraryError("Zotero did not confirm a consistent item key for the requested DOI.")
                saved_key = saved["item_key"]
                if saved["status"] == "created":
                    confirmed_create = saved_key
                    # Keep the positive create result if another route fails before completion.
                    connection.execute("UPDATE daily_papers SET item_key = ? WHERE doi = ?", (saved_key, doi))
                if destination is not None:
                    collection_key = saved.get("collection_key")
                    if not collection_key or collection_key not in (saved.get("collections") or ()):
                        raise LibraryError("Zotero did not confirm the requested collection membership.")
                    confirmed_collections[destination] = collection_key
                    connection.execute(
                        "UPDATE daily_collection_routes SET item_key = ? WHERE doi = ? AND collection_path = ?",
                        (saved_key, doi, destination),
                    )
            memberships = saved.get("collections") or ()
            for confirmed_path, collection_key in confirmed_collections.items():
                if collection_key not in memberships:
                    destination = confirmed_path
                    raise LibraryError("Zotero did not confirm all requested collections on the same item.")
        except _SaveNoLongerPending:
            return None
        except LibraryError as exc:
            error = str(exc) or type(exc).__name__
            if destination is not None:
                error = f"{destination}: {error}"
                connection.execute(
                    "UPDATE daily_collection_routes SET item_key = NULL WHERE doi = ? AND collection_path = ?",
                    (doi, destination),
                )
            # If a merge changes the key, clear confirmations still tied to the old item.
            if saved_key is not None:
                connection.execute(
                    "UPDATE daily_collection_routes SET item_key = NULL WHERE doi = ? AND item_key != ?",
                    (doi, saved_key),
                )
            connection.execute("UPDATE daily_papers SET error = ? WHERE doi = ?", (error, doi))
            row = connection.execute("SELECT * FROM daily_papers WHERE doi = ?", (doi,)).fetchone()
            return _paper(connection, row, status="failed")
        status = row["status"]
        if status == "pending":
            status = "created" if confirmed_create == saved_key else "existing"
        if row["status"] == "pending" and status == "existing" and connection.execute(
            "UPDATE daily_write_attempts SET recovered = 1 WHERE doi = ?", (doi,),
        ).rowcount:
            # Presence is confirmed. Zotero cannot attribute the successful insert to
            # this runner if the previous write response was lost.
            status = "created"
        abstract = _text(saved.get("abstract"))
        connection.execute(
            "UPDATE daily_papers SET status = ?, item_key = ?, title = COALESCE(?, title), "
            "abstract = COALESCE(?, abstract), abstract_source = COALESCE(?, abstract_source), error = NULL "
            "WHERE doi = ?",
            (status, saved["item_key"], _text(saved.get("title")), abstract,
             "Zotero" if abstract else None, doi),
        )
        connection.execute(
            "UPDATE candidates SET status = 'saved', item_key = ? WHERE doi = ?",
            (saved["item_key"], doi),
        )
        updated = connection.execute("SELECT * FROM daily_papers WHERE doi = ?", (doi,)).fetchone()
        # Newly routed work already counted or reported on an earlier run stays existing.
        return _paper(connection, updated, status="existing" if row["status"] != "pending" else None)


def _preview(discoveries, start: str, end: str, path: str | Path | None) -> list[dict]:
    found = {}
    configured = {
        record["watch_id"]: record["zotero_collection_path"]
        for record, _ in discoveries if "zotero_collection_path" in record
    }
    with inbox._connect(path) as connection:
        dismissed = {row["doi"] for row in connection.execute("SELECT doi FROM candidates WHERE status = 'dismissed'")}
        completed = {row["doi"] for row in connection.execute("SELECT doi FROM daily_papers WHERE status != 'pending'")}
        rows = connection.execute(
            "SELECT d.* FROM daily_papers d JOIN candidates c ON c.doi = d.doi "
            f"WHERE (d.status = 'pending' OR d.publication_date >= ? OR {_UNCONFIRMED_ROUTE}) "
            "AND c.status != 'dismissed' AND d.publication_date <= ?", (start, end),
        )
        for row in rows:
            found[row["doi"]] = _paper(connection, row, status="eligible")
        for record, papers in discoveries:
            for paper in papers:
                doi = paper["doi"]
                if doi in dismissed:
                    continue
                output = found.setdefault(doi, {
                    "doi": doi, "title": paper["title"], "abstract": paper["abstract"],
                    "source": paper["source"], "abstract_source": paper["source"] if paper["abstract"] else None,
                    "publication_date": paper["publication_date"], "status": "eligible", "item_key": None,
                    "error": None, "report_pending": False, "watch_ids": [], "followed_authors": [],
                })
                if not output["abstract"] and paper["abstract"]:
                    output.update(abstract=paper["abstract"], abstract_source=paper["source"])
                if record["watch_id"] not in output["watch_ids"]:
                    output["watch_ids"].append(record["watch_id"])
                if record["name"] not in output["followed_authors"]:
                    output["followed_authors"].append(record["name"])
        result = []
        for doi, output in found.items():
            for match in _matches(connection, doi):
                if match["id"] not in output["watch_ids"]:
                    output["watch_ids"].append(match["id"])
                if match["name"] not in output["followed_authors"]:
                    output["followed_authors"].append(match["name"])
            stored = _routes(connection, doi)
            retained = [
                row["collection_path"] for row in connection.execute(
                    "SELECT watch_id, collection_path FROM daily_collection_routes WHERE doi = ?", (doi,),
                ) if row["watch_id"] not in configured
            ]
            active = [configured[identifier] for identifier in output["watch_ids"] if configured.get(identifier)]
            destinations = sorted(set(retained + active))
            pending = [destination for destination in destinations if not stored.get(destination)]
            if pending or doi not in completed:
                result.append({
                    **output, "report_pending": False, "collection_paths": destinations,
                    "collection_paths_pending": pending,
                })
    return result


def _deliver(end: str, library: Library | None, setup_error: str | None, path: str | Path | None) -> tuple[list[dict], dict]:
    with inbox._connect(path, timeout=_WRITE_TIMEOUT) as connection:
        pending = [row["doi"] for row in connection.execute(
            "SELECT d.doi FROM daily_papers d JOIN candidates c ON c.doi = d.doi "
            f"WHERE (d.status = 'pending' OR {_UNCONFIRMED_ROUTE}) "
            "AND c.status != 'dismissed' AND d.publication_date <= ? "
            "ORDER BY d.publication_date DESC, d.doi", (end,),
        )]
    if pending and library is None and setup_error is None:
        library = Library()
    counts = {"created": 0, "recovered": 0, "existing": 0, "failed": 0}
    outcomes = {}
    for doi in pending:
        paper = _save_pending(doi, library, setup_error, path)
        if paper:
            counts[paper["status"]] += 1
            if paper["status"] not in {"created", "recovered"}:
                outcomes[doi] = paper
    with inbox._connect(path, timeout=_WRITE_TIMEOUT) as connection:
        rows = connection.execute(
            "SELECT d.* FROM daily_papers d JOIN candidates c ON c.doi = d.doi "
            "WHERE d.status = 'created' AND d.acknowledged_at IS NULL "
            f"AND c.status != 'dismissed' AND d.publication_date <= ? AND NOT {_UNCONFIRMED_ROUTE}", (end,),
        )
        outcomes.update((row["doi"], _paper(connection, row)) for row in rows)
    return list(outcomes.values()), counts


def run(
    *, date: CalendarDate | str | None = None, dry_run: bool = False, path: str | Path | None = None,
    fetch: AuthorSource | None = None, library: Library | None = None,
) -> dict:
    """Scan a three-day publication window and retry previously staged saves."""
    end = CalendarDate.today() if date is None else _publication_date(date)
    if end is None or end < CalendarDate.min + timedelta(days=_WINDOW_DAYS - 1):
        raise ValueError("Provide a valid YYYY-MM-DD report date.")
    start = end - timedelta(days=_WINDOW_DAYS - 1)
    write_setup = {"status": "configured"}
    if library is None and not config.has_web_credentials():
        write_setup = {
            "status": "not_configured",
            "error": "Set zotero.library_id and LIT_ZOTERO_WEB_API_KEY for Zotero Web API saves.",
        }
    subscriptions = [entry for entry in watch.list_watches(path=path) if entry["kind"] == "author"]
    discoveries = _discover(subscriptions, fetch or watch._fetch_author_papers, start, end)
    runs = [record for record, _ in discoveries]
    if dry_run:
        papers = _preview(discoveries, start.isoformat(), end.isoformat(), path)
        counts = {"created": 0, "recovered": 0, "existing": 0, "failed": 0}
    else:
        _stage(discoveries, start.isoformat(), end.isoformat(), path)
        papers, counts = _deliver(end.isoformat(), library, write_setup.get("error"), path)

    source_states = {record["status"] for record in runs}
    if not runs and not papers:
        status = "no_watches"
    elif source_states == {"failed"} and not any(paper["status"] != "failed" for paper in papers):
        status = "failed"
    elif source_states - {"ok"} or counts["failed"]:
        status = "partial"
    else:
        status = "ok"
    return {
        "status": status, "date": end.isoformat(), "window_start": start.isoformat(), "window_end": end.isoformat(),
        "dry_run": dry_run, "write_setup": write_setup, "runs": runs,
        "papers": sorted(papers, key=lambda paper: (paper["publication_date"], paper["doi"]), reverse=True),
        "report_pending": sum(paper["report_pending"] for paper in papers), **counts,
    }


def acknowledge(dois: Iterable[str], *, path: str | Path | None = None) -> dict:
    """Acknowledge previously created digest entries after the report is delivered."""
    selected = list(dict.fromkeys(watch._doi(value) for value in dois))
    if not selected or "" in selected:
        raise ValueError("Provide one or more valid DOI values to acknowledge.")
    now = inbox._timestamp()
    with inbox._connect(path, timeout=_WRITE_TIMEOUT) as connection:
        connection.execute("BEGIN IMMEDIATE")
        count = 0
        for doi in selected:
            row = connection.execute("SELECT status FROM daily_papers WHERE doi = ?", (doi,)).fetchone()
            if row is None or row["status"] != "created":
                raise ValueError(f"No created daily digest entry for DOI {doi}.")
            if not all(_routes(connection, doi).values()):
                raise ValueError(f"Collection confirmation remains pending for DOI {doi}.")
            count += connection.execute(
                "UPDATE daily_papers SET acknowledged_at = ? WHERE doi = ? AND acknowledged_at IS NULL", (now, doi),
            ).rowcount
    return {"status": "ok", "acknowledged": count, "dois": selected}
