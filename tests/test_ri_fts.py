"""The full-text tables: external-content fts over works, fts_notes over events, v1 -> v2."""

import json
import sqlite3

import pytest

from research_index import store

# Phase 1's schema, verbatim: an fts table nothing ever wrote to.
V1_SCHEMA = """
CREATE TABLE schema_version (version INTEGER NOT NULL);
CREATE TABLE works (
    work_id INTEGER PRIMARY KEY, title TEXT, authors_json TEXT, year INTEGER, date TEXT,
    venue TEXT, type TEXT, abstract TEXT, url TEXT, first_seen_at TEXT
);
CREATE TABLE aliases (scheme TEXT NOT NULL, value TEXT NOT NULL, work_id INTEGER NOT NULL,
    UNIQUE(scheme, value));
CREATE TABLE events (event_id INTEGER PRIMARY KEY, work_id INTEGER NOT NULL, kind TEXT NOT NULL,
    at TEXT NOT NULL, by TEXT, run TEXT, data_json TEXT);
CREATE TABLE maybe_same (work_a INTEGER, work_b INTEGER, reason TEXT);
CREATE VIRTUAL TABLE fts USING fts5(title, abstract);
CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
"""


def _hits(conn, term, table="fts"):
    return [r[0] for r in conn.execute(f"SELECT rowid FROM {table} WHERE {table} MATCH ?",
                                       (f'"{term}"',))]


def _integrity(conn):
    conn.execute("INSERT INTO fts(fts) VALUES('integrity-check')")


def test_fresh_index_is_version_2_with_external_content_fts(tmp_path):
    conn = store.connect(tmp_path / "i.db")
    assert conn.execute("SELECT version FROM schema_version").fetchall() == [(2,)]
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='fts'").fetchone()[0]
    assert "content='works'" in sql.replace('"', "'") or "content=works" in sql.replace("'", "")
    assert "content_rowid" in sql


def test_insert_is_searchable_and_integrity_holds(tmp_path):
    conn = store.connect(tmp_path / "i.db")
    wid = store.upsert_work(conn, {"title": "Plain Title", "doi": "10.1/a",
                                   "abstract": "zebra stripes"})
    conn.commit()
    assert _hits(conn, "zebra") == [wid] and _hits(conn, "plain") == [wid]
    _integrity(conn)


def test_abstract_fill_on_existing_work_is_found(tmp_path):
    # re-fetch merge: the work exists without an abstract; a later record fills it
    conn = store.connect(tmp_path / "i.db")
    wid = store.upsert_work(conn, {"title": "Bare", "doi": "10.1/a"})
    conn.commit()
    assert _hits(conn, "okapi") == []
    again = store.upsert_work(conn, {"title": "Bare", "doi": "10.1/a", "abstract": "okapi"})
    conn.commit()
    assert again == wid
    assert _hits(conn, "okapi") == [wid]
    _integrity(conn)


def test_delete_keeps_index_in_step(tmp_path):
    conn = store.connect(tmp_path / "i.db")
    wid = store.upsert_work(conn, {"title": "Gone", "doi": "10.1/a", "abstract": "yak"})
    conn.commit()
    conn.execute("DELETE FROM works WHERE work_id=?", (wid,))
    conn.commit()
    assert _hits(conn, "yak") == []
    _integrity(conn)


def test_rebuild_then_integrity(tmp_path):
    conn = store.connect(tmp_path / "i.db")
    store.upsert_work(conn, {"title": "One", "doi": "10.1/a", "abstract": "ibis"})
    conn.commit()
    conn.execute("INSERT INTO fts(fts) VALUES('rebuild')")
    conn.commit()
    _integrity(conn)
    assert len(_hits(conn, "ibis")) == 1


def _v1_file(path):
    c = sqlite3.connect(str(path))
    c.executescript(V1_SCHEMA)
    c.execute("INSERT INTO schema_version VALUES (1)")
    c.execute("INSERT INTO works (title, abstract, authors_json) VALUES "
              "('Old Paper', 'narwhal tusks', '[]')")
    c.execute("INSERT INTO works (title, abstract, authors_json) VALUES "
              "('Other Paper', NULL, '[]')")
    c.execute("INSERT INTO events (work_id, kind, at, by, run, data_json) VALUES "
              "(2, 'read', 't', 'x', 'r', ?)", (json.dumps({"depth": "full",
                                                          "notes": "lemur remarks"}),))
    c.commit()
    c.close()


def test_v1_index_is_rebuilt_and_searchable(tmp_path):
    p = tmp_path / "v1.db"
    _v1_file(p)
    conn = store.connect(p)
    assert conn.execute("SELECT version FROM schema_version").fetchall() == [(2,)]
    assert _hits(conn, "narwhal") == [1]
    _integrity(conn)
    # fts_notes is backfilled from the events already on file
    assert _hits(conn, "lemur", "fts_notes") == [1]
    # and the new triggers are live on the migrated file
    store.upsert_work(conn, {"title": "New", "doi": "10.1/n", "abstract": "quokka"})
    conn.commit()
    assert len(_hits(conn, "quokka")) == 1
    _integrity(conn)
    conn.close()
    again = store.connect(p)                       # a second open migrates nothing
    assert again.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1
    assert _hits(again, "narwhal") == [1]


def test_v1_migration_is_one_transaction(tmp_path, monkeypatch):
    p = tmp_path / "v1.db"
    _v1_file(p)
    real = store._backfill_notes

    def boom(conn):
        real(conn)
        raise RuntimeError("boom")

    monkeypatch.setattr(store, "_backfill_notes", boom)
    with pytest.raises(RuntimeError):
        store.connect(p)
    c = sqlite3.connect(str(p))
    assert c.execute("SELECT version FROM schema_version").fetchall() == [(1,)]
    assert c.execute("SELECT sql FROM sqlite_master WHERE name='fts'").fetchone()[0] \
        .count("content") == 0                      # the old table is still there
    assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='fts_notes'").fetchone()[0] == 0


def test_notes_table_fed_by_events_trigger(tmp_path):
    conn = store.connect(tmp_path / "i.db")
    wid = store.upsert_work(conn, {"title": "T", "doi": "10.1/a"})
    store.add_event(conn, wid, "triaged",
                    {"on_target": True, "rank": None, "why": "pangolin relevance", "topic": "x"})
    store.add_event(conn, wid, "read", {"depth": "full", "notes": "tapir notes"})
    store.add_event(conn, wid, "read", {"depth": "skim", "notes": ""})        # empty: not indexed
    store.add_event(conn, wid, "dismissed", {"reason": "capybara"})           # not a reader note
    conn.commit()
    assert len(_hits(conn, "pangolin", "fts_notes")) == 1
    assert len(_hits(conn, "tapir", "fts_notes")) == 1
    assert _hits(conn, "capybara", "fts_notes") == []
    assert conn.execute("SELECT COUNT(*) FROM fts_notes_docsize").fetchone()[0] == 2
