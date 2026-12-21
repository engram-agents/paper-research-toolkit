"""T5 backlog, T6 surprise, T10 search, T12 snowball, current_state, stats funnel."""

import json
import shutil

import pytest

from bibtoolkit import snowball as _snowball
from research_index import questions, resolve, store

from .ri_fakes import (add_work, counts, dismiss, read, run_cli, run_json, triage)


@pytest.fixture
def db(ri_env):
    return str(ri_env / "i.db")


@pytest.fixture
def conn(db):
    c = store.connect(db)
    yield c
    c.close()


def backlog(db, *extra):
    return run_json("backlog", "--db", db, *extra)["backlog"]


def ids(rows):
    return [r["work_id"] for r in rows]


# ---------------- current_state ----------------

def test_current_state_defaults(conn):
    w = add_work(conn, "P")
    s = store.current_state(conn, w)
    assert s == {"discovered": True, "triage": None, "read": False, "dismissed": False,
                 "cited_in": set(), "topics": set()}


def test_current_state_latest_triage_wins_and_topics_union(conn):
    w = add_work(conn, "P", topics=["a", "b"])
    triage(conn, w, on_target=True, rank=2, topic="c")
    triage(conn, w, on_target=False, topic="d")
    s = store.current_state(conn, w)
    assert s["triage"]["on_target"] is False and s["triage"]["topic"] == "d"
    assert s["topics"] == {"a", "b", "d"}


def test_current_state_read_dismissed_cited(conn, db):
    w = add_work(conn, "P", doi="10.1/p")
    read(conn, w)
    dismiss(conn, w)
    assert run_cli("cite", w, "--project", "proj", "--db", db)[0] == 0
    s = store.current_state(conn, w)
    assert s["read"] and s["dismissed"] and s["cited_in"] == {"proj"}


def test_all_states_agrees_with_current_state(conn, db):
    a = add_work(conn, "A", topics=["x"], doi="10.1/a")
    b = add_work(conn, "B", doi="10.1/b")
    triage(conn, a, rank=1, topic="y")
    read(conn, b)
    run_cli("cite", a, "--project", "p", "--db", db)
    states = store.all_states(conn)
    assert states[a] == store.current_state(conn, a) and states[b] == store.current_state(conn, b)


def test_new_event_kinds_accepted(conn):
    w = add_work(conn, "P")
    store.add_event(conn, w, "triaged", {"on_target": True, "rank": None, "why": "", "topic": ""})
    store.add_event(conn, w, "shown", {"seed": 1, "draw": "d"})
    assert {"triaged", "shown"} <= set(store.EVENT_KINDS)


# ---------------- T5 backlog ----------------

def test_t5_backlog_excludes_read_dismissed_off_target_untriaged(conn, db):
    keep = add_work(conn, "Keep")
    rd = add_work(conn, "Read")
    ds = add_work(conn, "Dismissed")
    off = add_work(conn, "Off")
    add_work(conn, "Untriaged")
    for w in (keep, rd, ds):
        triage(conn, w)
    triage(conn, off, on_target=False)
    read(conn, rd)
    dismiss(conn, ds)
    assert ids(backlog(db)) == [keep]


def test_t5_later_read_moves_a_paper_out(conn, db):
    w = add_work(conn, "P")
    triage(conn, w)
    assert ids(backlog(db)) == [w]
    read(conn, w)
    assert backlog(db) == []


def test_t5_later_triage_off_moves_out_and_on_again_moves_back(conn, db):
    w = add_work(conn, "P")
    triage(conn, w)
    triage(conn, w, on_target=False)
    assert backlog(db) == []
    triage(conn, w, on_target=True)
    assert ids(backlog(db)) == [w]


def test_backlog_order_ranked_first_then_unranked_newest_first(conn, db):
    old = add_work(conn, "Old", date="2026-01-01")
    new = add_work(conn, "New", date="2026-03-01")
    r2 = add_work(conn, "R2", date="2026-01-05")
    r1 = add_work(conn, "R1", date="2026-01-02")
    triage(conn, old)
    triage(conn, new)
    triage(conn, r2, rank=2)
    triage(conn, r1, rank=1)
    assert ids(backlog(db)) == [r1, r2, new, old]


