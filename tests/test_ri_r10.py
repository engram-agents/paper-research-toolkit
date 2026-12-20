"""Round 10: `ri show` and `ri stats` make maybe_same pairs visible."""

import json

import pytest

from research_index import bibio, cli, store

pytestmark = pytest.mark.usefixtures("ri_env")

URL = "https://github.com/foo/bar"


def _db(tmp_path):
    return str(tmp_path / "i.db")


def _split(tmp_path):
    """Two works with different dois that share a url: one maybe_same row."""
    conn = store.connect(_db(tmp_path))
    a = store.upsert_work(conn, {"doi": "10.1/aaa", "title": "Alpha", "url": URL})
    b = store.upsert_work(conn, {"doi": "10.2/bbb", "title": "Beta", "url": URL})
    conn.commit()
    conn.close()
    return a, b


def _title_pair(tmp_path):
    conn = store.connect(_db(tmp_path))
    a = store.upsert_work(conn, {"doi": "10.1/a", "title": "Deep  Memory: A Study!"})
    b = store.upsert_work(conn, {"arxiv": "2501.00002", "title": "deep memory a study"})
    conn.commit()
    conn.close()
    return a, b


def _run(capsys, *argv):
    assert cli.main(list(argv)) == 0
    return capsys.readouterr().out


def _show(capsys, tmp_path, wid, *extra):
    return _run(capsys, "show", str(wid), "--db", _db(tmp_path), *extra)


def test_url_split_listed_from_both_sides(tmp_path, capsys):
    a, b = _split(tmp_path)
    assert a != b
    out_a = _show(capsys, tmp_path, a)
    out_b = _show(capsys, tmp_path, b)
    assert f"  maybe same as work {b}: Beta (shared url, different ids)" in out_a.splitlines()
    assert f"  maybe same as work {a}: Alpha (shared url, different ids)" in out_b.splitlines()


def test_maybe_same_line_sits_after_aliases_before_events(tmp_path, capsys):
    a, b = _split(tmp_path)
    conn = store.connect(_db(tmp_path))
    store.add_event(conn, a, "read", {"depth": "full"}, "t", "r")
    conn.commit()
    conn.close()
    lines = _show(capsys, tmp_path, a).splitlines()
    i = next(n for n, l in enumerate(lines) if "maybe same as" in l)
    assert any(l.startswith("  doi:") for l in lines[:i])
    assert any("] " in l and " read " in l for l in lines[i + 1:])


def test_stats_counts_maybe_same(tmp_path, capsys):
    _split(tmp_path)
    out = _run(capsys, "stats", "--db", _db(tmp_path))
    lines = out.splitlines()
    assert "maybe_same 1" in lines
    assert lines.index("maybe_same 1") == lines.index(next(l for l in lines
                                                           if l.startswith("aliases "))) + 1
    obj = json.loads(_run(capsys, "stats", "--db", _db(tmp_path), "--json"))
    assert obj["maybe_same"] == 1


def test_stats_zero(tmp_path, capsys):
    store.connect(_db(tmp_path)).close()
    assert "maybe_same 0" in _run(capsys, "stats", "--db", _db(tmp_path)).splitlines()
    assert json.loads(_run(capsys, "stats", "--db", _db(tmp_path), "--json"))["maybe_same"] == 0


def test_title_only_pair_shown_from_both_sides(tmp_path, capsys):
    a, b = _title_pair(tmp_path)
    reason = "same normalised title, no shared alias"
    assert f"  maybe same as work {b}: deep memory a study ({reason})" in \
        _show(capsys, tmp_path, a).splitlines()
    assert f"  maybe same as work {a}: Deep  Memory: A Study! ({reason})" in \
        _show(capsys, tmp_path, b).splitlines()


def test_work_without_pairs_has_no_line_and_empty_json(tmp_path, capsys):
    conn = store.connect(_db(tmp_path))
    w = store.upsert_work(conn, {"doi": "10.1/solo", "title": "Solo"})
    conn.commit()
    conn.close()
    assert "maybe same" not in _show(capsys, tmp_path, w)
    obj = json.loads(_show(capsys, tmp_path, w, "--json"))
    assert obj["maybe_same"] == []


def test_json_shape_and_order_with_two_pairs(tmp_path, capsys):
    conn = store.connect(_db(tmp_path))
    # work 1 is the middle id so one pair is stored as work_a and one as work_b
    w1 = store.upsert_work(conn, {"doi": "10.1/one", "title": "One"})
    w2 = store.upsert_work(conn, {"doi": "10.1/two", "title": "Two"})
    w3 = store.upsert_work(conn, {"doi": "10.1/three", "title": "Three"})
    conn.execute("DELETE FROM maybe_same")
    conn.execute("INSERT INTO maybe_same VALUES (?,?,?)", (w3, w1, "zeta"))
    conn.execute("INSERT INTO maybe_same VALUES (?,?,?)", (w1, w2, "beta"))
    conn.execute("INSERT INTO maybe_same VALUES (?,?,?)", (w1, w2, "alpha"))
    conn.commit()
    conn.close()
    obj = json.loads(_show(capsys, tmp_path, w1, "--json"))
    assert obj["maybe_same"] == [
        {"work_id": w2, "title": "Two", "reason": "alpha"},
        {"work_id": w2, "title": "Two", "reason": "beta"},
        {"work_id": w3, "title": "Three", "reason": "zeta"},
    ]
    text = [l for l in _show(capsys, tmp_path, w1).splitlines() if "maybe same" in l]
    assert text == [f"  maybe same as work {w2}: Two (alpha)",
                    f"  maybe same as work {w2}: Two (beta)",
                    f"  maybe same as work {w3}: Three (zeta)"]


def test_import_warning_points_at_ri_show(tmp_path):
    conn = store.connect(_db(tmp_path))
    bib = ("@misc{a,\n  title = {Paper a},\n  doi = {10.1/aaa},\n  url = {" + URL + "},\n}\n"
           "@misc{b,\n  title = {Paper b},\n  doi = {10.2/bbb},\n  url = {" + URL + "},\n}\n")
    res = bibio.import_bib(conn, bib, "p", None, "t", "r")
    mine = bibio.current_citations(conn, "p")["b"][0]
    msgs = [w for w in res["warnings"] if "share a url" in w]
    assert len(msgs) == 1
    assert msgs[0].endswith(f"kept as two papers; ri show {mine} lists the pair")
    assert "(maybe_same)" not in msgs[0]
