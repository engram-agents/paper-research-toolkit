"""T8 shortfall, T9 identity, T11 one-parser rule, and the rest of `ri fetch`."""

import json

import pytest

from bibtoolkit import _arxiv, _openalex
from research_index import store

from .ri_fakes import arxiv_meta, counts, help_text, oa_work, run_cli, run_json


@pytest.fixture
def api(monkeypatch):
    """Fake OpenAlex and arXiv. Tests fill `api.oa[query]` / `api.ax[query]`."""
    class Api:
        oa, ax, oa_calls, ax_calls = {}, {}, [], []

    a = Api()
    a.oa, a.ax, a.oa_calls, a.ax_calls = {}, {}, [], []

    def search_works(filter_str, per_page=200, sort="publication_date:desc"):
        a.oa_calls.append(filter_str)
        q = filter_str.split("title_and_abstract.search:")[1].split(",from_")[0]
        v = a.oa.get(q, ([], 0))
        if isinstance(v, Exception):
            raise v
        return v

    def search(query, since=None, **kw):
        a.ax_calls.append(query)
        v = a.ax.get(query, [])
        if isinstance(v, Exception):
            raise v
        return _arxiv.SearchResult(entries=v, read=len(v), pages=1)

    monkeypatch.setattr(_openalex, "search_works", search_works)
    monkeypatch.setattr(_arxiv, "search", search)
    return a


def _topics(tmp_path, *topics):
    f = tmp_path / "topics.json"
    f.write_text(json.dumps(list(topics)))
    return str(f)


def T(name, oa="", ax="", why="because"):
    return {"name": name, "why": why, "openalex": oa, "arxiv": ax}


def fetch(tmp_path, *topics, extra=()):
    return run_cli("fetch", "--topics", _topics(tmp_path, *topics), "--since", "2026-01-01",
                   "--db", tmp_path / "i.db", *extra)


def test_fetch_adds_works_and_one_discovered_event_per_work(tmp_path, api):
    api.oa["agent memory"] = ([oa_work(1, "Alpha", doi="10.1/a"), oa_work(2, "Beta")], 2)
    api.ax['all:"agent memory"'] = [arxiv_meta("2501.00001", "Gamma")]
    out = run_json("fetch", "--topics", _topics(tmp_path, T("memory", "agent memory", "agent memory")),
                   "--since", "2026-01-01", "--db", tmp_path / "i.db")
    assert out["new"] == 3 and out["refound"] == 0 and out["shortfalls"] == [] and out["failures"] == []
    assert api.oa_calls == ["title_and_abstract.search:agent memory,from_publication_date:2026-01-01"]
    conn = store.connect(tmp_path / "i.db")
    ev = [e for w in range(1, 4) for e in store.events_of(conn, w) if e["kind"] == "discovered"]
    assert len(ev) == 3 and all(e["run"] == out["run"] and e["data"]["source"] == "fetch" for e in ev)
    assert ev[0]["data"] == {"source": "fetch", "topics": ["memory"], "query": "agent memory"}
    assert ev[2]["data"]["query"] == 'all:"agent memory"'      # the arXiv work: what was sent


def test_refound_work_gets_a_new_discovered_event_and_is_not_new(tmp_path, api):
    api.oa["q"] = ([oa_work(1, "Alpha", doi="10.1/a")], 1)
    assert run_json("fetch", "--topics", _topics(tmp_path, T("t", "q")), "--since", "2026-01-01",
                    "--db", tmp_path / "i.db")["new"] == 1
    second = run_json("fetch", "--topics", _topics(tmp_path, T("t", "q")), "--since", "2026-01-01",
                      "--db", tmp_path / "i.db")
    assert second["new"] == 0 and second["refound"] == 1
    conn = store.connect(tmp_path / "i.db")
    assert len([e for e in store.events_of(conn, 1) if e["kind"] == "discovered"]) == 2


def test_t8_truncated_openalex_reports_on_stderr_and_in_json(tmp_path, api):
    api.oa["q"] = ([oa_work(n, f"Paper {n}") for n in range(1, 201)], 350)
    rc, out, err = fetch(tmp_path, T("topicA", "q"), extra=("--json",))
    assert rc == 3
    assert "TRUNCATED openalex [topicA]: 200 of 350" in err
    assert json.loads(out)["shortfalls"] == [
        {"topic": "topicA", "source": "openalex", "got": 200, "count": 350}]


