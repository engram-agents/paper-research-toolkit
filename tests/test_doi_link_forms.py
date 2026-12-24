"""DOI links without a scheme or on www.doi.org, and what an index made before they were read
as DOIs may hold: a work under the link as a `url` alias only."""

import itertools
import json
import re
import sys

import pytest

from bibtoolkit import _bibtex, _openalex
from research_index import bibio, cli, store
from research_index.identity import classify, expand, normalize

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


# ---- ascii only ----------------------------------------------------------------------

# Every non-ASCII character that Unicode case-insensitive matching treats as an ASCII letter.
_A_TO_Z = re.compile("[a-z]", re.IGNORECASE)
LOOKALIKES: dict[str, list[str]] = {}
for _c in map(chr, range(128, sys.maxunicode + 1)):
    if _A_TO_Z.fullmatch(_c):
        _letter = next(a for a in "abcdefghijklmnopqrstuvwxyz"
                       if re.fullmatch(a, _c, re.IGNORECASE))
        LOOKALIKES.setdefault(_letter, []).append(_c)


def _swapped(form, start, end):
    """`form` with one letter in [start, end) replaced by one of its lookalikes, every way."""
    return [form[:i] + c + form[i + 1:] for i in range(start, end)
            for c in LOOKALIKES.get(form[i].lower(), [])]


# form -> what it reads as; the second entry is the span that holds its prefix or host
ASCII_FORMS = {
    "https://www.doi.org/10.1234/x": ("https://www.doi.org/", [("doi", "10.1234/x")]),
    "dx.doi.org/10.1234/x": ("dx.doi.org/", [("doi", "10.1234/x")]),
    "doi:10.1234/x": ("doi:", [("doi", "10.1234/x")]),
    "https://arxiv.org/abs/2501.00003": ("arxiv.org", [("arxiv", "2501.00003")]),
    "arxiv:2501.00003": ("arxiv:", [("arxiv", "2501.00003")]),
}
LOOKALIKE_FORMS = [swap for form, (part, _) in ASCII_FORMS.items()
                   for swap in _swapped(form, form.index(part), form.index(part) + len(part))]

ARABIC_ONE = "\u0661"      # a digit to `\d`, unless the pattern is ASCII


def _with_arabic_digit(form):
    """`form` with one of its digits replaced by ARABIC_ONE, every way."""
    return [form[:i] + ARABIC_ONE + form[i + 1:] for i, ch in enumerate(form) if ch.isdigit()]


BARE_DIGIT_FORMS = _with_arabic_digit("2501.00003")
DIGIT_FORMS = BARE_DIGIT_FORMS + [
    swapped for form in ("arxiv:2501.00003", "https://arxiv.org/abs/2501.00003", "W123",
                         "10.48550/arXiv.2501.00003")
    for swapped in _with_arabic_digit(form)]


def test_the_lookalike_characters_were_found():
    assert LOOKALIKES and LOOKALIKE_FORMS and DIGIT_FORMS


@pytest.mark.parametrize("form", LOOKALIKE_FORMS, ids=ascii)
def test_a_lookalike_letter_in_a_prefix_or_host_gives_no_doi_or_arxiv_id(form):
    assert [a for a in classify(form) if a[0] in ("doi", "arxiv")] == []


# A replaced last digit leaves a shorter id in some forms, as any trailing non-digit does.
@pytest.mark.parametrize("form", DIGIT_FORMS, ids=ascii)
def test_no_arxiv_or_openalex_alias_holds_a_non_ascii_digit(form):
    aliases = classify(form) + expand("arxiv", form) + expand("openalex", form)
    assert [v for s, v in aliases if s in ("arxiv", "openalex") and not v.isascii()] == []


@pytest.mark.parametrize("form", BARE_DIGIT_FORMS, ids=ascii)
def test_a_bare_id_with_a_non_ascii_digit_is_not_classified(form):
    assert classify(form) == []


@pytest.mark.parametrize("form", _swapped("https://example.org/p", 0, len("https")), ids=ascii)
def test_a_lookalike_letter_in_the_scheme_is_no_url(form):
    assert classify(form) == []


@pytest.mark.parametrize("form", ASCII_FORMS, ids=ascii)
def test_the_ascii_spellings_read_as_before_in_either_case(form):
    assert classify(form.lower()) == classify(form.upper()) == ASCII_FORMS[form][1]


# ---- a trailing slash ----------------------------------------------------------------

SLASH_LINKS = [f"{scheme}{host}/10.7777/abc{slashes}"
               for scheme, host, slashes in itertools.product(
                   ("", "http://", "https://"),
                   ("doi.org", "dx.doi.org", "www.doi.org"),
                   ("/", "//"))]


@pytest.mark.parametrize("form", SLASH_LINKS)
def test_a_doi_read_from_a_link_has_no_trailing_slash(form):
    assert classify(form) == [("doi", "10.7777/abc")]
    assert normalize("doi", form) == "10.7777/abc"
    assert _openalex.normalize_seed(form) == _openalex.normalize_seed("10.7777/abc")


