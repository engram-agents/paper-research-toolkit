"""One rule for "is this a work": it carries an id that names an OpenAlex work."""

import inspect
import urllib.parse

import pytest

from bibtoolkit import _openalex
from research_index import identity


@pytest.mark.parametrize("w", [
    None, [], {}, {"id": None}, {"id": 3}, {"id": True}, {"id": ""}, {"id": " "},
    {"id": "garbage"}, {"id": "https://openalex.org/"}, {"id": "W"},
    {"id": "https://openalex.org/Wabc"},
    {"id": "https://notopenalex.org/W1"}, {"id": "https://evil.com/openalex.org/W1"},
    {"id": "https://api.openalex.org/W1"}, {"id": "openalex.org/W1"},
    {"id": "https://example.org/W123"}, {"id": "notW123"}, {"id": "xW1"},
    {"id": "https://openalex.org/works/W1"},
    {"id": "W123abc"}, {"id": "https://openalexXorg/W1"}, {"id": "w123"},
], ids=repr)
def test_has_work_id_false(w):
    assert _openalex.has_work_id(w) is False


@pytest.mark.parametrize("w", [
    {"id": "W1"}, {"id": "https://openalex.org/W123"}, {"id": "https://openalex.org/W123 "},
    {"id": "http://openalex.org/W123"},
], ids=repr)
def test_has_work_id_true(w):
    assert _openalex.has_work_id(w) is True


def test_has_string_id_is_gone():
    assert not hasattr(_openalex, "has_string_id")


def test_identity_shares_the_work_id_pattern():
    assert identity._OPENALEX is _openalex.WORK_ID_RE


def test_identity_does_not_compile_its_own_work_id_pattern():
    # re.compile caches by pattern text, so a textual copy would still be the same object
    # and the `is` check above could not see it. Read the source as well.
    assert "W\\d" not in inspect.getsource(identity)


# ---------------- one home for the alias grammar ----------------

import itertools

from bibtoolkit import aliases
from research_index.identity import classify

_W = "W2741809807"

_GRAMMAR_NAMES = ("SCHEMES", "WORK_ID_RE", "_DOI_PREFIX", "_ARXIV_ID", "_ARXIV_URL", "_ARXIV_DOI",
                  "normalize", "expand", "classify")


@pytest.mark.parametrize("name", _GRAMMAR_NAMES)
def test_identity_re_exports_the_grammar_from_aliases(name):
    ident = "_OPENALEX" if name == "WORK_ID_RE" else name
    assert getattr(identity, ident) is getattr(aliases, name)


def test_openalex_module_uses_the_same_work_id_pattern_object():
    assert _openalex.WORK_ID_RE is aliases.WORK_ID_RE


@pytest.mark.parametrize("name", [
    "_ARXIV_ID_RE", "_DOI_RE", "_ARXIV_PREFIX_RE", "_ARXIV_ID_ANYWHERE_RE", "_DOI_PREFIX_RE",
    "_OPENALEX_WORK_RE"])
def test_openalex_module_holds_no_alias_pattern_of_its_own(name):
    assert not hasattr(_openalex, name)


def test_normalize_seed_is_built_on_classify_not_on_patterns():
    src = inspect.getsource(_openalex.normalize_seed)
    assert "classify" in src
    assert "re.match" not in src and "re.search" not in src and "re.compile" not in src


def test_openalex_url_seed_is_the_same_as_the_bare_work_id():
    bare = _openalex.normalize_seed(_W)
    assert bare.endswith("/works/" + _W)
    assert _openalex.normalize_seed("https://openalex.org/" + _W) == bare
    assert _openalex.normalize_seed("http://openalex.org/" + _W) == bare
    assert _openalex.normalize_seed("  https://openalex.org/" + _W + "  ") == bare


@pytest.mark.parametrize("seed", [
    "https://notopenalex.org/W1", "https://evil.com/openalex.org/W1",
    "https://api.openalex.org/works/W1", "https://openalex.org/works/W1",
    "openalex.org/W1", "https://openalex.org/Wabc", "w1",
])
def test_lookalike_openalex_seeds_are_refused(seed):
    with pytest.raises(_openalex.OpenAlexError):
        _openalex.normalize_seed(seed)