def test_backlog_topic_filter_limit_and_fields(conn, db):
    a = add_work(conn, "A", date="2026-01-01")
    b = add_work(conn, "B", date="2026-01-02")
    c = add_work(conn, "C", date="2026-01-03")
    triage(conn, a, topic="x", rank=1)
    triage(conn, b, topic="y")
    triage(conn, c, topic="x")
    rows = backlog(db, "--topic", "x")
    assert ids(rows) == [a, c]
    assert set(rows[0]) >= {"work_id", "rank", "topic", "title", "url"}
    assert ids(backlog(db, "--limit", "1")) == [a]
    rc, out, err = run_cli("backlog", "--db", db)
    assert rc == 0 and "A" in out


# ---------------- T6 surprise ----------------

def surprise(db, *extra):
    return run_json("surprise", "--db", db, *extra)


def _seed_backlog(conn, n, topics=("t",), ranked=0):
    out = []
    for i in range(n):
        w = add_work(conn, f"P{i}")
        triage(conn, w, topic=topics[i % len(topics)], rank=(i + 1) if i < ranked else None)
        out.append(w)
    return out


def test_t6_same_seed_same_store_same_picks(conn, db, tmp_path):
    _seed_backlog(conn, 30, topics=("a", "b", "c"), ranked=10)
    conn.close()
    copy = str(tmp_path / "copy.db")
    shutil.copy(db, copy)
    one = surprise(db, "--seed", "7", "--n", "3")
    two = surprise(copy, "--seed", "7", "--n", "3")
    assert one["seed"] == 7 and ids(one["picks"]) == ids(two["picks"]) and len(one["picks"]) == 3


def test_t6_different_seeds_differ_somewhere(conn, db, tmp_path):
    _seed_backlog(conn, 30)
    conn.close()
    seen = set()
    for s in range(6):
        copy = str(tmp_path / f"c{s}.db")
        shutil.copy(db, copy)
        seen.add(tuple(ids(surprise(copy, "--seed", str(s), "--n", "3")["picks"])))
    assert len(seen) > 1


def test_t6_seed_drawn_and_printed_when_not_given(conn, db):
    _seed_backlog(conn, 5)
    out = surprise(db)
    assert isinstance(out["seed"], int) and 0 <= out["seed"] < 2 ** 31
    conn.close()
    c = store.connect(db)
    shown = [json.loads(r[0]) for r in c.execute("SELECT data_json FROM events WHERE kind='shown'")]
    assert all(d["seed"] == out["seed"] for d in shown)


def test_t6_never_two_of_one_topic_while_another_has_candidates(conn, db, tmp_path):
    _seed_backlog(conn, 12, topics=("a", "a", "a", "a", "b", "c"))   # a has 8, b 2, c 2
    conn.close()
    for s in range(15):
        copy = str(tmp_path / f"c{s}.db")
        shutil.copy(db, copy)
        picks = surprise(copy, "--seed", str(s), "--n", "3")["picks"]
        assert sorted(p["topic"] for p in picks) == ["a", "b", "c"], (s, picks)


def test_t6_spread_continues_in_rounds_when_n_exceeds_topics(conn, db):
    _seed_backlog(conn, 12, topics=("a", "b"))
    picks = surprise(db, "--seed", "3", "--n", "4")["picks"]
    topics = [p["topic"] for p in picks]
    assert topics.count("a") == 2 and topics.count("b") == 2


def test_t6_exhausted_topic_lets_the_rest_fill(conn, db):
    _seed_backlog(conn, 6, topics=("a", "a", "a", "a", "a", "b"))
    picks = surprise(db, "--seed", "1", "--n", "3")["picks"]
    assert len(picks) == 3 and [p["topic"] for p in picks].count("b") == 1


def test_t6_records_shown_events(conn, db):
    _seed_backlog(conn, 6, topics=("a", "b"))
    out = surprise(db, "--seed", "5", "--n", "2")
    conn.close()
    c = store.connect(db)
    rows = c.execute("SELECT work_id, run, data_json FROM events WHERE kind='shown' "
                     "ORDER BY event_id").fetchall()
    assert [r[0] for r in rows] == ids(out["picks"])
    assert all(r[1] == out["draw"] and json.loads(r[2]) == {"seed": 5, "draw": out["draw"]}
               for r in rows)


