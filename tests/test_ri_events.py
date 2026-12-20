"""Append-only events, and read/dismiss visible in show."""

import json
import sqlite3
from pathlib import Path

import pytest

from research_index import cli, store

pytestmark = pytest.mark.usefixtures("ri_env")


def _seed(tmp_path):
    p = tmp_path / "i.db"
    conn = store.connect(p)
    w = store.upsert_work(conn, {"arxiv": "2501.13956", "title": "T"})
    store.add_event(conn, w, "discovered", {"source": "manual"}, by="a", run="r")
    conn.commit()
    conn.close()
    return p, w


def test_update_and_delete_on_events_raise(tmp_path):
    p, _ = _seed(tmp_path)
    raw = sqlite3.connect(p)
    with pytest.raises(sqlite3.DatabaseError):
        raw.execute("UPDATE " + "events SET kind='read'")
    with pytest.raises(sqlite3.DatabaseError):
        raw.execute("DELETE FROM " + "events")
    assert raw.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1


def test_no_module_contains_mutating_event_sql():
    pkg = Path(__file__).resolve().parent.parent / "research_index"
    files = list(pkg.rglob("*.py"))
    assert files
    bad = ["UPDATE " + "events", "DELETE FROM " + "events"]
    for f in files:
        text = f.read_text(encoding="utf-8")
        for s in bad:
            assert s not in text, f"{f.name} contains {s!r}"


def test_unknown_kind_refused(tmp_path):
    p, w = _seed(tmp_path)
    conn = store.connect(p)
    with pytest.raises(ValueError):
        store.add_event(conn, w, "triaged", {}, by="", run="")


def test_read_then_show_and_dismiss(tmp_path, capsys):
    p, w = _seed(tmp_path)
    db = str(p)
    assert cli.main(["read", "2501.13956", "--depth", "skim", "--notes", "n1", "--db", db]) == 0
    assert cli.main(["dismiss", str(w), "--reason", "off topic", "--db", db]) == 0
    capsys.readouterr()
    assert cli.main(["show", "arXiv:2501.13956", "--json", "--db", db]) == 0
    out = json.loads(capsys.readouterr().out)
    kinds = [e["kind"] for e in out["events"]]
    assert kinds == ["discovered", "read", "dismissed"]
    assert out["events"][1]["data"]["depth"] == "skim"
    assert out["events"][2]["data"]["reason"] == "off topic"
    assert cli.main(["show", "2501.13956", "--db", db]) == 0
    assert "read" in capsys.readouterr().out
