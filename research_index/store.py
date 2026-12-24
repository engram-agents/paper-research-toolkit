"""SQLite store: schema, work upsert with alias identity, append-only events."""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import identity

EVENT_KINDS = ("discovered", "cited", "linked", "read", "dismissed", "triaged", "shown")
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
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
"""

SCHEMA_VERSION = 2

# Version 2: `fts` is an external-content index over `works`, `fts_notes` indexes what the
# reader wrote (triage `why`, read `notes`, `ri add --note`, `ri dismiss --reason`). Triggers keep both in step, so neither can drift
# from the rows it indexes. Version 1 declared an `fts` table that nothing ever wrote to.
# Statements, not a script: the whole step runs inside one transaction.
_NOTE_FIELDS = (("triaged", "why"), ("read", "notes"), ("discovered", "note"),
               ("dismissed", "reason"))
_FTS_STATEMENTS = [
    "DROP TRIGGER IF EXISTS works_fts_ai",
    "DROP TRIGGER IF EXISTS works_fts_au",
    "DROP TRIGGER IF EXISTS works_fts_ad",
    "DROP TABLE IF EXISTS fts",
    "CREATE VIRTUAL TABLE fts USING fts5(title, abstract, content='works', "
    "content_rowid='work_id')",
    "CREATE TRIGGER works_fts_ai AFTER INSERT ON works BEGIN "
    "INSERT INTO fts(rowid, title, abstract) VALUES (new.work_id, new.title, new.abstract); END",
    "CREATE TRIGGER works_fts_ad AFTER DELETE ON works BEGIN "
    "INSERT INTO fts(fts, rowid, title, abstract) "
    "VALUES ('delete', old.work_id, old.title, old.abstract); END",
    "CREATE TRIGGER works_fts_au AFTER UPDATE OF title, abstract ON works BEGIN "
    "INSERT INTO fts(fts, rowid, title, abstract) "
    "VALUES ('delete', old.work_id, old.title, old.abstract); "
    "INSERT INTO fts(rowid, title, abstract) VALUES (new.work_id, new.title, new.abstract); END",
    "DROP TABLE IF EXISTS fts_notes",
    "CREATE VIRTUAL TABLE fts_notes USING fts5(text)",
] + [
    f"DROP TRIGGER IF EXISTS events_notes_{kind}" for kind, _ in _NOTE_FIELDS
] + [
    f"CREATE TRIGGER events_notes_{kind} AFTER INSERT ON events WHEN new.kind='{kind}' "
    f"AND json_valid(new.data_json) AND coalesce(json_extract(new.data_json, '$.{field}'), '') <> '' "
    f"BEGIN INSERT INTO fts_notes(rowid, text) "
    f"VALUES (new.event_id, json_extract(new.data_json, '$.{field}')); END"
    for kind, field in _NOTE_FIELDS
]
STRONG = ("doi", "arxiv", "openalex")  # each names one paper; the url is weak
_FILL_FIELDS = ("title", "year", "date", "venue", "type", "abstract", "url")


class IdentityConflict(Exception):
    """The strong aliases (doi, arxiv, openalex) of one record point at two different works."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _backfill_notes(conn) -> None:
    """Index the reader's notes already on file (a v1 index has events but no notes table)."""
    for kind, field in _NOTE_FIELDS:
        conn.execute(
            "INSERT INTO fts_notes(rowid, text) "
            f"SELECT event_id, json_extract(data_json, '$.{field}') FROM events "
            f"WHERE kind=? AND json_valid(data_json) "
            f"AND coalesce(json_extract(data_json, '$.{field}'), '') <> '' ORDER BY event_id",
            (kind,))


