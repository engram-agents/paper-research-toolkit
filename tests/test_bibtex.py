"""Tests for bibtoolkit._bibtex — parser, renderer, append idempotency."""

import tempfile
from pathlib import Path

from bibtoolkit import _bibtex


SAMPLE_BIB = """% Header comment

@misc{arxiv-2501.13956,
  title        = {Zep: A Temporal Knowledge Graph Architecture for Agent Memory},
  year         = {2025},
  eprint       = {2501.13956},
  archivePrefix = {arXiv},
  url          = {https://arxiv.org/abs/2501.13956},
}

@article{kahl2026occ,
  author       = {Kahl, A.},
  title        = {Operationally Coherent Cognitive},
  journal      = {Journal of AGI},
  year         = {2026},
}
"""


def test_parse_two_entries():
    entries = _bibtex.parse_bib(SAMPLE_BIB)
    assert len(entries) == 2
    keys = [e.key for e in entries]
    assert keys == ["arxiv-2501.13956", "kahl2026occ"]


def test_parse_extracts_fields():
    entries = _bibtex.parse_bib(SAMPLE_BIB)
    zep = entries[0]
    assert zep.entry_type == "misc"
    assert zep.fields["title"] == "Zep: A Temporal Knowledge Graph Architecture for Agent Memory"
    assert zep.fields["year"] == "2025"
    assert zep.fields["eprint"] == "2501.13956"
    assert zep.fields["url"] == "https://arxiv.org/abs/2501.13956"


def test_parse_handles_quoted_strings():
    text = '@misc{key1, title = "Quoted Title", year = "2024"}'
    entries = _bibtex.parse_bib(text)
    assert len(entries) == 1
    assert entries[0].fields["title"] == "Quoted Title"
    assert entries[0].fields["year"] == "2024"


def test_parse_handles_nested_braces():
    text = "@misc{key1, title = {Nested {brace} stuff}, year = {2024}}"
    entries = _bibtex.parse_bib(text)
    assert len(entries) == 1
    assert entries[0].fields["title"] == "Nested {brace} stuff"


def test_parse_skips_comment_string_preamble():
    text = """@string{anth = {Anthropic}}
@comment{Just a note}
@misc{real_entry, title = {Real}, year = {2024}}
"""
    entries = _bibtex.parse_bib(text)
    assert len(entries) == 1
    assert entries[0].key == "real_entry"


def test_existing_keys_returns_set():
    with tempfile.NamedTemporaryFile("w", suffix=".bib", delete=False) as f:
        f.write(SAMPLE_BIB)
        path = Path(f.name)
    try:
        keys = _bibtex.existing_keys(path)
        assert keys == {"arxiv-2501.13956", "kahl2026occ"}
    finally:
        path.unlink()


def test_existing_keys_missing_file_returns_empty():
    keys = _bibtex.existing_keys(Path("/tmp/nonexistent_xyz_123.bib"))
    assert keys == set()


def test_render_entry_includes_fields():
    entry = _bibtex.BibEntry(
        entry_type="misc",
        key="testkey",
        fields={"title": "Test Title", "year": "2024", "url": "https://example.com"},
    )
    rendered = _bibtex.render_entry(entry)
    assert rendered.startswith("@misc{testkey,")
    assert "title" in rendered
    assert "Test Title" in rendered
    assert "2024" in rendered
    assert rendered.endswith("}")


def test_render_escapes_special_chars():
    entry = _bibtex.BibEntry(
        entry_type="misc",
        key="testkey",
        fields={"title": "Cost is $5 & rising 50%", "url": "https://example.com"},
    )
    rendered = _bibtex.render_entry(entry)
    assert r"\$" in rendered
    assert r"\&" in rendered
    assert r"\%" in rendered


