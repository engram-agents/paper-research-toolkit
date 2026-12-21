"""Tests for bibtoolkit.add — bibkey derivation, entry construction, dedup.

Network-dependent tests (against arxiv / OpenAlex APIs) are intentionally
omitted from the unit-test layer; they belong in a separate `test_integration.py`
gated behind an env-var so CI can run them on demand.
"""

import tempfile
from pathlib import Path

from bibtoolkit import _bibtex, add


def test_suggest_bibkey_arxiv_first():
    key = add.suggest_bibkey(arxiv_id="2501.13956", doi="10.1/x", openalex_id="W123")
    assert key == "arxiv-2501.13956"


def test_suggest_bibkey_doi_when_no_arxiv():
    key = add.suggest_bibkey(doi="10.1234/abc.xyz", openalex_id="W123")
    assert key.startswith("doi-")
    assert "10-1234" in key  # slugified


def test_suggest_bibkey_openalex_fallback():
    key = add.suggest_bibkey(openalex_id="W12345")
    assert key == "oa-W12345"


def test_suggest_bibkey_evidence_id_last_resort():
    key = add.suggest_bibkey(evidence_id="src-0042")
    assert key == "src-0042"


def test_suggest_bibkey_empty_returns_empty():
    key = add.suggest_bibkey()
    assert key == ""


def test_build_entry_from_arxiv_basic():
    meta = {
        "arxiv_id": "2501.13956",
        "title": "Zep Paper",
        "authors": ["Smith, J.", "Doe, J."],
        "published": "2025-01-23",
        "primary_category": "cs.AI",
        "comment": "10 pages",
    }
    entry = add.build_entry_from_arxiv(meta, "arxiv-2501.13956", "src-0058")
    assert entry.entry_type == "misc"
    assert entry.key == "arxiv-2501.13956"
    assert entry.fields["title"] == "Zep Paper"
    assert entry.fields["author"] == "Smith, J. and Doe, J."
    assert entry.fields["year"] == "2025"
    assert entry.fields["month"] == "jan"
    assert entry.fields["eprint"] == "2501.13956"
    assert entry.fields["archivePrefix"] == "arXiv"
    assert entry.fields["primaryClass"] == "cs.AI"
    assert "src-0058" in entry.fields["note"]
    assert "10 pages" in entry.fields["note"]


def test_build_entry_from_arxiv_handles_missing_fields():
    meta = {"arxiv_id": "2501.13956", "title": "T", "published": ""}
    entry = add.build_entry_from_arxiv(meta, "arxiv-2501.13956", "")
    assert entry.fields["year"] == ""
    assert entry.fields["month"] == ""
    assert entry.fields["author"] == ""


def test_build_entry_from_openalex_with_arxiv_id():
    summary = {
        "openalex_id": "W12345",
        "doi": "10.1/abc",
        "arxiv_id": "2501.13956",
        "title": "T",
        "year": 2025,
        "authors": ["A"],
        "venue": "arXiv",
        "landing_page": "https://arxiv.org/abs/2501.13956",
    }
    entry = add.build_entry_from_openalex(summary, "arxiv-2501.13956", "src-0058")
    assert entry.fields["eprint"] == "2501.13956"
    assert entry.fields["archivePrefix"] == "arXiv"
    assert entry.fields["doi"] == "10.1/abc"


def test_add_paper_dedup_with_arxiv(monkeypatch):
    """Two add_paper calls with the same arxiv ID → second is a no-op."""
    fake_meta = {
        "arxiv_id": "2501.13956",
        "title": "Mock Title",
        "authors": ["Mock, A."],
        "published": "2025-01-23",
        "primary_category": "cs.AI",
        "comment": "",
    }
    monkeypatch.setattr(
        "bibtoolkit.add._arxiv.fetch_metadata",
        lambda _id: fake_meta,
    )
    with tempfile.TemporaryDirectory() as tmp:
        bib_path = Path(tmp) / "test.bib"
        r1 = add.add_paper("2501.13956", bib_path, quiet=True)
        assert r1["status"] == "added"
        assert r1["bibkey"] == "arxiv-2501.13956"
        r2 = add.add_paper("2501.13956", bib_path, quiet=True)
        assert r2["status"] == "duplicate"
        assert r2["bibkey"] == "arxiv-2501.13956"
        # File should contain exactly one entry
        text = bib_path.read_text()
        assert text.count("@misc{arxiv-2501.13956,") == 1


