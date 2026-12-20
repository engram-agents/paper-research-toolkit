"""Identity contract: aliases, conflicts, title-only matches."""

import pytest

from research_index import identity, store

pytestmark = pytest.mark.usefixtures("ri_env")


def _db(tmp_path):
    return store.connect(tmp_path / "i.db")


def _counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("works", "aliases", "events", "maybe_same")}


def test_normalize_forms():
    assert identity.normalize("doi", "https://doi.org/10.1234/ABC") == "10.1234/abc"
    assert identity.normalize("doi", "doi:10.1234/ABC") == "10.1234/abc"
    assert identity.normalize("doi", "http://dx.doi.org/10.1/X") == "10.1/x"
    for raw in ("2501.13956", "2501.13956v3", "arXiv:2501.13956",
                "https://arxiv.org/abs/2501.13956v2",
                "https://arxiv.org/pdf/2501.13956"):
        assert identity.normalize("arxiv", raw) == "2501.13956"
    assert identity.normalize("openalex", "https://openalex.org/W123") == "W123"
    assert identity.normalize("url", "https://x.org/a/") == "https://x.org/a"


@pytest.mark.parametrize("v", [
    "https://notopenalex.org/W1", "https://evil.com/openalex.org/W1",
    "https://api.openalex.org/W1", "openalex.org/W1", "https://example.org/W123",
    "notW123", "xW1", "https://openalex.org/works/W1",
    "W123abc", "https://openalexXorg/W1", "w123",
])
def test_normalize_openalex_refuses_foreign_forms(v):
    assert identity.normalize("openalex", v) == ""


def test_normalize_openalex_accepts_http_prefix():
    assert identity.normalize("openalex", "http://openalex.org/W123") == "W123"


def test_arxiv_doi_yields_arxiv_alias_but_not_reverse():
    al = identity.expand("doi", "10.48550/arXiv.2501.13956")
    assert ("arxiv", "2501.13956") in al and ("doi", "10.48550/arxiv.2501.13956") in al
    assert identity.expand("arxiv", "2501.13956") == [("arxiv", "2501.13956")]


def test_all_forms_land_on_one_work(tmp_path):
    conn = _db(tmp_path)
    ids = set()
    for rec in ({"arxiv": "2501.13956"}, {"arxiv": "2501.13956v3"},
                {"arxiv": "arXiv:2501.13956"},
                {"arxiv": "https://arxiv.org/abs/2501.13956v2"},
                {"doi": "10.48550/arXiv.2501.13956"}):
        ids.add(store.upsert_work(conn, dict(rec, title="T")))
    assert len(ids) == 1
    assert _counts(conn)["works"] == 1
    a = store.upsert_work(conn, {"doi": "https://doi.org/10.1234/ABC", "title": "Q"})
    b = store.upsert_work(conn, {"doi": "10.1234/abc", "title": "Q"})
    assert a == b and _counts(conn)["works"] == 2


def test_merge_fills_empty_only(tmp_path):
    conn = _db(tmp_path)
    w = store.upsert_work(conn, {"arxiv": "2501.13956", "title": "Keep", "year": ""})
    store.upsert_work(conn, {"arxiv": "2501.13956", "title": "Other", "year": "2025"})
    row = conn.execute("SELECT title, year FROM works WHERE work_id=?", (w,)).fetchone()
    assert (row[0], str(row[1])) == ("Keep", "2025")


def test_conflicting_aliases_refused_store_unchanged(tmp_path):
    conn = _db(tmp_path)
    a = store.upsert_work(conn, {"doi": "10.1/a", "title": "A paper"})
    b = store.upsert_work(conn, {"arxiv": "2501.00001", "title": "B paper"})
    conn.commit()
    before = _counts(conn)
    with pytest.raises(store.IdentityConflict) as ei:
        store.upsert_work(conn, {"doi": "10.1/a", "arxiv": "2501.00001",
                                 "title": "C paper", "venue": "V"})
    assert str(a) in str(ei.value) and str(b) in str(ei.value)
    assert _counts(conn) == before


def test_title_only_match_not_merged(tmp_path):
    conn = _db(tmp_path)
    a = store.upsert_work(conn, {"doi": "10.1/a", "title": "Deep  Memory: A Study!"})
    b = store.upsert_work(conn, {"arxiv": "2501.00002", "title": "deep memory a study"})
    assert a != b
    c = _counts(conn)
    assert c["works"] == 2 and c["maybe_same"] == 1
