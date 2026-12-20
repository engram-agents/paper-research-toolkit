"""work_summary must survive any OpenAlex field being missing or present-as-null."""

import copy

import pytest

from bibtoolkit import _openalex

VALID = {
    "id": "https://openalex.org/W123",
    "ids": {"doi": "https://doi.org/10.1/x", "arxiv": "https://arxiv.org/abs/2501.13956"},
    "title": "A Title",
    "publication_year": 2024,
    "authorships": [{"author": {"display_name": "Ann A"}}, {"author": {"display_name": "Bob B"}}],
    "cited_by_count": 7,
    "primary_location": {
        "source": {"display_name": "arXiv"},
        "landing_page_url": "https://arxiv.org/abs/2501.13956",
    },
    "abstract_inverted_index": {"hello": [0], "world": [1]},
}

# (label, mutator) -- each sets exactly one field to None.
def _set(path):
    def mut(w):
        d = w
        for k in path[:-1]:
            d = d[k]
        d[path[-1]] = None
    return mut


CASES = {
    "id": _set(["id"]),
    "ids": _set(["ids"]),
    "ids.doi": _set(["ids", "doi"]),
    "ids.arxiv": _set(["ids", "arxiv"]),
    "title": _set(["title"]),
    "publication_year": _set(["publication_year"]),
    "authorships": _set(["authorships"]),
    "authorships[0]": _set(["authorships", 0]),
    "authorships[0].author": _set(["authorships", 0, "author"]),
    "author.display_name": _set(["authorships", 0, "author", "display_name"]),
    "cited_by_count": _set(["cited_by_count"]),
    "primary_location": _set(["primary_location"]),
    "primary_location.source": _set(["primary_location", "source"]),
    "source.display_name": _set(["primary_location", "source", "display_name"]),
    "landing_page_url": _set(["primary_location", "landing_page_url"]),
    "abstract_inverted_index": _set(["abstract_inverted_index"]),
}

STR_FIELDS = ("openalex_id", "doi", "arxiv_id", "title", "abstract", "venue",
              "openalex_url", "landing_page")


def _check_types(s):
    for f in STR_FIELDS:
        assert isinstance(s[f], str), f
    assert s["year"] is None or isinstance(s["year"], int)
    assert isinstance(s["cited_by_count"], int)
    assert isinstance(s["authors"], list)
    assert all(isinstance(a, str) and a for a in s["authors"])


def test_valid_baseline():
    s = _openalex.work_summary(copy.deepcopy(VALID))
    _check_types(s)
    assert s["openalex_id"] == "W123" and s["doi"] == "10.1/x"
    assert s["arxiv_id"] == "2501.13956" and s["venue"] == "arXiv"
    assert s["authors"] == ["Ann A", "Bob B"] and s["abstract"] == "hello world"


@pytest.mark.parametrize("label", sorted(CASES))
def test_single_field_none(label):
    w = copy.deepcopy(VALID)
    CASES[label](w)
    _check_types(_openalex.work_summary(w))


@pytest.mark.parametrize("label", sorted(CASES))
def test_single_field_missing_or_none_other_fields_intact(label):
    # Only the nulled field may change the output; unrelated fields stay populated.
    w = copy.deepcopy(VALID)
    CASES[label](w)
    s = _openalex.work_summary(w)
    if not label.startswith(("id", "ids")):
        assert s["openalex_id"] == "W123"
    if label != "title":
        assert s["title"] == "A Title"


def test_all_none_and_empty():
    _check_types(_openalex.work_summary({k: None for k in VALID}))
    _check_types(_openalex.work_summary({}))


def test_nameless_authors_are_dropped():
    w = copy.deepcopy(VALID)
    w["authorships"] = [{"author": {"display_name": None}}, {"author": {"display_name": ""}},
                        {"author": None}, None, {}, {"author": {"display_name": "Cy C"}}]
    assert _openalex.work_summary(w)["authors"] == ["Cy C"]


def test_year_none_stays_none_count_defaults_zero():
    s = _openalex.work_summary({})
    assert s["year"] is None and s["cited_by_count"] == 0


# ---- C3 abstract rebuild ----

def _abs(index):
    return _openalex.work_summary({"abstract_inverted_index": index})["abstract"]


def test_abstract_position_order():
    assert _abs({"c": [2], "a": [0], "b": [1]}) == "a b c"


def test_abstract_repeated_word():
    assert _abs({"the": [0, 2], "cat": [1], "sat": [3]}) == "the cat the sat"


@pytest.mark.parametrize("index", [None, {}, "text", [], {"a": None}, {"a": []}])
def test_abstract_empty_cases(index):
    assert _abs(index) == ""


