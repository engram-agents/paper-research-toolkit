"""Source form must not leak into plain-text outputs (manifest, works table, ri cite)."""

import json

import pytest

from bibtoolkit import _bibtex
from research_index import bibio, cli, store

pytestmark = pytest.mark.usefixtures("ri_env")

HEADER = "evidence_id\tbibkey\turl\ttitle"

BIB = r"""@misc{pa2025,
  author = {G{\"o}del, Kurt and Clark \& Chalmers},
  title  = {A \& B {GPT}},
  year   = {2025},
  eprint = {2501.00001},
  archivePrefix = {arXiv},
  url    = {https://arxiv.org/abs/2501.00001},
}

@article{pb2024,
  author = {Roe, Rae},
  title  = {Second Paper},
  year   = {2024},
  doi    = {10.1/second},
}
"""


def _manifest(rows):
    return HEADER + "\n" + "".join("\t".join(r) + "\n" for r in rows)


def _setup(tmp_path, rows, bib=BIB, project="p"):
    db = str(tmp_path / "i.db")
    b, m = tmp_path / "in.bib", tmp_path / "in.tsv"
    b.write_text(bib)
    m.write_text(_manifest(rows))
    assert cli.main(["import-bib", str(b), "--project", project, "--manifest", str(m),
                     "--db", db]) == 0
    return db, b, m


def _import(db, b, m, project="p"):
    assert cli.main(["import-bib", str(b), "--project", project, "--manifest", str(m),
                     "--db", db]) == 0


def _rows(db, project="p"):
    conn = store.connect(db)
    try:
        return bibio.manifest_rows(conn, project)
    finally:
        conn.close()


def _rendered_rows(db, tmp_path, project="p"):
    out = tmp_path / "o.tsv"
    assert cli.main(["manifest", "--project", project, "--out", str(out), "--db", db]) == 0
    lines = out.read_text().splitlines()
    assert lines[0] == HEADER
    return [tuple(l.split("\t")) for l in lines[1:]]


def _n_linked(db):
    conn = store.connect(db)
    try:
        return conn.execute("SELECT COUNT(*) FROM events WHERE kind='linked'").fetchone()[0]
    finally:
        conn.close()


def _entry(text, key):
    return {e.key: e for e in _bibtex.parse_bib(text)}[key]


# ---- M1: a manifest row keeps its own data --------------------------------------------------

def test_two_rows_for_one_paper_keep_their_own_urls(tmp_path):
    rows = [("ref_1", "pa2025", "https://arxiv.org/abs/2501.00001", "A and B"),
            ("ref_2", "pa2025", "https://arxiv.org/html/2501.00001v1", "A and B")]
    db, _, _ = _setup(tmp_path, rows)
    assert _rendered_rows(db, tmp_path) == sorted(rows, key=lambda r: (r[1], r[0]))


def test_row_title_that_differs_from_the_bib_title_is_kept(tmp_path):
    rows = [("ref_1", "pa2025", "https://arxiv.org/abs/2501.00001", "Evidence heading text")]
    db, _, _ = _setup(tmp_path, rows)
    assert _rendered_rows(db, tmp_path) == rows


def test_ampersand_in_manifest_title_comes_back_bare(tmp_path):
    rows = [("ref_1", "pa2025", "https://arxiv.org/abs/2501.00001", "Clark & Chalmers")]
    db, _, _ = _setup(tmp_path, rows)
    out = _rendered_rows(db, tmp_path)
    assert out == rows
    assert "\\&" not in out[0][3]


def test_ri_link_with_project_renders_plain_title_not_bib_source_form(tmp_path):
    db, _, _ = _setup(tmp_path, [])
    assert cli.main(["link", "2501.00001", "ref_9", "--project", "p", "--db", db]) == 0
    out = _rendered_rows(db, tmp_path)
    assert out == [("ref_9", "pa2025", "https://arxiv.org/abs/2501.00001", "A & B GPT")]


def test_double_import_writes_nothing_and_stats_are_identical(tmp_path, capsys):
    rows = [("ref_1", "pa2025", "https://arxiv.org/abs/2501.00001", "A and B"),
            ("ref_2", "pa2025", "https://arxiv.org/html/2501.00001v1", "A and B"),
            ("ref_3", "pb2024", "", "Second Paper")]
    db, b, m = _setup(tmp_path, rows)
    capsys.readouterr()
    assert cli.main(["stats", "--json", "--db", db]) == 0
    before = capsys.readouterr().out
    assert json.loads(before)["events"]["linked"] == 3
    _import(db, b, m)
    capsys.readouterr()
    assert cli.main(["stats", "--json", "--db", db]) == 0
    assert capsys.readouterr().out == before


def test_changed_row_url_adds_exactly_one_linked_event_and_renders(tmp_path):
    rows = [("ref_1", "pa2025", "https://arxiv.org/abs/2501.00001", "A and B"),
            ("ref_2", "pa2025", "https://arxiv.org/html/2501.00001v1", "A and B")]
    db, b, m = _setup(tmp_path, rows)
    n = _n_linked(db)
    changed = [rows[0], ("ref_2", "pa2025", "https://arxiv.org/pdf/2501.00001v2", "A and B")]
    m.write_text(_manifest(changed))
    _import(db, b, m)
    assert _n_linked(db) == n + 1
    assert _rendered_rows(db, tmp_path) == changed