def _migrate(conn, version: int) -> None:
    """Bring an index at `version` (0 = brand new) to SCHEMA_VERSION in one transaction."""
    conn.execute("BEGIN")
    try:
        for stmt in _FTS_STATEMENTS:
            conn.execute(stmt)
        conn.execute("INSERT INTO fts(fts) VALUES('rebuild')")
        _backfill_notes(conn)
        conn.execute("DELETE FROM schema_version")
        conn.execute("INSERT INTO schema_version VALUES (?)", (SCHEMA_VERSION,))
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def connect(path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.create_function("ri_normtitle", 1, identity.normalize_title, deterministic=True)
    conn.executescript(SCHEMA)
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    version = row[0] or 0
    if version < SCHEMA_VERSION:
        _migrate(conn, version)
    return conn


def find_work(conn, raw) -> int | None:
    """Resolve a work_id (digits) or any alias form to a work_id, or None.

    The aliases `identity.classify` reads in `raw` are tried first. If none matches, `raw` is
    tried as a url alias: an older index may hold a link only that way (see `alias_check`).
    """
    s = str(raw).strip()
    if s.isdigit():
        row = conn.execute("SELECT work_id FROM works WHERE work_id=?", (int(s),)).fetchone()
        return row[0] if row else None
    for scheme, value in identity.classify(s):
        row = conn.execute("SELECT work_id FROM aliases WHERE scheme=? AND value=?",
                           (scheme, value)).fetchone()
        if row:
            return row[0]
    url = identity.normalize("url", s)
    return _owner(conn, "url", url) if url else None


def alias_check(conn) -> dict:
    """Url aliases that read as a DOI whose ids conflict with, or are missing from, the work
    holding them. Read-only.

    Returns {"url_aliases": how many were read, "items": [...]}, the items ordered by work_id
    then url, each {"work_id", "url", "doi", "status", "other_work_ids"}. Every id the url
    implies is looked up (an arXiv DOI also implies an arXiv id). `status` is "other-work"
    (the works `other_work_ids`, sorted, hold one of those ids), else "second-doi" or
    "new-doi" when this work does not hold the doi and has a different one, or none;
    `other_work_ids` is empty for the last two.
    """
    rows = conn.execute("SELECT work_id, value FROM aliases WHERE scheme='url' "
                        "ORDER BY work_id, value").fetchall()
    items = []
    for work_id, url in rows:
        implied = identity.classify(url)
        doi = dict(implied).get("doi")
        if doi is None:
            continue
        others = sorted({_owner(conn, s, v) for s, v in implied} - {None, work_id})
        if others:
            status = "other-work"
        elif _owner(conn, "doi", doi) == work_id:
            continue
        elif conn.execute("SELECT 1 FROM aliases WHERE work_id=? AND scheme='doi' LIMIT 1",
                          (work_id,)).fetchone():
            status = "second-doi"
        else:
            status = "new-doi"
        items.append({"work_id": work_id, "url": url, "doi": doi, "status": status,
                      "other_work_ids": others})
    return {"url_aliases": len(rows), "items": items}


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
        raise ValueError(f"unknown event kind {kind!r}; accepted kinds: {', '.join(EVENT_KINDS)}")
    if kind == "discovered" and data.get("source") not in DISCOVERY_SOURCES:
        raise ValueError(f"discovered.source must be one of {DISCOVERY_SOURCES}")
    if kind == "read" and data.get("depth") not in READ_DEPTHS:
        raise ValueError(f"read.depth must be one of {READ_DEPTHS}")
    if kind == "triaged" and not isinstance(data.get("on_target"), bool):
        raise ValueError("triaged.on_target must be true or false")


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


# ---- effective state: the ONE place that says what the events of a work add up to ----

def _blank():
    return {"discovered": False, "triage": None, "read": False, "dismissed": False,
            "cited_in": set(), "topics": set(), "_disc_topics": set(), "_cites": set()}


def _fold(acc: dict, kind: str, data: dict) -> None:
    """Apply one event to a work's accumulator, in event order. A later `triaged` supersedes
    an earlier one; `read` and `dismissed` stay set; the topics of `discovered` events union."""
    if kind == "discovered":
        acc["discovered"] = True
        acc["_disc_topics"].update(t for t in data.get("topics") or [] if isinstance(t, str))
    elif kind == "triaged":
        acc["triage"] = data
    elif kind == "read":
        acc["read"] = True
    elif kind == "dismissed":
        acc["dismissed"] = True
    elif kind == "cited":
        acc["_cites"].add((data.get("project"), data.get("bibkey")))


def _finish(acc: dict, wid: int, holder_of) -> dict:
    """The public state. A citation counts while its (project, bibkey) still names this work:
    the latest `cited` event of a bibkey wins, as in `bibio.current_citations`."""
    topics = set(acc["_disc_topics"])
    if acc["triage"] and acc["triage"].get("topic"):
        topics.add(acc["triage"]["topic"])
    return {"discovered": acc["discovered"], "triage": acc["triage"], "read": acc["read"],
            "dismissed": acc["dismissed"], "topics": topics,
            "cited_in": {p for p, k in acc["_cites"] if holder_of(p, k) == wid}}


_STATE_KINDS = "('discovered','triaged','read','dismissed','cited')"


def current_state(conn, work_id: int) -> dict:
    """Effective state of one work: keys discovered, triage (latest triaged data or None),
    read, dismissed, cited_in (set of projects), topics (set)."""
    acc = _blank()
    for kind, raw in conn.execute(
            f"SELECT kind, data_json FROM events WHERE work_id=? AND kind IN {_STATE_KINDS} "
            "ORDER BY event_id", (work_id,)):
        _fold(acc, kind, json.loads(raw or "{}"))

    def holder_of(project, bibkey):
        row = conn.execute(
            "SELECT work_id FROM events WHERE kind='cited' "
            "AND json_extract(data_json, '$.project') IS ? "
            "AND json_extract(data_json, '$.bibkey') IS ? ORDER BY event_id DESC LIMIT 1",
            (project, bibkey)).fetchone()
        return row[0] if row else None

    return _finish(acc, work_id, holder_of)


def all_states(conn) -> dict[int, dict]:
    """`current_state` of every work, in one pass over the events (same fold, same rule)."""
    accs = {r[0]: _blank() for r in conn.execute("SELECT work_id FROM works")}
    holders: dict[tuple, int] = {}
    for wid, kind, raw in conn.execute(
            f"SELECT work_id, kind, data_json FROM events WHERE kind IN {_STATE_KINDS} "
            "ORDER BY event_id"):
        data = json.loads(raw or "{}")
        if wid in accs:
            _fold(accs[wid], kind, data)
        if kind == "cited":
            holders[(data.get("project"), data.get("bibkey"))] = wid
    return {wid: _finish(acc, wid, lambda p, k: holders.get((p, k)))
            for wid, acc in accs.items()}
