"""Round 7: no phantom manifest rows, a byte-deterministic manifest, conflicting duplicate
rows refused, and a fresh database reproducing the rendered bib and manifest TEXT across
histories (the text, not the grouping of entries into works)."""

import os
import random
import shutil
import subprocess
import sys

import pytest

from research_index import bibio, store

pytestmark = pytest.mark.usefixtures("ri_env")

HEADER = "evidence_id\tbibkey\turl\ttitle"


def _bib(entries):
    """entries: [(bibkey, doi-or-None)] -> bib text; the title is the bibkey."""
    out = []
    for key, doi in entries:
        doi_line = f"  doi = {{{doi}}},\n" if doi else ""
        out.append(f"@misc{{{key},\n  title = {{Paper {key}}},\n  year = {{2025}},\n"
                   f"{doi_line}}}\n")
    return "\n".join(out)


def _man(rows):
    return HEADER + "\n" + "".join("\t".join(r) + "\n" for r in rows)


def _conn(tmp_path, name="i.db"):
    return store.connect(str(tmp_path / name))


def _import(conn, bib, man=None):
    return bibio.import_bib(conn, bib, "p", man, "t", "r")


# ---- B1: a row whose bibkey moved away renders nothing under the old work -----------------

def _b1_setup(tmp_path):
    conn = _conn(tmp_path)
    same = _bib([("a", "10.1/x"), ("b", "10.1/x")])
    man = _man([("ref_1", "a", "ua", "ta"), ("ref_1", "b", "ub", "tb")])
    _import(conn, same, man)
    assert bibio.manifest_rows(conn, "p") == [("ref_1", "a", "ua", "ta"),
                                              ("ref_1", "b", "ub", "tb")]
    moved = _bib([("a", "10.1/x"), ("b", "10.1/y")])
    return conn, man, moved


def test_b1_moved_key_row_is_not_rendered_under_the_old_works_other_key(tmp_path):
    conn, man, moved = _b1_setup(tmp_path)
    res = _import(conn, moved)  # bib only: the row for (ref_1, b) still sits on the old work
    assert any("moved" in w for w in res["warnings"])
    assert bibio.manifest_rows(conn, "p") == [("ref_1", "a", "ua", "ta")]


def test_b1_moved_warning_says_the_row_is_left_out_until_reimport(tmp_path):
    conn, man, moved = _b1_setup(tmp_path)
    res = _import(conn, moved)  # bib only
    line = next(w for w in res["warnings"] if "moved" in w)
    wids = sorted({r[0] for r in conn.execute("SELECT work_id FROM events WHERE kind='cited'")})
    assert "'b'" in line and all(f"work {i}" in line for i in wids)
    assert "ri manifest" in line and "re-imported" in line
    assert "left out" in line and "stay on" not in line
    # the behaviour the sentence describes: the moved key's pair is absent right now
    assert [(r[0], r[1]) for r in bibio.manifest_rows(conn, "p")] == [("ref_1", "a")]
    _import(conn, moved, man)  # ... and re-importing the manifest brings it back
    assert ("ref_1", "b") in [(r[0], r[1]) for r in bibio.manifest_rows(conn, "p")]


def test_b1_reimporting_the_manifest_relinks_the_moved_key_to_its_new_work(tmp_path):
    conn, man, moved = _b1_setup(tmp_path)
    _import(conn, moved)
    _import(conn, moved, man)
    assert bibio.manifest_rows(conn, "p") == [("ref_1", "a", "ua", "ta"),
                                              ("ref_1", "b", "ub", "tb")]


def test_b1_render_never_emits_two_rows_for_one_pair(tmp_path):
    conn, man, moved = _b1_setup(tmp_path)
    _import(conn, moved)
    pairs = [(r[0], r[1]) for r in bibio.manifest_rows(conn, "p")]
    assert len(pairs) == len(set(pairs))


