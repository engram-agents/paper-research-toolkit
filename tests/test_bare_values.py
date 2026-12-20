"""Undelimited BibTeX values (`month = may`, `year = 2020`) stay undelimited end to end,
and what the parser cannot round-trip (@string, @preamble, a `#` concatenation that starts
with a braced or quoted part) is refused loudly by `ri import-bib`."""

import json

import pytest

from bibtoolkit import _bibtex, add
from research_index import bibio, store

from .ri_fakes import run_cli

pytestmark = pytest.mark.usefixtures("ri_env")

BARE = """@article{a1,
  title = {T One},
  month = may,
  year = 2020,
  doi = {10.1234/one},
}

@article{a2,
  title = {T Two},
  year = {2021},
  doi = {10.1234/two},
}
"""


def _entry(text, key=None):
    es = _bibtex.parse_bib(text)
    return es[0] if key is None else {e.key: e for e in es}[key]


def _counts(db):
    conn = store.connect(db)
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("works", "aliases", "events", "maybe_same")}


def _import(tmp_path, text, db, name="in.bib"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return run_cli("import-bib", p, "--project", "p", "--db", db)


def _bib_out(db, project="p"):
    rc, out, err = run_cli("bib", "--project", project, "--db", db)
    assert rc == 0, err
    return out


# ---- C1 ----
def test_c1_parse_records_bare_fields():
    e = _entry(BARE, "a1")
    assert e.bare == frozenset({"month", "year"})
    assert e.fields["month"] == "may" and e.fields["year"] == "2020"
    assert _entry(BARE, "a2").bare == frozenset()


def test_c1_default_constructor_has_empty_bare():
    assert _bibtex.BibEntry("misc", "k").bare == frozenset()
    assert _bibtex.BibEntry("misc", "k", {"a": "b"}).bare == frozenset()


def test_c1_bare_names_are_lowercase():
    assert _entry("@misc{k,\n  Month = may,\n  Title = {x}}").bare == frozenset({"month"})


# ---- C2 ----
@pytest.mark.parametrize("escape", [True, False])
def test_c2_render_bare_without_braces(escape):
    e = _bibtex.BibEntry("misc", "k", {"title": "T", "month": "may", "year": "2020"},
                         bare=frozenset({"month", "year"}))
    out = _bibtex.render_entry(e, escape=escape)
    lines = [l.strip() for l in out.splitlines()]
    assert any(l.startswith("month") and l.endswith("= may,") for l in lines), out
    assert any(l.startswith("year") and l.endswith("= 2020,") for l in lines), out
    assert any(l.startswith("title") and l.endswith("= {T},") for l in lines), out


def test_c2_extra_field_bare_and_empty_bare_stays_valid():
    e = _bibtex.BibEntry("misc", "k", {"zzz": "foo", "month": ""},
                         bare=frozenset({"zzz", "month"}))
    out = _bibtex.render_entry(e, escape=False)
    assert "zzz" in out and "= foo," in out
    assert "month        = {}," in out  # an empty value is never written bare


# ---- C3 ----
def test_c3_round_trip_source_form():
    src = "@misc{k,\n  month = may,\n  year = 2020,\n  title = {T},\n}"
    out = _bibtex.render_entry(_entry(src), escape=False)
    got = _entry(out)
    assert got.bare == frozenset({"month", "year"})
    assert got.fields == {"month": "may", "year": "2020", "title": "T"}
    lines = [" ".join(l.split()) for l in out.splitlines()]
    assert "month = may," in lines and "year = 2020," in lines and "title = {T}," in lines


def test_c3_bare_value_containing_hash_is_verbatim():
    src = '@misc{k,\n  month = jan # "~1",\n  title = {T},\n}'
    e = _entry(src)
    assert e.bare == frozenset({"month"}) and e.concat == frozenset()
    out = _bibtex.render_entry(e, escape=False)
    assert 'month        = jan # "~1",' in out
    assert _entry(out).fields["month"] == 'jan # "~1"'


# ---- C4 ----
def test_c4_cited_event_stores_bare_set_and_bib_renders_bare(tmp_path):
    db = str(tmp_path / "i.db")
    rc, out, err = _import(tmp_path, BARE, db)
    assert rc == 0, err
    conn = store.connect(db)
    rows = [json.loads(r[0]) for r in conn.execute(
        "SELECT data_json FROM events WHERE kind='cited' ORDER BY event_id")]
    by_key = {d["bibkey"]: d for d in rows}
    assert by_key["a1"]["bare_fields"] == ["month", "year"]
    assert by_key["a1"]["fields"]["month"] == "may"
    out = _bib_out(db)
    parsed = {e.key: e for e in _bibtex.parse_bib(out)}
    assert parsed["a1"].bare == frozenset({"month", "year"})
    assert parsed["a2"].bare == frozenset()
    assert "{may}" not in out and "{2020}" not in out
    assert parsed["a2"].fields["year"] == "2021" and "{2021}" in out


def test_c4_old_shape_event_renders_all_braced(tmp_path):
    db = str(tmp_path / "i.db")
    conn = store.connect(db)
    e = _entry(BARE, "a1")
    wid = store.upsert_work(conn, bibio.record_from_entry(e))
    store.add_event(conn, wid, "discovered", {"source": "bib-import", "project": "p"})
    store.add_event(conn, wid, "cited", {"project": "p", "bibkey": "a1",
                                         "entry_type": e.entry_type, "fields": e.fields})
    conn.commit()
    out = _bib_out(db)
    assert "= {may}," in out and "= {2020}," in out
    assert _entry(out).bare == frozenset()


def test_c4_cite_carries_bare_set_to_another_project(tmp_path):
    db = str(tmp_path / "i.db")
    assert _import(tmp_path, BARE, db)[0] == 0
    rc, out, err = run_cli("cite", "10.1234/one", "--project", "q", "--db", db)
    assert rc == 0, err
    got = _entry(_bib_out(db, "q"))
    assert got.bare == frozenset({"month", "year"})


# ---- C5 ----
def test_c5_second_import_writes_nothing(tmp_path):
    db = str(tmp_path / "i.db")
    assert _import(tmp_path, BARE, db)[0] == 0
    before = _counts(db)
    stats = run_cli("stats", "--db", db)
    assert _import(tmp_path, BARE, db)[0] == 0
    assert _counts(db) == before
    assert run_cli("stats", "--db", db) == stats


def test_c5_import_over_pre_change_index_adds_one_cited_per_bare_entry(tmp_path):
    db = str(tmp_path / "i.db")
    conn = store.connect(db)
    for e in _bibtex.parse_bib(BARE):  # an index built before this change: no bare_fields
        wid = store.upsert_work(conn, bibio.record_from_entry(e))
        store.add_event(conn, wid, "discovered", {"source": "bib-import", "project": "p"})
        store.add_event(conn, wid, "cited", {"project": "p", "bibkey": e.key,
                                             "entry_type": e.entry_type, "fields": e.fields})
    conn.commit()
    before = _counts(db)
    assert _import(tmp_path, BARE, db)[0] == 0
    after = _counts(db)
    assert after["events"] == before["events"] + 1  # a1 only; a2 has no bare field
    assert after["works"] == before["works"]
    assert _entry(_bib_out(db), "a1").bare == frozenset({"month", "year"})
    assert _import(tmp_path, BARE, db)[0] == 0  # and now it is stable
    assert _counts(db) == after


# ---- C6 ----
def test_c6_bib_add_writes_month_bare(tmp_path):
    meta = {"title": "T", "authors": ["A B"], "published": "2025-05-01", "arxiv_id": "2505.00001",
            "primary_category": "cs.AI"}
    entry = add.build_entry_from_arxiv(meta, "k", "ev1")
    out = _bibtex.render_entry(entry)
    assert " = may," in out and "= {may}" not in out
    assert "= {2025}," in out  # year is unchanged: braced
    bib = tmp_path / "c.bib"
    assert _bibtex.append_entries(bib, [entry]) == 1
    back = _entry(bib.read_text())
    assert back.bare == frozenset({"month"}) and back.fields["month"] == "may"


def test_c6_no_month_means_no_bare_field():
    meta = {"title": "T", "authors": [], "published": "", "arxiv_id": "2505.00001"}
    entry = add.build_entry_from_arxiv(meta, "k", "ev1")
    assert entry.bare == frozenset()
    out = _bibtex.render_entry(entry)
    assert "month" not in out


# ---- C7 ----
@pytest.mark.parametrize("head", [
    '@string{jan = "January"}\n',
    '@STRING{jan = "January"}\n@Preamble{"\\newcommand{\\x}{y}"}\n',
])
def test_c7a_string_and_preamble_refused_store_unchanged(tmp_path, head):
    db = str(tmp_path / "i.db")
    assert _import(tmp_path, BARE, db, "seed.bib")[0] == 0
    before = _counts(db)
    rc, out, err = _import(tmp_path, head + BARE.replace("a1", "b1"), db)
    assert rc == 2
    low = err.lower()
    assert "@string" in low and "lost" in low
    if "preamble" in head.lower():
        assert "1 @preamble" in low and "1 @string" in low
    assert _counts(db) == before


def test_c7a_comment_is_silently_skipped(tmp_path):
    db = str(tmp_path / "i.db")
    rc, out, err = _import(tmp_path, '@comment{anything, at all}\n' + BARE, db)
    assert rc == 0, err


@pytest.mark.parametrize("val", ['"A" # jan', "{A} # jan"])
def test_c7b_leading_delimited_concatenation_refused(tmp_path, val):
    db = str(tmp_path / "i.db")
    before = _counts(db)
    text = BARE + "\n@misc{cat1,\n  title = %s,\n  doi = {10.1234/cat},\n}\n" % val
    rc, out, err = _import(tmp_path, text, db)
    assert rc == 2
    assert "cat1" in err and "title" in err
    assert _counts(db) == before


def test_c7b_bare_with_hash_round_trips_through_ri(tmp_path):
    db = str(tmp_path / "i.db")
    text = '@misc{h1,\n  month = jan # "~1",\n  title = {T},\n  doi = {10.1234/h},\n}\n'
    rc, out, err = _import(tmp_path, text, db)
    assert rc == 0, err
    got = _entry(_bib_out(db))
    assert got.bare == frozenset({"month"}) and got.fields["month"] == 'jan # "~1"'


# ---- C8 ----
def test_c8_parse_bib_itself_does_not_refuse(tmp_path):
    text = ('@string{jan = "January"}\n@preamble{"x"}\n'
            '@misc{c1,\n  title = "A" # jan,\n}\n@misc{c2,\n  title = {B},\n}\n')
    assert [e.key for e in _bibtex.parse_bib(text)] == ["c1", "c2"]
    bib = tmp_path / "x.bib"
    bib.write_text(text)
    assert _bibtex.existing_keys(bib) == {"c1", "c2"}


# ---- C9: a `#` concatenation is ONE expression ----
C9A_CELLS = {
    "comma": 'jan # " 1, 2026"',
    "close_brace_in_braces": "jan # {a {b, c} d}",
    "newline_in_quotes": 'jan # "line1\n    line2"',
    "two_joins": 'jan # " a, " # feb',
    "newline_before_hash": 'jan\n    # " x, y"',
}


def _c9_text(expr, key="k1"):
    return ("@misc{%s,\n  title = {T},\n  note = %s,\n  year = {2026},\n"
            "  doi = {10.1234/c9},\n}\n" % (key, expr))


@pytest.mark.parametrize("cell", sorted(C9A_CELLS))
def test_c9a_bare_first_concatenation_round_trips_at_source_form(tmp_path, cell):
    expr = C9A_CELLS[cell]
    src = _c9_text(expr)
    s = _entry(src)
    assert s.bare == frozenset({"note"}) and s.concat == frozenset()
    assert s.fields["note"] == expr.strip()
    assert s.fields["title"] == "T" and s.fields["year"] == "2026"
    db = str(tmp_path / "i.db")
    rc, out, err = _import(tmp_path, src, db)
    assert rc == 0, err
    bib = _bib_out(db)
    assert expr.strip() in bib  # the expression is written back verbatim
    got = _entry(bib)
    assert got.fields["note"] == s.fields["note"]
    assert got.bare == s.bare
    assert got.fields["year"] == "2026" and got.fields["title"] == "T"


@pytest.mark.parametrize("val", [
    '{A} # " x, y"',
    '"A" # {x, y}',
    '{A} # jan # " x, y"',
])
def test_c9b_delimited_first_concatenation_refused_even_with_comma_tail(tmp_path, val):
    db = str(tmp_path / "i.db")
    assert _import(tmp_path, BARE, db, "seed.bib")[0] == 0
    before = _counts(db)
    text = "@misc{cat2,\n  title = %s,\n  year = {2026},\n  doi = {10.1234/cat2},\n}\n" % val
    e = _entry(text)
    assert e.concat == frozenset({"title"})
    assert set(e.fields) == {"title", "year", "doi"}  # not cut into value plus garbage
    assert e.fields["year"] == "2026"
    rc, out, err = _import(tmp_path, text, db)
    assert rc == 2
    assert "cat2" in err and "title" in err
    assert _counts(db) == before


@pytest.mark.parametrize("text,key", [
    ('@misc{u1,\n  title = {T},\n  note = jan # "abc, \n  year = {2026}\n}\n', "u1"),
    ('@misc{u2,\n  title = {T},\n  note = jan # {abc,\n  year = {2026},\n', "u2"),
    ('@misc{u3,\n  title = {A} # "x,\n  year = {2026}\n}\n', "u3"),
])
def test_c9c_unterminated_part_refused_and_parse_bib_does_not_raise(tmp_path, text, key):
    _bibtex.parse_bib(text)  # no hang, no raise: malformed input as before
    db = str(tmp_path / "i.db")
    assert _import(tmp_path, BARE, db, "seed.bib")[0] == 0
    before = _counts(db)
    rc, out, err = _import(tmp_path, BARE.replace("a1", "b1") + "\n" + text, db)
    assert rc == 2
    assert key in err
    assert _counts(db) == before


def test_c9c_parse_bib_stays_in_its_entry_and_keeps_later_entries():
    text = ('@misc{u1,\n  title = {T},\n  note = jan # "abc, \n  year = {2026}\n}\n'
            '@misc{u4,\n  title = {Four},\n}\n')
    es = {e.key: e for e in _bibtex.parse_bib(text)}
    assert "u4" in es and es["u4"].fields["title"] == "Four"
    assert "note" not in es["u1"].fields  # the unterminated field is not invented


def test_c9d_plain_values_unchanged():
    src = ('@misc{p,\n  a = {x {y, z} w},\n  b = "q, r",\n  c = 2020,\n  d = may\n,\n'
           '  e = {1} ,\n  f = ab # cd,\n}\n')
    e = _entry(src)
    assert e.fields == {"a": "x {y, z} w", "b": "q, r", "c": "2020", "d": "may",
                        "e": "1", "f": "ab # cd"}
    assert e.bare == frozenset({"c", "d", "f"}) and e.concat == frozenset()


# ---- C11: parenthesis forms are refused, never dropped ----
@pytest.mark.parametrize("head,counts", [
    ('@string(foo = "Foo")\n', ["1 @string"]),
    ('@STRING(foo = "Foo")\n@Preamble("x")\n', ["1 @string", "1 @preamble"]),
    ('@string{a = "A"}\n@string(b = "B")\n', ["2 @string"]),
    ('@preamble{"x"}\n@PREAMBLE ("y")\n', ["2 @preamble"]),
])
def test_c11a_paren_string_and_preamble_refused_like_brace_form(tmp_path, head, counts):
    db = str(tmp_path / "i.db")
    assert _import(tmp_path, BARE, db, "seed.bib")[0] == 0
    before = _counts(db)
    rc, out, err = _import(tmp_path, head + BARE.replace("a1", "b1"), db)
    assert rc == 2
    low = err.lower()
    assert "lost" in low
    for c in counts:
        assert c in low, err
    assert _counts(db) == before


@pytest.mark.parametrize("opener,typ", [
    ("@misc(k2,", "misc"),
    ("@MISC (k2,", "misc"),
    ("@article(\n  k2 ,", "article"),
])
def test_c11b_paren_entry_refused_naming_type_and_key(tmp_path, opener, typ):
    db = str(tmp_path / "i.db")
    assert _import(tmp_path, BARE, db, "seed.bib")[0] == 0
    before = _counts(db)
    text = BARE + "\n%s title = {T}, year = {2026})\n" % opener
    rc, out, err = _import(tmp_path, text, db)
    assert rc == 2
    low = err.lower()
    assert "parenthes" in low and "k2" in err and typ in low
    assert _counts(db) == before


def test_c11b_paren_entry_alone_is_refused_not_imported_as_zero(tmp_path):
    db = str(tmp_path / "i.db")
    rc, out, err = _import(tmp_path, "@misc(k2, title = {T}, year = {2026})\n", db)
    assert rc == 2 and "k2" in err
    assert _counts(db)["events"] == 0


@pytest.mark.parametrize("text", [
    "@misc{k3,\n  title = {T},\n  note = {see @misc(x)},\n  doi = {10.1234/in},\n}\n",
    '@misc{k3,\n  title = {T},\n  note = "see @string(x) and @preamble(y)",\n'
    "  doi = {10.1234/in},\n}\n",
    "@comment(anything @misc(k4, title = {T}) at all)\n"
    "@misc{k3,\n  title = {T},\n  doi = {10.1234/in},\n}\n",
    "@comment{@misc(k4, title = {T})}\n"
    "@misc{k3,\n  title = {T},\n  doi = {10.1234/in},\n}\n",
])
def test_c11_paren_text_inside_a_value_or_a_comment_is_not_refused(tmp_path, text):
    db = str(tmp_path / "i.db")
    rc, out, err = _import(tmp_path, text, db)
    assert rc == 0, err
    assert _counts(db)["works"] == 1


def test_c11_parse_bib_does_not_raise_and_keeps_returning_brace_entries():
    text = ('@string(foo = "Foo")\n@preamble("x")\n@misc(k2, title = {T}, year = {2026})\n'
            '@misc{k1,\n  title = {One},\n}\n')
    assert [e.key for e in _bibtex.parse_bib(text)] == ["k1"]


# ---- C12: a `#` with no following part ----
C12_CELLS = {
    "newline_then_comma": "@misc{d1,\n  title = {T},\n  month = jan #\n  ,\n  year = {2026},\n}\n",
    "close_brace_right_after": "@misc{d1,\n  title = {T},\n  month = jan #}\n",
    "space_then_close_brace": "@misc{d1,\n  title = {T},\n  month = jan # }\n",
    "newline_then_close_brace": "@misc{d1,\n  title = {T},\n  year = {2026},\n  month = jan #\n}\n",
    "same_line_comma": "@misc{d1,\n  title = {T},\n  month = jan # ,\n  year = {2026},\n}\n",
    "delimited_first": "@misc{d1,\n  month = {A} #\n  ,\n  title = {T},\n}\n",
}


@pytest.mark.parametrize("cell", sorted(C12_CELLS))
def test_c12_dangling_hash_marks_the_field_unterminated(cell):
    e = _entry(C12_CELLS[cell])  # parse_bib raises nothing
    field = "month"
    assert e.unterminated == frozenset({field}), (cell, e)


@pytest.mark.parametrize("cell", sorted(C12_CELLS))
def test_c12_dangling_hash_refused_store_unchanged(tmp_path, cell):
    db = str(tmp_path / "i.db")
    assert _import(tmp_path, BARE, db, "seed.bib")[0] == 0
    before = _counts(db)
    rc, out, err = _import(tmp_path, BARE.replace("a1", "b1") + "\n" + C12_CELLS[cell], db)
    assert rc == 2
    assert "d1" in err and "month" in err
    assert _counts(db) == before


def test_c12_a_complete_concatenation_is_not_marked():
    e = _entry("@misc{d1,\n  month = jan # {x},\n  note = jan #\n   feb,\n}\n")
    assert e.unterminated == frozenset()
