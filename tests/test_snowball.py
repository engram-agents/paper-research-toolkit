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


# ---------------- a seed that cannot be followed is reported ----------------

import pytest

from bibtoolkit import _openalex

from .ri_fakes import oa_work


@pytest.fixture
def net(monkeypatch):
    """Fake OpenAlex for the traversal: `net.works[seed]` is a work or an Exception."""
    class Net:
        works = {}

    n = Net()
    n.works = {}

    def fetch_work(seed):
        v = n.works[seed]
        if isinstance(v, Exception):
            raise v
        return v

    monkeypatch.setattr(_openalex, "fetch_work", fetch_work)
    monkeypatch.setattr(_openalex, "fetch_works_batch",
                        lambda ids: [oa_work(9, "Cited by the seed")])
    return n


def _seed_work(n):
    return {**oa_work(n, f"Seed {n}"), "referenced_works": ["https://openalex.org/W9"]}


def test_every_seed_failing_raises_and_names_each_seed(net):
    net.works = {"10.1/a": _openalex.OpenAlexError("HTTP 404 for a"),
                 "10.1/b": _openalex.OpenAlexError("timed out\nfor b")}
    skipped = []
    with pytest.raises(_openalex.OpenAlexError) as ei:
        snowball.snowball(["10.1/a", "10.1/b"], direction="backward", skipped=skipped)
    msg = str(ei.value)
    assert "10.1/a" in msg and "HTTP 404 for a" in msg
    assert "10.1/b" in msg and "timed out for b" in msg and "\n" not in msg
    assert [s["seed"] for s in skipped] == ["10.1/a", "10.1/b"]


def test_every_seed_failing_raises_without_a_skipped_list_too(net):
    net.works = {"10.1/a": _openalex.OpenAlexError("nope")}
    with pytest.raises(_openalex.OpenAlexError, match="10.1/a"):
        snowball.snowball(["10.1/a"], direction="backward")


def test_one_failing_seed_is_listed_and_the_other_is_followed(net):
    net.works = {"10.1/bad": _openalex.OpenAlexError("HTTP 404"), "10.1/ok": _seed_work(1)}
    skipped = []
    res = snowball.snowball(["10.1/bad", "10.1/ok"], direction="backward", skipped=skipped)
    assert [r["title"] for r in res] == ["Cited by the seed"]
    assert skipped == [{"seed": "10.1/bad", "reason": "HTTP 404"}]


def test_skipped_keeps_seed_order_and_the_seed_as_given(net):
    net.works = {"10.1/ok": _seed_work(1), " z ": _openalex.OpenAlexError("z"),
                 "10.1/a": _openalex.OpenAlexError("a")}
    skipped = []
    snowball.snowball([" z ", "10.1/ok", "10.1/a"], direction="backward", skipped=skipped)
    assert [s["seed"] for s in skipped] == [" z ", "10.1/a"]


def test_a_seed_without_a_work_id_is_skipped_and_listed(net):
    net.works = {"10.1/noid": {"id": None, "title": "x"}, "10.1/ok": _seed_work(1)}
    skipped = []
    res = snowball.snowball(["10.1/noid", "10.1/ok"], direction="backward", skipped=skipped)
    assert res and [s["seed"] for s in skipped] == ["10.1/noid"]
    assert "work id" in skipped[0]["reason"]


def test_only_a_seed_without_a_work_id_raises(net):
    net.works = {"10.1/noid": {"id": None}}
    with pytest.raises(_openalex.OpenAlexError, match="10.1/noid"):
        snowball.snowball(["10.1/noid"], direction="backward")


def test_no_seeds_is_a_value_error():
    with pytest.raises(ValueError, match="no seeds given"):
        snowball.snowball([])


def test_bib_snowball_exits_2_with_error_when_no_seed_resolves(net, capsys):
    net.works = {"10.1/a": _openalex.OpenAlexError("HTTP 404")}
    assert snowball.main(["10.1/a", "--direction", "backward"]) == 2
    err = capsys.readouterr().err
    assert "ERROR:" in err and "10.1/a" in err and "HTTP 404" in err


def test_bib_snowball_exits_0_and_warns_when_only_some_seeds_resolve(net, capsys):
    net.works = {"10.1/bad": _openalex.OpenAlexError("HTTP 404"), "10.1/ok": _seed_work(1)}
    assert snowball.main(["10.1/bad", "10.1/ok", "--direction", "backward"]) == 0
    cap = capsys.readouterr()
    assert "WARN: cannot resolve seed '10.1/bad'" in cap.err and "Cited by the seed" in cap.out