def test_t6_skips_papers_shown_in_last_4_draws_and_shows_again_on_the_5th(conn, db):
    papers = _seed_backlog(conn, 5)
    conn.close()
    picks = [ids(surprise(db, "--n", "1")["picks"])[0] for _ in range(5)]
    assert sorted(picks) == sorted(papers)           # draws 2-5 each skipped every earlier pick
    sixth = surprise(db, "--n", "1")
    assert ids(sixth["picks"]) == [picks[0]]         # only draw 1's paper is outside the last 4


def test_t6_fewer_fresh_than_n_is_topped_up_with_repeats(conn, db):
    _seed_backlog(conn, 3)
    surprise(db, "--n", "2")
    out = surprise(db, "--n", "3")
    assert len(out["picks"]) == 3 and out["fresh"] == 1 and out["repeats"] == 2
    assert out["backlog"] == 3


def test_t6_empty_backlog_is_not_an_error(db):
    out = surprise(db)
    assert out["picks"] == []


def test_t6_surprise_uses_a_private_rng_not_the_global_one(conn, db, tmp_path):
    import random
    _seed_backlog(conn, 20)
    conn.close()
    random.seed(1)
    state = random.getstate()
    copy = str(tmp_path / "c.db")
    shutil.copy(db, copy)
    surprise(copy, "--seed", "9", "--n", "3")
    assert random.getstate() == state


def test_weights_ranked_are_inverse_rank_unranked_get_lowest(conn):
    rows = [{"work_id": 1, "rank": 1}, {"work_id": 2, "rank": 4}, {"work_id": 3, "rank": None}]
    assert questions.weights(rows) == {1: 1.0, 2: 0.25, 3: 0.25}
    assert questions.weights([{"work_id": 1, "rank": None}, {"work_id": 2, "rank": None}]) \
        == {1: 1.0, 2: 1.0}


# ---------------- T10 search ----------------

def search(db, q, *extra):
    rc, out, err = run_cli("search", "--db", db, "--json", *extra, "--", q)
    assert rc == 0, err
    return json.loads(out)["results"]


def test_t10_term_only_in_abstract_finds_the_work(conn, db):
    w = add_work(conn, "Plain", abstract="the axolotl regrows limbs")
    add_work(conn, "Other", abstract="nothing")
    rows = search(db, "axolotl")
    assert ids(rows) == [w] and rows[0]["matched"] == ["title/abstract"]
    assert set(rows[0]) >= {"work_id", "title", "year", "stage"}


def test_t10_terms_are_anded_and_title_is_searched(conn, db):
    a = add_work(conn, "Gecko climbing", abstract="adhesion physics")
    add_work(conn, "Gecko only", abstract="x")
    assert ids(search(db, "gecko adhesion")) == [a]


@pytest.mark.parametrize("hostile", ['"', "*", "NEAR", "-", ":", "a:b", '"unbalanced', "x*",
                                     "NEAR(a b)", "a OR b", "(", ")", "^", "AND", "-foo",
                                     "title:x", "\x00", "é", "'; DROP TABLE works; --", "\\"])
def test_t10_hostile_input_never_raises_a_sqlite_error(conn, db, hostile):
    add_work(conn, "Plain", abstract="axolotl")
    rc, out, err = run_cli("search", "--db", db, "--", hostile)
    assert rc in (0, 2), (rc, err)
    assert "Traceback" not in err and "sqlite" not in err.lower()


@pytest.mark.parametrize("term", ["NEAR", "a:b", "x*", "-foo", "title:x", "AND", "OR", "(a", '"q'])
def test_t10_hostile_terms_present_in_the_data_are_found_literally(conn, db, term):
    # not merely "no traceback": the text is data, so a work that holds it is returned
    w = add_work(conn, "Literal", abstract='NEAR a:b x* -foo title:x AND OR (a "q')
    assert ids(search(db, term)) == [w]


@pytest.mark.parametrize("empty", ["", "   ", "\t\n"])
def test_t10_empty_query_is_a_clean_error(db, empty):
    rc, out, err = run_cli("search", "--db", db, "--", empty)
    assert rc == 2 and err.startswith("ERROR")


