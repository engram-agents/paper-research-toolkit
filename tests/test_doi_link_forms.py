"""DOI links without a scheme or on www.doi.org, and what an index made before they were read
as DOIs may hold: a work under the link as a `url` alias only."""

import itertools
import json

import pytest

from bibtoolkit import _bibtex, _openalex
from research_index import bibio, cli, store
from research_index.identity import classify, normalize

pytestmark = pytest.mark.usefixtures("ri_env")

DOI = "10.1234/xyz"
WWW = f"https://www.doi.org/{DOI}"
SCHEMELESS = f"doi.org/{DOI}"
STRONG = ("doi", "arxiv", "openalex")


# ---- the grammar ---------------------------------------------------------------------

LINK_FORMS = [case(f"{scheme}{host}/{DOI}")
              for scheme, host, case in itertools.product(
                  ("", "http://", "https://"),
                  ("doi.org", "dx.doi.org", "www.doi.org"),
                  (str.lower, str.upper))]


@pytest.mark.parametrize("form", LINK_FORMS)
def test_doi_link_form_is_read_as_the_doi(form):
    assert classify(form) == [("doi", DOI)]
    assert normalize("doi", form) == DOI
    assert _openalex.normalize_seed(form) == _openalex.normalize_seed(DOI)


@pytest.mark.parametrize("form", [
    "www.doi.org/10.48550/arXiv.2501.13956", "doi.org/10.48550/arXiv.2501.13956",
    "https://www.doi.org/10.48550/arXiv.2501.13956",
])
def test_arxiv_doi_link_yields_doi_then_arxiv(form):
    assert classify(form) == [("doi", "10.48550/arxiv.2501.13956"), ("arxiv", "2501.13956")]


@pytest.mark.parametrize("form", [
    "https://evil.com/doi.org/10.1234/x", "evil.com/doi.org/10.1234/x",
    "https://notdoi.org/10.1234/xyz", "notdoi.org/10.1234/xyz",
    "https://doi.org.evil.com/10.1234/xyz", "doi.org.evil.com/10.1234/xyz",
    "www.dx.doi.org/10.1234/xyz", "xwww.doi.org/10.1234/xyz",
    "https://evil.com/?u=https://doi.org/10.1234/xyz", "ftp://doi.org/10.1234/xyz",
    "//doi.org/10.1234/xyz", "doi.org/not-a-doi", "www.doi.org/", "doi.org",
    "wwwXdoi.org/10.1234/xyz", "doiXorg/10.1234/xyz",
])
def test_lookalike_link_is_no_strong_alias(form):
    assert [a for a in classify(form) if a[0] in STRONG] == []
    with pytest.raises(_openalex.OpenAlexError):
        _openalex.normalize_seed(form)


@pytest.mark.parametrize("form", [
    "10.1234/a/doi.org/b", "https://doi.org/10.1234/a/doi.org/b",
])
def test_a_doi_suffix_that_names_the_host_is_kept_whole(form):
    assert classify(form) == [("doi", "10.1234/a/doi.org/b")]


# ---- looking a work up ---------------------------------------------------------------

def _conn(tmp_path, name="i.db"):
    return store.connect(str(tmp_path / name))


def _work(conn, title, *aliases):
    """A work holding exactly these alias rows, inserted directly: an older version could
    leave rows that `upsert_work` no longer writes."""
    wid = conn.execute("INSERT INTO works (title) VALUES (?)", (title,)).lastrowid
    for scheme, value in aliases:
        conn.execute("INSERT INTO aliases VALUES (?,?,?)", (scheme, value, wid))
    conn.commit()
    return wid


@pytest.mark.parametrize("stored", [WWW, SCHEMELESS])
def test_find_work_reaches_a_work_that_holds_the_link_only_as_a_url(tmp_path, stored):
    conn = _conn(tmp_path)
    a = _work(conn, "A", ("url", stored))
    assert store.find_work(conn, stored) == a
    assert store.find_work(conn, f"  {stored}/  ") == a      # the url alias is normalized


def test_find_work_prefers_the_strong_alias_over_the_url(tmp_path):
    conn = _conn(tmp_path)
    _work(conn, "A", ("url", WWW))
    b = _work(conn, "B", ("doi", DOI))
    assert store.find_work(conn, WWW) == b


def test_find_work_still_reads_digits_as_a_work_id_and_misses_words(tmp_path):
    conn = _conn(tmp_path)
    a = _work(conn, "A", ("url", WWW), ("url", "999"))
    assert store.find_work(conn, str(a)) == a
    assert store.find_work(conn, "999") is None
    assert store.find_work(conn, "retrieval") is None
    assert store.find_work(conn, "") is None