def test_append_creates_file_with_header():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "new.bib"
        entry = _bibtex.BibEntry(
            entry_type="misc",
            key="newkey",
            fields={"title": "New Paper", "year": "2026"},
        )
        n = _bibtex.append_entries(path, [entry], header="% Generated header")
        assert n == 1
        text = path.read_text()
        assert "% Generated header" in text
        assert "@misc{newkey," in text


def test_append_is_idempotent():
    """Appending an entry whose key already exists writes nothing."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "test.bib"
        entry = _bibtex.BibEntry(
            entry_type="misc",
            key="dup",
            fields={"title": "First", "year": "2026"},
        )
        # First append writes
        n1 = _bibtex.append_entries(path, [entry])
        assert n1 == 1
        # Second append with same key writes nothing
        entry2 = _bibtex.BibEntry(
            entry_type="misc",
            key="dup",
            fields={"title": "Different", "year": "2026"},
        )
        n2 = _bibtex.append_entries(path, [entry2])
        assert n2 == 0
        # And the original content is preserved
        text = path.read_text()
        assert text.count("@misc{dup,") == 1
        assert "First" in text
        assert "Different" not in text


def test_append_partial_dedup():
    """Appending a mix where some keys exist and some don't writes only the new."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "test.bib"
        first = _bibtex.BibEntry(entry_type="misc", key="existing",
                                 fields={"title": "T", "year": "2024"})
        _bibtex.append_entries(path, [first])
        # Now try to append [existing, new1, new2]
        new1 = _bibtex.BibEntry(entry_type="misc", key="new1",
                                fields={"title": "T1", "year": "2025"})
        new2 = _bibtex.BibEntry(entry_type="misc", key="new2",
                                fields={"title": "T2", "year": "2026"})
        n = _bibtex.append_entries(path, [first, new1, new2])
        assert n == 2  # only new1 and new2 written; existing skipped
        text = path.read_text()
        assert text.count("@misc{existing,") == 1
        assert text.count("@misc{new1,") == 1
        assert text.count("@misc{new2,") == 1


def test_render_entry_escape_false_writes_values_verbatim():
    """escape=False keeps source-form values as stored; the default still escapes."""
    e = _bibtex.BibEntry(entry_type="misc", key="k",
                         fields={"title": r"R\&D {{BERT}}", "note": "ev_test_1"})
    verbatim = _bibtex.render_entry(e, escape=False)
    assert r"{R\&D {{BERT}}}" in verbatim
    assert "{ev_test_1}" in verbatim
    escaped = _bibtex.render_entry(e)
    assert r"ev\_test\_1" in escaped
    assert escaped == _bibtex.render_entry(e, escape=True)


def test_render_verbatim_keeps_empty_field_and_default_skips_it():
    src = "@misc{k,\n  title = {T},\n  note  = {},\n}\n"
    e = _bibtex.parse_bib(src)[0]
    assert e.fields == {"title": "T", "note": ""}
    back = _bibtex.parse_bib(_bibtex.render_entry(e, escape=False))[0]
    assert back.fields == e.fields
    assert "note" not in _bibtex.parse_bib(_bibtex.render_entry(e))[0].fields


def test_bib_add_path_never_escapes_url_doi_eprint():
    e = _bibtex.BibEntry(entry_type="misc", key="k", fields={
        "title": "a_b", "url": "https://example.org/a_b", "doi": "10.1/x_y",
        "eprint": "cs_AI/1", "note": "n_1"})
    out = _bibtex.render_entry(e)
    assert r"{a\_b}" in out and r"{n\_1}" in out
    assert "{https://example.org/a_b}" in out
    assert "{10.1/x_y}" in out and "{cs_AI/1}" in out


def test_escape_field_contract():
    assert _bibtex.VERBATIM_FIELDS == frozenset({"url", "doi", "eprint"})
    assert _bibtex.escape_field("URL", " a_b\n&c ") == "a_b &c"
    assert _bibtex.escape_field("Doi", "x_y") == "x_y"
    assert _bibtex.escape_field("title", "a_b") == r"a\_b"
