"""Tests for bibtoolkit.snowball — pure-functions: bibkey suggestion,
filter_existing, render functions. Network-dependent BFS lives behind
an integration-test gate (omitted from this fast suite).
"""

import json
import tempfile
from pathlib import Path

from bibtoolkit import _bibtex, snowball


def test_suggested_bibkey_arxiv_first():
    summary = {"arxiv_id": "2501.13956", "doi": "10.1/x", "openalex_id": "W123"}
    assert snowball._suggested_bibkey(summary) == "arxiv-2501.13956"


def test_suggested_bibkey_doi_when_no_arxiv():
    summary = {"arxiv_id": "", "doi": "10.1234/abc.xyz", "openalex_id": "W123"}
    key = snowball._suggested_bibkey(summary)
    assert key.startswith("doi-")


def test_suggested_bibkey_openalex_fallback():
    summary = {"arxiv_id": "", "doi": "", "openalex_id": "W12345"}
    assert snowball._suggested_bibkey(summary) == "oa-W12345"


def test_filter_existing_drops_duplicates():
    existing_text = """@misc{arxiv-2501.13956,
  title = {X}, year = {2025},
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        bib_path = Path(tmp) / "existing.bib"
        bib_path.write_text(existing_text)
        results = [
            {"arxiv_id": "2501.13956", "doi": "", "openalex_id": "W1", "title": "X"},
            {"arxiv_id": "2502.99999", "doi": "", "openalex_id": "W2", "title": "Y"},
        ]
        filtered = snowball.filter_existing(results, bib_path)
        assert len(filtered) == 1
        assert filtered[0]["arxiv_id"] == "2502.99999"


def test_filter_existing_no_file_returns_all():
    results = [
        {"arxiv_id": "2501.13956", "doi": "", "openalex_id": "W1", "title": "X"},
    ]
    filtered = snowball.filter_existing(results, Path("/tmp/nonexistent_xyz.bib"))
    assert len(filtered) == 1


def test_render_markdown_empty():
    out = snowball.render_markdown([], top=10)
    assert "No candidates" in out


def test_render_markdown_columns_present():
    results = [{
        "arxiv_id": "2501.13956",
        "doi": "",
        "openalex_id": "W1",
        "title": "Test Paper",
        "year": 2025,
        "cited_by_count": 42,
        "hop_distance": 1,
        "connection_count": 2,
        "score": 5.5,
        "landing_page": "https://example.com/paper",
        "openalex_url": "https://openalex.org/W1",
    }]
    out = snowball.render_markdown(results, top=10)
    assert "Test Paper" in out
    assert "arxiv-2501.13956" in out  # suggested bibkey
    assert "42" in out  # cited_by_count
    assert "https://example.com/paper" in out


def test_render_json_includes_suggested_bibkey():
    results = [{
        "arxiv_id": "2501.13956", "doi": "", "openalex_id": "W1",
        "title": "T", "year": 2025, "cited_by_count": 10,
        "hop_distance": 1, "connection_count": 1, "score": 2.4,
    }]
    out = snowball.render_json(results, top=10)
    parsed = json.loads(out)
    assert len(parsed) == 1
    assert parsed[0]["suggested_bibkey"] == "arxiv-2501.13956"


def test_render_json_respects_top_limit():
    results = [
        {"arxiv_id": f"2501.{i:05d}", "doi": "", "openalex_id": f"W{i}",
         "title": f"P{i}", "year": 2025, "cited_by_count": i,
         "hop_distance": 1, "connection_count": 1, "score": float(i)}
        for i in range(20)
    ]
    out = snowball.render_json(results, top=5)
    assert len(json.loads(out)) == 5


def test_snowball_validates_depth():
    import pytest
    with pytest.raises(ValueError, match="depth"):
        snowball.snowball(["2501.13956"], depth=0)


def test_snowball_validates_direction():
    import pytest
    with pytest.raises(ValueError, match="direction"):
        snowball.snowball(["2501.13956"], direction="sideways")


# ── Scoring formula tests (no network) ────────────────────────────────


def test_cite_smoothing_constant_is_5():
    """+5 (not +1) so 0-cite papers don't zero out via log(1)=0."""
    assert snowball.CITE_SMOOTHING == 5


def test_relevance_exponent_dominates():
    """Exponent > 1 means relevance term outweighs popularity ordering
    when relevance differences exist."""
    assert snowball.RELEVANCE_EXPONENT > 1.0


def test_render_markdown_with_relevance_column():
    """When with_relevance=True, output includes a 'rel' column."""
    results = [{
        "arxiv_id": "2501.13956", "doi": "", "openalex_id": "W1",
        "title": "Test Paper", "year": 2025, "cited_by_count": 42,
        "hop_distance": 1, "connection_count": 2, "relevance": 0.812,
        "score": 5.5,
        "landing_page": "https://example.com/paper",
        "openalex_url": "https://openalex.org/W1",
    }]
    out = snowball.render_markdown(results, top=10, with_relevance=True)
    assert "rel" in out
    assert "0.812" in out


def test_render_markdown_without_relevance_column_default():
    """Default rendering omits relevance column."""
    results = [{
        "arxiv_id": "2501.13956", "doi": "", "openalex_id": "W1",
        "title": "Test Paper", "year": 2025, "cited_by_count": 42,
        "hop_distance": 1, "connection_count": 2, "relevance": 0.0,
        "score": 5.5,
        "landing_page": "", "openalex_url": "",
    }]
    out = snowball.render_markdown(results, top=10)
    # No "rel" header column when with_relevance=False
    assert "| rel |" not in out


def test_zero_cite_paper_gets_nonzero_score():
    """Regression: under +1 smoothing, log(1)=0 zeroed out fresh papers."""
    import math
    # Direct math check using the new constant.
    score = math.log(0 + snowball.CITE_SMOOTHING) * (1 ** 1.5) / 1
    assert score > 0.0, (
        f"0-cite paper should have positive score with +"
        f"{snowball.CITE_SMOOTHING} smoothing; got {score}"
    )


def test_popular_paper_still_outranks_fresh_one():
    """+5 smoothing must still preserve popularity ordering."""
    import math
    fresh = math.log(0 + snowball.CITE_SMOOTHING)
    popular = math.log(100 + snowball.CITE_SMOOTHING)
    assert popular > fresh
    # And the ratio should be substantial (popular paper at least 2x fresh).
    assert popular / fresh > 2.0