def test_changed_row_title_adds_exactly_one_linked_event(tmp_path):
    rows = [("ref_1", "pa2025", "https://arxiv.org/abs/2501.00001", "Old heading")]
    db, b, m = _setup(tmp_path, rows)
    n = _n_linked(db)
    m.write_text(_manifest([("ref_1", "pa2025", rows[0][2], "New heading")]))
    _import(db, b, m)
    assert _n_linked(db) == n + 1
    assert _rendered_rows(db, tmp_path)[0][3] == "New heading"


def test_linked_event_stores_row_data_verbatim(tmp_path):
    rows = [("ref_1", "pa2025", "https://arxiv.org/abs/2501.00001", "Clark & Chalmers")]
    db, _, _ = _setup(tmp_path, rows)
    conn = store.connect(db)
    data = json.loads(conn.execute("SELECT data_json FROM events WHERE kind='linked'").fetchone()[0])
    assert data == {"project": "p", "refs": ["ref_1"], "bibkey": "pa2025",
                    "url": "https://arxiv.org/abs/2501.00001", "title": "Clark & Chalmers"}


def test_ri_link_without_row_data_renders_from_works_table_as_plain_text(tmp_path):
    db, _, _ = _setup(tmp_path, [])
    assert cli.main(["link", "2501.00001", "ref_7", "--db", db]) == 0  # no project: every citing project
    out = _rendered_rows(db, tmp_path)
    assert out == [("ref_7", "pa2025", "https://arxiv.org/abs/2501.00001", "A & B GPT")]


def test_fallback_row_per_citing_bibkey(tmp_path):
    bib = BIB + "\n@misc{pa_alt,\n  title = {A \\& B {GPT}},\n  eprint = {2501.00001},\n" \
                "  archivePrefix = {arXiv},\n}\n"
    db, _, _ = _setup(tmp_path, [], bib=bib)
    assert cli.main(["link", "2501.00001", "ref_7", "--db", db]) == 0
    out = _rendered_rows(db, tmp_path)
    assert [r[:2] for r in out] == [("ref_7", "pa2025"), ("ref_7", "pa_alt")]


def test_two_bibkeys_of_one_work_under_one_evidence_id_keep_both_pairs(tmp_path):
    bib = BIB + "\n@misc{pa_alt,\n  title = {A \\& B {GPT}},\n  eprint = {2501.00001},\n" \
                "  archivePrefix = {arXiv},\n}\n"
    rows = [("ref_1", "pa2025", "https://arxiv.org/abs/2501.00001", "T1"),
            ("ref_1", "pa_alt", "https://arxiv.org/abs/2501.00001v2", "T2")]
    db, b, m = _setup(tmp_path, rows, bib=bib)
    assert _rendered_rows(db, tmp_path) == rows
    n = _n_linked(db)
    _import(db, b, m)
    assert _n_linked(db) == n


def test_row_naming_a_bibkey_that_no_longer_cites_the_work_falls_back_to_citing_keys(tmp_path):
    db = str(tmp_path / "i.db")
    conn = store.connect(db)
    wid = store.upsert_work(conn, {"doi": "10.1/x", "title": "T", "authors": [], "year": "2020",
                                   "url": ""})
    store.add_event(conn, wid, "cited", {"project": "p", "bibkey": "k1", "entry_type": "misc",
                                         "fields": {"title": "T"}})
    store.add_event(conn, wid, "linked", {"project": "p", "refs": ["ref_1"], "bibkey": "gone",
                                          "url": "http://x/u", "title": "own title"})
    conn.commit()
    conn.close()
    assert _rendered_rows(db, tmp_path) == [("ref_1", "k1", "http://x/u", "own title")]


def test_tab_and_newline_in_url_or_title_become_single_spaces(tmp_path):
    db = str(tmp_path / "i.db")
    conn = store.connect(db)
    wid = store.upsert_work(conn, {"doi": "10.1/x", "title": "T", "authors": [], "year": "2020",
                                   "url": ""})
    store.add_event(conn, wid, "cited", {"project": "p", "bibkey": "k", "entry_type": "misc",
                                         "fields": {"title": "T"}})
    store.add_event(conn, wid, "linked", {"project": "p", "refs": ["ref_1"], "bibkey": "k",
                                          "url": "http://x/a\tb\nc", "title": "t1\tt2\nt3"})
    conn.commit()
    conn.close()
    out = _rendered_rows(db, tmp_path)
    assert out == [("ref_1", "k", "http://x/a b c", "t1 t2 t3")]


# ---- M2: display metadata is plain text -----------------------------------------------------

