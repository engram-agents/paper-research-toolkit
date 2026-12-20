"""import-bib / bib / manifest round trip and refusals."""

import json
from pathlib import Path

import pytest

from bibtoolkit import _bibtex
from research_index import cli, store

pytestmark = pytest.mark.usefixtures("ri_env")

FIX = Path(__file__).parent / "fixtures"
HEADER = "evidence_id\tbibkey\turl\ttitle"


def _parsed(text):
    return {e.key: (e.entry_type, e.fields) for e in _bibtex.parse_bib(text)}


def _rows(text):
    lines = [l for l in text.splitlines() if l.strip()]
    assert lines[0] == HEADER
    return [tuple(l.split("\t")) for l in lines[1:]]


def _counts(db):
    conn = store.connect(db)
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("works", "aliases", "events", "maybe_same")}


def test_round_trip(tmp_path):
    db = str(tmp_path / "i.db")
    bib = FIX / "ri_sample.bib"
    assert cli.main(["import-bib", str(bib), "--project", "p", "--manifest",
                     str(FIX / "ri_sample.tsv"), "--db", db]) == 0
    out_bib, out_man = tmp_path / "o.bib", tmp_path / "o.tsv"
    assert cli.main(["bib", "--project", "p", "--out", str(out_bib), "--db", db]) == 0
    assert cli.main(["manifest", "--project", "p", "--out", str(out_man), "--db", db]) == 0
    assert _parsed(out_bib.read_text()) == _parsed(bib.read_text())
    expected = [r for r in _rows((FIX / "ri_sample.tsv").read_text()) if r[0]]
    assert len(expected) == 3
    assert _rows(out_man.read_text()) == sorted(expected, key=lambda r: (r[1], r[0]))
    # the arXiv-style DOI entry also carries an arxiv alias
    conn = store.connect(db)
    assert conn.execute("SELECT 1 FROM aliases WHERE scheme='arxiv' AND value='2502.00001'").fetchone()
    assert conn.execute("SELECT COUNT(*) FROM aliases WHERE scheme='arxiv' AND value='2501.13956'").fetchone()[0] == 1


def test_unknown_manifest_bibkey_refuses_whole_import(tmp_path, capsys):
    db = str(tmp_path / "i.db")
    store.connect(db).close()
    before = _counts(db)
    man = tmp_path / "m.tsv"
    man.write_text(HEADER + "\nev_test_1\tzep2025\tu\tt\nev_test_9\tnope\tu\tt\n")
    rc = cli.main(["import-bib", str(FIX / "ri_sample.bib"), "--project", "p",
                   "--manifest", str(man), "--db", db])
    assert rc != 0
    assert "nope" in capsys.readouterr().err
    assert _counts(db) == before


def test_two_keys_same_work_keeps_both_and_warns(tmp_path, capsys):
    db = str(tmp_path / "i.db")
    bib = tmp_path / "d.bib"
    bib.write_text("@misc{a1,\n  title = {X},\n  eprint = {2501.00009},\n  archiveprefix = {arXiv},\n}\n\n"
                   "@misc{b1,\n  title = {X},\n  url = {https://arxiv.org/abs/2501.00009v2},\n}\n")
    assert cli.main(["import-bib", str(bib), "--project", "p", "--db", db]) == 0
    err = capsys.readouterr().err
    assert "a1" in err and "b1" in err
    assert _counts(db)["works"] == 1
    out = tmp_path / "o.bib"
    cli.main(["bib", "--project", "p", "--out", str(out), "--db", db])
    assert set(_parsed(out.read_text())) == {"a1", "b1"}


def test_latest_cited_wins(tmp_path):
    db = str(tmp_path / "i.db")
    conn = store.connect(db)
    w = store.upsert_work(conn, {"doi": "10.1/x", "title": "T"})
    store.add_event(conn, w, "cited", {"project": "p", "bibkey": "k", "entry_type": "misc",
                                       "fields": {"title": "Old"}}, by="", run="")
    store.add_event(conn, w, "cited", {"project": "p", "bibkey": "k", "entry_type": "article",
                                       "fields": {"title": "New"}}, by="", run="")
    conn.commit()
    out = tmp_path / "o.bib"
    cli.main(["bib", "--project", "p", "--out", str(out), "--db", db])
    assert _parsed(out.read_text()) == {"k": ("article", {"title": "New"})}
