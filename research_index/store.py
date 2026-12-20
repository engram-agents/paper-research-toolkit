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
STRONG = ("doi", "arxiv", "openalex")  # each names one paper; the url is weak
_FILL_FIELDS = ("title", "year", "date", "venue", "type", "abstract", "url")


class IdentityConflict(Exception):
    """The strong aliases (doi, arxiv, openalex) of one record point at two different works."""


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


def _owner(conn, scheme: str, value: str) -> int | None:
    row = conn.execute("SELECT work_id FROM aliases WHERE scheme=? AND value=?",
                       (scheme, value)).fetchone()
    return row[0] if row else None


def _has_strong_alias(conn, work_id: int) -> bool:
    return conn.execute(
        f"SELECT 1 FROM aliases WHERE work_id=? AND scheme IN ({','.join('?' * len(STRONG))}) "
        "LIMIT 1", (work_id, *STRONG)).fetchone() is not None


def maybe_same_of(conn, work_id: int) -> list[dict]:
    """Every `maybe_same` pair the work is on, from either side, ordered by the other work's
    id and then the reason."""
    rows = conn.execute(
        "SELECT w.work_id, w.title, m.reason FROM maybe_same m JOIN works w "
        "ON w.work_id = CASE WHEN m.work_a = ? THEN m.work_b ELSE m.work_a END "
        "WHERE m.work_a = ? OR m.work_b = ? ORDER BY w.work_id, m.reason",
        (work_id, work_id, work_id)).fetchall()
    return [{"work_id": w, "title": t, "reason": r} for w, t, r in rows]


def _note_maybe_same(conn, a: int, b: int, reason: str) -> bool:
    """Record the pair (a, b) unless it is already recorded, in either order. True if written."""
    if conn.execute("SELECT 1 FROM maybe_same WHERE (work_a=? AND work_b=?) "
                    "OR (work_a=? AND work_b=?)", (a, b, b, a)).fetchone():
        return False
    conn.execute("INSERT INTO maybe_same VALUES (?,?,?)", (a, b, reason))
    return True


def upsert_work(conn, record: dict, into: int | None = None,
                notes: list | None = None) -> int:
    """Create or merge a work. Does not commit. The identity rule is in `identity`'s module
    docstring: strong aliases (doi, arxiv, openalex) name one paper; the url is weak and
    never bridges two papers that each carry a strong id.

    `into` names an existing work to merge into when NO alias of the record matches any
    work (used by re-import, which knows the work from its earlier `cited` event).
    `notes`, if given, receives one `(work_a, work_b)` tuple for every `maybe_same` pair this
    call newly records because of a shared url (an already-recorded pair adds nothing).
    """
    aliases = identity.aliases_of_record(record)
    strong = [a for a in aliases if a[0] in STRONG]
    weak = [a for a in aliases if a[0] not in STRONG]
    strong_hits = {w for w in (_owner(conn, s, v) for s, v in strong) if w is not None}
    if len(strong_hits) > 1:
        a, b = sorted(strong_hits)
        raise IdentityConflict(
            f"aliases {aliases} map to two different works: {a} and {b}; nothing merged")
    weak_owner = {(s, v): _owner(conn, s, v) for s, v in weak}
    url_hits = {w for w in weak_owner.values() if w is not None}
    attach = list(strong)           # aliases written to the work the record lands on
    shared_url_with = None          # the work that keeps the url the record also names
    reason = None
    merge_into = None
    if strong_hits:
        merge_into = next(iter(strong_hits))
        for key, owner in weak_owner.items():
            if owner is None:
                attach.append(key)
            elif owner != merge_into and shared_url_with is None:
                shared_url_with, reason = owner, "shared url"
    elif url_hits:
        v = min(url_hits)
        if strong and _has_strong_alias(conn, v):
            shared_url_with, reason = v, "shared url, different ids"  # a new work, below
        else:
            merge_into = v
            attach += [k for k, o in weak_owner.items() if o is None]
    else:
        attach += weak
        merge_into = into
    authors = record.get("authors")
    fields = {k: record.get(k) for k in _FILL_FIELDS}
    if merge_into is not None:
        work_id = merge_into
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
        if title_key and shared_url_with is None:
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
    for scheme, value in attach:
        conn.execute("INSERT OR IGNORE INTO aliases VALUES (?,?,?)", (scheme, value, work_id))
    if shared_url_with is not None and \
            _note_maybe_same(conn, shared_url_with, work_id, reason) and notes is not None:
        notes.append((shared_url_with, work_id))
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
