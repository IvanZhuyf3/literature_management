"""Local watch state and candidate decisions. Zotero remains the library."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from lit.core.config import USER_ROOT


_SCHEMA = """
CREATE TABLE IF NOT EXISTS watches (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    profile_name TEXT NOT NULL,
    name TEXT NOT NULL,
    last_run TEXT,
    last_status TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS candidates (
    id TEXT PRIMARY KEY,
    doi TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    year INTEGER,
    url TEXT,
    source TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'saved', 'dismissed')),
    item_key TEXT,
    first_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS candidate_matches (
    candidate_id TEXT NOT NULL REFERENCES candidates(id),
    watch_id TEXT NOT NULL REFERENCES watches(id),
    source TEXT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY (candidate_id, watch_id, source, reason)
);
CREATE INDEX IF NOT EXISTS candidate_matches_by_watch ON candidate_matches(watch_id, candidate_id);
CREATE TABLE IF NOT EXISTS daily_papers (
    doi TEXT PRIMARY KEY REFERENCES candidates(doi),
    title TEXT,
    abstract TEXT,
    source TEXT NOT NULL,
    abstract_source TEXT,
    publication_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'created', 'existing')),
    item_key TEXT,
    error TEXT,
    acknowledged_at TEXT
);
CREATE TABLE IF NOT EXISTS daily_write_attempts (
    doi TEXT PRIMARY KEY REFERENCES daily_papers(doi),
    started_at TEXT NOT NULL,
    recovered INTEGER NOT NULL DEFAULT 0 CHECK (recovered IN (0, 1))
);
CREATE TABLE IF NOT EXISTS daily_collection_routes (
    doi TEXT NOT NULL REFERENCES daily_papers(doi),
    watch_id TEXT NOT NULL REFERENCES watches(id),
    collection_path TEXT NOT NULL,
    item_key TEXT,
    PRIMARY KEY (doi, watch_id)
);
"""


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _state_path(path: str | Path | None) -> Path:
    configured = path or os.getenv("LIT_STATE_PATH")
    if configured:
        return Path(configured).expanduser()
    local_data = os.getenv("LOCALAPPDATA")
    if local_data:
        return Path(local_data) / "literature_management" / "state.sqlite3"
    return USER_ROOT / ".literature_management" / "state.sqlite3"


@contextmanager
def _connect(path: str | Path | None = None, *, timeout: float = 5):
    database = _state_path(path)
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database, timeout=timeout)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(_SCHEMA)
        with connection:
            yield connection
    finally:
        connection.close()


def _candidate(connection: sqlite3.Connection, row: sqlite3.Row) -> dict:
    result = dict(row)
    reasons = [dict(match) for match in connection.execute(
        "SELECT watch_id, source, reason FROM candidate_matches WHERE candidate_id = ? "
        "ORDER BY watch_id, source, reason",
        (result["id"],),
    )]
    result["reasons"] = reasons
    result["watch_ids"] = list(dict.fromkeys(match["watch_id"] for match in reasons))
    return result


def list_candidates(
    *, status: str | None = None, watch_id: str | None = None, path: str | Path | None = None,
) -> list[dict]:
    """List stored candidates, most recently surfaced first."""
    if status is not None and status not in {"pending", "saved", "dismissed"}:
        raise ValueError(f"Unknown candidate status: {status}")
    with _connect(path) as connection:
        rows = connection.execute(
            "SELECT c.* FROM candidates c WHERE (? IS NULL OR c.status = ?) "
            "AND (? IS NULL OR EXISTS (SELECT 1 FROM candidate_matches m "
            "WHERE m.candidate_id = c.id AND m.watch_id = ?)) "
            "ORDER BY c.first_seen DESC, c.year DESC, c.id",
            (status, status, watch_id, watch_id),
        )
        return [_candidate(connection, row) for row in rows]


def get_candidate(candidate_id: str, *, path: str | Path | None = None) -> dict | None:
    with _connect(path) as connection:
        row = connection.execute("SELECT * FROM candidates WHERE id = ?", (candidate_id,)).fetchone()
        return _candidate(connection, row) if row is not None else None


def _set_status(candidate_id: str, status: str, item_key: str | None, path: str | Path | None) -> dict | None:
    with _connect(path) as connection:
        connection.execute(
            "UPDATE candidates SET status = ?, item_key = COALESCE(?, item_key) WHERE id = ?",
            (status, item_key, candidate_id),
        )
        row = connection.execute("SELECT * FROM candidates WHERE id = ?", (candidate_id,)).fetchone()
        return _candidate(connection, row) if row is not None else None


def mark_saved(candidate_id: str, item_key: str | None = None, *, path: str | Path | None = None) -> dict | None:
    """Record a save confirmed by the caller."""
    return _set_status(candidate_id, "saved", item_key, path)


def dismiss(candidate_id: str, *, path: str | Path | None = None) -> dict | None:
    """Suppress this candidate in future watch reports."""
    return _set_status(candidate_id, "dismissed", None, path)
