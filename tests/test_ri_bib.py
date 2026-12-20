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
    # real-data shapes survive verbatim: bare underscore, escapes, case-protecting braces, ~ in a url
    parsed = _parsed(out_bib.read_text())
    assert parsed["note2025"][1]["note"] == "Evidence id ev_test_1"
    assert parsed["rd2023"][1]["title"] == r"R\&D Spend Rose 50\% in Our Tests"
    assert parsed["bert2024"][1]["title"] == "{{BERT}} for {S}cience"
    assert parsed["rd2023"][1]["url"] == "https://example.org/~a/b_c.pdf"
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


def test_render_verbatim_contract_per_entry():
    """parse_bib(render_entry(E, escape=False)) has E's key, type and field dict exactly."""
    for e in _bibtex.parse_bib((FIX / "ri_sample.bib").read_text()):
        back = _bibtex.parse_bib(_bibtex.render_entry(e, escape=False))
        assert len(back) == 1
        assert (back[0].key, back[0].entry_type, back[0].fields) == (e.key, e.entry_type, e.fields)


def test_cite_stores_source_form_and_bib_round_trips(tmp_path):
    db = str(tmp_path / "i.db")
    conn = store.connect(db)
    store.upsert_work(conn, {"doi": "10.1/x", "title": "R&D in a_b", "authors": ["Roe, R"],
                             "year": "2023", "url": "https://example.org/a_b"})
    conn.commit()
    conn.close()
    assert cli.main(["cite", "10.1/x", "--project", "p", "--bibkey", "k", "--db", db]) == 0
    conn = store.connect(db)
    data = json.loads(conn.execute("SELECT data_json FROM events WHERE kind='cited'").fetchone()[0])
    assert data["fields"]["title"] == r"R\&D in a\_b"
    out = tmp_path / "o.bib"
    assert cli.main(["bib", "--project", "p", "--out", str(out), "--db", db]) == 0
    assert _parsed(out.read_text())["k"][1]["title"] == r"R\&D in a\_b"
    assert r"{R\&D in a\_b}" in out.read_text()


def test_cite_and_bib_leave_url_doi_unescaped(tmp_path):
    db = str(tmp_path / "i.db")
    conn = store.connect(db)
    store.upsert_work(conn, {"doi": "10.1/x_y", "title": "T a_b", "authors": ["Roe, R"],
                             "year": "2023", "url": "https://example.org/a_b"})
    conn.commit()
    conn.close()
    assert cli.main(["cite", "10.1/x_y", "--project", "p", "--bibkey", "k", "--db", db]) == 0
    conn = store.connect(db)
    data = json.loads(conn.execute("SELECT data_json FROM events WHERE kind='cited'").fetchone()[0])
    assert data["fields"]["url"] == "https://example.org/a_b"
    assert data["fields"]["doi"] == "10.1/x_y"
    assert data["fields"]["title"] == r"T a\_b"
    out = tmp_path / "o.bib"
    assert cli.main(["bib", "--project", "p", "--out", str(out), "--db", db]) == 0
    text = out.read_text()
    assert "{https://example.org/a_b}" in text and "{10.1/x_y}" in text


def _import(db, bib, man=FIX / "ri_sample.tsv"):
    assert cli.main(["import-bib", str(bib), "--project", "p", "--manifest", str(man),
                     "--db", db]) == 0


def test_double_import_is_idempotent(tmp_path):
    db = str(tmp_path / "i.db")
    _import(db, FIX / "ri_sample.bib")
    first = _counts(db)
    conn = store.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM aliases WHERE scheme='url' AND "
                        "value='https://example.org/~a/b_c.pdf'").fetchone()[0] == 1
    conn.close()
    _import(db, FIX / "ri_sample.bib")
    assert _counts(db) == first
    # the alias-less entries did not spawn a second work or a maybe_same row
    assert first["maybe_same"] == 0


def test_reimport_with_one_changed_field_adds_exactly_one_event(tmp_path):
    db = str(tmp_path / "i.db")
    _import(db, FIX / "ri_sample.bib")
    before = _counts(db)
    changed = tmp_path / "c.bib"
    changed.write_text((FIX / "ri_sample.bib").read_text().replace(
        "Memory in Agents", "Memory in Agents, Revised"))
    _import(db, changed)
    after = _counts(db)
    assert after["events"] == before["events"] + 1
    assert {k: v for k, v in after.items() if k != "events"} == \
        {k: v for k, v in before.items() if k != "events"}
    conn = store.connect(db)
    assert conn.execute("SELECT kind FROM events ORDER BY event_id DESC LIMIT 1").fetchone()[0] == "cited"
    out = tmp_path / "o.bib"
    assert cli.main(["bib", "--project", "p", "--out", str(out), "--db", db]) == 0
    assert _parsed(out.read_text())["smith2024"][1]["title"] == "Memory in Agents, Revised"