def test_no_shortfall_when_all_rows_returned(tmp_path, api):
    api.oa["q"] = ([oa_work(1, "A")], 1)
    rc, out, err = fetch(tmp_path, T("a", "q"), extra=("--json",))
    assert "TRUNCATED" not in err and json.loads(out)["shortfalls"] == []


def test_t8_source_failure_is_listed_and_the_run_continues(tmp_path, api):
    api.oa["qa"] = _openalex.OpenAlexError("boom")
    api.ax["all:qa"] = RuntimeError("arxiv throttled")
    api.oa["qb"] = ([oa_work(5, "Survivor")], 1)
    rc, out, err = fetch(tmp_path, T("A", "qa", "qa"), T("B", "qb"), extra=("--json",))
    assert rc == 3
    assert "SOURCE FAILED openalex [A]: boom" in err
    assert "SOURCE FAILED arxiv [A]: arxiv throttled" in err
    res = json.loads(out)
    assert {(f["source"], f["topic"]) for f in res["failures"]} == {("openalex", "A"), ("arxiv", "A")}
    assert res["new"] == 1


def test_failure_is_in_text_output_too(tmp_path, api):
    api.oa["q"] = _openalex.OpenAlexError("down")
    rc, out, err = fetch(tmp_path, T("A", "q"))
    assert rc == 3 and "SOURCE FAILED openalex [A]: down" in out


def test_t9_same_paper_from_both_sources_is_one_work_with_both_topics(tmp_path, api):
    api.oa["qa"] = ([oa_work(1, "Same Paper", doi="10.48550/arXiv.2501.13956")], 1)
    api.ax["all:qb"] = [arxiv_meta("2501.13956", "Same Paper")]
    out = run_json("fetch", "--topics", _topics(tmp_path, T("A", "qa"), T("B", "", "qb")),
                   "--since", "2026-01-01", "--db", tmp_path / "i.db")
    assert out["new"] == 1
    conn = store.connect(tmp_path / "i.db")
    assert counts(conn)[0] == 1
    ev = [e for e in store.events_of(conn, 1) if e["kind"] == "discovered"]
    assert len(ev) == 1 and ev[0]["data"]["topics"] == ["A", "B"]


def test_t9_title_only_match_is_maybe_same_never_a_merge(tmp_path, api):
    api.oa["qa"] = ([oa_work(1, "Memory for Agents")], 1)
    api.ax["all:qb"] = [arxiv_meta("2501.00007", "Memory for agents")]
    out = run_json("fetch", "--topics", _topics(tmp_path, T("A", "qa"), T("B", "", "qb")),
                   "--since", "2026-01-01", "--db", tmp_path / "i.db")
    assert out["new"] == 2
    conn = store.connect(tmp_path / "i.db")
    assert counts(conn)[0] == 2 and conn.execute("SELECT COUNT(*) FROM maybe_same").fetchone()[0] == 1


def test_t11_null_primary_location_and_author_do_not_raise(tmp_path, api):
    w = oa_work(9, "Nully", primary_location=None, authorships=[None, {"author": None}],
                ids=None, abstract_inverted_index=None)
    api.oa["q"] = ([w], 1)
    rc, out, err = fetch(tmp_path, T("A", "q"))
    assert rc == 0, err
    conn = store.connect(tmp_path / "i.db")
    assert counts(conn)[0] == 1


def test_work_without_openalex_id_is_skipped_and_reported(tmp_path, api):
    api.oa["q"] = ([{"title": "Ghost", "id": None}, oa_work(1, "Real")], 2)
    rc, out, err = fetch(tmp_path, T("A", "q"), extra=("--json",))
    assert rc == 0 and json.loads(out)["new"] == 1
    assert json.loads(out)["topics"][0]["openalex"]["skipped"] == 1


def test_arxiv_entries_older_than_since_are_dropped(tmp_path, api):
    api.ax["all:q"] = [arxiv_meta("2501.00001", "Old", published="2025-12-31"),
                   arxiv_meta("2501.00002", "Fresh", published="2026-01-01")]
    out = run_json("fetch", "--topics", _topics(tmp_path, T("A", "", "q")), "--since", "2026-01-01",
                   "--db", tmp_path / "i.db")
    assert out["new"] == 1


