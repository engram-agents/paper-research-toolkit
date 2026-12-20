"""SQLite store: schema, work upsert with alias identity, append-only events."""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import identity

EVENT_KINDS = ("discovered", "cited", "linked", "read", "dismissed")
DISCOVERY_SOURCES = ("manual", "bib-import", "fetch", "snowball")
READ_DEPTHS = ("skim", "full")

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS works (
    work_id INTEGER PRIMARY KEY, title TEXT, authors_json TEXT, year INTEGER, date TEXT,
    venue TEXT, type TEXT, abstract TEXT, url TEXT, first_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS aliases (
    scheme TEXT NOT NULL, value TEXT NOT NULL, work_id INTEGER NOT NULL,
    UNIQUE(scheme, value)
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY, work_id INTEGER NOT NULL, kind TEXT NOT NULL,
    at TEXT NOT NULL, by TEXT, run TEXT, data_json TEXT
);
CREATE TABLE IF NOT EXISTS maybe_same (work_a INTEGER, work_b INTEGER, reason TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(title, abstract);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
"""

SCHEMA_VERSION = 1
_FILL_FIELDS = ("title", "year", "date", "venue", "type", "abstract", "url")


class IdentityConflict(Exception):
    """Aliases of one record point at two different existing works."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.create_function("ri_normtitle", 1, identity.normalize_title, deterministic=True)
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 0:
        conn.execute("INSERT INTO schema_version VALUES (?)", (SCHEMA_VERSION,))
        conn.commit()
    return conn


def find_work(conn, raw) -> int | None:
    """Resolve a work_id (digits) or any alias form to a work_id, or None."""
    s = str(raw).strip()
    if s.isdigit():
        row = conn.execute("SELECT work_id FROM works WHERE work_id=?", (int(s),)).fetchone()
        return row[0] if row else None
    for scheme, value in identity.classify(s):
        row = conn.execute("SELECT work_id FROM aliases WHERE scheme=? AND value=?",
                           (scheme, value)).fetchone()
        if row:
            return row[0]
    return None


def upsert_work(conn, record: dict, into: int | None = None) -> int:
    """Create or merge a work. Does not commit. See module docs for the identity contract.

    `into` names an existing work to merge into when NO alias of the record matches any
    work (used by re-import, which knows the work from its earlier `cited` event).
    """
    aliases = identity.aliases_of_record(record)
    hits = set()
    for scheme, value in aliases:
        row = conn.execute("SELECT work_id FROM aliases WHERE scheme=? AND value=?",
                           (scheme, value)).fetchone()
        if row:
            hits.add(row[0])
    if len(hits) > 1:
        a, b = sorted(hits)
        raise IdentityConflict(
            f"aliases {aliases} map to two different works: {a} and {b}; nothing merged")
    authors = record.get("authors")
    fields = {k: record.get(k) for k in _FILL_FIELDS}
    if hits or into is not None:
        work_id = hits.pop() if hits else into
        cur = conn.execute("SELECT title, year, date, venue, type, abstract, url, authors_json "
                           "FROM works WHERE work_id=?", (work_id,)).fetchone()
        have = dict(zip(_FILL_FIELDS + ("authors_json",), cur))
        for k, v in fields.items():
            if v not in (None, "") and have[k] in (None, ""):
                conn.execute(f"UPDATE works SET {k}=? WHERE work_id=?", (v, work_id))
        if authors and have["authors_json"] in (None, "", "[]"):
            conn.execute("UPDATE works SET authors_json=? WHERE work_id=?",
                         (json.dumps(authors), work_id))
    else:
        title_key = identity.normalize_title(record.get("title") or "")
        similar = []
        if title_key:
            similar = [r[0] for r in conn.execute(
                "SELECT work_id FROM works WHERE ri_normtitle(title)=?", (title_key,))]
        cur = conn.execute(
            "INSERT INTO works (title, authors_json, year, date, venue, type, abstract, url, "
            "first_seen_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (fields["title"], json.dumps(authors or []), fields["year"] or None, fields["date"],
             fields["venue"], fields["type"], fields["abstract"], fields["url"], now()))
        work_id = cur.lastrowid
        for other in similar:
            conn.execute("INSERT INTO maybe_same VALUES (?,?,?)",
                         (other, work_id, "same normalised title, no shared alias"))
    for scheme, value in aliases:
        conn.execute("INSERT OR IGNORE INTO aliases VALUES (?,?,?)", (scheme, value, work_id))
    return work_id


def _check_event(kind: str, data: dict) -> None:
    if kind not in EVENT_KINDS:
        raise ValueError(f"unknown event kind {kind!r}; phase 1 accepts {', '.join(EVENT_KINDS)}")
    if kind == "discovered" and data.get("source") not in DISCOVERY_SOURCES:
        raise ValueError(f"discovered.source must be one of {DISCOVERY_SOURCES}")
    if kind == "read" and data.get("depth") not in READ_DEPTHS:
        raise ValueError(f"read.depth must be one of {READ_DEPTHS}")


def add_event(conn, work_id: int, kind: str, data: dict, by: str = "", run: str = "") -> int:
    """Append one event. Does not commit."""
    _check_event(kind, data)
    cur = conn.execute(
        "INSERT INTO events (work_id, kind, at, by, run, data_json) VALUES (?,?,?,?,?,?)",
        (work_id, kind, now(), by, run, json.dumps(data, sort_keys=True)))
    return cur.lastrowid


def events_of(conn, work_id: int) -> list[dict]:
    rows = conn.execute("SELECT event_id, kind, at, by, run, data_json FROM events "
                        "WHERE work_id=? ORDER BY event_id", (work_id,))
    return [{"event_id": r[0], "kind": r[1], "at": r[2], "by": r[3], "run": r[4],
             "data": json.loads(r[5] or "{}")} for r in rows]
