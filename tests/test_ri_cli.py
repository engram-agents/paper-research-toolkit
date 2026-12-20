"""CLI paths that resolve metadata (clients mocked) plus cite/link/stats."""

import json

import pytest

from research_index import cli, resolve

pytestmark = pytest.mark.usefixtures("ri_env")


def _mock(monkeypatch):
    monkeypatch.setattr(resolve._arxiv, "fetch_metadata", lambda i: {
        "arxiv_id": "2501.13956", "title": "Zep Paper", "authors": ["A B"],
        "abstract": "abs", "primary_category": "cs.AI",
        "published": "2025-01-23", "updated": "2025-01-24", "comment": ""})
    monkeypatch.setattr(resolve._openalex, "fetch_work", lambda s: {"seed": s, "id": "https://openalex.org/W42"})
    monkeypatch.setattr(resolve._openalex, "work_summary", lambda w: {
        "openalex_id": "W42", "doi": "10.1234/xyz", "arxiv_id": "", "title": "OA Paper",
        "year": 2024, "authors": ["C D"], "venue": "V", "openalex_url": "u",
        "landing_page": ""})


def test_add_cite_link_stats(tmp_path, monkeypatch, capsys):
    _mock(monkeypatch)
    db = str(tmp_path / "i.db")
    assert cli.main(["add", "2501.13956", "--note", "n", "--by", "x", "--db", db]) == 0
    assert "Zep Paper" in capsys.readouterr().out
    assert cli.main(["add", "10.1234/XYZ", "--db", db]) == 0
    capsys.readouterr()
    assert cli.main(["cite", "2501.13956", "--project", "p", "--db", db]) == 0
    assert cli.main(["cite", "W42", "--project", "p", "--bibkey", "mine", "--db", db]) == 0
    assert cli.main(["link", "2501.13956", "ref_a", "ref_b", "--project", "p", "--db", db]) == 0
    capsys.readouterr()
    assert cli.main(["stats", "--json", "--db", db]) == 0
    s = json.loads(capsys.readouterr().out)
    assert s["works"] == 2 and s["events"]["discovered"] == 2 and s["events"]["cited"] == 2
    cli.main(["bib", "--project", "p", "--db", db])
    out = capsys.readouterr().out
    assert "arxiv-2501.13956" in out and "mine" in out


def test_unknown_id_errors(tmp_path, capsys):
    assert cli.main(["read", "2501.99999", "--db", str(tmp_path / "i.db")]) != 0
    assert "ERROR" in capsys.readouterr().err


@pytest.mark.parametrize("bad", [None, {"title": "Ghost", "id": None}, {"title": "Ghost", "id": 3},
                          {"title": "Ghost", "id": ""}, {"title": "Ghost", "id": " "},
                          {"title": "Ghost", "id": "garbage"},
                          {"title": "Ghost", "id": "https://openalex.org/"}],
                         ids=repr)
def test_add_refuses_idless_openalex_work(tmp_path, monkeypatch, capsys, bad):
    import sqlite3
    monkeypatch.setattr(resolve._openalex, "fetch_work", lambda s: bad)
    db = str(tmp_path / "i.db")
    for _ in range(2):
        assert cli.main(["add", "10.1234/abc", "--db", db]) == 2
    err = capsys.readouterr().err
    lines = [l for l in err.splitlines() if l.startswith("ERROR:")]
    assert len(lines) == 2 and all("without an OpenAlex work id" in l for l in lines)
    conn = sqlite3.connect(db)
    for table in ("works", "aliases", "events", "maybe_same"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
    conn.close()
