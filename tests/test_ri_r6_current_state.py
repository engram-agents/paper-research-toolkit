"""Round 6: a manifest row is skipped only when the CURRENT effective state equals it;
a manifest line is one newline-terminated line; the "moved" warning names the links."""

import pytest

from research_index import bibio, cli, store

pytestmark = pytest.mark.usefixtures("ri_env")

HEADER = "evidence_id\tbibkey\turl\ttitle"
BIB = "@misc{k1,\n  title = {Paper A},\n  year = {2025},\n  doi = {10.1/a},\n}\n"


def _write_manifest(path, rows):
    path.write_text(HEADER + "\n" + "".join("\t".join(r) + "\n" for r in rows),
                    encoding="utf-8")


def _setup(tmp_path):
    db = str(tmp_path / "i.db")
    b = tmp_path / "in.bib"
    b.write_text(BIB, encoding="utf-8")
    return db, b


def _import(db, b, m, capsys=None):
    rc = cli.main(["import-bib", str(b), "--project", "p", "--manifest", str(m),
                   "--db", db])
    assert rc == 0


def _rows(db):
    conn = store.connect(db)
    try:
        return bibio.manifest_rows(conn, "p")
    finally:
        conn.close()


def _n_events(db, kind):
    conn = store.connect(db)
    try:
        return conn.execute("SELECT COUNT(*) FROM events WHERE kind=?", (kind,)).fetchone()[0]
    finally:
        conn.close()


def _manifest_file(tmp_path, name, url, title):
    m = tmp_path / name
    _write_manifest(m, [("ref_1", "k1", url, title)])
    return m


def test_b1_revert_restores_the_earlier_row(tmp_path):
    db, b = _setup(tmp_path)
    m1 = _manifest_file(tmp_path, "m1.tsv", "https://u/1", "T1")
    m2 = _manifest_file(tmp_path, "m2.tsv", "https://u/2", "T2")
    _import(db, b, m1)
    _import(db, b, m2)
    assert _rows(db) == [("ref_1", "k1", "https://u/2", "T2")]
    before = _n_events(db, "linked")
    _import(db, b, m1)
    assert _rows(db) == [("ref_1", "k1", "https://u/1", "T1")]
    assert _n_events(db, "linked") == before + 1
    # a further identical import writes nothing
    _import(db, b, m1)
    assert _rows(db) == [("ref_1", "k1", "https://u/1", "T1")]
    assert _n_events(db, "linked") == before + 1


def test_b1_revert_report_counts_a_real_write(tmp_path, capsys):
    db, b = _setup(tmp_path)
    m1 = _manifest_file(tmp_path, "m1.tsv", "https://u/1", "T1")
    m2 = _manifest_file(tmp_path, "m2.tsv", "https://u/2", "T2")
    _import(db, b, m1)
    _import(db, b, m2)
    conn = store.connect(db)
    try:
        # the reported link count after a revert matches what was written
        n0 = conn.execute("SELECT COUNT(*) FROM events WHERE kind='linked'").fetchone()[0]
        res = bibio.import_bib(conn, b.read_text(encoding="utf-8"), "p",
                               m1.read_text(encoding="utf-8"), "", "")
        n1 = conn.execute("SELECT COUNT(*) FROM events WHERE kind='linked'").fetchone()[0]
    finally:
        conn.close()
    assert n1 - n0 == 1 and res["links"] == 1


def test_b1_data_less_link_then_reimport_restores_file_values(tmp_path):
    db, b = _setup(tmp_path)
    m = _manifest_file(tmp_path, "m.tsv", "https://u/1", "Manifest title")
    _import(db, b, m)
    conn = store.connect(db)
    try:
        wid = conn.execute("SELECT work_id FROM events WHERE kind='cited'").fetchone()[0]
    finally:
        conn.close()
    assert cli.main(["link", str(wid), "ref_1", "--project", "p", "--db", db]) == 0
    assert _rows(db)[0][3] != "Manifest title"  # the data-less event took over
    before = _n_events(db, "linked")
    _import(db, b, m)
    assert _rows(db) == [("ref_1", "k1", "https://u/1", "Manifest title")]
    assert _n_events(db, "linked") == before + 1
    _import(db, b, m)
    assert _n_events(db, "linked") == before + 1


def test_b1_import_and_render_share_one_state_helper(tmp_path):
    """A row equal to the rendered state writes nothing, for whatever history led there."""
    db, b = _setup(tmp_path)
    m1 = _manifest_file(tmp_path, "m1.tsv", "https://u/1", "T1")
    m2 = _manifest_file(tmp_path, "m2.tsv", "https://u/2", "T2")
    for m in (m1, m2, m1, m2, m2, m1, m1):
        _import(db, b, m)
    expect = _rows(db)
    out = tmp_path / "o.tsv"
    assert cli.main(["manifest", "--project", "p", "--out", str(out), "--db", db]) == 0
    n = _n_events(db, "linked")
    _import(db, b, out)
    assert _n_events(db, "linked") == n
    assert _rows(db) == expect


def test_s1_unicode_line_separators_round_trip(tmp_path):
    """A title put into the works table by a path that skips `_plain` (as `ri add` does)
    renders, then `import-bib --manifest` accepts the rendered file, title unchanged."""
    db = str(tmp_path / "i.db")
    title = "a\u2028b\u0085c\x0cd\u2029e"
    conn = store.connect(db)
    try:
        wid = store.upsert_work(conn, {"doi": "10.1/a", "title": title, "year": "2025"})
        conn.commit()
    finally:
        conn.close()
    assert cli.main(["cite", str(wid), "--project", "p", "--bibkey", "k1", "--db", db]) == 0
    assert cli.main(["link", str(wid), "ref_1", "--project", "p", "--db", db]) == 0
    man, bib = tmp_path / "o.tsv", tmp_path / "o.bib"
    assert cli.main(["manifest", "--project", "p", "--out", str(man), "--db", db]) == 0
    assert cli.main(["bib", "--project", "p", "--out", str(bib), "--db", db]) == 0
    assert _rows(db)[0][3] == title
    db2 = str(tmp_path / "j.db")
    _import(db2, bib, man)
    assert _rows(db2) == [("ref_1", "k1", "", title)]


def test_s1_read_manifest_splits_on_newline_only_and_strips_one_cr():
    rows = bibio.read_manifest("evidence_id\tbibkey\turl\ttitle\r\nref_1\tk1\tu\tt\u2028x\r\n")
    assert rows == [(2, ["ref_1", "k1", "u", "t\u2028x"])]


def test_s2_moved_warning_names_both_works_and_the_links(tmp_path, capsys):
    db = str(tmp_path / "i.db")
    b = tmp_path / "in.bib"
    b.write_text("@misc{k1,\n  title = {Alias less},\n}\n", encoding="utf-8")
    m = tmp_path / "m.tsv"
    _write_manifest(m, [("ref_1", "k1", "", "")])
    _import(db, b, m)
    b.write_text("@misc{k1,\n  title = {Alias less},\n  doi = {10.1/new},\n}\n",
                 encoding="utf-8")
    capsys.readouterr()
    _import(db, b, m)
    err = capsys.readouterr().err
    line = next(ln for ln in err.splitlines() if "moved" in ln)
    conn = store.connect(db)
    try:
        ids = sorted({r[0] for r in conn.execute("SELECT work_id FROM events WHERE kind='cited'")})
    finally:
        conn.close()
    assert len(ids) == 2
    assert all(f"work {i}" in line for i in ids)
    assert "link" in line.lower() and "re-import" in line.lower()
