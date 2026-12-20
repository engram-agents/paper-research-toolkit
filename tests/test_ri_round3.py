"""Round 3: what real use of round 2 found. The arXiv query translation, the short-page rule,
the snowball seed's system note, and the singular for one."""

import json

import pytest

from bibtoolkit import _arxiv
from research_index import intake, store
from research_index.errors import CliError

from .ri_fakes import add_work, arxiv_meta, help_text, oa_work, run_cli
from .test_ri_fetch import IN, OLD, ArxivHttp, T, _topics, api, fetch  # noqa: F401 (api: fixture)


@pytest.fixture
def ax(monkeypatch):
    h = ArxivHttp()
    monkeypatch.setattr(_arxiv.requests, "get", h.get)
    monkeypatch.setattr(_arxiv, "_throttle", lambda: None)
    return h


# ---------------- 1. the query arXiv is sent ----------------

@pytest.mark.parametrize("given, sent", [
    ("long-term memory AND LLM agent", 'all:"long-term memory" AND all:"LLM agent"'),
    ("knowledge editing AND negation", 'all:"knowledge editing" AND all:negation'),
    ("memory consolidation AND language model AND fine-tuning",
     'all:"memory consolidation" AND all:"language model" AND all:fine-tuning'),
    ("negation", "all:negation"),
])
def test_arxiv_search_query_translation(given, sent):
    assert intake.arxiv_search_query(given) == sent


def test_arxiv_search_query_strips_each_part():
    assert intake.arxiv_search_query("  a b  AND  c ") == 'all:"a b" AND all:c'


def test_fetch_sends_arxiv_the_translated_query_and_records_it(tmp_path, api):
    sent = 'all:"personal identity" AND all:"language model"'
    api.ax[sent] = [arxiv_meta("2501.00001", "G")]
    rc, out, err = fetch(tmp_path, T("t", "", "personal identity AND language model"),
                         extra=("--json",))
    assert rc == 0, err
    assert api.ax_calls == [sent]
    conn = store.connect(tmp_path / "i.db")
    ev = [e for e in store.events_of(conn, 1) if e["kind"] == "discovered"][0]
    assert ev["data"]["query"] == sent


def test_fetch_records_the_openalex_query_unchanged(tmp_path, api):
    api.oa["agent memory"] = ([oa_work(1, "A", doi="10.1/a")], 1)
    fetch(tmp_path, T("t", "agent memory", ""))
    conn = store.connect(tmp_path / "i.db")
    ev = [e for e in store.events_of(conn, 1) if e["kind"] == "discovered"][0]
    assert ev["data"]["query"] == "agent memory"


@pytest.mark.parametrize("bad", ["   ", "a AND  AND b", "AND a", "a AND", "AND",
                                 'say "hi" there', 'a AND "b c"'])
def test_load_topics_refuses_a_bad_arxiv_string(tmp_path, bad):
    f = tmp_path / "t.json"
    f.write_text(json.dumps([{"name": "Topic X", "arxiv": bad}]))
    with pytest.raises(CliError) as e:
        intake.load_topics(f)
    assert "Topic X" in str(e.value)


def test_load_topics_accepts_no_arxiv_query_and_a_good_one(tmp_path):
    f = tmp_path / "t.json"
    f.write_text(json.dumps([{"name": "A"}, {"name": "B", "arxiv": None},
                             {"name": "D", "arxiv": ""}, {"name": "C", "arxiv": "x y AND z"}]))
    assert len(intake.load_topics(f)) == 4


def test_a_bad_arxiv_string_is_a_usage_error_exit_2(tmp_path, api):
    rc, out, err = fetch(tmp_path, T("T", "", "a AND  AND b"))
    assert rc == 2 and "T" in err


def test_the_grammar_is_stated_in_help_and_docstring():
    line = "arxiv: phrases joined by ' AND '; each phrase is searched in all fields as an exact phrase"
    assert line in help_text("fetch")
    assert line in " ".join(intake.load_topics.__doc__.split())


# ---------------- 2. a short page ends the walk only when the feed agrees ----------------

def _short(rows, total, tmp_path, ax, extra=("--json",)):
    ax.pages = {0: rows}
    ax.total = total
    return fetch(tmp_path, T("A", "", "q"), extra=extra)


def test_short_first_page_that_matches_the_feed_total_is_complete(tmp_path, ax):
    rc, out, err = _short([ax.entry(IN) for _ in range(16)], 16, tmp_path, ax)
    assert rc == 0 and json.loads(out)["shortfalls"] == [] and "SHORT" not in err


def test_short_first_page_below_the_feed_total_is_a_shortfall(tmp_path, ax):
    rc, out, err = _short([ax.entry(IN) for _ in range(10)], 5000, tmp_path, ax)
    line = "SHORT arxiv [A]: page at 0 returned 10 of 40; the feed reports 5000"
    assert rc == 3 and line in err
    assert json.loads(out)["shortfalls"] == [
        {"topic": "A", "source": "arxiv", "kind": "short page", "start": 0, "got": 10,
         "total": 5000}]
    assert ax.starts == [0]


def test_the_short_page_line_is_in_the_text_output_too(tmp_path, ax):
    rc, out, err = _short([ax.entry(IN) for _ in range(10)], 5000, tmp_path, ax, extra=())
    assert rc == 3 and "SHORT arxiv [A]: page at 0 returned 10 of 40; the feed reports 5000" in out