@pytest.mark.parametrize("seed", ["", "   ", "garbage", "https://example.org/paper",
                                  "https://example.org/", "10.", "arxiv:", "doi:", "doi: x"])
def test_no_strong_alias_is_refused(seed):
    with pytest.raises(_openalex.OpenAlexError):
        _openalex.normalize_seed(seed)


# ---------------- forward: normalize_seed accepts what the index resolver accepts ----------------

def _generated_alias_forms():
    """One input per branch of `aliases.classify`, per url form, per prefix form, per
    registrant length and suffix character class. Each item is (scheme, form)."""
    forms = []
    for n in ("1", "2741809807"):
        for pre in ("", "https://openalex.org/", "http://openalex.org/"):
            forms.append(("openalex", f"{pre}W{n}"))
    ids = ("2501.13956", "2502.12110")
    for aid, ver in itertools.product(ids, ("", "v1", "v12")):
        forms.append(("arxiv", aid + ver))                                      # fullmatch branch
        for host, kind, ext in itertools.product(
                ("https://arxiv.org", "http://arxiv.org", "https://www.arxiv.org",
                 "https://ARXIV.ORG", "https://arXiv.org", "http://www.ArXiv.Org"),
                ("abs", "pdf", "html", "ABS", "Pdf"), ("", ".pdf")):
            forms.append(("arxiv", f"{host}/{kind}/{aid}{ver}{ext}"))           # _ARXIV_URL branch
        for pre in ("arxiv:", "arXiv:", "ARXIV:", "arxiv: ", "arXiv:  ", "arxiv:abs/",
                    "arXiv:arxiv.org/abs/"):
            forms.append(("arxiv", f"{pre}{aid}{ver}"))                         # `^arxiv:` branch
    registrants = ("123", "1234", "123456789", "1234567890")
    suffixes = ("x", "xyz", "abc.def-1_2", "a;b", "a<b>c", "A(1)/B:c", "a%2Fb", "x y")
    for reg, suf in itertools.product(registrants, suffixes):
        doi = f"10.{reg}/{suf}"
        forms.append(("doi", doi))                                              # bare 10. branch
        for host in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/",
                     "http://dx.doi.org/", "HTTPS://DOI.ORG/"):
            forms.append(("doi", host + doi))                                   # _DOI_PREFIX url
        for pre in ("doi:", "DOI:", "Doi:", "doi: ", "doi:   "):
            forms.append(("doi", pre + doi))                                    # _DOI_PREFIX doi:
    for doi in ("10.48550/arXiv.2501.13956", "10.48550/arxiv.2501.13956v2"):
        for pre in ("", "https://doi.org/", "doi:"):
            forms.append(("doi", pre + doi))                                    # arXiv DOI
    return forms


_STRONG = ("doi", "arxiv", "openalex")


def _expected_doi_text(doi):
    """The DOI as it must appear in the request URL, written out here and not taken from the
    code under test: `#` and `?` are escaped by hand, each whitespace character as its UTF-8
    percent bytes, and every other character, `%` included, is kept as written."""
    fixed = {"#": "%23", "?": "%3F"}
    return "".join(fixed.get(ch) or (urllib.parse.quote(ch, safe="") if ch.isspace() else ch)
                   for ch in doi)


def _work_url_of(alias):
    scheme, value = alias
    return {"openalex": value, "arxiv": f"https://arxiv.org/abs/{value}",
            "doi": f"https://doi.org/{_expected_doi_text(value)}"}[scheme]


def test_generated_forms_cover_every_scheme_and_prefix():
    forms = _generated_alias_forms()
    assert {s for s, _ in forms} == {"openalex", "arxiv", "doi"}
    assert len(forms) == len(set(forms)) > 400
    assert any(f.lower().startswith("arxiv:") for _, f in forms)
    assert any(f.lower().startswith("doi:") for _, f in forms)
    assert any("ARXIV.ORG" in f for _, f in forms)                  # case-variant arxiv.org url
    assert any(f.startswith("10.123/") for _, f in forms)           # 3-digit registrant
    assert any(";" in f for _, f in forms)                          # suffix character outside \w.()/:-
    assert any(f.lower().startswith("arxiv:abs/") for _, f in forms)


