"""popularity_score: zero-cite papers must still rank by connections and hop."""

from bibtoolkit import snowball


def test_zero_cites_scores_positive():
    assert snowball.popularity_score(0, 1, 1) > 0


def test_more_cites_scores_more():
    assert snowball.popularity_score(100, 1, 1) > snowball.popularity_score(0, 1, 1)


def test_more_connections_scores_more():
    assert snowball.popularity_score(10, 2, 1) > snowball.popularity_score(10, 1, 1)


def test_smoothing_constant_and_hop_floor():
    assert snowball.CITE_SMOOTHING == 5
    assert snowball.popularity_score(3, 1, 0) == snowball.popularity_score(3, 1, 1)
