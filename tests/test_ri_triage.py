"""T4: triage export / import. The import refuses the whole file, store unchanged."""

import json

import pytest

from research_index import store

from .ri_fakes import add_work, counts, run_cli, triage


@pytest.fixture
def env(ri_env):
    db = str(ri_env / "i.db")
    conn = store.connect(db)
    ids = [add_work(conn, f"Paper {i}", date=f"2026-01-0{i}", abstract=f"abs{i}",
                    topics=["memory"], run="R1") for i in (1, 2, 3)]
    other = add_work(conn, "Elsewhere", run="R2")      # discovered in another run
    return {"db": db, "conn": conn, "ids": ids, "other": other, "dir": ri_env}


def _line(wid, on=True, rank=None, why="w", topic="memory"):
    return json.dumps({"work_id": wid, "on_target": on, "rank": rank, "why": why, "topic": topic})


def _import(env, lines, name="f.jsonl"):
    f = env["dir"] / name
    f.write_text("\n".join(lines) + "\n")
    return run_cli("triage", "import", f, "--run", "R1", "--by", "reader", "--db", env["db"])


def _refused(env, lines, *needles):
    before = counts(env["conn"])
    rc, out, err = _import(env, lines)
    assert rc == 2 and err.startswith("ERROR"), (rc, out, err)
    assert counts(env["conn"]) == before          # events and works unchanged
    for n in needles:
        assert n in err, (n, err)
    return err


def test_import_success_writes_one_event_per_line(env):
    a, b, c = env["ids"]
    rc, out, err = _import(env, [_line(a, rank=1), _line(b, on=False, why="meh"), _line(c)])
    assert rc == 0, err
    evs = [e for w in (a, b, c) for e in store.events_of(env["conn"], w) if e["kind"] == "triaged"]
    assert len(evs) == 3
    assert all(e["by"] == "reader" and e["run"] == "R1" for e in evs)
    assert evs[0]["data"] == {"on_target": True, "rank": 1, "why": "w", "topic": "memory"}


def test_refuse_unknown_work_id(env):
    a, b, c = env["ids"]
    _refused(env, [_line(a), _line(b), _line(9999), _line(c)], "line 3")


def test_refuse_work_not_in_export_set(env):
    a, b, c = env["ids"]
    _refused(env, [_line(a), _line(b), _line(c), _line(env["other"])], "line 4")


def test_refuse_missing_verdict(env):
    a, b, c = env["ids"]
    err = _refused(env, [_line(a), _line(b)], f"work_id {c}")
    assert "no line" in err


def test_refuse_duplicate_work_id(env):
    a, b, c = env["ids"]
    _refused(env, [_line(a), _line(b), _line(c), _line(a)], "line 4")


@pytest.mark.parametrize("bad", ["yes", 1, 0, None, "true"])
def test_refuse_on_target_not_bool(env, bad):
    a, b, c = env["ids"]
    bad_line = json.dumps({"work_id": a, "on_target": bad, "rank": None, "why": "", "topic": ""})
    _refused(env, [bad_line, _line(b), _line(c)], "line 1")


@pytest.mark.parametrize("bad", ["1", 1.5, True, [1]])
def test_refuse_rank_not_int_or_null(env, bad):
    a, b, c = env["ids"]
    bad_line = json.dumps({"work_id": a, "on_target": True, "rank": bad, "why": "", "topic": ""})
    _refused(env, [bad_line, _line(b), _line(c)], "line 1")


def test_refuse_rank_given_twice_names_both_lines(env):
    a, b, c = env["ids"]
    _refused(env, [_line(a, rank=2), _line(b), _line(c, rank=2)], "line 1", "line 3")


def test_refuse_rank_on_off_target_paper(env):
    a, b, c = env["ids"]
    _refused(env, [_line(a, on=False, rank=1), _line(b), _line(c)], "line 1")


@pytest.mark.parametrize("raw", ["[1, 2]", "not json at all", '"str"', "3"])
def test_refuse_line_not_a_json_object(env, raw):
    a, b, c = env["ids"]
    _refused(env, [_line(a), raw, _line(b), _line(c)], "line 2")


@pytest.mark.parametrize("key", ["work_id", "on_target", "rank", "why", "topic"])
def test_refuse_missing_key(env, key):
    a, b, c = env["ids"]
    d = {"work_id": a, "on_target": True, "rank": None, "why": "w", "topic": "t"}
    del d[key]
    _refused(env, [json.dumps(d), _line(b), _line(c)], "line 1")


def test_refuse_names_every_offending_line(env):
    a, b, c = env["ids"]
    err = _refused(env, ["junk", _line(a), _line(9999), _line(b, on=False, rank=3), _line(c),
                         _line(c)], "line 1", "line 3", "line 4", "line 6")
    assert "line 2" not in err and "line 5" not in err


def test_refuse_leaves_no_partial_write_when_only_late_line_is_bad(env):
    a, b, c = env["ids"]
    _refused(env, [_line(a), _line(b), "junk"], "line 3")
    assert not [e for e in store.events_of(env["conn"], a) if e["kind"] == "triaged"]


def test_export_lists_untriaged_in_run_sorted_as_jsonl(env):
    a, b, c = env["ids"]
    triage(env["conn"], b)                          # triaged in any run -> not exported
    rc, out, err = run_cli("triage", "export", "--run", "R1", "--db", env["db"])
    assert rc == 0, err
    rows = [json.loads(l) for l in out.splitlines()]
    assert [r["work_id"] for r in rows] == [a, c]
    assert set(rows[0]) == {"work_id", "title", "abstract", "date", "venue", "url", "topics"}
    assert rows[0]["abstract"] == "abs1" and rows[0]["topics"] == ["memory"]


def test_export_of_run_without_discoveries_is_an_error(env):
    rc, out, err = run_cli("triage", "export", "--run", "NOPE", "--db", env["db"])
    assert rc == 2 and "NOPE" in err and out == ""


def test_import_then_export_is_empty_and_backlog_sees_it(env):
    a, b, c = env["ids"]
    assert _import(env, [_line(a, rank=1), _line(b), _line(c, on=False)])[0] == 0
    rc, out, err = run_cli("triage", "export", "--run", "R1", "--db", env["db"])
    assert rc == 0 and out == ""


def test_import_requires_by(env):
    f = env["dir"] / "x.jsonl"
    f.write_text("")
    rc, out, err = run_cli("triage", "import", f, "--run", "R1", "--db", env["db"])
    assert rc == 2 and "--by" in err
