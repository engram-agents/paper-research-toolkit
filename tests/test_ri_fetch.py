"""T8 shortfall, T9 identity, T11 one-parser rule, and the rest of `ri fetch`."""

import json

import pytest

from bibtoolkit import _arxiv, _openalex
from research_index import store

from .ri_fakes import arxiv_meta, counts, oa_work, run_cli, run_json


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

    def search(query, max_results=40):
        a.ax_calls.append(query)
        v = a.ax.get(query, [])
        if isinstance(v, Exception):
            raise v
        return v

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
    api.ax["agent memory"] = [arxiv_meta("2501.00001", "Gamma")]
    out = run_json("fetch", "--topics", _topics(tmp_path, T("memory", "agent memory", "agent memory")),
                   "--since", "2026-01-01", "--db", tmp_path / "i.db")
    assert out["new"] == 3 and out["refound"] == 0 and out["shortfalls"] == [] and out["failures"] == []
    assert api.oa_calls == ["title_and_abstract.search:agent memory,from_publication_date:2026-01-01"]
    conn = store.connect(tmp_path / "i.db")
    ev = [e for w in range(1, 4) for e in store.events_of(conn, w) if e["kind"] == "discovered"]
    assert len(ev) == 3 and all(e["run"] == out["run"] and e["data"]["source"] == "fetch" for e in ev)
    assert ev[0]["data"] == {"source": "fetch", "topics": ["memory"], "query": "agent memory"}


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
    assert rc == 0
    assert "TRUNCATED openalex [topicA]: 200 of 350" in err
    assert json.loads(out)["shortfalls"] == [
        {"topic": "topicA", "source": "openalex", "got": 200, "count": 350}]


def test_no_shortfall_when_all_rows_returned(tmp_path, api):
    api.oa["q"] = ([oa_work(1, "A")], 1)
    rc, out, err = fetch(tmp_path, T("a", "q"), extra=("--json",))
    assert "TRUNCATED" not in err and json.loads(out)["shortfalls"] == []


def test_t8_source_failure_is_listed_and_the_run_continues(tmp_path, api):
    api.oa["qa"] = _openalex.OpenAlexError("boom")
    api.ax["qa"] = RuntimeError("arxiv throttled")
    api.oa["qb"] = ([oa_work(5, "Survivor")], 1)
    rc, out, err = fetch(tmp_path, T("A", "qa", "qa"), T("B", "qb"), extra=("--json",))
    assert rc == 0
    assert "SOURCE FAILED openalex [A]: boom" in err
    assert "SOURCE FAILED arxiv [A]: arxiv throttled" in err
    res = json.loads(out)
    assert {(f["source"], f["topic"]) for f in res["failures"]} == {("openalex", "A"), ("arxiv", "A")}
    assert res["new"] == 1


def test_failure_is_in_text_output_too(tmp_path, api):
    api.oa["q"] = _openalex.OpenAlexError("down")
    rc, out, err = fetch(tmp_path, T("A", "q"))
    assert rc == 0 and "SOURCE FAILED openalex [A]: down" in out


def test_t9_same_paper_from_both_sources_is_one_work_with_both_topics(tmp_path, api):
    api.oa["qa"] = ([oa_work(1, "Same Paper", doi="10.48550/arXiv.2501.13956")], 1)
    api.ax["qb"] = [arxiv_meta("2501.13956", "Same Paper")]
    out = run_json("fetch", "--topics", _topics(tmp_path, T("A", "qa"), T("B", "", "qb")),
                   "--since", "2026-01-01", "--db", tmp_path / "i.db")
    assert out["new"] == 1
    conn = store.connect(tmp_path / "i.db")
    assert counts(conn)[0] == 1
    ev = [e for e in store.events_of(conn, 1) if e["kind"] == "discovered"]
    assert len(ev) == 1 and ev[0]["data"]["topics"] == ["A", "B"]


def test_t9_title_only_match_is_maybe_same_never_a_merge(tmp_path, api):
    api.oa["qa"] = ([oa_work(1, "Memory for Agents")], 1)
    api.ax["qb"] = [arxiv_meta("2501.00007", "Memory for agents")]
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
    api.ax["q"] = [arxiv_meta("2501.00001", "Old", published="2025-12-31"),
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


def test_identity_conflict_is_reported_and_the_run_continues(tmp_path, api):
    # two works already in the index; one fetched record names both -> conflict, skipped
    conn = store.connect(tmp_path / "i.db")
    store.upsert_work(conn, {"title": "X", "doi": "10.1/x"})
    store.upsert_work(conn, {"title": "Y", "openalex": "W2"})
    conn.commit()
    conn.close()
    api.oa["q"] = ([oa_work(2, "Both", doi="10.1/x"), oa_work(3, "Fine")], 2)
    rc, out, err = fetch(tmp_path, T("A", "q"), extra=("--json",))
    assert rc == 0 and "SKIPPED" in err
    res = json.loads(out)
    assert res["new"] == 1 and len(res["failures"]) == 1