@pytest.mark.parametrize("form", [
    "doi.org/10.48550/arXiv.2501.13956/", "https://www.doi.org/10.48550/arXiv.2501.13956//",
])
def test_arxiv_doi_link_with_a_trailing_slash_still_gives_the_arxiv_id(form):
    assert classify(form) == [("doi", "10.48550/arxiv.2501.13956"), ("arxiv", "2501.13956")]


@pytest.mark.parametrize("form", ["10.7777/abc/", "doi:10.7777/abc/", "DOI: 10.7777/abc/"])
def test_a_bare_or_prefixed_doi_keeps_its_slash(form):
    assert classify(form) == [("doi", "10.7777/abc/")]
    assert normalize("doi", form) == "10.7777/abc/"


@pytest.mark.parametrize("form", ["https://doi.org/10.1234/", "www.doi.org/10.1234//"])
def test_a_link_with_a_registrant_and_nothing_after_it_is_no_doi(form):
    assert [a for a in classify(form) if a[0] in STRONG] == []
    assert normalize("doi", form) == ""
    with pytest.raises(_openalex.OpenAlexError):
        _openalex.normalize_seed(form)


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


@pytest.mark.parametrize("holds_url", [False, True], ids=["doi-only", "doi-and-url"])
def test_a_slashed_link_finds_a_slashed_doi_only_through_a_stored_url(tmp_path, holds_url):
    conn = _conn(tmp_path)
    link = "https://doi.org/10.7777/abc/"
    url = [("url", "https://doi.org/10.7777/abc")] if holds_url else []
    a = _work(conn, "A", ("doi", "10.7777/abc/"), *url)
    assert store.find_work(conn, link) == (a if holds_url else None)
    assert store.find_work(conn, "10.7777/abc/") == a
    assert store.find_work(conn, str(a)) == a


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
    item = lambda w, url, doi, status, *others: {
        "work_id": w, "url": url, "doi": doi, "status": status, "other_work_ids": list(others)}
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
         ",".join(map(str, i["other_work_ids"])) or "-"]
        for i in expected["items"]]
    assert lines[-1] == "url aliases read: 7; items: 4"


def test_alias_check_with_nothing_to_report_still_says_what_it_read(tmp_path, capsys):
    conn = _conn(tmp_path)
    _work(conn, "A", ("url", "https://example.org/paper"))
    assert _run(capsys, tmp_path / "i.db") == (0, "url aliases read: 1; items: 0\n")
    code, out = _run(capsys, tmp_path / "i.db", "--json")
    assert (code, json.loads(out)) == (0, {"url_aliases": 1, "items": []})


ARXIV_DOI_LINK = "https://www.doi.org/10.48550/arXiv.2501.00003"


def _arxiv_item(work_id, *others):
    return {"work_id": work_id, "url": ARXIV_DOI_LINK, "doi": "10.48550/arxiv.2501.00003",
            "status": "other-work", "other_work_ids": list(others)}


@pytest.mark.parametrize("own", [(), (("arxiv", "2501.00004"),)], ids=["url-only", "own-arxiv"])
def test_alias_check_sees_the_arxiv_id_an_arxiv_doi_link_implies(tmp_path, own):
    conn = _conn(tmp_path)
    first = _work(conn, "1", ("arxiv", "2501.00003"))
    second = _work(conn, "2", ("url", ARXIV_DOI_LINK), *own)
    assert store.alias_check(conn)["items"] == [_arxiv_item(second, first)]


def test_alias_check_reports_another_owner_even_when_the_work_holds_the_doi(tmp_path):
    conn = _conn(tmp_path)
    checked = _work(conn, "checked", ("url", ARXIV_DOI_LINK),
                    ("doi", "10.48550/arxiv.2501.00003"))
    other = _work(conn, "arxiv owner", ("arxiv", "2501.00003"))
    assert store.alias_check(conn)["items"] == [_arxiv_item(checked, other)]


def test_alias_check_lists_every_other_owner_sorted_and_once(tmp_path, capsys):
    conn = _conn(tmp_path)
    checked = _work(conn, "checked", ("url", ARXIV_DOI_LINK))
    # the doi owner gets the larger id, so the order is not the order of the lookups
    by_arxiv = _work(conn, "arxiv owner", ("arxiv", "2501.00003"))
    by_doi = _work(conn, "doi owner", ("doi", "10.48550/arxiv.2501.00003"))
    assert store.alias_check(conn)["items"] == [_arxiv_item(checked, by_arxiv, by_doi)]
    _, out = _run(capsys, tmp_path / "i.db")
    assert out.splitlines()[0].split("\t")[-1] == f"{by_arxiv},{by_doi}"


def test_alias_check_names_a_work_that_owns_both_ids_once(tmp_path):
    conn = _conn(tmp_path)
    checked = _work(conn, "checked", ("url", ARXIV_DOI_LINK))
    both = _work(conn, "owner", ("doi", "10.48550/arxiv.2501.00003"), ("arxiv", "2501.00003"))
    assert store.alias_check(conn)["items"] == [_arxiv_item(checked, both)]


