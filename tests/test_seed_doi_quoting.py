"""A DOI in a traversal URL is percent-encoded where it would change the request.

`#` starts a fragment (never sent), `?` starts a query, `%` begins an escape and whitespace is
not allowed in a URL: each makes the request name a different identifier than the seed. `/` is
kept, and an ordinary DOI's URL is unchanged.
"""

import pytest

from bibtoolkit import _openalex

_PREFIX = "https://api.openalex.org/works/https://doi.org/"

_CASES = [
    ("10.1234/abc#frag", "10.1234/abc%23frag"),
    ("10.1234/abc?select=id", "10.1234/abc%3Fselect=id"),
    ("10.1234/a%20b", "10.1234/a%2520b"),
    ("10.1234/a b", "10.1234/a%20b"),
    ("10.1234/a\tb", "10.1234/a%09b"),
]


@pytest.mark.parametrize("doi,quoted", _CASES, ids=repr)
@pytest.mark.parametrize("form", ["bare", "https", "http-dx", "prefix"])
def test_special_characters_are_encoded(doi, quoted, form):
    seed = {
        "bare": doi,
        "https": "https://doi.org/" + doi,
        "http-dx": "http://dx.doi.org/" + doi,
        "prefix": "doi:" + doi,
    }[form]
    url = _openalex.normalize_seed(seed)
    assert url == _PREFIX + quoted
    tail = url[len(_PREFIX):]
    assert "#" not in tail and "?" not in tail and " " not in tail and "\t" not in tail


@pytest.mark.parametrize("doi", [
    "10.1234/xyz", "10.48550/arxiv.2501.13956", "10.1002/a/b/c",
    "10.1002/(sici)1097-4571(199806)49:8<693::aid-asi4>3.0.co;2-o",
])
def test_ordinary_doi_url_is_unchanged(doi):
    assert _openalex.normalize_seed(doi) == _PREFIX + doi
    assert _openalex.normalize_seed("https://doi.org/" + doi) == _PREFIX + doi


def test_encoding_happens_after_lowercasing():
    # the escape's hex digits keep their case: %3F, not %3f
    assert _openalex.normalize_seed("10.1234/ABC?X") == _PREFIX + "10.1234/abc%3Fx"