def test_default_since_is_seven_days_back(tmp_path, api):
    from datetime import datetime, timedelta, timezone
    api.oa["q"] = ([], 0)
    run_json("fetch", "--topics", _topics(tmp_path, T("A", "q")), "--db", tmp_path / "i.db")
    want = (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()
    assert api.oa_calls[0].endswith(f"from_publication_date:{want}")


def test_dry_run_writes_nothing_but_reports(tmp_path, api):
    api.oa["q"] = ([oa_work(1, "A"), oa_work(2, "B")], 2)
    out = run_json("fetch", "--topics", _topics(tmp_path, T("A", "q")), "--since", "2026-01-01",
                   "--dry", "--db", tmp_path / "i.db")
    assert out["new"] == 2 and out["dry"] is True
    assert counts(store.connect(tmp_path / "i.db")) == (0, 0)


def test_refuses_topic_without_name_and_comma_in_openalex_query(tmp_path, api):
    for bad in ({"why": "x", "openalex": "q"}, T("A", "one, two"), "notadict"):
        rc, out, err = fetch(tmp_path, bad)
        assert rc == 2 and err.startswith("ERROR"), bad
    assert counts(store.connect(tmp_path / "i.db")) == (0, 0)
    assert api.oa_calls == [] and api.ax_calls == []


def test_non_list_topics_file_refused(tmp_path, api):
    f = tmp_path / "t.json"
    f.write_text('{"name": "x"}')
    rc, out, err = run_cli("fetch", "--topics", f, "--db", tmp_path / "i.db")
    assert rc == 2


@pytest.mark.parametrize("blank", ["   ", " ", "\t"])
def test_a_blank_openalex_query_is_refused_like_a_blank_arxiv_query(tmp_path, api, blank):
    rc, out, err = fetch(tmp_path, T("A", blank, ""))
    assert rc == 2 and "topic 'A': the openalex query is empty" in err
    assert api.oa_calls == [] and api.ax_calls == []
    assert counts(store.connect(tmp_path / "i.db")) == (0, 0)
    rc, out, err = fetch(tmp_path, T("A", "", blank))
    assert rc == 2 and "the arxiv query is empty" in err          # the rule it mirrors


@pytest.mark.parametrize("topic", [
    {"name": "A", "openalex": "", "arxiv": "q"}, {"name": "A", "openalex": None, "arxiv": "q"},
    {"name": "A", "arxiv": "q"}], ids=["empty", "null", "missing"])
def test_an_empty_null_or_missing_openalex_query_still_skips_openalex(tmp_path, api, topic):
    rc, out, err = fetch(tmp_path, topic)
    assert rc == 0, err
    assert api.oa_calls == [] and len(api.ax_calls) == 1


def test_identity_conflict_is_reported_and_the_run_continues(tmp_path, api):
    # two works already in the index; one fetched record names both -> conflict, skipped
    conn = store.connect(tmp_path / "i.db")
    store.upsert_work(conn, {"title": "X", "doi": "10.1/x"})
    store.upsert_work(conn, {"title": "Y", "openalex": "W2"})
    conn.commit()
    conn.close()
    api.oa["q"] = ([oa_work(2, "Both", doi="10.1/x"), oa_work(3, "Fine")], 2)
    rc, out, err = fetch(tmp_path, T("A", "q"), extra=("--json",))
    assert rc == 3 and "SKIPPED" in err
    res = json.loads(out)
    assert res["new"] == 1 and len(res["failures"]) == 1


# ---------------- round 2: arXiv paging, exit status, reporting what was dropped ----------------

IN, OLD = "2026-02-01", "2025-12-01"


class ArxivHttp:
    """Fake arXiv over HTTP. `pages` maps `start` to a list of (arxiv_id_or_raw, published)."""

    def __init__(self):
        self.pages, self.starts, self.params = {}, [], []
        self.n = 0
        self.total = None            # the feed's opensearch:totalResults; None leaves it out

    def entry(self, published, aid=None):
        self.n += 1
        return (aid or f"2601.{self.n:05d}", published)

    def full_page(self, published=IN):
        return [self.entry(published) for _ in range(_arxiv.ARXIV_PAGE_SIZE)]

    def get(self, url, params=None, headers=None, timeout=None):
        self.params.append(dict(params))
        self.starts.append(params.get("start", 0))
        rows = self.pages.get(params.get("start", 0), [])

        total = ("" if self.total is None else
                 "<opensearch:totalResults xmlns:opensearch='http://a9.com/-/spec/opensearch/1.1/'>"
                 f"{self.total}</opensearch:totalResults>")

        class R:
            status_code = 200
            text = ("<?xml version='1.0'?><feed xmlns='http://www.w3.org/2005/Atom'>" + total + "".join(
                f"<entry><id>http://arxiv.org/abs/{aid}v1</id>"
                + (f"<published>{pub}T00:00:00Z</published>" if pub else "")
                + f"<title>T {aid}</title><summary>S</summary></entry>" for aid, pub in rows)
                + "</feed>")
        return R()


@pytest.fixture
def ax(monkeypatch):
    h = ArxivHttp()
    monkeypatch.setattr(_arxiv.requests, "get", h.get)
    monkeypatch.setattr(_arxiv, "_throttle", lambda: None)
    return h


def test_arxiv_pages_until_an_entry_older_than_since(tmp_path, ax):
    size = _arxiv.ARXIV_PAGE_SIZE
    ax.pages = {0: ax.full_page(), size: ax.full_page(), 2 * size: ax.full_page(),
                3 * size: ax.full_page()[:-1] + [ax.entry(OLD)]}
    rc, out, err = fetch(tmp_path, T("A", "", "q"), extra=("--json",))
    assert rc == 0, err
    res = json.loads(out)
    assert ax.starts == [0, size, 2 * size, 3 * size]
    assert res["new"] == 4 * size - 1 and res["shortfalls"] == [] and "TRUNCATED" not in err
    assert all(p["sortBy"] == "submittedDate" and p["sortOrder"] == "descending"
               and p["max_results"] == size for p in ax.params)


def test_arxiv_only_full_in_window_pages_stops_at_the_cap_and_reports_it(tmp_path, ax):
    size, cap = _arxiv.ARXIV_PAGE_SIZE, _arxiv.ARXIV_MAX_PAGES
    assert (size, cap) == (40, 5)
    ax.pages = {i * size: ax.full_page() for i in range(cap + 3)}
    rc, out, err = fetch(tmp_path, T("A", "", "q"), extra=("--json",))
    assert len(ax.starts) == cap
    assert "TRUNCATED arxiv [A]: 200+ in window, read 200" in err
    res = json.loads(out)
    assert [(s["source"], s["topic"]) for s in res["shortfalls"]] == [("arxiv", "A")]
    assert res["new"] == cap * size
    assert rc == 3


def test_arxiv_truncation_line_is_in_the_text_output_too(tmp_path, ax):
    size, cap = _arxiv.ARXIV_PAGE_SIZE, _arxiv.ARXIV_MAX_PAGES
    ax.pages = {i * size: ax.full_page() for i in range(cap)}
    rc, out, err = fetch(tmp_path, T("A", "", "q"))
    assert "TRUNCATED arxiv [A]: 200+ in window, read 200" in out and rc == 3


def test_arxiv_short_first_page_is_one_call_and_no_shortfall(tmp_path, ax):
    ax.pages = {0: [ax.entry(IN) for _ in range(7)]}
    ax.total = 7
    rc, out, err = fetch(tmp_path, T("A", "", "q"), extra=("--json",))
    assert ax.starts == [0] and rc == 0 and json.loads(out)["shortfalls"] == []
    assert json.loads(out)["new"] == 7


def test_arxiv_full_last_page_with_an_older_entry_is_not_a_truncation(tmp_path, ax):
    size, cap = _arxiv.ARXIV_PAGE_SIZE, _arxiv.ARXIV_MAX_PAGES
    ax.pages = {i * size: ax.full_page() for i in range(cap - 1)}
    ax.pages[(cap - 1) * size] = ax.full_page()[:-1] + [ax.entry(OLD)]
    rc, out, err = fetch(tmp_path, T("A", "", "q"), extra=("--json",))
    assert len(ax.starts) == cap and rc == 0 and json.loads(out)["shortfalls"] == []


def test_arxiv_dropped_entries_are_reported_in_text_and_on_stderr(tmp_path, ax):
    ax.pages = {0: [ax.entry(IN), ax.entry(IN, aid="hep-th/9901001"), ax.entry(""),
                    ax.entry(IN, aid="cs/0501001"), ax.entry(OLD)]}
    rc, out, err = fetch(tmp_path, T("A", "", "q"))
    assert rc == 0, err
    assert "arxiv 1 (3 dropped: 2 old-style id, 1 no published date)" in out
    assert "SKIPPED arxiv [A]: 2 entries with an old-style id" in err
    assert "SKIPPED arxiv [A]: 1 entry without a published date" in err


def test_arxiv_entries_older_than_since_are_not_counted_as_dropped(tmp_path, ax):
    ax.pages = {0: [ax.entry(IN), ax.entry(OLD)]}
    rc, out, err = fetch(tmp_path, T("A", "", "q"))
    assert "arxiv 1" in out and "dropped" not in out and "SKIPPED" not in err


def test_openalex_skipped_rows_are_in_text_and_on_stderr(tmp_path, api):
    api.oa["q"] = ([{"title": "Ghost", "id": None}, oa_work(1, "Real")], 2)
    rc, out, err = fetch(tmp_path, T("A", "q"))
    assert rc == 0, err
    assert "openalex 1 of 2 (1 skipped: no work id)" in out
    assert "SKIPPED openalex [A]: 1 row without a work id" in err


def test_openalex_response_without_a_results_list_is_a_failure(tmp_path, api, monkeypatch):
    monkeypatch.undo()                                     # drop the stubbed search_works
    monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: {"error": "rate limited"})
    rc, out, err = fetch(tmp_path, T("A", "q"), extra=("--json",))
    assert rc == 3
    res = json.loads(out)
    assert [(f["source"], f["topic"]) for f in res["failures"]] == [("openalex", "A")]
    assert "SOURCE FAILED openalex [A]" in err