def test_record_from_entry_unescapes_the_five_characters_and_keeps_other_sequences():
    e = _bibtex.parse_bib(
        "@misc{k,\n  title = {A \\& B {GPT} 50\\% a\\_b \\#1 \\$5},\n"
        "  author = {G{\\\"o}del, Kurt},\n  journal = {J \\& K},\n}\n")[0]
    rec = bibio.record_from_entry(e)
    assert rec["title"] == "A & B GPT 50% a_b #1 $5"
    assert rec["venue"] == "J & K"
    assert rec["authors"] == ['G\\"odel, Kurt']  # the stated bound: accents stay as written


def test_record_from_entry_unescapes_authors_and_leaves_url_untouched():
    e = _bibtex.parse_bib(
        "@misc{k,\n  author = {Clark \\& Chalmers and R\\_D},\n"
        "  url = {https://example.org/a\\_b},\n}\n")[0]
    rec = bibio.record_from_entry(e)
    assert rec["authors"] == ["Clark & Chalmers", "R_D"]
    assert rec["url"] == "https://example.org/a\\_b"


def test_works_table_holds_plain_text_after_import(tmp_path):
    db, _, _ = _setup(tmp_path, [])
    conn = store.connect(db)
    title, authors = conn.execute("SELECT title, authors_json FROM works WHERE title LIKE 'A%'"
                                  ).fetchone()
    assert title == "A & B GPT"
    assert json.loads(authors) == ['G\\"odel, Kurt', "Clark & Chalmers"]


# ---- M3: ri cite reuses source form ----------------------------------------------------------

def test_cite_of_a_bib_imported_work_copies_source_form_to_another_project(tmp_path):
    db, b, _ = _setup(tmp_path, [])
    wid = store.find_work(store.connect(db), "2501.00001")
    assert cli.main(["cite", str(wid), "--project", "second", "--db", db]) == 0
    out = tmp_path / "second.bib"
    assert cli.main(["bib", "--project", "second", "--out", str(out), "--db", db]) == 0
    src = _entry(b.read_text(), "pa2025")
    got = _entry(out.read_text(), "pa2025")  # default bibkey is the latest cited event's
    assert got.entry_type == src.entry_type
    assert got.fields == src.fields
    assert "textbackslash" not in out.read_text()
    assert r"G{\"o}del" in out.read_text()


def test_cite_bibkey_override_still_copies_source_form(tmp_path):
    db, b, _ = _setup(tmp_path, [])
    wid = store.find_work(store.connect(db), "2501.00001")
    assert cli.main(["cite", str(wid), "--project", "second", "--bibkey", "mine", "--db", db]) == 0
    out = tmp_path / "second.bib"
    assert cli.main(["bib", "--project", "second", "--out", str(out), "--db", db]) == 0
    assert _entry(out.read_text(), "mine").fields == _entry(b.read_text(), "pa2025").fields


def test_cite_copies_from_the_latest_cited_event(tmp_path):
    db, b, _ = _setup(tmp_path, [])
    changed = tmp_path / "c.bib"
    changed.write_text(b.read_text().replace("A \\& B {GPT}", "A \\& B {GPT} Revised"))
    assert cli.main(["import-bib", str(changed), "--project", "p", "--db", db]) == 0
    wid = store.find_work(store.connect(db), "2501.00001")
    assert cli.main(["cite", str(wid), "--project", "second", "--db", db]) == 0
    out = tmp_path / "second.bib"
    assert cli.main(["bib", "--project", "second", "--out", str(out), "--db", db]) == 0
    assert _entry(out.read_text(), "pa2025").fields["title"] == r"A \& B {GPT} Revised"


def test_cite_collision_refusal_still_applies_with_reused_form(tmp_path, capsys):
    db, _, _ = _setup(tmp_path, [])
    conn = store.connect(db)
    other = store.upsert_work(conn, {"doi": "10.1/other", "title": "Other", "authors": [],
                                     "year": "2020", "url": ""})
    conn.commit()
    conn.close()
    assert cli.main(["cite", str(other), "--project", "p", "--bibkey", "pa2025", "--db", db]) == 2
    assert "already cited" in capsys.readouterr().err
    c2 = store.connect(db)
    wid = store.find_work(c2, "2501.00001")
    store.add_event(c2, other, "cited", {"project": "second", "bibkey": "pa2025",
                                         "entry_type": "misc", "fields": {"title": "Other"}})
    c2.commit()
    c2.close()
    assert cli.main(["cite", str(wid), "--project", "second", "--db", db]) == 2
    assert "already cited" in capsys.readouterr().err


def test_cite_of_a_work_with_no_cited_event_escapes_plain_metadata_once(tmp_path):
    db = str(tmp_path / "i.db")
    conn = store.connect(db)
    store.upsert_work(conn, {"doi": "10.1/x", "title": "R&D in a_b", "authors": ["Roe, R"],
                             "year": "2023", "url": "https://example.org/a_b"})
    conn.commit()
    conn.close()
    assert cli.main(["cite", "10.1/x", "--project", "p", "--bibkey", "k", "--db", db]) == 0
    out = tmp_path / "o.bib"
    assert cli.main(["bib", "--project", "p", "--out", str(out), "--db", db]) == 0
    assert _entry(out.read_text(), "k").fields["title"] == r"R\&D in a\_b"
