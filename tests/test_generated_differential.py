"""C20 as a two-way generated differential: for ANY text, the keys this branch's `parse_bib`
reads are exactly the keys main's `parse_bib` reads (the frozen oracle
`_main_bibtex_b2398550`), or `ri import-bib` refuses the text and leaves the store unchanged.
Neither direction may differ silently: no key main reads may be lost, and no key main hides
may be read. Seeded, stdlib `random` only."""

import random
import time

import pytest

from bibtoolkit import _bibtex
from research_index import bibio, store

from . import _main_bibtex_b2398550 as oracle

WORDS = ["misc", "article", "book", "comment", "string", "preamble", "Misc", "STRING"]
PROSE = ["see below", "note", "x y z", "TODO", "a, b", "e = mc2", "{", "}", "(", ")", '"',
         ":(", ":)", '")"', '"("', "@", "@word", "@word(", "@misc(zz, t={1})", "%", "\\",
         "title = {x}", "- ", "\n", "\n\n", "1 (2) 3"]
VALUES = ["{A title}", '"quoted, text"', "2020", "may", "{x {y} z}", 'jan # " 1"',
          '"A" # jan', "{A} # {B}", "foo", "{}", "{unclosed", '"unclosed', "jan #", ""]
FIELDS = ["title", "year", "month", "doi", "note", "author", "foo", "2nd", "title"]


class _Gen:
    def __init__(self, seed, index):
        self.r = random.Random(f"{seed}:{index}")
        self.n = 0

    def key(self):
        self.n += 1
        return f"k{self.n}"

    def inner(self, depth=0):
        r = self.r
        parts = []
        for _ in range(r.randint(0, 5)):
            c = r.random()
            if c < 0.45:
                parts.append(r.choice(PROSE))
            elif c < 0.6:
                parts.append("@%s{%s, title={x}}" % (r.choice(WORDS), self.key()))
            elif c < 0.7:
                parts.append("@%s{%s}" % (r.choice(WORDS), self.key()))
            elif c < 0.8:
                parts.append("@%s(%s, title={x})" % (r.choice(WORDS), self.key()))
            elif c < 0.85:
                parts.append('@string{x = "y"}')
            elif depth < 2:
                parts.append(self.block(depth + 1))
            else:
                parts.append(r.choice(PROSE))
        return r.choice([" ", "", "\n"]).join(parts)

    def block(self, depth=0):
        kind = self.r.choice(["comment", "comment", "string", "preamble", "Comment"])
        o, c = self.r.choice(["{}", "()"])
        if self.r.random() < 0.1:
            return f"@{kind} {o}{self.inner(depth)}"  # never closed
        return f"@{kind}{self.r.choice(['', ' '])}{o}{self.inner(depth)}{c}"

    def fields(self):
        r = self.r
        out = []
        for _ in range(r.randint(0, 4)):
            out.append("  %s = %s" % (r.choice(FIELDS), r.choice(VALUES)))
            if r.random() < 0.1:
                out.append("  " + r.choice(["junk", "oops", "2"]))
        sep = r.choice([",\n", ",\n", ", ", ",,\n"])
        return sep.join(out) + r.choice([",", "", ",\n"])

    def entry(self):
        r = self.r
        kind = r.choice(["brace"] * 6 + ["paren", "nokey", "nofields"])
        t = r.choice(["misc", "article", "book", "Misc"])
        if kind == "brace":
            return "@%s{%s,\n%s\n}" % (t, self.key(), self.fields())
        if kind == "paren":
            return "@%s(%s,\n%s\n)" % (t, self.key(), self.fields())
        if kind == "nokey":
            return "@%s{title = {X}, year = 2020}" % t
        return "@%s{%s}" % (t, self.key())

    def fragment(self):
        r = self.r
        c = r.random()
        if c < 0.35:
            return self.entry()
        if c < 0.65:
            return self.block()
        if c < 0.75:
            return r.choice(["% ", "%", "  % "]) + r.choice(
                ["@misc{%s, title={x}}" % self.key(), "@misc(zz, t={1})", "plain", "@"])
        if c < 0.9:
            return r.choice(["see @smith (2020)", "mail me @ home", "@", "text", "x @misc y",
                             "@article {" , "} stray", ") stray", "stray ("])
        return r.choice(["", "\n", " "])

    def text(self):
        r = self.r
        text = r.choice(["\n", "\n\n", " "]).join(self.fragment() for _ in range(r.randint(1, 6)))
        if r.random() < 0.15:
            text = text.replace("\n", "\r\n")
        return text


def _keys(parse, text):
    return {e.key for e in parse(text)}