def test_t10_quoted_term_is_literal_not_syntax(conn, db):
    w = add_work(conn, "Operators", abstract="the word NEAR appears and AND too")
    assert ids(search(db, "NEAR")) == [w]
    assert ids(search(db, "NEAR AND")) == [w]


def test_t10_search_finds_triage_why_and_read_notes_once_each(conn, db):
    w = add_work(conn, "Plain Title", abstract="plain")
    triage(conn, w, why="pangolin relevance")
    read(conn, w, notes="tapir remark")
    r = search(db, "pangolin")
    assert ids(r) == [w] and r[0]["matched"] == ["notes"]
    assert ids(search(db, "tapir")) == [w]
    both = search(db, "plain")                       # title/abstract only
    assert both[0]["matched"] == ["title/abstract"]
    triage(conn, w, why="plain words again")
    r = search(db, "plain")
    assert ids(r) == [w] and r[0]["matched"] == ["title/abstract", "notes"]


def test_search_order_stage_topic_and_limit(conn, db):
    a = add_work(conn, "Lynx old", date="2026-01-01", topics=["cats"])
    b = add_work(conn, "Lynx new", date="2026-03-01", topics=["cats"])
    c = add_work(conn, "Lynx mid", date="2026-02-01", topics=["dogs"])
    triage(conn, b, on_target=False, topic="cats")
    read(conn, c)
    rows = search(db, "lynx")
    assert ids(rows) == [b, c, a]
    assert {r["work_id"]: r["stage"] for r in rows} == {b: "off-target", c: "read", a: "discovered"}
    assert ids(search(db, "lynx", "--stage", "read")) == [c]
    assert ids(search(db, "lynx", "--topic", "cats")) == [b, a]
    assert ids(search(db, "lynx", "--limit", "1")) == [b]


def test_stage_precedence_cited_read_dismissed_on_off_discovered(conn, db):
    w = add_work(conn, "Stage zebra", doi="10.1/s")
    stage = lambda: search(db, "zebra")[0]["stage"]
    assert stage() == "discovered"
    triage(conn, w, on_target=False)
    assert stage() == "off-target"
    triage(conn, w, on_target=True)
    assert stage() == "on-target"
    dismiss(conn, w)
    assert stage() == "dismissed"
    read(conn, w)
    assert stage() == "read"
    run_cli("cite", w, "--project", "p", "--db", db)
    assert stage() == "cited"


# ---------------- T12 snowball ----------------

def _cand(n, **kw):
    d = {"openalex_id": f"W{n}", "doi": f"10.9/c{n}", "arxiv_id": "", "title": f"Cand {n}",
         "abstract": "snow", "year": 2025, "authors": ["Z Z"], "cited_by_count": 4,
         "venue": "V", "openalex_url": f"https://openalex.org/W{n}", "landing_page": "",
         "publication_date": "2025-05-05", "hop_distance": 1, "connection_count": 2,
         "score": 3.5 - n}
    d.update(kw)
    return d


def test_t12_snowball_adds_top_n_as_discovered_and_adds_missing_seed_first(conn, db, monkeypatch):
    calls = {}

    def fake(seeds, depth=1, direction="both", limit_per_hop=50, skipped=None):
        calls.update(seeds=seeds, depth=depth, direction=direction, limit=limit_per_hop)
        return [_cand(1), _cand(2), _cand(3)]

    monkeypatch.setattr(_snowball, "snowball", fake)
    monkeypatch.setattr(resolve._arxiv, "fetch_metadata", lambda i: {
        "arxiv_id": "2501.13956", "title": "Seed Paper", "authors": [], "abstract": "",
        "published": "2025-01-23"})
    known = add_work(conn, "Known seed", doi="10.1/known")
    out = run_json("snowball", "2501.13956", "10.1/known", "--depth", "2", "--direction",
                   "forward", "--limit-per-hop", "9", "--top", "2", "--db", db)
    assert calls == {"seeds": ["2501.13956", "10.1/known"], "depth": 2, "direction": "forward",
                     "limit": 9}
    assert len(out["added"]) == 2 and out["known"] == []
    c = store.connect(db)
    seed_id = store.find_work(c, "2501.13956")
    seed_ev = [e for e in store.events_of(c, seed_id) if e["kind"] == "discovered"]
    assert seed_ev[0]["data"] == {"source": "manual", "via": "snowball seed"}
    assert not [e for e in store.events_of(c, known) if e["data"].get("via") == "snowball seed"]
    first = store.find_work(c, "W1")
    ev = [e for e in store.events_of(c, first) if e["kind"] == "discovered"][0]
    assert ev["data"] == {"source": "snowball", "seeds": ["2501.13956", "10.1/known"],
                          "hop": 1, "conn": 2, "score": 2.5}
    assert store.find_work(c, "W3") is None            # beyond --top
    assert c.execute("SELECT date FROM works WHERE work_id=?", (first,)).fetchone()[0] == "2025-05-05"


