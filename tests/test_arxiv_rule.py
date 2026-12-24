"""One arXiv grammar: a link is an arXiv link only on an arXiv host (or a web archive copy of
one), and `bib-add`, the arXiv client and the index all read ids through `bibtoolkit.aliases`."""

import ast
import inspect
import itertools
import re
import sys

import pytest

from bibtoolkit import _arxiv, _openalex, add, aliases
from bibtoolkit.aliases import classify, expand, normalize

AID = "2612.16892"
ARXIV = [("arxiv", AID)]
HOSTS = ("arxiv.org", "www.arxiv.org", "export.arxiv.org", "browse.arxiv.org",
         "ar5iv.labs.arxiv.org")
SCHEMES = ("", "http://", "https://")
ARCHIVES = ("http://web.archive.org/web/2026/", "https://web.archive.org/web/20260101000000id_/",
            "HTTPS://WEB.ARCHIVE.ORG/web/*/")


# ---- what is an arXiv link -----------------------------------------------------------

LINKS = [f"{scheme}{case(host)}/{kind}/{AID}"
         for scheme, host, case, kind in itertools.product(
             SCHEMES, HOSTS, (str.lower, str.upper), ("abs", "pdf", "html"))]


@pytest.mark.parametrize("link", LINKS)
def test_a_link_on_a_listed_host_is_the_arxiv_id(link):
    assert classify(link) == ARXIV


@pytest.mark.parametrize("tail", ["v2", ".pdf", "v2.pdf", "?x=1", "#s1", "/"])
@pytest.mark.parametrize("host", HOSTS)
def test_what_may_follow_the_id(host, tail):
    assert classify(f"https://{host}/abs/{AID}{tail}") == ARXIV


@pytest.mark.parametrize("host", HOSTS)
def test_one_more_digit_after_the_id_is_refused(host):
    link = f"https://{host}/abs/{AID}0"
    assert classify(link) == [("url", link)]


@pytest.mark.parametrize("archive,link", list(itertools.product(
    ARCHIVES, [f"{s}{h}/abs/{AID}" for s in SCHEMES for h in HOSTS])))
def test_a_web_archive_copy_of_the_paper_page_is_the_paper(archive, link):
    assert classify(archive + link) == ARXIV


@pytest.mark.parametrize("link", [
    f"https://web.archive.org/web/2026/https://notarxiv.org/abs/{AID}",
    f"https://notarxiv.org/abs/{AID}",
    f"https://arxiv.org.example.com/abs/{AID}",
    f"https://example.com/p?ref=arxiv.org/abs/{AID}",
    f"https://user@arxiv.org/abs/{AID}",
    f"https://arxiv.org:443/abs/{AID}",
    f"https://arxiv.org/list/{AID}",
    f"https://arxiv.org//abs/{AID}",
    # other subdomains
    f"https://foo.arxiv.org/abs/{AID}",
    f"https://labs.arxiv.org/abs/{AID}",
    f"https://ar5iv.arxiv.org/abs/{AID}",
    f"https://evil.www.arxiv.org/abs/{AID}",
    f"https://www.ar5iv.labs.arxiv.org/abs/{AID}",
    # other things in front of an arXiv link
    f"https://example.com/web/2026/https://arxiv.org/abs/{AID}",
    f"https://example.com/https://arxiv.org/abs/{AID}",
    f"https://archive.org/web/2026/https://arxiv.org/abs/{AID}",
    f"https://web.archive.org.example.com/web/2026/https://arxiv.org/abs/{AID}",
    f"https://web.archive.org/2026/https://arxiv.org/abs/{AID}",
    f"https://web.archive.org/web/https://arxiv.org/abs/{AID}",
    f"https://web.archive.org/web/2026/x/https://arxiv.org/abs/{AID}",
    f"https://web.archive.org/web/?u=/https://arxiv.org/abs/{AID}",
    f"https://web.archive.org/web/#/https://arxiv.org/abs/{AID}",
    f"https://web.archive.org/web/1/https://web.archive.org/web/2/https://arxiv.org/abs/{AID}",
])
def test_a_link_that_only_looks_like_arxiv_is_a_url(link):
    assert classify(link) == [("url", link)]