def test_abstract_skips_unusable_entries():
    assert _abs({"ok": [0], "bad": "x", "worse": ["1", None, 1.5], "fine": [1]}) == "ok fine"


# ---- C6 sweep: the other readers of response data ----

def test_referenced_works_null_cases():
    assert _openalex.referenced_works({"referenced_works": None}) == []
    assert _openalex.referenced_works({}) == []
    assert _openalex.referenced_works({"referenced_works": ["W1", None, "", 3]}) == ["W1"]


def test_cited_by_and_batch_survive_null_response_parts(monkeypatch):
    pages = iter([{"results": [None, {"id": None, "title": None}], "meta": None}])
    monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: next(pages))
    # Both works lack an OpenAlex work id, so cited_by skips them (same rule as the batch).
    assert list(_openalex.cited_by("W1", max_results=10)) == []
    for bad in (None, [], {"results": None}):
        monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: bad)
        assert _openalex.fetch_works_batch(["W1"]) == []
        assert list(_openalex.cited_by("W1")) == []


def test_batch_drops_works_without_string_id(monkeypatch):
    monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: {
        "results": [None, {"id": None}, {"title": "x"}, {"id": 3},
                    {"id": "https://openalex.org/W9"}]})
    assert _openalex.fetch_works_batch(["W9"]) == [{"id": "https://openalex.org/W9"}]


def test_arxiv_primary_category_without_term_is_empty_string(monkeypatch):
    from bibtoolkit import _arxiv

    xml = ('<feed xmlns="http://www.w3.org/2005/Atom" '
           'xmlns:arxiv="http://arxiv.org/schemas/atom"><entry><title>T</title>'
           '<arxiv:primary_category/></entry></feed>')

    class R:
        status_code = 200
        text = xml

    monkeypatch.setattr(_arxiv.requests, "get", lambda *a, **k: R())
    meta = _arxiv.fetch_metadata("2501.13956")
    assert meta["primary_category"] == "" and meta["title"] == "T"


def test_cited_by_skips_works_without_string_id(monkeypatch):
    pages = iter([{"results": [
        None, {"title": "A"}, {"id": None, "title": "B"}, {"id": 7, "title": "C"},
        {"id": "https://openalex.org/W9", "title": "Good"}], "meta": None}])
    monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: next(pages))
    out = list(_openalex.cited_by("W1", max_results=10))
    assert [o["title"] for o in out] == ["Good"]
    assert out[0]["openalex_url"] == "https://openalex.org/W9"


def test_cited_by_idless_works_count_toward_max_results(monkeypatch):
    page = {"results": [{"title": "n1"}, {"id": None}, {"id": "https://openalex.org/W1"},
                        {"id": "https://openalex.org/W2"}],
            "meta": {"next_cursor": "more"}}
    calls = []

    def fake(*a, **k):
        calls.append((a, k))
        return page

    monkeypatch.setattr(_openalex, "_get_json", fake)
    out = list(_openalex.cited_by("W1", max_results=3))
    assert [o["openalex_id"] for o in out] == ["W1"]
    assert len(calls) == 1


# ---- bool is not an int here ----

def test_bool_year_is_none():
    assert _openalex.work_summary({"publication_year": True})["year"] is None
    assert _openalex.work_summary({"publication_year": False})["year"] is None


def test_bool_cited_by_count_is_zero():
    assert _openalex.work_summary({"cited_by_count": True})["cited_by_count"] == 0
    assert _openalex.work_summary({"cited_by_count": False})["cited_by_count"] == 0
    assert _openalex.work_summary({"cited_by_count": 4})["cited_by_count"] == 4


# ---- resolve refuses a fetched work that has no OpenAlex work id ----

BAD_WORKS = [None, [], {"title": "Ghost"}, {"title": "Ghost", "id": None},
             {"title": "Ghost", "id": 3}, {"title": "Ghost", "id": ""},
             {"title": "Ghost", "id": " "}, {"title": "Ghost", "id": "garbage"},
             {"title": "Ghost", "id": "https://openalex.org/"}]


@pytest.mark.parametrize("bad", BAD_WORKS, ids=repr)
@pytest.mark.parametrize("raw", ["10.1234/abc", "W123"])
def test_resolve_refuses_work_without_work_id(monkeypatch, bad, raw):
    from research_index import resolve
    monkeypatch.setattr(resolve._openalex, "fetch_work", lambda s: bad)
    with pytest.raises(resolve.ResolveError) as ei:
        resolve.resolve(raw)
    assert "without an OpenAlex work id" in str(ei.value)
    assert raw in str(ei.value)