def test_b1_dataless_link_still_renders_one_row_per_citing_key(tmp_path):
    conn = _conn(tmp_path)
    _import(conn, _bib([("a", "10.1/x"), ("b", "10.1/x")]))
    wid = conn.execute("SELECT work_id FROM events WHERE kind='cited' LIMIT 1").fetchone()[0]
    store.add_event(conn, wid, "linked", {"project": "p", "refs": ["ref_1"]}, "t", "r")
    conn.commit()
    rows = bibio.manifest_rows(conn, "p")
    assert [(r[0], r[1]) for r in rows] == [("ref_1", "a"), ("ref_1", "b")]


# ---- B2: the manifest is byte-deterministic -----------------------------------------------

_RENDER = """
import sys
from research_index import bibio, store
conn = store.connect(sys.argv[1])
sys.stdout.write(bibio.render_manifest(conn, "p"))
"""


def test_b2_manifest_bytes_do_not_depend_on_the_hash_seed(tmp_path):
    conn, man, moved = _b1_setup(tmp_path)
    _import(conn, moved)  # the moved-key state that used to emit tied rows in set order
    conn.close()
    outs = []
    for seed in ("1", "2", "3", "4", "5", "6"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        outs.append(subprocess.run([sys.executable, "-c", _RENDER, str(tmp_path / "i.db")],
                                   env=env, capture_output=True, check=True).stdout)
    assert outs[0].startswith(HEADER.encode()) and outs[0].count(b"\n") >= 2
    assert len(set(outs)) == 1


def test_b2_rows_sort_on_the_full_tuple(tmp_path, monkeypatch):
    conn, man, moved = _b1_setup(tmp_path)
    tied = {("ref_1", "a", "u2", "t1"), ("ref_1", "a", "u1", "t2"), ("ref_1", "a", "u1", "t1")}
    monkeypatch.setattr(bibio, "_rows_for", lambda *a, **k: set(tied))
    assert bibio.manifest_rows(conn, "p") == sorted(tied)


# ---- S1: conflicting duplicate rows in one manifest file are refused ---------------------

def test_s1_conflicting_duplicate_rows_refuse_the_import(tmp_path):
    conn = _conn(tmp_path)
    man = _man([("ref_1", "a", "u1", "t1"), ("ref_1", "a", "u2", "t2")])
    with pytest.raises(bibio.ImportRefused) as ei:
        _import(conn, _bib([("a", "10.1/x")]), man)
    assert "ref_1" in str(ei.value) and "'a'" in str(ei.value)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_s1_a_title_only_conflict_is_also_refused(tmp_path):
    conn = _conn(tmp_path)
    man = _man([("ref_1", "a", "u1", "t1"), ("ref_1", "a", "u1", "t2")])
    with pytest.raises(bibio.ImportRefused):
        _import(conn, _bib([("a", "10.1/x")]), man)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_s1_identical_duplicate_rows_are_allowed_and_count_once(tmp_path):
    conn = _conn(tmp_path)
    man = _man([("ref_1", "a", "u1", "t1"), ("ref_1", "a", "u1", "t1")])
    res = _import(conn, _bib([("a", "10.1/x")]), man)
    assert res["links"] == 1
    assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='linked'").fetchone()[0] == 1
    assert bibio.manifest_rows(conn, "p") == [("ref_1", "a", "u1", "t1")]


def test_s1_same_bibkey_different_evidence_ids_is_not_a_conflict(tmp_path):
    conn = _conn(tmp_path)
    man = _man([("ref_1", "a", "u1", "t1"), ("ref_2", "a", "u2", "t2")])
    assert _import(conn, _bib([("a", "10.1/x")]), man)["links"] == 2


# ---- S2: a fresh database reproduces the rendered pair's TEXT, across histories ----------
# Aliases are history: a live database can hold one work for entries that, as exported,
# share no alias, so a fresh import of the rendered pair may group entries into works
# differently. What it must reproduce is the rendered bib and manifest text.

KEYS = ("a", "b", "c")
DOIS = (None, "10.1/x", "10.1/y", "10.1/z")
REFS = ("ref_1", "ref_2")
CELLS = (("u1", "t1"), ("u2", "t2"), ("", ""), ("u3", "t 3"))


def _history(rng):
    """Yield random operations; returns the database-building closure's inputs."""
    ops = []
    for _ in range(rng.randint(2, 7)):
        kind = rng.choice(("import", "import", "link", "revert"))
        if kind == "import":
            keys = rng.sample(KEYS, rng.randint(1, len(KEYS)))
            bib = _bib([(k, rng.choice(DOIS)) for k in keys])
            rows, seen = [], {}
            for _ in range(rng.randint(0, 4)):
                r, k, cell = rng.choice(REFS), rng.choice(keys), rng.choice(CELLS)
                if seen.setdefault((r, k), cell) == cell:
                    rows.append((r, k, *cell))
            ops.append(("import", bib, _man(rows)))
        elif kind == "link":
            ops.append(("link", rng.choice(KEYS), rng.choice(REFS)))
        else:
            ops.append(("revert", rng.random()))
    return ops


def _play(conn, ops):
    done = []
    for op in ops:
        if op[0] == "import":
            _import(conn, op[1], op[2])
            done.append(op)
        elif op[0] == "link":
            cites = bibio.current_citations(conn, "p")
            if op[1] in cites:
                store.add_event(conn, cites[op[1]][0], "linked",
                                {"project": "p", "refs": [op[2]]}, "t", "r")
                conn.commit()
        elif done:
            prior = done[int(op[1] * len(done))]
            _import(conn, prior[1], prior[2])


def test_s2_fresh_database_round_trip_across_histories(tmp_path):
    """Text, not work grouping: the rendered bib and manifest of a fresh database that
    imported the rendered pair equal the originals; the works may be grouped differently."""
    rng = random.Random(7)
    store.connect(str(tmp_path / "empty.db")).close()  # the schema is built once, then copied
    fresh_db = lambda name: shutil.copy(tmp_path / "empty.db", tmp_path / name)  # noqa: E731
    ran = rows_seen = 0
    for n in range(300):
        fresh_db(f"h{n}.db")
        conn = _conn(tmp_path, f"h{n}.db")
        _play(conn, _history(rng))
        bib, man = bibio.render_bib(conn, "p"), bibio.render_manifest(conn, "p")
        fresh_db(f"f{n}.db")
        fresh = _conn(tmp_path, f"f{n}.db")
        _import(fresh, bib, man)
        assert bibio.render_manifest(fresh, "p") == man, (n, bib, man)
        assert bibio.render_bib(fresh, "p") == bib
        ran += 1
        rows_seen += man.count("\n") - 1
        conn.close()
        fresh.close()
    assert ran == 300 and rows_seen > 100  # the histories did produce manifest rows


# ---- W5: a manifest row with more than 4 columns refuses the import -------------------------

def test_w5_a_row_with_more_than_four_columns_refuses_the_whole_import(tmp_path):
    conn = _conn(tmp_path)
    man = (HEADER + "\n" + "ref_1\ta\tua\tta\n"
           + "ref_2\ta\tub\tTitle with\tstray tab\n"          # line 3: 5 columns
           + "ref_3\ta\tuc\tt\tx\ty\n")                        # line 4: 6 columns
    with pytest.raises(bibio.ImportRefused) as ei:
        _import(conn, _bib([("a", "10.1/x")]), man)
    msg = str(ei.value)
    assert "import refused, nothing written" in msg
    assert "line 3" in msg and "5 columns" in msg
    assert "line 4" in msg and "6 columns" in msg
    assert "line 2" not in msg                                 # the 4-column row is not named
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_w5_two_and_three_column_rows_still_import_with_empty_padding(tmp_path):
    conn = _conn(tmp_path)
    man = HEADER + "\n" + "ref_1\ta\n" + "ref_2\ta\tu2\n"
    _import(conn, _bib([("a", "10.1/x")]), man)
    assert bibio.manifest_rows(conn, "p") == [("ref_1", "a", "", ""), ("ref_2", "a", "u2", "")]