def test_snowball_default_top_is_30_and_known_candidates_are_reported(conn, db, monkeypatch):
    monkeypatch.setattr(_snowball, "snowball",
                        lambda seeds, depth=1, direction="both", limit_per_hop=50, skipped=None:
                        [_cand(n) for n in range(1, 41)])
    add_work(conn, "Already", doi="10.9/c1")
    # the seed is in the index, so no resolve is needed
    add_work(conn, "Seed", doi="10.1/seed")
    out = run_json("snowball", "10.1/seed", "--db", db)
    assert len(out["added"]) + len(out["known"]) == 30 and len(out["known"]) == 1


def test_snowball_failure_is_a_clean_error(conn, db, monkeypatch):
    from bibtoolkit import _openalex

    def boom(*a, **k):
        raise _openalex.OpenAlexError("down")

    monkeypatch.setattr(_snowball, "snowball", boom)
    add_work(conn, "Seed", doi="10.1/seed")
    rc, out, err = run_cli("snowball", "10.1/seed", "--db", db)
    assert rc == 2 and "down" in err


# ---- a seed that cannot be followed is reported, never silent ----

@pytest.fixture
def oa_net(monkeypatch):
    """Fake OpenAlex for the real traversal. `oa_net[seed]` is a work or an Exception."""
    from bibtoolkit import _openalex
    from .ri_fakes import oa_work
    works = {}

    def fetch_work(seed):
        v = works[seed]
        if isinstance(v, Exception):
            raise v
        return v

    monkeypatch.setattr(_openalex, "fetch_work", fetch_work)
    monkeypatch.setattr(_openalex, "fetch_works_batch",
                        lambda ids: [oa_work(9, "Cited by the seed")])
    return works


def _followed_seed(n=1):
    from .ri_fakes import oa_work
    return {**oa_work(n, f"Seed {n}"), "referenced_works": ["https://openalex.org/W9"]}


def test_ri_snowball_with_no_followable_seed_exits_2_and_writes_nothing(conn, db, oa_net,
                                                                       monkeypatch):
    from bibtoolkit import _openalex
    add_work(conn, "Known", doi="10.1/known")
    monkeypatch.setattr(resolve, "resolve", lambda s: {"title": "New seed", "doi": "10.2/new"})
    oa_net.update({"10.1/known": _openalex.OpenAlexError("HTTP 404"),
                   "10.2/new": _openalex.OpenAlexError("timed out")})
    before = counts(conn)
    rc, out, err = run_cli("snowball", "10.1/known", "10.2/new", "--db", db)
    assert rc == 2 and "snowball failed" in err
    assert "10.1/known" in err and "10.2/new" in err and "timed out" in err
    c = store.connect(db)
    try:
        assert counts(c) == before and store.find_work(c, "10.2/new") is None
    finally:
        c.close()


