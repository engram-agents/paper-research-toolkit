r"""`\url{...}` around a bib url, the refusal that shows the accepted forms, and an arXiv feed
entry whose id cannot be read as a url."""

import xml.etree.ElementTree as ET

import pytest
import requests

from bibtoolkit import _arxiv, _openalex, add, aliases
from bibtoolkit.aliases import ACCEPTED_FORMS, classify
from research_index import cli, resolve, store

pytestmark = pytest.mark.usefixtures("ri_env")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*a, **k):
        pytest.fail("the network was asked")
    monkeypatch.setattr(requests, "get", refuse)


# ---- \url{...} -----------------------------------------------------------------------

AID = "2501.13956"
ABS = f"https://arxiv.org/abs/{AID}"


def _entry(key, **fields):
    return "@misc{%s,\n  title = {T %s},\n%s}\n" % (
        key, key, "".join("  %s = {%s},\n" % kv for kv in fields.items()))


def _import(tmp_path, *entries):
    bib, db = tmp_path / "r.bib", str(tmp_path / "i.db")
    bib.write_text("".join(entries))
    assert cli.main(["import-bib", str(bib), "--project", "p", "--db", db]) == 0
    return db


def _rows(db, sql):
    return store.connect(db).execute(sql).fetchall()


def _aliases(db):
    return set(_rows(db, "SELECT scheme, value FROM aliases"))


@pytest.mark.parametrize("value", [r"\url{%s}" % ABS, "  \\url{ %s }  " % ABS])
def test_a_wrapped_arxiv_link_and_an_eprint_are_one_work(tmp_path, value):
    db = _import(tmp_path, _entry("a", url=value),
                 _entry("b", eprint=AID, archiveprefix="arXiv"))
    assert _rows(db, "SELECT COUNT(*) FROM works") == [(1,)]
    assert ("arxiv", AID) in _aliases(db)


def test_the_eprint_wins_over_a_wrapped_link_to_another_paper(tmp_path):
    db = _import(tmp_path, _entry("a", url=r"\url{%s}" % ABS,
                                  eprint="1706.03762", archiveprefix="arXiv"))
    assert {a for a in _aliases(db) if a[0] == "arxiv"} == {("arxiv", "1706.03762")}


@pytest.mark.parametrize("link", [
    f"arxiv.org/pdf/{AID}v2", f"http://export.arxiv.org/abs/{AID}",
    f"https://web.archive.org/web/2026/{ABS}",
])
def test_every_arxiv_link_the_grammar_reads_is_read_inside_the_command(tmp_path, link):
    value = r"\url{%s}" % link
    db = _import(tmp_path, _entry("a", url=value))
    assert _aliases(db) == {("arxiv", AID), ("url", value)}


@pytest.mark.parametrize("inside", [
    "https://doi.org/10.5555/x", f"https://doi.org/10.48550/arXiv.{AID}", "https://example.org/p",
    AID, f"arxiv:{AID}", f"10.48550/arXiv.{AID}", "W123", "https://openalex.org/W123",
    f"https://notarxiv.org/abs/{AID}", f"see {ABS}",
])
def test_nothing_but_an_arxiv_link_is_read_inside_the_command(tmp_path, inside):
    value = r"\url{%s}" % inside
    db = _import(tmp_path, _entry("a", url=value))
    assert _aliases(db) == {("url", value)}


@pytest.mark.parametrize("text,aid", [
    (ABS, AID), (f"arxiv.org/abs/{AID}v3", AID), (AID, ""), (f"arxiv:{AID}", ""),
    (f"https://doi.org/10.48550/arXiv.{AID}", ""), (f"https://notarxiv.org/abs/{AID}", ""),
    ("", ""),
])
def test_arxiv_link_id(text, aid):
    assert aliases.arxiv_link_id(text) == aid


def test_bib_add_help_shows_the_accepted_forms(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit):
        add.main(["--help"])
    assert " ".join(ACCEPTED_FORMS.split()) in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("value", [
    r"see \url{%s}" % ABS, r"\url{%s} (v2)" % ABS, r"\url{%s}\url{%s}" % (ABS, ABS),
    r"\href{%s}{Y}" % ABS, "<%s>" % ABS, r"\url{%s?a={b}}" % ABS, r"\URL{%s}" % ABS,
])
def test_other_forms_are_not_unwrapped(tmp_path, value):
    db = _import(tmp_path, _entry("a", url=value))
    assert [s for s, _ in _aliases(db) if s != "url"] == []


def test_an_unclosed_brace_is_not_unwrapped():
    from bibtoolkit import _bibtex
    from research_index import bibio
    entry = _bibtex.BibEntry("misc", "a", {"url": r"\url{%s" % ABS})
    assert "arxiv" not in bibio.record_from_entry(entry)


def test_the_grammar_itself_does_not_read_the_command():
    assert classify(r"\url{%s}" % ABS) == []


@pytest.mark.parametrize("url", [ABS, "https://doi.org/10.5555/x", "https://example.org/p"])
def test_the_url_is_stored_and_written_back_as_written(tmp_path, url):
    value = r"\url{%s}" % url
    db = _import(tmp_path, _entry("a", url=value))
    assert _rows(db, "SELECT url FROM works") == [(value,)]
    out = tmp_path / "out.bib"
    assert cli.main(["bib", "--project", "p", "--out", str(out), "--db", db]) == 0
    assert "{%s}" % value in out.read_text()
    before = _rows(db, "SELECT * FROM events"), _aliases(db)
    _import(tmp_path, _entry("a", url=value))
    assert (_rows(db, "SELECT * FROM events"), _aliases(db)) == before


# ---- the refusal shows the accepted forms --------------------------------------------

EXAMPLES = {"2501.13956": "arxiv", "arxiv:2501.13956": "arxiv", ABS: "arxiv",
            "10.1234/xyz": "doi", "https://doi.org/10.1234/xyz": "doi", "W123": "openalex"}


@pytest.mark.parametrize("example,scheme", EXAMPLES.items())
def test_each_form_the_refusal_shows_is_accepted(example, scheme):
    assert example in ACCEPTED_FORMS
    assert scheme in dict(classify(example))


def test_both_refusals_show_the_forms(tmp_path):
    with pytest.raises(_openalex.OpenAlexError) as seed:
        _openalex.normalize_seed("arXiv 2501.13956")
    assert "Cannot resolve seed" in str(seed.value) and ACCEPTED_FORMS in str(seed.value)
    with pytest.raises(resolve.ResolveError) as ri:
        resolve.resolve("arXiv 2501.13956")
    assert "cannot resolve" in str(ri.value) and ACCEPTED_FORMS in str(ri.value)
    result = add.add_paper("arXiv 2501.13956", tmp_path / "x.bib", quiet=True)
    assert ACCEPTED_FORMS in result["error"]


# ---- an unreadable feed id -----------------------------------------------------------

_BAD = "<entry><id>http://[x</id><summary>s</summary></entry>"
_ERROR = "<entry><id>https://arxiv.org/api/errors#x</id><summary>bad request</summary></entry>"


def _feed(*entries):
    return ET.fromstring('<feed xmlns="http://www.w3.org/2005/Atom">%s</feed>' % "".join(entries))


def test_an_unreadable_feed_id_is_not_the_errors_url():
    assert _arxiv._error_message(_feed(_BAD)) is None


def test_an_error_entry_after_an_unreadable_one_is_still_found():
    assert _arxiv._error_message(_feed(_BAD, _ERROR)) == "bad request"