def test_alias_check_reports_a_work_left_with_a_slashed_doi(tmp_path):
    conn = _conn(tmp_path)
    a = _work(conn, "A", ("doi", "10.7777/abc/"), ("url", "https://doi.org/10.7777/abc"))
    assert store.alias_check(conn)["items"] == [
        {"work_id": a, "url": "https://doi.org/10.7777/abc", "doi": "10.7777/abc",
         "status": "second-doi", "other_work_ids": []}]


def test_alias_check_text_keeps_a_url_with_a_tab_or_line_break_on_one_line(tmp_path, capsys):
    conn = _conn(tmp_path)
    url = "https://www.doi.org/10.6/a\tb\r\nc"
    a = _work(conn, "A", ("url", url))
    _, out = _run(capsys, tmp_path / "i.db")
    assert out == (f"{a}\thttps://www.doi.org/10.6/a b  c\t10.6/a b  c\tnew-doi\t-\n"
                   "url aliases read: 1; items: 1\n")
    _, out = _run(capsys, tmp_path / "i.db", "--json")
    assert json.loads(out)["items"][0]["url"] == url


# ---- what a re-import does to an index the old code left ---------------------------------

def _cited_work(conn, key, fields, *aliases):
    """A work as an earlier import left it: its alias rows and the `cited` event."""
    wid = _work(conn, key, *aliases)
    store.add_event(conn, wid, "cited",
                    {"project": "p", "bibkey": key, "entry_type": "misc", "fields": fields},
                    "t", "r")
    conn.commit()
    return wid


def _bib_of(**entries):
    return "".join("@misc{%s,\n%s}\n" % (key, "".join(
        "  %s = {%s},\n" % kv for kv in fields.items())) for key, fields in entries.items())


def _import(conn, bib):
    return bibio.import_bib(conn, bib, "p", None, "t", "r2")


A_FIELDS = {"title": "A", "doi": DOI}
B_FIELDS = {"title": "B", "eprint": "2501.00009", "archiveprefix": "arXiv", "url": WWW}


def test_reimport_is_refused_when_an_entry_now_names_two_works(tmp_path):
    conn = _conn(tmp_path)
    _cited_work(conn, "a", A_FIELDS, ("doi", DOI))
    _cited_work(conn, "b", B_FIELDS, ("arxiv", "2501.00009"), ("url", WWW))
    before = _tables(conn)
    with pytest.raises(store.IdentityConflict):
        _import(conn, _bib_of(a=A_FIELDS, b=B_FIELDS))
    assert _tables(conn) == before


def test_reimport_moves_a_url_only_bibkey_and_leaves_the_read_event(tmp_path):
    conn = _conn(tmp_path)
    b_fields = {"title": "B", "url": WWW}
    a = _cited_work(conn, "a", A_FIELDS, ("doi", DOI))
    b = _cited_work(conn, "b", b_fields, ("url", WWW))
    store.add_event(conn, b, "read", {"depth": "full"}, "t", "r")
    conn.commit()
    res = _import(conn, _bib_of(a=A_FIELDS, b=b_fields))
    assert bibio.current_citations(conn, "p")["b"][0] == a
    assert any(f"'b' moved from work {b} to work {a}" in w for w in res["warnings"])
    assert [w for w, in conn.execute("SELECT work_id FROM events WHERE kind='read'")] == [b]


def test_reimport_refusal_from_a_doi_field_is_invisible_to_alias_check(tmp_path):
    conn = _conn(tmp_path)
    a_fields = {"title": "A", "eprint": "2501.00009", "archiveprefix": "arXiv",
                "doi": "www.doi.org/10.5555/q"}
    c_fields = {"title": "C", "doi": "10.5555/q"}
    _cited_work(conn, "a", a_fields, ("arxiv", "2501.00009"))
    _cited_work(conn, "c", c_fields, ("doi", "10.5555/q"))
    assert store.alias_check(conn)["items"] == []
    before = _tables(conn)
    with pytest.raises(store.IdentityConflict):
        _import(conn, _bib_of(a=a_fields, c=c_fields))
    assert _tables(conn) == before


@pytest.mark.parametrize("field", ["url", "doi"])
def test_reimport_of_a_slashed_link_moves_the_bibkey_to_a_new_work(tmp_path, field):
    conn = _conn(tmp_path)
    fields = {"title": "A", field: "https://doi.org/10.7777/abc/"}
    aliases = [("doi", "10.7777/abc/")]
    if field == "url":          # the old code also kept the link, without the slash
        aliases.append(("url", "https://doi.org/10.7777/abc"))
    old = _cited_work(conn, "a", fields, *aliases)
    store.add_event(conn, old, "read", {"depth": "full"}, "t", "r")
    conn.commit()
    res = _import(conn, _bib_of(a=fields))
    new = bibio.current_citations(conn, "p")["a"][0]
    assert new != old
    assert conn.execute("SELECT work_id FROM aliases WHERE scheme='doi' AND value=?",
                        ("10.7777/abc",)).fetchall() == [(new,)]
    assert any(f"'a' moved from work {old} to work {new}" in w for w in res["warnings"])
    assert [w for w, in conn.execute("SELECT work_id FROM events WHERE kind='read'")] == [old]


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