def test_exit_0_when_clean(tmp_path, api):
    api.oa["q"] = ([oa_work(1, "A")], 1)
    assert fetch(tmp_path, T("A", "q"))[0] == 0


def test_exit_3_when_one_source_fails_and_the_rest_is_still_written(tmp_path, api):
    api.oa["qa"] = _openalex.OpenAlexError("boom")
    api.oa["qb"] = ([oa_work(5, "Survivor")], 1)
    rc, out, err = fetch(tmp_path, T("A", "qa"), T("B", "qb"))
    assert rc == 3
    assert counts(store.connect(tmp_path / "i.db"))[0] == 1


def test_exit_3_on_one_shortfall(tmp_path, api):
    api.oa["q"] = ([oa_work(1, "A")], 5)
    rc, out, err = fetch(tmp_path, T("A", "q"))
    assert rc == 3 and "TRUNCATED openalex [A]: 1 of 5" in err
    assert counts(store.connect(tmp_path / "i.db"))[0] == 1


def test_exit_3_when_every_source_fails(tmp_path, api):
    api.oa["q"] = _openalex.OpenAlexError("down")
    api.ax["all:q"] = RuntimeError("down too")
    rc, out, err = fetch(tmp_path, T("A", "q", "q"))
    assert rc == 3 and counts(store.connect(tmp_path / "i.db")) == (0, 0)


def test_skipped_rows_alone_do_not_change_the_exit_code(tmp_path, api):
    api.oa["q"] = ([{"title": "Ghost", "id": None}], 1)
    assert fetch(tmp_path, T("A", "q"))[0] == 0


def test_usage_errors_stay_2(tmp_path, api):
    rc, out, err = run_cli("fetch", "--topics", tmp_path / "missing.json", "--db", tmp_path / "i.db")
    assert rc == 2


def test_exit_codes_are_stated_in_help_and_docstring():
    from research_index import intake
    helptext = help_text("fetch")
    assert "Exit status: 0 clean; 3 when any source failed" in helptext
    assert "3" in intake.__doc__ and "exit" in intake.__doc__.lower()
