"""Review fold (round 4): bibkey fallback scope, DOI/url validity, duplicate keys, cite collision."""

import pytest

from research_index import cli, identity, store

pytestmark = pytest.mark.usefixtures("ri_env")


def _counts(db):
    conn = store.connect(db)
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("works", "aliases", "events", "maybe_same")}


def _bib(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


def _entry(key, title, **fields):
    body = "".join(f"  {k} = {{{v}}},\n" for k, v in fields.items())
    return f"@misc{{{key},\n  title = {{{title}}},\n{body}}}\n\n"


def _bibout(tmp_path, db):
    out = tmp_path / "o.bib"
    assert cli.main(["bib", "--project", "p", "--out", str(out), "--db", db]) == 0
    return out.read_text()


# --- B1 -------------------------------------------------------------------

def test_reused_key_with_new_doi_is_a_new_work(tmp_path, capsys):
    db = str(tmp_path / "i.db")
    man = _bib(tmp_path, "m.tsv", "evidence_id\tbibkey\turl\ttitle\nev_x\tK\t\t\n")
    first = _bib(tmp_path, "a.bib", _entry("K", "First Paper", doi="10.1/a"))
    second = _bib(tmp_path, "b.bib", _entry("K", "Second Paper", doi="10.1/b"))
    assert cli.main(["import-bib", first, "--project", "p", "--manifest", man, "--db", db]) == 0
    capsys.readouterr()
    assert cli.main(["import-bib", second, "--project", "p", "--manifest", man, "--db", db]) == 0
    err = capsys.readouterr().err
    assert "'K'" in err and "work 1" in err and "work 2" in err
    assert _counts(db)["works"] == 2
    text = _bibout(tmp_path, db)
    assert text.count("@misc{K,") == 1 and "Second Paper" in text and "First Paper" not in text
    out = tmp_path / "o.tsv"
    assert cli.main(["manifest", "--project", "p", "--out", str(out), "--db", db]) == 0
    rows = [l for l in out.read_text().splitlines()[1:] if l]
    assert len(rows) == 1 and rows[0].startswith("ev_x\tK\t")
    # and re-importing the second file again changes nothing
    before = _counts(db)
    assert cli.main(["import-bib", second, "--project", "p", "--manifest", man, "--db", db]) == 0
    assert _counts(db) == before


def test_aliasless_entry_still_reimports_idempotently(tmp_path):
    db = str(tmp_path / "i.db")
    bib = _bib(tmp_path, "a.bib", _entry("K", "No Ids Here"))
    assert cli.main(["import-bib", bib, "--project", "p", "--db", db]) == 0
    first = _counts(db)
    assert cli.main(["import-bib", bib, "--project", "p", "--db", db]) == 0
    assert _counts(db) == first and first["works"] == 1


# --- S1 -------------------------------------------------------------------

def test_normalize_doi_rejects_non_dois():
    for bad in ("N/A", "n/a", "none", "10.1234", "doi:abc", "https://doi.org/xyz/abc", "10/abc"):
        assert identity.normalize("doi", bad) == ""
    assert identity.normalize("doi", "doi:10.1/X") == "10.1/x"
    assert identity.aliases_of_record({"doi": "N/A"}) == []


def test_placeholder_dois_do_not_merge_and_are_warned(tmp_path, capsys):
    db = str(tmp_path / "i.db")
    bib = _bib(tmp_path, "a.bib", _entry("a1", "Alpha One", doi="N/A") +
               _entry("b1", "Beta Two", doi="n/a"))
    assert cli.main(["import-bib", bib, "--project", "p", "--db", db]) == 0
    err = capsys.readouterr().err
    assert err.count("N/A") == 1 and err.count("n/a") == 1 and "a1" in err and "b1" in err
    assert _counts(db)["works"] == 2
    conn = store.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM aliases WHERE scheme='doi'").fetchone()[0] == 0


# --- S2 -------------------------------------------------------------------

def test_duplicate_bibkey_in_file_refuses_whole_import(tmp_path, capsys):
    db = str(tmp_path / "i.db")
    store.connect(db).close()
    before = _counts(db)
    bib = _bib(tmp_path, "d.bib", _entry("ok1", "Fine", doi="10.1/f") +
               _entry("dup", "One", doi="10.1/a") + _entry("dup", "Two", doi="10.1/b"))
    assert cli.main(["import-bib", bib, "--project", "p", "--db", db]) != 0
    assert "dup" in capsys.readouterr().err
    assert _counts(db) == before


# --- S3 -------------------------------------------------------------------

def test_normalize_url_needs_a_path():
    for root in ("https://example.org", "https://example.org/", "https://example.org/?a=1",
                 "https://example.org/#top"):
        assert identity.normalize("url", root) == ""
    assert identity.normalize("url", "https://x.org/a/") == "https://x.org/a"


def test_site_root_urls_do_not_merge(tmp_path):
    db = str(tmp_path / "i.db")
    bib = _bib(tmp_path, "u.bib", _entry("a1", "Alpha One", url="https://example.org/") +
               _entry("b1", "Beta Two", url="https://example.org"))
    assert cli.main(["import-bib", bib, "--project", "p", "--db", db]) == 0
    assert _counts(db)["works"] == 2
    conn = store.connect(db)
    assert conn.execute("SELECT url FROM works ORDER BY work_id").fetchall() == \
        [("https://example.org/",), ("https://example.org",)]


# --- S4 -------------------------------------------------------------------

def test_cite_bibkey_collision_refused(tmp_path, capsys):
    db = str(tmp_path / "i.db")
    conn = store.connect(db)
    store.upsert_work(conn, {"doi": "10.1/a", "title": "A"})
    store.upsert_work(conn, {"doi": "10.1/b", "title": "B"})
    conn.commit()
    conn.close()
    assert cli.main(["cite", "10.1/a", "--project", "p", "--bibkey", "k", "--db", db]) == 0
    before = _counts(db)
    capsys.readouterr()
    assert cli.main(["cite", "10.1/b", "--project", "p", "--bibkey", "k", "--db", db]) != 0
    err = capsys.readouterr().err
    assert "work 1" in err and "work 2" in err and "'k'" in err
    assert _counts(db) == before
    # the same work may re-cite its own key, and another project may reuse the key
    assert cli.main(["cite", "10.1/a", "--project", "p", "--bibkey", "k", "--db", db]) == 0
    assert cli.main(["cite", "10.1/b", "--project", "q", "--bibkey", "k", "--db", db]) == 0


# --- N1 -------------------------------------------------------------------

def test_arxiv_ids_are_anchored():
    for bad in ("2501.123456", "12501.13956", "arXiv:2501.123456", "2501.13956.5",
                "https://arxiv.org/abs/2501.123456"):
        assert identity.normalize("arxiv", bad) == "", bad
    for good in ("2501.13956", "2501.1395", "arXiv:2501.13956v2 [cs.AI]",
                 "https://arxiv.org/abs/2501.13956v2"):
        assert identity.normalize("arxiv", good) in ("2501.13956", "2501.1395")
    assert identity.classify("2501.123456") == []
