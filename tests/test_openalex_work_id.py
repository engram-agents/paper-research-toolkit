"""One rule for "is this a work": it carries an id that names an OpenAlex work."""

import inspect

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


# ---------------- normalize_seed accepts what the index resolver accepts ----------------

import itertools
import re

from research_index.identity import classify

_W = "W2741809807"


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


def _generated_alias_forms():
    """One input per branch of `identity.classify`, per url form and per prefix form.

    Each item is (scheme, form). Case and spacing variants are generated for the prefixes
    (`classify` matches them case-insensitively and lets `\\s*` follow `doi:`)."""
    forms = []
    for n in ("1", "2741809807"):
        for pre in ("", "https://openalex.org/", "http://openalex.org/"):
            forms.append(("openalex", f"{pre}W{n}"))
    ids = ("2501.13956", "2502.12110")
    for aid, ver in itertools.product(ids, ("", "v1", "v12")):
        forms.append(("arxiv", aid + ver))                                      # fullmatch branch
        for host, kind, ext in itertools.product(
                ("https://arxiv.org", "http://arxiv.org", "https://www.arxiv.org"),
                ("abs", "pdf", "html"), ("", ".pdf")):
            forms.append(("arxiv", f"{host}/{kind}/{aid}{ver}{ext}"))           # _ARXIV_URL branch
        for pre in ("arxiv:", "arXiv:", "ARXIV:", "arxiv: ", "arXiv:  "):
            forms.append(("arxiv", f"{pre}{aid}{ver}"))                         # `^arxiv:` branch
    for doi in ("10.1234/xyz", "10.1000/abc.def-1_2", "10.48550/arXiv.2501.13956"):
        forms.append(("doi", doi))                                              # bare 10. branch
        for host in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/",
                     "http://dx.doi.org/"):
            forms.append(("doi", host + doi))                                   # _DOI_PREFIX url
        for pre in ("doi:", "DOI:", "Doi:", "doi: ", "doi:   "):
            forms.append(("doi", pre + doi))                                    # _DOI_PREFIX doi:
    return forms


def _work_part(url):
    return url.split("/works/", 1)[1]


def test_generated_forms_cover_every_scheme_and_prefix():
    forms = _generated_alias_forms()
    assert {s for s, _ in forms} == {"openalex", "arxiv", "doi"}
    assert len(forms) == len(set(forms)) > 100
    assert any(f.lower().startswith("arxiv:") for _, f in forms)
    assert any(f.lower().startswith("doi:") for _, f in forms)


@pytest.mark.parametrize("scheme,form", _generated_alias_forms(), ids=repr)
def test_normalize_seed_accepts_every_form_classify_turns_into_a_strong_alias(scheme, form):
    aliases = dict(classify(form))
    assert scheme in aliases, f"classify does not read {form!r} as {scheme}"   # not vacuous
    got = _work_part(_openalex.normalize_seed(form))
    want = aliases[scheme]
    if scheme == "openalex":
        assert got == want
    elif scheme == "arxiv":
        assert got == f"https://arxiv.org/abs/{want}"
    else:                                   # identity lowercases a doi; the url keeps its case
        assert got.lower() == f"https://doi.org/{want}"