def test_ri_snowball_with_a_skipped_seed_exits_3_and_names_it(conn, db, oa_net, monkeypatch):
    from bibtoolkit import _openalex
    add_work(conn, "Good seed", doi="10.1/ok")
    monkeypatch.setattr(resolve, "resolve", lambda s: {"title": "Bad seed", "doi": "10.2/bad"})
    oa_net.update({"10.1/ok": _followed_seed(), "10.2/bad": _openalex.OpenAlexError("HTTP 404")})
    rc, out, err = run_cli("snowball", "10.1/ok", "10.2/bad", "--db", db, "--direction",
                           "backward", "--json")
    assert rc == 3, err
    res = json.loads(out)
    assert res["seeds_skipped"] == [{"seed": "10.2/bad", "reason": "HTTP 404"}]
    assert len(res["added"]) == 1                       # the rest of the run is kept
    assert [r["title"] for r in res["seeds_added"]] == ["Bad seed"]
    c = store.connect(db)
    try:                                                # the seed ri added stays, with its event
        wid = store.find_work(c, "10.2/bad")
        assert wid is not None and store.find_work(c, "W9") is not None
        assert [e["data"]["via"] for e in store.events_of(c, wid)
                if e["kind"] == "discovered"] == ["snowball seed"]
    finally:
        c.close()


def test_ri_snowball_text_output_names_the_skipped_seed(conn, db, oa_net):
    from bibtoolkit import _openalex
    add_work(conn, "Good seed", doi="10.1/ok")
    add_work(conn, "Bad seed", doi="10.2/bad")
    oa_net.update({"10.1/ok": _followed_seed(), "10.2/bad": _openalex.OpenAlexError("HTTP 404")})
    rc, out, err = run_cli("snowball", "10.1/ok", "10.2/bad", "--db", db, "--direction",
                           "backward")
    assert rc == 3, err
    assert "seed skipped: 10.2/bad\tHTTP 404" in out.splitlines()


def test_ri_snowball_with_no_seed_skipped_exits_0_and_lists_none(conn, db, oa_net):
    add_work(conn, "Good seed", doi="10.1/ok")
    oa_net["10.1/ok"] = _followed_seed()
    rc, out, err = run_cli("snowball", "10.1/ok", "--db", db, "--direction", "backward",
                           "--json")
    assert rc == 0, err
    assert json.loads(out)["seeds_skipped"] == []
    rc, out, err = run_cli("snowball", "10.1/ok", "--db", db, "--direction", "backward")
    assert rc == 0 and "seed skipped" not in out


# ---------------- stats funnel ----------------

def test_stats_funnel_overall_and_per_topic_counts_works_not_events(conn, db):
    a = add_work(conn, "A", topics=["x"], doi="10.1/a")
    b = add_work(conn, "B", topics=["x", "y"], doi="10.1/b")
    c = add_work(conn, "C", topics=["y"], doi="10.1/c")
    triage(conn, a, topic="x")
    triage(conn, a, topic="x", rank=1)                # two triage events, one work
    triage(conn, b, on_target=False, topic="x")
    triage(conn, c, topic="y")
    read(conn, a)
    read(conn, a)
    run_cli("cite", a, "--project", "p", "--db", db)
    s = run_json("stats", "--db", db)
    assert s["works"] == 3 and s["maybe_same"] == 0 and s["events"]["triaged"] == 4
    assert s["funnel"]["overall"] == {"discovered": 3, "triaged_on_target": 2, "read": 1, "cited": 1}
    assert s["funnel"]["topics"]["x"] == {"discovered": 2, "triaged_on_target": 1, "read": 1, "cited": 1}
    assert s["funnel"]["topics"]["y"] == {"discovered": 2, "triaged_on_target": 1, "read": 0, "cited": 0}
    rc, out, err = run_cli("stats", "--db", db)
    assert "discovered 3" in out and "triaged_on_target 2" in out


# ---------------- surprise never stalls on a small backlog (top-up rule) ----------------

def _draws(db, count, *extra):
    return [surprise(db, *extra) for _ in range(count)]


def test_s1_backlog_of_6_n3_ten_draws_each_return_three(conn, db):
    _seed_backlog(conn, 6)
    conn.close()
    for i, out in enumerate(_draws(db, 10, "--n", "3")):
        assert len(out["picks"]) == 3, (i, out)
        assert len(set(ids(out["picks"]))) == 3