def test_short_first_page_without_a_total_is_a_shortfall(tmp_path, ax):
    rc, out, err = _short([ax.entry(IN) for _ in range(10)], None, tmp_path, ax)
    assert rc == 3
    assert "SHORT arxiv [A]: page at 0 returned 10 of 40; the feed reports no total" in err
    s = json.loads(out)["shortfalls"][0]
    assert s["kind"] == "short page" and s["total"] is None


def test_short_page_holding_an_older_entry_is_complete(tmp_path, ax):
    rc, out, err = _short([ax.entry(IN), ax.entry(OLD)], 5000, tmp_path, ax)
    assert rc == 0 and json.loads(out)["shortfalls"] == [] and "SHORT" not in err


def test_a_full_page_then_an_empty_page_is_a_shortfall_at_the_second_start(tmp_path, ax):
    size = _arxiv.ARXIV_PAGE_SIZE
    ax.pages = {0: ax.full_page(), size: []}
    ax.total = 5000
    rc, out, err = fetch(tmp_path, T("A", "", "q"), extra=("--json",))
    assert rc == 3 and ax.starts == [0, size]
    assert json.loads(out)["shortfalls"] == [
        {"topic": "A", "source": "arxiv", "kind": "short page", "start": size, "got": 0,
         "total": 5000}]
    assert f"SHORT arxiv [A]: page at {size} returned 0 of {size}; the feed reports 5000" in err


def test_the_truncation_shortfall_carries_its_kind(tmp_path, ax):
    size, cap = _arxiv.ARXIV_PAGE_SIZE, _arxiv.ARXIV_MAX_PAGES
    ax.pages = {i * size: ax.full_page() for i in range(cap)}
    rc, out, err = fetch(tmp_path, T("A", "", "q"), extra=("--json",))
    assert [s["kind"] for s in json.loads(out)["shortfalls"]] == ["truncated"]


def test_search_without_since_ignores_the_total(ax):
    ax.pages = {0: [ax.entry(IN) for _ in range(3)]}
    ax.total = 5000
    res = _arxiv.search("q")
    assert res.short is None and not res.truncated


def test_search_reports_the_short_page_on_the_result(ax):
    ax.pages = {0: [ax.entry(IN) for _ in range(3)]}
    ax.total = 99
    res = _arxiv.search("q", "2026-01-01")
    assert res.short == {"start": 0, "got": 3, "total": 99}
    ax.total = None
    assert _arxiv.search("q", "2026-01-01").short == {"start": 0, "got": 3, "total": None}


@pytest.mark.parametrize("total", ["many", ""])
def test_a_total_that_is_not_an_integer_reads_as_none(ax, total):
    ax.pages = {0: [ax.entry(IN)]}
    ax.total = total
    assert _arxiv.search("q", "2026-01-01").short["total"] is None


# ---------------- 3. the snowball seed's system note is not searchable ----------------

def _cand():
    return {"openalex_url": "https://openalex.org/W1", "title": "Candidate one", "authors": [],
            "year": "2025", "doi": "", "arxiv_id": "", "venue": "", "landing_page": "",
            "publication_date": "2025-05-05", "hop_distance": 1, "connection_count": 2,
            "score": 1.0}


def test_the_snowball_seed_note_is_not_searchable_but_a_persons_note_is(tmp_path, monkeypatch):
    from research_index import resolve
    monkeypatch.setattr(intake._snowball, "snowball", lambda *a, **k: [_cand()])
    monkeypatch.setattr(resolve._arxiv, "fetch_metadata", lambda i: {
        "arxiv_id": "2501.13956", "title": "Zeta Paper", "authors": [], "abstract": "",
        "published": "2025-01-23"})
    db = tmp_path / "i.db"
    rc, out, err = run_cli("snowball", "2501.13956", "--db", db)
    assert rc == 0, err
    conn = store.connect(db)
    wid = add_work(conn, "Plain", source="manual")
    store.add_event(conn, wid, "discovered", {"source": "manual", "note": "a seed idea"})
    conn.commit()
    rc, out, err = run_cli("search", "seed", "--db", db, "--json")
    assert rc == 0, err
    got = [r["title"] for r in json.loads(out)["results"]]
    assert got == ["Plain"]


# ---------------- 4. the singular for one ----------------

def test_one_skipped_openalex_row_is_singular(tmp_path, api):
    api.oa["q"] = ([{"title": "Ghost", "id": None}, oa_work(1, "Real")], 2)
    rc, out, err = fetch(tmp_path, T("A", "q"))
    assert "SKIPPED openalex [A]: 1 row without a work id" in err


def test_two_skipped_openalex_rows_are_plural(tmp_path, api):
    api.oa["q"] = ([{"title": "G1", "id": None}, {"title": "G2", "id": None}], 2)
    rc, out, err = fetch(tmp_path, T("A", "q"))
    assert "SKIPPED openalex [A]: 2 rows without a work id" in err


def test_one_dropped_arxiv_entry_is_singular(tmp_path, ax):
    ax.pages = {0: [ax.entry(IN), ax.entry(IN, aid="hep-th/9901001"),
                    ax.entry(IN, aid="cs/0501001"), ax.entry("")]}
    ax.total = 4
    rc, out, err = fetch(tmp_path, T("A", "", "q"))
    assert "SKIPPED arxiv [A]: 2 entries with an old-style id" in err
    assert "SKIPPED arxiv [A]: 1 entry without a published date" in err