def test_a_query_on_a_site_root_that_names_an_arxiv_link_is_not_arxiv():
    # the path is bare, so the url rule (a site root names no paper) decides what is left
    assert classify(f"https://example.com/?ref=arxiv.org/abs/{AID}") == []


def _dots_replaced(link):
    """`link` with one dot before the path's id replaced by a letter, every way."""
    return [link[:i] + "x" + link[i + 1:] for i, ch in enumerate(link[:link.rindex("/")])
            if ch == "."]


@pytest.mark.parametrize("link", sorted({
    swapped for form in [f"https://{h}/abs/{AID}" for h in HOSTS]
    + [f"https://web.archive.org/web/2026/arxiv.org/abs/{AID}"]
    for swapped in _dots_replaced(form)}))
def test_a_dot_in_a_host_is_a_dot(link):
    assert classify(link) == [("url", link)]


@pytest.mark.parametrize("doi", [f"10.1234/arxiv.org/abs/{AID}",
                                 f"10.1234/https://arxiv.org/abs/{AID}"])
@pytest.mark.parametrize("prefix", ["", "https://doi.org/", "doi:"])
def test_a_doi_that_contains_an_arxiv_link_is_the_doi(prefix, doi):
    assert classify(prefix + doi) == [("doi", doi.lower())]


@pytest.mark.parametrize("text", [
    f"notarxiv.org/abs/{AID}", f"//arxiv.org/abs/{AID}", f"see https://arxiv.org/abs/{AID}",
    f"web.archive.org/web/2026/https://arxiv.org/abs/{AID}", f"ftp://arxiv.org/abs/{AID}",
])
def test_text_that_is_no_link_names_nothing(text):
    assert classify(text) == []


# every non-ASCII character that Unicode case-insensitive matching treats as an ASCII letter
_A_TO_Z = re.compile("[a-z]", re.IGNORECASE)
LOOKALIKES: dict = {}
for _c in map(chr, range(128, sys.maxunicode + 1)):
    if _A_TO_Z.fullmatch(_c):
        _letter = next(a for a in "abcdefghijklmnopqrstuvwxyz"
                       if re.fullmatch(a, _c, re.IGNORECASE))
        LOOKALIKES.setdefault(_letter, []).append(_c)

SWAPPED = sorted({
    form[:i] + c + form[i + 1:]
    for form in [f"https://{h}/{k}/{AID}" for h in HOSTS for k in ("abs", "pdf", "html")]
    + [f"https://web.archive.org/web/2026/https://arxiv.org/abs/{AID}"]
    for i, ch in enumerate(form) for c in LOOKALIKES.get(ch.lower(), [])})


def test_the_lookalike_letters_include_a_dotless_i():
    assert "\u0131" in LOOKALIKES["i"] and any("\u0131" in f for f in SWAPPED)


@pytest.mark.parametrize("link", SWAPPED, ids=ascii)
def test_a_lookalike_letter_is_not_arxiv(link):
    assert [a for a in classify(link) if a[0] == "arxiv"] == []


@pytest.mark.parametrize("link", [f"https://arxiv.org/abs/261\u0662.16892",
                                  f"https://arxiv.org/abs/2612.1689\u0662"], ids=ascii)
def test_no_arxiv_alias_from_a_link_holds_a_non_ascii_digit(link):
    # a replaced last digit leaves a four digit id, as any trailing non-digit does
    assert [v for s, v in classify(link) if s == "arxiv" and not v.isascii()] == []


# ---- unchanged -----------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    AID, AID + "v3", f"arXiv:{AID}", f"arxiv: {AID}v2", f"arXiv:arxiv.org/abs/{AID}",
])
def test_bare_and_prefixed_ids_are_read_as_before(text):
    assert classify(text) == ARXIV


def test_an_arxiv_doi_gives_both_aliases():
    doi = f"10.48550/arxiv.{AID}"
    assert classify(doi) == [("doi", doi), ("arxiv", AID)]