def test_add_paper_writes_manifest(monkeypatch):
    fake_meta = {
        "arxiv_id": "2501.13956",
        "title": "Mock Title",
        "authors": ["Mock, A."],
        "published": "2025-01-23",
        "primary_category": "cs.AI",
        "comment": "",
    }
    monkeypatch.setattr(
        "bibtoolkit.add._arxiv.fetch_metadata",
        lambda _id: fake_meta,
    )
    with tempfile.TemporaryDirectory() as tmp:
        bib_path = Path(tmp) / "test.bib"
        manifest_path = Path(tmp) / "test.manifest"
        result = add.add_paper(
            "2501.13956", bib_path,
            manifest_path=manifest_path,
            evidence_id="src-9999",
            quiet=True,
        )
        assert result["status"] == "added"
        m_text = manifest_path.read_text()
        assert "src-9999" in m_text
        assert "arxiv-2501.13956" in m_text
        assert "Mock Title" in m_text


def test_add_paper_explicit_bibkey_override(monkeypatch):
    fake_meta = {
        "arxiv_id": "2501.13956",
        "title": "T",
        "authors": [],
        "published": "2025-01-23",
        "primary_category": "",
        "comment": "",
    }
    monkeypatch.setattr(
        "bibtoolkit.add._arxiv.fetch_metadata",
        lambda _id: fake_meta,
    )
    with tempfile.TemporaryDirectory() as tmp:
        bib_path = Path(tmp) / "test.bib"
        result = add.add_paper(
            "2501.13956", bib_path,
            bibkey_override="zep2025",
            quiet=True,
        )
        assert result["status"] == "added"
        assert result["bibkey"] == "zep2025"
        text = bib_path.read_text()
        assert "@misc{zep2025," in text


# ---- an OpenAlex work without an OpenAlex work id is not a work ----

import pytest

IDLESS_WORKS = [None, [], {"title": "Ghost"},
                {"id": None, "ids": {"doi": "https://doi.org/10.1234/abc"}},
                {"id": 3}, {"id": ""}, {"id": " "}, {"id": "garbage"},
                {"id": "https://openalex.org/"}]


@pytest.mark.parametrize("bad", IDLESS_WORKS, ids=repr)
@pytest.mark.parametrize("bib_exists", [False, True])
def test_add_paper_refuses_openalex_work_without_id(monkeypatch, bad, bib_exists):
    monkeypatch.setattr("bibtoolkit.add._openalex.fetch_work", lambda _s: bad)
    with tempfile.TemporaryDirectory() as tmp:
        bib_path = Path(tmp) / "test.bib"
        manifest_path = Path(tmp) / "test.manifest"
        if bib_exists:
            bib_path.write_bytes(b"@misc{old,\n  title = {Old},\n}\n")
        before = bib_path.read_bytes() if bib_exists else None
        result = add.add_paper("10.1234/abc", bib_path,
                               manifest_path=manifest_path, evidence_id="src-1", quiet=True)
        assert result["status"] == "error"
        assert "without an OpenAlex work id" in result["error"]
        assert "10.1234/abc" in result["error"]
        if bib_exists:
            assert bib_path.read_bytes() == before
        else:
            assert not bib_path.exists()
        assert not manifest_path.exists()


def test_main_returns_2_for_openalex_work_without_id(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("bibtoolkit.add._openalex.fetch_work", lambda _s: {"id": None})
    bib = tmp_path / "x.bib"
    rc = add.main(["10.1234/abc", "--bib", str(bib), "--quiet"])
    assert rc == 2
    assert "without an OpenAlex work id" in capsys.readouterr().err
    assert not bib.exists()


def test_add_paper_valid_openalex_work_still_added(monkeypatch, tmp_path):
    work = {"id": "https://openalex.org/W123", "title": "Fine", "publication_year": 2024}
    monkeypatch.setattr("bibtoolkit.add._openalex.fetch_work", lambda _s: work)
    bib = tmp_path / "x.bib"
    result = add.add_paper("10.1234/abc", bib, quiet=True)
    assert result["status"] == "added"
    assert "Fine" in bib.read_text()
