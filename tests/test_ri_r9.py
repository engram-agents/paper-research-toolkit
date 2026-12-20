"""Round 9: a url is a weak alias (never bridges two papers that each carry a strong id),
and the project filter in `_fold_linked` is pinned."""

import pytest

from research_index import bibio, store

pytestmark = pytest.mark.usefixtures("ri_env")

HEADER = "evidence_id\tbibkey\turl\ttitle"
URL = "https://github.com/foo/bar"


def _entry(key, doi=None, url=None, arxiv=None):
    lines = [f"  title = {{Paper {key}}},", "  year = {2025},"]
    if doi:
        lines.append(f"  doi = {{{doi}}},")
    if url:
        lines.append(f"  url = {{{url}}},")
    if arxiv:
        lines += [f"  eprint = {{{arxiv}}},", "  archiveprefix = {arXiv},"]
    return "@misc{" + key + ",\n" + "\n".join(lines) + "\n}\n"


def _bib(*entries):
    return "\n".join(_entry(*e) if isinstance(e, tuple) else _entry(**e) for e in entries)


def _conn(tmp_path, name="i.db"):
    return store.connect(str(tmp_path / name))


def _import(conn, bib, man=None, project="p"):
    return bibio.import_bib(conn, bib, project, man, "t", "r")


def _wid(conn, key, project="p"):
    return bibio.current_citations(conn, project)[key][0]


def _count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _maybe(conn):
    return conn.execute("SELECT work_a, work_b, reason FROM maybe_same ORDER BY rowid").fetchall()


F1 = _bib(("a", "10.1/aaa", URL), ("b", "10.2/bbb", URL))


# ---- F1: a url never bridges two papers that each have a strong id ---------------------

def test_f1_shared_url_keeps_two_papers_and_records_maybe_same(tmp_path):
    conn = _conn(tmp_path)
    res = _import(conn, F1)
    wa, wb = _wid(conn, "a"), _wid(conn, "b")
    assert wa != wb and _count(conn, "works") == 2
    assert _maybe(conn) == [(wa, wb, "shared url, different ids")]
    assert not any("resolve to the same work" in w for w in res["warnings"])
    assert any("share a url but have different ids: kept as two papers (maybe_same)" in w
               and "'a'" in w and "'b'" in w for w in res["warnings"])
    # the url stays with the first paper; each doi stays with its own paper
    owner = lambda s, v: conn.execute("SELECT work_id FROM aliases WHERE scheme=? AND value=?",
                                      (s, v)).fetchone()[0]
    assert owner("url", URL) == wa
    assert owner("doi", "10.1/aaa") == wa and owner("doi", "10.2/bbb") == wb
    store.add_event(conn, wa, "read", {"depth": "full"}, "t", "r")
    assert [e["kind"] for e in store.events_of(conn, wb) if e["kind"] == "read"] == []


def test_f1_refusal_case_imports_in_a_fresh_db(tmp_path):
    conn = _conn(tmp_path)
    bib = _bib(("k1", "10.9/p2"), ("k2", None, "https://example.org/p2"),
               ("k4", "10.9/p2", "https://example.org/p2"))
    res = _import(conn, bib)
    w1, w2, w4 = _wid(conn, "k1"), _wid(conn, "k2"), _wid(conn, "k4")
    assert w4 == w1 and w2 != w1
    assert conn.execute("SELECT work_id FROM aliases WHERE scheme='url'").fetchone()[0] == w2
    assert _maybe(conn) == [(w2, w1, "shared url")]
    assert any("share a url but have different ids" in w for w in res["warnings"])
    # k1 and k4 really are one paper (that warning stays); k2 is not merged with either
    assert [w for w in res["warnings"] if "resolve to the same work" in w] == [
        f"bibkeys 'k1' and 'k4' resolve to the same work {w1}"]


def test_f1_upgrade_path_url_only_entry_gains_a_doi(tmp_path):
    conn = _conn(tmp_path)
    _import(conn, _bib(("k", None, "https://example.org/u")))
    first = _wid(conn, "k")
    _import(conn, _bib(("k", "10.5/d", "https://example.org/u")))
    assert _wid(conn, "k") == first and _count(conn, "works") == 1
    assert conn.execute("SELECT work_id FROM aliases WHERE scheme='doi'").fetchone()[0] == first
    assert _maybe(conn) == []


