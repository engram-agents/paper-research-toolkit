"""One parser per source: the new search entry points and the record mapping."""

import pytest

from bibtoolkit import _arxiv, _openalex
from research_index import resolve

from .ri_fakes import arxiv_meta, oa_work

FEED = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
 <entry><id>http://arxiv.org/abs/2501.13956v2</id><updated>2026-02-02T00:00:00Z</updated>
  <published>2026-01-12T10:00:00Z</published><title> Zep Paper </title>
  <summary> About memory. </summary><author><name>Ann A</name></author>
  <arxiv:primary_category term="cs.AI"/><arxiv:comment>12 pages</arxiv:comment></entry>
 <entry><id>http://arxiv.org/abs/2502.00001v1</id><updated>2026-02-03T00:00:00Z</updated>
  <published>2026-02-03T10:00:00Z</published><title>Second</title><summary>S</summary>
  <author><name>Bob B</name></author></entry>
 <entry><id>http://arxiv.org/abs/hep-th/9901001v1</id><published>1999-01-01T00:00:00Z</published>
  <title>Old id style</title><summary>x</summary></entry>
</feed>"""


class _Resp:
    status_code = 200

    def __init__(self, text):
        self.text = text


@pytest.fixture
def feed(monkeypatch):
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(params)
        return _Resp(FEED)

    monkeypatch.setattr(_arxiv.requests, "get", fake_get)
    monkeypatch.setattr(_arxiv, "_throttle", lambda: None)
    return calls


def test_arxiv_search_returns_fetch_metadata_shape(feed):
    res = _arxiv.search('all:"agent memory"')
    got = res.entries
    assert [g["arxiv_id"] for g in got] == ["2501.13956", "2502.00001"]   # old-style id dropped
    assert res.dropped == {"old-style id": 1} and res.read == 3 and not res.truncated
    assert got[0] == {"arxiv_id": "2501.13956", "title": "Zep Paper", "authors": ["Ann A"],
                      "abstract": "About memory.", "primary_category": "cs.AI",
                      "published": "2026-01-12", "updated": "2026-02-02", "comment": "12 pages"}
    assert feed[0]["search_query"] == 'all:"agent memory"'
    assert feed[0]["max_results"] == _arxiv.ARXIV_PAGE_SIZE and feed[0]["start"] == 0


def test_arxiv_search_and_fetch_share_one_entry_parser(feed):
    one = _arxiv.fetch_metadata("2501.13956")
    assert one == _arxiv.search("q").entries[0]


def test_arxiv_search_failure_modes(monkeypatch):
    monkeypatch.setattr(_arxiv, "_throttle", lambda: None)
    monkeypatch.setattr(_arxiv.requests, "get", lambda *a, **k: _Resp("Rate exceeded."))
    with pytest.raises(RuntimeError):
        _arxiv.search("q")


def test_arxiv_pause_between_requests(monkeypatch):
    slept = []

    class T:
        monotonic = staticmethod(lambda: 100.0)
        sleep = staticmethod(slept.append)

    monkeypatch.setattr(_arxiv, "time", T)
    monkeypatch.setattr(_arxiv.requests, "get", lambda *a, **k: _Resp(FEED))
    monkeypatch.setattr(_arxiv, "_last_call_at", 0.0)
    _arxiv.search("a", page_size=40, max_pages=1)    # first request: no pause
    _arxiv.search("b", page_size=40, max_pages=1)    # second, no time passed: the 3 second pause
    assert slept == [3.0]


def test_openalex_search_works_passes_params_and_returns_count(monkeypatch):
    seen = {}

    def fake(url, params=None, timeout=30):
        seen.update(url=url, params=params)
        return {"meta": {"count": 350}, "results": [oa_work(1, "A"), None, oa_work(2, "B")]}

    monkeypatch.setattr(_openalex, "_get_json", fake)
    works, count = _openalex.search_works("title_and_abstract.search:x,from_publication_date:2026-01-01")
    assert count == 350 and [w["title"] for w in works if w] == ["A", "B"]
    assert seen["url"].endswith("/works")
    assert seen["params"]["filter"].startswith("title_and_abstract.search:x")
    assert seen["params"]["per-page"] == 200 and seen["params"]["sort"] == "publication_date:desc"


@pytest.mark.parametrize("payload", [None, {}, {"meta": None, "results": None},
                                     {"meta": {"count": None}, "results": "x"},
                                     {"error": "rate limited"}])
def test_openalex_search_works_without_a_results_list_is_a_failure(monkeypatch, payload):
    monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: payload)
    with pytest.raises(_openalex.OpenAlexError):
        _openalex.search_works("f")


@pytest.mark.parametrize("payload", [{"results": []}, {"meta": None, "results": []},
                                     {"meta": {"count": None}, "results": [None, "x"]}])
def test_openalex_search_works_null_safe(monkeypatch, payload):
    monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: payload)
    works, count = _openalex.search_works("f")
    assert works == [] and count == 0


def test_work_summary_carries_publication_date():
    assert _openalex.work_summary(oa_work(1, "A", date="2026-03-04"))["publication_date"] == "2026-03-04"
    assert _openalex.work_summary({"publication_date": None})["publication_date"] == ""


def test_record_from_openalex_and_resolve_share_the_mapping(monkeypatch):
    rec = resolve.record_from_openalex(oa_work(7, "T", doi="10.1/z", date="2026-03-04"))
    assert rec["openalex"] == "W7" and rec["doi"] == "10.1/z" and rec["title"] == "T"
    assert rec["date"] == "2026-03-04" and rec["year"] == "2026" and rec["abstract"] == "alpha beta"
    seen = []
    monkeypatch.setattr(resolve, "record_from_openalex", lambda w: seen.append(w) or {"x": 1})
    monkeypatch.setattr(resolve._openalex, "fetch_work", lambda s: oa_work(7, "T"))
    assert resolve.resolve("W7") == {"x": 1} and len(seen) == 1


def test_record_from_arxiv_and_resolve_share_the_mapping(monkeypatch):
    rec = resolve.record_from_arxiv(arxiv_meta("2501.13956", "P"))
    assert rec["arxiv"] == "2501.13956" and rec["type"] == "preprint" and rec["date"] == "2026-01-12"
    assert rec["url"] == "https://arxiv.org/abs/2501.13956" and rec["year"] == "2026"
    seen = []
    monkeypatch.setattr(resolve, "record_from_arxiv", lambda m: seen.append(m) or {"x": 2})
    monkeypatch.setattr(resolve._arxiv, "fetch_metadata", lambda i: arxiv_meta("2501.13956", "P"))
    assert resolve.resolve("2501.13956") == {"x": 2} and len(seen) == 1
