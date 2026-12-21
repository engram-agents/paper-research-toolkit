"""popularity_score: zero-cite papers must still rank by connections and hop."""

import math

import pytest

from bibtoolkit import _openalex, snowball


def test_zero_cites_scores_positive():
    assert snowball.popularity_score(0, 1, 1) > 0


def test_more_cites_scores_more():
    assert snowball.popularity_score(100, 1, 1) > snowball.popularity_score(0, 1, 1)


def test_more_connections_scores_more():
    assert snowball.popularity_score(10, 2, 1) > snowball.popularity_score(10, 1, 1)


def test_smoothing_constant_and_hop_floor():
    assert snowball.CITE_SMOOTHING == 5
    assert snowball.popularity_score(3, 1, 0) == snowball.popularity_score(3, 1, 1)


@pytest.mark.parametrize("c,n,h", [(0, 1, 1), (3, 4, 2), (10, 2, 0), (10, 2, 3), (250, 5, 1)])
def test_popularity_score_formula_exact(c, n, h):
    assert snowball.popularity_score(c, n, h) == pytest.approx(
        math.log(c + 5) * n ** 1.5 / max(h, 1))


def _stub_network(monkeypatch, seed_cites_to):
    """Seed S1 cites nothing; one citing work per entry of `seed_cites_to` = [cites]."""
    seed = {"id": "https://openalex.org/W9001", "title": "Seed", "referenced_works": []}
    monkeypatch.setattr(_openalex, "fetch_work", lambda s: seed)
    monkeypatch.setattr(_openalex, "fetch_works_batch", lambda ids, **k: [])

    def fake_cited_by(wid, max_results=200):
        for i, c in enumerate(seed_cites_to):
            yield _openalex.work_summary({
                "id": f"https://openalex.org/W{i + 1}", "title": f"T{i + 1}",
                "cited_by_count": c})
    monkeypatch.setattr(_openalex, "cited_by", fake_cited_by)


def test_snowball_scores_through_popularity_score(monkeypatch):
    _stub_network(monkeypatch, [0, 7, 120])
    res = snowball.snowball(["seed"], depth=1, direction="forward")
    assert len(res) == 3
    for r in res:
        expected = round(snowball.popularity_score(
            r["cited_by_count"], r["connection_count"], r["hop_distance"]), 3)
        assert r["score"] == expected
    zero = [r for r in res if r["cited_by_count"] == 0][0]
    assert zero["score"] > 0


def test_snowball_score_uses_conn_and_hop_in_the_right_slots(monkeypatch):
    # Two seeds both cited by the same work: conn == 2 but hop == 1, so a
    # swapped (hop, conn) call cannot hide behind conn == hop.
    seeds = {"a": {"id": "https://openalex.org/W9002", "referenced_works": []},
             "b": {"id": "https://openalex.org/W9003", "referenced_works": []}}
    monkeypatch.setattr(_openalex, "fetch_work", lambda s: seeds[s])
    monkeypatch.setattr(_openalex, "fetch_works_batch", lambda ids, **k: [])
    monkeypatch.setattr(_openalex, "cited_by", lambda wid, max_results=200: iter([
        _openalex.work_summary({"id": "https://openalex.org/W9", "title": "Shared",
                                "cited_by_count": 10})]))
    res = snowball.snowball(["a", "b"], depth=1, direction="forward")
    assert len(res) == 1
    r = res[0]
    assert (r["connection_count"], r["hop_distance"]) == (2, 1)
    assert r["score"] == round(math.log(15) * 2 ** 1.5 / 1, 3)


def test_snowball_forward_does_not_create_empty_key_candidate(monkeypatch):
    seed = {"id": "https://openalex.org/W9001", "referenced_works": []}
    monkeypatch.setattr(_openalex, "fetch_work", lambda s: seed)
    monkeypatch.setattr(_openalex, "fetch_works_batch", lambda ids, **k: [])
    pages = iter([{"results": [
        {"title": "A"}, {"id": None, "title": "B"},
        {"id": "https://openalex.org/W5", "title": "Good"}], "meta": None}])
    monkeypatch.setattr(_openalex, "_get_json", lambda *a, **k: next(pages))
    res = snowball.snowball(["seed"], depth=1, direction="forward")
    assert [r["title"] for r in res] == ["Good"]
    assert all(r["openalex_url"] for r in res)


@pytest.mark.parametrize("bad", [{"title": "x"}, {"id": None}, {"id": 3}, {"id": ""}, {"id": " "},
                                 {"id": "garbage"}, {"id": "https://openalex.org/"}, None, []])
def test_snowball_seed_without_work_id_is_skipped_with_warning(monkeypatch, capsys, bad):
    monkeypatch.setattr(_openalex, "fetch_work", lambda s: bad)
    skipped = []
    with pytest.raises(_openalex.OpenAlexError, match="seedX"):    # no seed left: not an empty list
        snowball.snowball(["seedX"], depth=1, skipped=skipped)
    err = capsys.readouterr().err
    assert "WARN" in err and "seedX" in err and "without an OpenAlex work id" in err
    assert [k["seed"] for k in skipped] == ["seedX"]