def _refuses(text):
    conn = store.connect(":memory:")
    before = [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("works", "aliases", "events", "maybe_same")]
    try:
        bibio.import_bib(conn, text, "p", None, "t", "r")
    except bibio.ImportRefused:
        after = [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                 for t in ("works", "aliases", "events", "maybe_same")]
        return after == before
    return False


def check_c20(text):
    """None when C20 holds for `text`, else a description of the violation."""
    main_keys = _keys(oracle.parse_bib, text)
    branch_keys = _keys(_bibtex.parse_bib, text)
    missing = main_keys - branch_keys
    extra = branch_keys - main_keys
    if (missing or extra) and not _refuses(text):
        return (f"keys read by main but missing here: {sorted(missing)}; keys read here but "
                f"hidden by main: {sorted(extra)}; and the import is not refused")
    return None


SEEDS = [11, 23, 37, 41, 59, 61]
PER_SEED = 600  # 3600 files in all


def test_c21_the_generator_is_deterministic():
    assert _Gen(11, 5).text() == _Gen(11, 5).text()
    assert _Gen(11, 5).text() != _Gen(11, 6).text()


@pytest.mark.parametrize("seed", SEEDS)
def test_c20_branch_keys_equal_main_keys_or_the_import_is_refused(seed):
    bad = []
    for i in range(PER_SEED):
        text = _Gen(seed, i).text()
        why = check_c20(text)
        if why:
            bad.append((i, why, text))
    assert not bad, "\n".join(f"seed={seed} index={i}: {w}\n{t!r}" for i, w, t in bad[:5])


def test_c21_the_generated_files_reach_the_paths_that_matter():
    """The generator is not vacuous: over all files it produces each of the situations the
    invariant is about (counts are of the files, from this branch's own scan)."""
    seen = dict(main_keys=0, brace_in_paren_block=0, brace_in_brace_block=0, paren_entry=0,
                nokey=0, string=0, crlf=0)
    t0 = time.time()
    for seed in SEEDS:
        for i in range(PER_SEED):
            text = _Gen(seed, i).text()
            es, skipped, unclosed, paren, nokey = _bibtex.scan_bib_report(text)
            seen["main_keys"] += bool(_keys(oracle.parse_bib, text))
            seen["paren_entry"] += bool(paren)
            seen["nokey"] += bool(nokey)
            seen["string"] += bool(skipped)
            seen["crlf"] += "\r\n" in text
            if "@comment(" in text.lower() and "@misc{" in text:
                seen["brace_in_paren_block"] += 1
            if "@comment{" in text.lower() and "@misc{" in text:
                seen["brace_in_brace_block"] += 1
    assert time.time() - t0 < 10
    assert all(v >= 50 for v in seen.values()), seen


def _stored_keys(text):
    """Import `text` into an in-memory store the way `ri import-bib` does; the cited bibkeys, or
    None when the import is refused."""
    conn = store.connect(":memory:")
    try:
        bibio.import_bib(conn, text, "p", None, "t", "r")
    except bibio.ImportRefused:
        return None
    return set(bibio.current_citations(conn, "p"))


C22_CELLS = [
    "@comment{note, @misc{dead, title={x}}}\n@misc{k, title={y}}\n",
    "@comment{@misc{dead, title={x}}}\n@misc{k, title={y}}\n",
]


@pytest.mark.parametrize("text", C22_CELLS)
def test_c22_a_closed_key_shaped_brace_block_hides_its_inner_entry(text):
    """Exactly as main does: the inner `dead` is inside a closed block, so it is not an entry."""
    assert sorted(_keys(oracle.parse_bib, text)) == ["k"]
    assert sorted(_keys(_bibtex.parse_bib, text)) == ["k"]
    stored = _stored_keys(text)
    assert stored is not None, "the import was refused"
    assert "k" in stored and "dead" not in stored, stored


def test_c23_an_unclosed_comment_block_reads_the_entry_after_it_as_main_does():
    text = "@comment{@misc{k17, title={x}}\n@misc{k2, title={y}}\n"
    assert sorted(_keys(oracle.parse_bib, text)) == ["k2"]
    assert sorted(_keys(_bibtex.parse_bib, text)) == ["k2"]


def test_c22_a_string_block_hides_its_inner_entry_and_the_file_is_refused():
    """Same hiding as the @comment cells; but this PR refuses every file holding an @string
    (ri does not model them), so the import is refused with the store unchanged."""
    text = "@string{s, @misc{dead, title={x}}}\n@misc{k, title={y}}\n"
    assert sorted(_keys(oracle.parse_bib, text)) == ["k"]
    assert sorted(_keys(_bibtex.parse_bib, text)) == ["k"]
    assert _refuses(text)