# ---- ri alias-check ------------------------------------------------------------------

def _mixed_index(conn):
    """One url alias per status, plus url aliases that must not be reported."""
    other = _work(conn, "other-work holder", ("url", "https://www.doi.org/10.1/taken"))
    holder = _work(conn, "holds the doi", ("doi", "10.1/taken"))
    second = _work(conn, "second-doi", ("doi", "10.2/own"),
                   ("url", "https://www.doi.org/10.2/b"), ("url", "doi.org/10.2/a"))
    new = _work(conn, "new-doi", ("url", "https://www.doi.org/10.3/NEW"),
                ("openalex", "W7"))
    _work(conn, "already has it", ("doi", "10.4/fine"), ("url", "doi.org/10.4/fine"))
    _work(conn, "not a doi", ("url", "https://example.org/paper"),
          ("url", "https://evil.com/doi.org/10.5/x"))
    conn.execute("INSERT INTO maybe_same VALUES (?,?,?)", (other, holder, "shared url"))
    store.add_event(conn, new, "read", {"depth": "full"}, "t", "r")
    conn.commit()
    item = lambda w, url, doi, status, o=None: {
        "work_id": w, "url": url, "doi": doi, "status": status, "other_work_id": o}
    return {"url_aliases": 7, "items": [
        item(other, "https://www.doi.org/10.1/taken", "10.1/taken", "other-work", holder),
        item(second, "doi.org/10.2/a", "10.2/a", "second-doi"),
        item(second, "https://www.doi.org/10.2/b", "10.2/b", "second-doi"),
        item(new, "https://www.doi.org/10.3/NEW", "10.3/new", "new-doi"),
    ]}


def _tables(conn):
    return {t: conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()
            for t in ("works", "aliases", "events", "maybe_same")}


def _run(capsys, db, *flags):
    code = cli.main(["alias-check", "--db", str(db), *flags])
    return code, capsys.readouterr().out


def test_alias_check_reports_each_status_in_order(tmp_path):
    conn = _conn(tmp_path)
    expected = _mixed_index(conn)
    assert store.alias_check(conn) == expected


def test_alias_check_json_prints_the_report_and_writes_no_row(tmp_path, capsys):
    conn = _conn(tmp_path)
    expected = _mixed_index(conn)
    before = _tables(conn)
    code, out = _run(capsys, tmp_path / "i.db", "--json")
    assert code == 0
    assert json.loads(out) == expected
    assert _tables(conn) == before


def test_alias_check_text_has_a_line_per_item_and_a_summary(tmp_path, capsys):
    conn = _conn(tmp_path)
    expected = _mixed_index(conn)
    code, out = _run(capsys, tmp_path / "i.db")
    assert code == 0
    lines = out.splitlines()
    assert [line.split("\t") for line in lines[:-1]] == [
        [str(i["work_id"]), i["url"], i["doi"], i["status"],
         "-" if i["other_work_id"] is None else str(i["other_work_id"])]
        for i in expected["items"]]
    assert lines[-1] == "url aliases read: 7; items: 4"


def test_alias_check_with_nothing_to_report_still_says_what_it_read(tmp_path, capsys):
    conn = _conn(tmp_path)
    _work(conn, "A", ("url", "https://example.org/paper"))
    assert _run(capsys, tmp_path / "i.db") == (0, "url aliases read: 1; items: 0\n")
    code, out = _run(capsys, tmp_path / "i.db", "--json")
    assert (code, json.loads(out)) == (0, {"url_aliases": 1, "items": []})


# ---- what an upsert does to such a work ----------------------------------------------

def _record_of_link_entry():
    [entry] = _bibtex.parse_bib("@misc{k,\n  title = {T},\n  url = {%s},\n}\n" % WWW)
    return bibio.record_from_entry(entry)


def test_upsert_of_the_link_lands_on_the_url_only_work_and_adds_the_doi(tmp_path):
    conn = _conn(tmp_path)
    a = _work(conn, "A", ("url", WWW))
    assert store.upsert_work(conn, _record_of_link_entry()) == a
    assert conn.execute("SELECT work_id FROM aliases WHERE scheme='doi' AND value=?",
                        (DOI,)).fetchall() == [(a,)]


def test_upsert_of_the_link_beside_a_strong_id_makes_a_second_work(tmp_path):
    conn = _conn(tmp_path)
    a = _work(conn, "A", ("url", WWW), ("openalex", "W1"))
    b = store.upsert_work(conn, _record_of_link_entry())
    assert b != a
    assert conn.execute("SELECT work_a, work_b FROM maybe_same").fetchall() == [(a, b)]