@pytest.mark.parametrize("scheme,form", _generated_alias_forms(), ids=repr)
def test_normalize_seed_accepts_every_form_classify_turns_into_a_strong_alias(scheme, form):
    strong = [a for a in classify(form) if a[0] in _STRONG]
    assert scheme in dict(strong), f"classify does not read {form!r} as {scheme}"   # not vacuous
    got = _work_part(_openalex.normalize_seed(form))
    assert got == _work_url_of(strong[0])          # classify's own order: the first strong alias


def _work_part(url):
    return url.split("/works/", 1)[1]


# ---------------- reverse: what the old normalize_seed took, the new one still takes ----------------
# Inputs are generated from each branch of the b9a1344 normalize_seed (its work-id, arxiv-url,
# bare-arxiv-id, doi.org-url and bare-doi patterns). A real paper form must keep mapping to the
# same work; the lookalikes the old patterns also took must now be refused.

def _old_branch_forms():
    out = []
    for aid, ver in itertools.product(("2501.13956", "2502.12110"), ("", "v2")):
        out.append((f"{aid}{ver}", f"https://arxiv.org/abs/{aid}"))             # bare arxiv id
        for kind in ("abs", "pdf", "html"):
            out.append((f"https://arxiv.org/{kind}/{aid}{ver}",
                        f"https://arxiv.org/abs/{aid}"))                        # arxiv url
    for reg, suf in itertools.product(("1234", "12345", "123456789"),
                                      ("xyz", "a.b-c_d", "A(1)/B:c", "s0140-6736(20)30183-5")):
        doi = f"10.{reg}/{suf}"
        out.append((doi, f"https://doi.org/{doi.lower()}"))                     # bare doi
        out.append((f"https://doi.org/{doi}", f"https://doi.org/{doi.lower()}"))  # doi url
        out.append((f"http://dx.doi.org/{doi}", f"https://doi.org/{doi.lower()}"))
    for n in ("1", "2741809807"):
        out.append((f"W{n}", f"W{n}"))
    return out


@pytest.mark.parametrize("seed,work", _old_branch_forms(), ids=repr)
def test_forms_the_old_normalize_seed_read_still_map_to_the_same_work(seed, work):
    assert _work_part(_openalex.normalize_seed(seed)) == work


@pytest.mark.parametrize("seed", [
    "https://evil.com/doi.org/10.1/x", "https://evil.com/doi.org/10.1234/x",
    "https://notdoi.org/10.1234/xyz", "https://doi.org.evil.com/10.1234/xyz",
    "https://evil.com/?u=https://doi.org/10.1234/xyz",
    "doi.org/10.1234/xyz", "https://doi.org/not-a-doi", "https://doi.org/",
])
def test_lookalike_doi_hosts_are_refused(seed):
    # the b9a1344 patterns searched for `doi.org/...` anywhere in the string
    with pytest.raises(_openalex.OpenAlexError):
        _openalex.normalize_seed(seed)


@pytest.mark.parametrize("seed", [
    "doi.org/10.1234/xyz", "dx.doi.org/10.1234/xyz",
    "www.doi.org/10.1234/xyz", "https://www.doi.org/10.1234/xyz",
])
def test_doi_links_without_scheme_or_on_www_are_refused_as_classify_refuses_them(seed):
    # These look like paper links, but `aliases._DOI_PREFIX` only reads `http(s)://` followed by
    # `doi.org` or `dx.doi.org`. The seed reader refuses them because the index grammar does:
    # the two layers agree, and widening one without the other is a separate change.
    assert [a for a in classify(seed) if a[0] in _STRONG] == []
    with pytest.raises(_openalex.OpenAlexError):
        _openalex.normalize_seed(seed)
