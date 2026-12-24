"""`work_summary` reads arXiv ids through `bibtoolkit.aliases`, the one arXiv grammar."""

from pathlib import Path

import pytest

import bibtoolkit
import research_index
from bibtoolkit import _openalex


def _arxiv_id(landing, source="arXiv", ids_arxiv=None):
    work = {"primary_location": {"landing_page_url": landing,
                                 "source": {"display_name": source}},
            "ids": {"arxiv": ids_arxiv}}
    return _openalex.work_summary(work)["arxiv_id"]


@pytest.mark.parametrize("landing", [
    "http://arxiv.org/abs/2501.13956",          # what the live API returns
    "https://arxiv.org/pdf/2501.13956v2",
])
@pytest.mark.parametrize("source", ["arXiv", "ARXIV", "arxiv"])
def test_the_id_of_an_arxiv_landing_page(source, landing):
    assert _arxiv_id(landing, source) == "2501.13956"


def test_a_landing_page_on_another_host_gives_no_id():
    assert _arxiv_id("https://notarxiv.org/abs/2501.13956") == ""


@pytest.mark.parametrize("ids_arxiv,aid", [
    (None, ""), ("https://arxiv.org/abs/1706.03762", "1706.03762"),
])
def test_under_another_source_only_ids_arxiv_is_read(ids_arxiv, aid):
    landing = "https://proceedings.neurips.cc/paper/7181"
    assert _arxiv_id(landing, "NeurIPS", ids_arxiv) == aid
    assert _arxiv_id("https://arxiv.org/abs/2501.13956", "NeurIPS", ids_arxiv) == aid


def test_the_landing_page_wins_over_ids_arxiv():
    assert _arxiv_id("https://arxiv.org/abs/2501.13956", ids_arxiv="1706.03762") == "2501.13956"


@pytest.mark.parametrize("ids_arxiv,aid", [
    ("1706.03762", "1706.03762"),              # already declared an arXiv id: read leniently
    ("arXiv:1706.03762v5", "1706.03762"),
    ("https://arxiv.org/abs/2501.123456", ""),
    (1706.03762, ""), (["1706.03762"], ""), ({}, ""), ("", ""),
])
def test_ids_arxiv(ids_arxiv, aid):
    assert _arxiv_id("", ids_arxiv=ids_arxiv) == aid


@pytest.mark.parametrize("landing", [None, 3, [], {}, "", "http://[x"], ids=repr)
def test_an_unreadable_landing_page_falls_back_to_ids_arxiv(landing):
    assert _arxiv_id(landing) == ""
    assert _arxiv_id(landing, ids_arxiv="1706.03762") == "1706.03762"


def test_only_the_alias_module_holds_the_arxiv_digit_pattern():
    pattern = r"\d{4}\.\d{4,5}"
    files = [f for package in (bibtoolkit, research_index)
             for f in sorted(Path(package.__file__).parent.rglob("*.py"))]
    holders = {f"{f.parent.name}/{f.name}" for f in files
               if pattern in f.read_text(encoding="utf-8")}
    assert holders == {"bibtoolkit/aliases.py"}