def test_f1_url_only_citation_joins_a_known_paper(tmp_path):
    conn = _conn(tmp_path)
    res = _import(conn, _bib(("a", "10.1/aaa", URL), ("c", None, URL)))
    assert _wid(conn, "a") == _wid(conn, "c") and _count(conn, "works") == 1
    assert _maybe(conn) == []
    assert any("resolve to the same work" in w for w in res["warnings"])  # a real merge


def test_f1_strong_id_bridge_is_kept(tmp_path):
    conn = _conn(tmp_path)
    bib = _bib(("x", "10.48550/arXiv.2501.00001"),
               ("y", "10.1145/zzz", None, "2501.00001"))
    _import(conn, bib)
    assert _wid(conn, "x") == _wid(conn, "y") and _count(conn, "works") == 1
    dois = {r[0] for r in conn.execute("SELECT value FROM aliases WHERE scheme='doi'")}
    assert dois == {"10.48550/arxiv.2501.00001", "10.1145/zzz"}


def test_f1_two_strong_conflicts_still_refuse_and_write_nothing(tmp_path):
    conn = _conn(tmp_path)
    a = store.upsert_work(conn, {"doi": "10.1/a", "title": "A"})
    b = store.upsert_work(conn, {"arxiv": "2501.00001", "title": "B"})
    before = (_count(conn, "aliases"), _count(conn, "maybe_same"))
    with pytest.raises(store.IdentityConflict):
        store.upsert_work(conn, {"doi": "10.1/a", "arxiv": "2501.00001", "url": URL,
                                 "title": "AB"})
    assert a != b and (_count(conn, "aliases"), _count(conn, "maybe_same")) == before


def test_f1_double_import_writes_no_new_rows_or_events(tmp_path):
    conn = _conn(tmp_path)
    _import(conn, F1)
    before = (_count(conn, "maybe_same"), _count(conn, "events"), _count(conn, "aliases"),
              _count(conn, "works"))
    res = _import(conn, F1)
    assert (_count(conn, "maybe_same"), _count(conn, "events"), _count(conn, "aliases"),
            _count(conn, "works")) == before
    assert res["warnings"] == []


def test_f1_double_import_of_the_refusal_bib_is_idempotent_too(tmp_path):
    conn = _conn(tmp_path)
    bib = _bib(("k1", "10.9/p2"), ("k2", None, "https://example.org/p2"),
               ("k4", "10.9/p2", "https://example.org/p2"))
    _import(conn, bib)
    before = (_count(conn, "maybe_same"), _count(conn, "events"))
    _import(conn, bib)
    assert (_count(conn, "maybe_same"), _count(conn, "events")) == before


def test_f1_maybe_same_check_looks_in_either_order(tmp_path):
    # A re-import meets its own pair in the same role order, so only a pair that an earlier
    # rule recorded the other way round tells an either-order check from a one-order check:
    # A and B share a title (pair recorded as (A, B)); then a record names A by doi and the
    # url that B owns, so the shared-url rule would write (B, A).
    conn = _conn(tmp_path)
    a = store.upsert_work(conn, {"doi": "10.1/a", "title": "Same Title"})
    b = store.upsert_work(conn, {"doi": "10.2/b", "title": "Same Title"})
    store.upsert_work(conn, {"doi": "10.2/b", "url": URL, "title": "Same Title"})
    assert _maybe(conn) == [(a, b, "same normalised title, no shared alias")]
    notes = []
    assert store.upsert_work(conn, {"doi": "10.1/a", "url": URL, "title": "Same Title"},
                             notes=notes) == a
    assert _maybe(conn) == [(a, b, "same normalised title, no shared alias")]
    assert notes == []  # nothing newly recorded, so nothing to warn about


# ---- F3: the project filter in _fold_linked ---------------------------------------------

def test_f3_two_projects_with_different_rows_do_not_mix(tmp_path):
    conn = _conn(tmp_path)
    bib = _bib(("a", "10.1/x"))
    man = lambda u, t: HEADER + f"\nref_1\ta\t{u}\t{t}\n"  # noqa: E731
    _import(conn, bib, man("up", "tp"), project="p")
    _import(conn, bib, man("uq", "tq"), project="q")
    assert bibio.manifest_rows(conn, "p") == [("ref_1", "a", "up", "tp")]
    assert bibio.manifest_rows(conn, "q") == [("ref_1", "a", "uq", "tq")]
