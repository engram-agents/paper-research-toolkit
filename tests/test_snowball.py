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