@pytest.mark.parametrize("value", [
    AID, f"https://notarxiv.org/abs/{AID}", f"see https://arxiv.org/abs/{AID}",
    f"abs/{AID}v2", f"arXiv {AID} [cs.AI]",
])
def test_a_value_known_to_be_an_arxiv_id_is_read_leniently(value):
    assert normalize("arxiv", value) == AID
    assert expand("arxiv", value) == ARXIV


# ---- one grammar ---------------------------------------------------------------------

@pytest.mark.parametrize("raw,aid", [
    ("http://arxiv.org/abs/2501.13956v2", "2501.13956"),       # an API feed id
    ("2501.13956v2", "2501.13956"),
    ("http://arxiv.org/abs/hep-th/9901001v1", None),
    ("hep-th/9901001", None),
    ("10.1145/3543507.3583780", None),
    ("2501.123456", None),
    ("12501.13956", None),
    ("", None),
])
def test_normalize_arxiv_id(raw, aid):
    assert _arxiv.normalize_arxiv_id(raw) == aid


def test_the_arxiv_client_has_no_id_pattern_of_its_own(monkeypatch):
    assert not hasattr(_arxiv, "_ARXIV_ID_RE")
    monkeypatch.setattr(aliases, "normalize", lambda scheme, value: f"{scheme}|{value}")
    assert _arxiv.normalize_arxiv_id("x") == "arxiv|x"


def test_the_grammar_imports_nothing_from_the_packages():
    for node in ast.walk(ast.parse(inspect.getsource(aliases))):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] not in (
                "bibtoolkit", "research_index")
        if isinstance(node, ast.Import):
            assert all(n.name.split(".")[0] not in ("bibtoolkit", "research_index")
                       for n in node.names)


# ---- which source bib-add asks -------------------------------------------------------

@pytest.fixture
def asked(monkeypatch):
    """Both fetchers stubbed; the list of (source, argument) calls."""
    calls = []

    def arxiv(aid):
        calls.append(("arxiv", aid))
        return {"arxiv_id": aid, "title": "T", "published": "2025-01-23"}

    def openalex(seed):
        calls.append(("openalex", seed))
        return {"id": "https://openalex.org/W123", "title": "T"}

    monkeypatch.setattr(_arxiv, "fetch_metadata", arxiv)
    monkeypatch.setattr(_openalex, "fetch_work", openalex)
    return calls


@pytest.mark.parametrize("seed", [
    "10.1145/3543507.3583780", "https://doi.org/10.1145/3442188.3445922",
    "10.1145/3586183.3606763", "10.1145/3292500.3330701", "10.1145/3411706.1234567",
    "W2741809807", "https://openalex.org/W2741809807",
])
def test_bib_add_asks_openalex_with_the_seed_as_given(asked, tmp_path, seed):
    assert add.add_paper(seed, tmp_path / "x.bib", quiet=True)["status"] == "added"
    assert asked == [("openalex", seed)]


@pytest.mark.parametrize("seed", [
    "2501.13956v2", "arXiv:2501.13956", "https://arxiv.org/pdf/2501.13956v2",
    "10.48550/arXiv.2501.13956",
])
def test_bib_add_asks_arxiv_with_the_id(asked, tmp_path, seed):
    result = add.add_paper(seed, tmp_path / "x.bib", quiet=True)
    assert (result["status"], result["bibkey"]) == ("added", "arxiv-2501.13956")
    assert asked == [("arxiv", "2501.13956")]


@pytest.mark.parametrize("seed", [
    "some title 2501.13956", "https://openreview.net/forum?id=2501.13956",
])
def test_bib_add_refuses_a_seed_that_names_nothing(monkeypatch, tmp_path, seed):
    calls = []
    monkeypatch.setattr(_arxiv, "fetch_metadata", calls.append)
    # the real fetch_work, with its network layer closed
    monkeypatch.setattr(_openalex, "_get_json",
                        lambda *a, **k: pytest.fail("OpenAlex was called"))
    bib, manifest = tmp_path / "x.bib", tmp_path / "x.manifest"
    result = add.add_paper(seed, bib, manifest_path=manifest, quiet=True)
    assert result["status"] == "error"
    assert calls == []
    assert not bib.exists() and not manifest.exists()
