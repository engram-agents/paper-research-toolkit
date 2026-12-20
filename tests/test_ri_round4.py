"""Round 4: an arXiv error feed is a failure, an OpenAlex reply needs a usable count, the page
cap is not TRUNCATED when the feed total says the read was complete, arxiv phrases hold plain
spaces only."""

import json

import pytest

from bibtoolkit import _arxiv, _openalex
from research_index import intake
from research_index.errors import CliError

from .test_ri_fetch import IN, ArxivHttp, T, _topics, api, fetch  # noqa: F401 (api: fixture)

# The reply arXiv sends for a bad request, as captured from the live API.
ERROR_FEED = """<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns="http://www.w3.org/2005/Atom">
  <id>https://arxiv.org/</id>
  <title>arXiv Search Results</title>
  <updated>2026-12-20T21:24:24Z</updated>
  <opensearch:itemsPerPage>1</opensearch:itemsPerPage>
  <opensearch:totalResults>1</opensearch:totalResults>
  <opensearch:startIndex>0</opensearch:startIndex>
  <entry>
    <id>https://arxiv.org/api/errors</id>
    <title>Error</title>
    <updated>2026-12-20T21:24:24Z</updated>
    <link href="https://arxiv.org/api/errors" rel="alternate" type="text/html"/>
    <summary>Invalid query string: '('</summary>
    <author>
      <name>arXiv api core</name>
    </author>
  </entry>
</feed>
"""


class _Resp:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status


def _serve(monkeypatch, text, status=200):
    monkeypatch.setattr(_arxiv.requests, "get", lambda *a, **k: _Resp(text, status))
    monkeypatch.setattr(_arxiv, "_throttle", lambda: None)


# ---------------- 1. an arXiv error feed is always a failure ----------------

def test_error_feed_with_200_is_a_failed_source_exit_3(tmp_path, monkeypatch):
    _serve(monkeypatch, ERROR_FEED)
    rc, out, err = fetch(tmp_path, T("A", "", "foo (bar) AND baz"), extra=("--json",))
    assert rc == 3
    assert "SOURCE FAILED arxiv [A]: arxiv API error: Invalid query string: '('" in err
    assert "SKIPPED arxiv" not in err and "old-style" not in err
    res = json.loads(out)
    assert [(f["source"], f["topic"]) for f in res["failures"]] == [("arxiv", "A")]


def test_error_feed_with_400_carries_the_status_and_the_summary(tmp_path, monkeypatch):
    _serve(monkeypatch, ERROR_FEED, 400)
    rc, out, err = fetch(tmp_path, T("A", "", "q"), extra=("--json",))
    assert rc == 3
    assert "SOURCE FAILED arxiv [A]: arxiv API returned 400: Invalid query string: '('" in err
    assert json.loads(out)["failures"][0]["error"] == \
        "arxiv API returned 400: Invalid query string: '('"


def test_a_non_200_without_an_error_entry_keeps_the_old_message(monkeypatch):
    _serve(monkeypatch, "<feed xmlns='http://www.w3.org/2005/Atom'></feed>", 503)
    with pytest.raises(RuntimeError) as e:
        _arxiv.search("q")
    assert str(e.value) == "arxiv API returned 503"
    _serve(monkeypatch, "Bad gateway", 502)
    with pytest.raises(RuntimeError) as e:
        _arxiv.search("q")
    assert str(e.value) == "arxiv API returned 502"


def test_error_feed_with_an_empty_summary_says_no_message(monkeypatch):
    _serve(monkeypatch, ERROR_FEED.replace("<summary>Invalid query string: '('</summary>",
                                           "<summary>  </summary>"))
    with pytest.raises(RuntimeError) as e:
        _arxiv.search("q")
    assert str(e.value) == "arxiv API error: no message"


def test_error_entry_beside_real_entries_still_fails(monkeypatch):
    real = ("<entry><id>http://arxiv.org/abs/2601.00001v1</id><published>2026-02-01T00:00:00Z"
            "</published><title>T</title><summary>S</summary></entry>")
    _serve(monkeypatch, ERROR_FEED.replace("<entry>", real + "<entry>", 1))
    with pytest.raises(RuntimeError, match="arxiv API error"):
        _arxiv.search("q")