def test_s2_top_up_takes_the_oldest_shown_paper_first(conn, db):
    papers = _seed_backlog(conn, 4)
    for i, w in enumerate(papers):                  # shown in draws D0 (oldest) .. D3 (newest)
        store.add_event(conn, w, "shown", {"seed": 1, "draw": f"D{i}"}, "t", f"D{i}")
    conn.commit()
    conn.close()
    out = surprise(db, "--n", "2", "--seed", "4")
    assert sorted(ids(out["picks"])) == sorted(papers[:2])
    assert all(p["repeat"] for p in out["picks"])
    ago = {p["work_id"]: p["shown_draws_ago"] for p in out["picks"]}
    assert ago == {papers[0]: 4, papers[1]: 3}


def test_s3_backlog_of_2_n3_each_draw_returns_two(conn, db):
    _seed_backlog(conn, 2)
    conn.close()
    for out in _draws(db, 6, "--n", "3"):
        assert len(out["picks"]) == 2


def test_s4_a_fresh_paper_is_preferred_to_a_repeat(conn, db):
    papers = _seed_backlog(conn, 7)
    conn.close()
    first = surprise(db, "--n", "3")
    second = surprise(db, "--n", "3")
    seen = set(ids(first["picks"])) | set(ids(second["picks"]))
    (last,) = set(papers) - seen
    third = surprise(db, "--n", "3")
    assert last in ids(third["picks"]) and len(third["picks"]) == 3
    by_id = {p["work_id"]: p for p in third["picks"]}
    assert by_id[last]["repeat"] is False
    assert sum(p["repeat"] for p in third["picks"]) == 2


def test_s5_repeat_marker_in_text_and_json(conn, db):
    _seed_backlog(conn, 2)
    conn.close()
    a = surprise(db, "--n", "1")["picks"][0]
    b = surprise(db, "--n", "1")["picks"][0]
    assert a["repeat"] is False and b["repeat"] is False and a["work_id"] != b["work_id"]
    third = surprise(db, "--n", "1")["picks"][0]
    assert third["work_id"] == a["work_id"]                       # the oldest shown
    assert third["repeat"] is True and third["shown_draws_ago"] == 2
    rc, out, err = run_cli("surprise", "--n", "1", "--db", db)
    assert rc == 0, err
    assert "again (shown 2 draws ago)" in out or "again (shown 1 draw ago)" in out


def test_s5_summary_line_counts_fresh_and_repeats(conn, db):
    _seed_backlog(conn, 4)
    conn.close()
    surprise(db, "--n", "3")
    rc, out, err = run_cli("surprise", "--n", "3", "--db", db)
    assert rc == 0, err
    assert "1 fresh, 2 repeats" in out
    res = surprise(db, "--n", "3")
    assert res["fresh"] + res["repeats"] == 3


def test_empty_backlog_still_gives_an_empty_draw_and_records_nothing(db):
    out = surprise(db, "--n", "3")
    assert out["picks"] == []
    c = store.connect(db)
    assert c.execute("SELECT COUNT(*) FROM events WHERE kind='shown'").fetchone()[0] == 0


# ---------------- argument bounds ----------------

@pytest.mark.parametrize("argv,flag", [
    (("surprise", "--n", "0"), "--n"),
    (("surprise", "--n", "-2"), "--n"),
    (("search", "word", "--limit", "0"), "--limit"),
    (("search", "word", "--limit", "-1"), "--limit"),
    (("backlog", "--limit", "0"), "--limit"),
    (("backlog", "--limit", "-3"), "--limit"),
    (("snowball", "W1", "--top", "0"), "--top"),
    (("snowball", "W1", "--limit-per-hop", "0"), "--limit-per-hop"),
    (("snowball", "W1", "--depth", "0"), "--depth"),
    (("snowball", "W1", "--depth", "-1"), "--depth"),
])
def test_argument_below_one_is_a_cli_error_naming_the_flag(db, argv, flag):
    rc, out, err = run_cli(*argv, "--db", db)
    assert rc == 2 and err.startswith("ERROR") and flag in err, (rc, err)


# ---------------- search: control characters ----------------

def test_nul_in_a_query_splits_the_terms_instead_of_gluing_them(conn, db):
    w = add_work(conn, "Agent memory systems")
    add_work(conn, "Agentmemory glued")
    conn.close()
    rows = run_json("search", "agent\x00memory", "--db", db)["results"]
    assert ids(rows) == [w]
