"""An abstract from OpenAlex reaches works.abstract through `ri add` (client mocked)."""

import pytest

from research_index import cli, resolve

pytestmark = pytest.mark.usefixtures("ri_env")

WORK = {
    "id": "https://openalex.org/W42", "ids": {"doi": "https://doi.org/10.1234/xyz"},
    "title": "OA Paper", "publication_year": 2024, "authorships": [],
    "cited_by_count": 1, "primary_location": None,
    "abstract_inverted_index": {"zebra": [2], "quokka": [0], "habitats": [1]},
}


def test_resolve_carries_abstract(monkeypatch):
    monkeypatch.setattr(resolve._openalex, "fetch_work", lambda s: WORK)
    assert resolve.resolve("10.1234/xyz")["abstract"] == "quokka habitats zebra"


def test_ri_add_stores_abstract(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setattr(resolve._openalex, "fetch_work", lambda s: WORK)
    db = str(tmp_path / "i.db")
    assert cli.main(["add", "10.1234/xyz", "--db", db]) == 0
    row = sqlite3.connect(db).execute("SELECT abstract FROM works").fetchone()
    assert row[0] == "quokka habitats zebra"