def test_fetch_metadata_does_not_read_the_error_entry_as_a_paper(monkeypatch):
    _serve(monkeypatch, ERROR_FEED)
    assert _arxiv.fetch_metadata("2501.13956") is None       # the existing "not found" contract
    _serve(monkeypatch, ERROR_FEED, 400)
    assert _arxiv.fetch_metadata("2501.13956") is None


# ---------------- 2. OpenAlex: a reply without a usable count is a failure ----------------

def _oa_payload(meta):
    p = {"results": [{"id": "https://openalex.org/W1", "title": "A"}]}
    if meta != "absent":
        p["meta"] = meta
    return p


@pytest.mark.parametrize("meta", ["absent", None, {}, {"count": None}, {"count": "7"},
                                  {"count": -1}, {"count": True}, {"count": 1.5}, "x"])
def test_openalex_search_works_without_a_usable_count_is_a_failure(monkeypatch, meta):
    monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: _oa_payload(meta))
    with pytest.raises(_openalex.OpenAlexError, match="count"):
        _openalex.search_works("f")


def test_openalex_search_works_accepts_a_zero_count(monkeypatch):
    monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: {"results": [], "meta": {"count": 0}})
    assert _openalex.search_works("f") == ([], 0)


@pytest.mark.parametrize("meta", ["absent", None, {"count": None}, {"count": "7"}])
def test_fetch_lists_an_openalex_reply_without_a_count_as_a_failure(tmp_path, monkeypatch, meta):
    monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: _oa_payload(meta))
    rc, out, err = fetch(tmp_path, T("A", "q"), extra=("--json",))
    assert rc == 3 and "SOURCE FAILED openalex [A]:" in err
    assert [(f["source"], f["topic"]) for f in json.loads(out)["failures"]] == [("openalex", "A")]


# ---------------- 3. no TRUNCATED when the feed total shows the read is complete ----------------

@pytest.fixture
def ax(monkeypatch):
    h = ArxivHttp()
    monkeypatch.setattr(_arxiv.requests, "get", h.get)
    monkeypatch.setattr(_arxiv, "_throttle", lambda: None)
    return h


def _five_full_pages(ax, total):
    size, cap = _arxiv.ARXIV_PAGE_SIZE, _arxiv.ARXIV_MAX_PAGES
    ax.pages = {i * size: ax.full_page() for i in range(cap)}
    ax.total = total


def test_five_full_pages_and_a_total_of_exactly_200_is_complete(tmp_path, ax):
    _five_full_pages(ax, 200)
    rc, out, err = fetch(tmp_path, T("A", "", "q"), extra=("--json",))
    assert rc == 0, err
    assert json.loads(out)["shortfalls"] == [] and "TRUNCATED" not in err
    assert len(ax.starts) == _arxiv.ARXIV_MAX_PAGES


def test_five_full_pages_and_a_total_of_201_is_truncated(tmp_path, ax):
    _five_full_pages(ax, 201)
    rc, out, err = fetch(tmp_path, T("A", "", "q"), extra=("--json",))
    assert rc == 3 and "TRUNCATED arxiv [A]" in err
    assert [s["kind"] for s in json.loads(out)["shortfalls"]] == ["truncated"]


@pytest.mark.parametrize("total", [None, "many"])
def test_five_full_pages_without_an_integer_total_is_truncated(ax, total):
    _five_full_pages(ax, total)
    assert _arxiv.search("q", "2026-01-01").truncated


def test_search_result_is_not_truncated_when_the_total_is_complete(ax):
    _five_full_pages(ax, 150)            # the feed says fewer than were read: still complete
    assert not _arxiv.search("q", "2026-01-01").truncated


# ---------------- 4. arxiv phrases hold plain spaces only ----------------

@pytest.mark.parametrize("bad", ["x\ty", "x\ny", "x\ry", "x y\x0bz", "x\x00y", "x\u00a0y"])
def test_load_topics_refuses_whitespace_other_than_a_plain_space(tmp_path, bad):
    f = tmp_path / "t.json"
    f.write_text(json.dumps([{"name": "Topic X", "arxiv": bad}]))
    with pytest.raises(CliError) as e:
        intake.load_topics(f)
    assert "Topic X" in str(e.value)


def test_load_topics_still_accepts_plain_spaces(tmp_path):
    f = tmp_path / "t.json"
    f.write_text(json.dumps([{"name": "A", "arxiv": "long term  memory AND agent"}]))
    assert len(intake.load_topics(f)) == 1
