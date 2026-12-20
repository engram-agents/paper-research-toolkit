"""BibTeX read/write/append — minimal pure-Python, no external bibtex dep.

Scope:
- Parse a `.bib` file into entries (a list of dicts with type, key, fields).
- Identify which bibkeys already exist (for snowball dedup + bib-add idempotency).
- Render an entry back to the canonical multi-line `@type{key, ...}` form.
- Append entries to a file without rewriting unrelated entries.

Non-goals:
- Full BibTeX grammar (including @string, @comment, cross-refs, etc.). Real
  bibtex parsers exist (bibtexparser, biblib, pybtex); we deliberately stay
  minimal so the toolkit has zero non-stdlib dependencies for parsing.
- Round-trip preservation of comments / whitespace inside entries.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

# Match an opening @type{key, sequence; capture type + key.
# Multiline DOTALL because field values can span lines.
_ENTRY_OPEN_RE = re.compile(
    r"@(?P<type>[a-zA-Z]+)\s*\{\s*(?P<key>[^,\s]+)\s*,",
    re.MULTILINE,
)


@dataclass
class BibEntry:
    """A parsed BibTeX entry."""

    entry_type: str  # 'misc', 'article', etc. (without the @)
    key: str
    fields: dict[str, str] = field(default_factory=dict)
    raw: str = ""  # original source text, for round-tripping
    # Lower-case names of the fields written undelimited in the source (`year = 2020`,
    # `month = may`). A bare value is a number or a macro name a BibTeX style expands, so it
    # must be written back bare: `{may}` is the literal string, not the macro.
    bare: frozenset[str] = frozenset()
    # Fields whose source value is a `#` concatenation that STARTS with a braced or quoted
    # part. The parser keeps only that first part, so these cannot round-trip; `parse_bib`
    # records them and leaves the refusal to the caller.
    concat: frozenset[str] = frozenset()
    # Fields whose value holds a part (`{...}` or `"..."`) that is never closed. `parse_bib`
    # stops reading the entry's fields there, as it always did for malformed input; the
    # caller that must not lose data (`ri import-bib`) refuses.
    unterminated: frozenset[str] = frozenset()
    # Text in the entry body that no field consumed (a name with no `=`, junk after a closed
    # value, the `2` of `2nd = x`): snippets of at most 30 characters. `parse_bib` still returns
    # exactly what it always read; the caller that must not lose data refuses.
    unread: tuple[str, ...] = ()
    # Lower-case names of fields that occur more than once in the entry (the last one wins).
    repeated: frozenset[str] = frozenset()


def _find_matching_brace(text: str, open_pos: int) -> int:
    """Return index of the closing brace matching the open brace at open_pos.

    Tracks nested braces. Returns -1 if no match (malformed entry).
    """
    depth = 0
    i = open_pos
    while i < len(text):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


_FIELD_RE = re.compile(
    r"(?P<name>[a-zA-Z_][a-zA-Z0-9_-]*)\s*=\s*",
    re.MULTILINE,
)


def _scan_part(body: str, i: int) -> int:
    """End index (exclusive) of the value part starting at `i`, or -1 if it never closes.

    A part is a balanced `{...}`, a `"..."` string (braces inside it balanced, the closing
    quote only at brace depth 0), or an undelimited token, which runs to a `,`, a newline
    or a `#` (or the end of the body).
    """
    ch = body[i]
    if ch == "{":
        close = _find_matching_brace(body, i)
        return -1 if close == -1 else close + 1
    if ch == '"':
        depth = 0
        j = i + 1
        while j < len(body):
            c = body[j]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            elif c == '"' and depth <= 0:
                return j + 1
            j += 1
        return -1
    j = i
    while j < len(body) and body[j] not in ",\n#":
        j += 1
    return j


def _scan_value(body: str, start: int) -> tuple[int, int, int, bool]:
    """Read one field value, a `#` concatenation of parts, starting at `start`.

    Returns (end, parts, first_end, dangling): `end` is where the expression stops (a `,`
    or the end of the body lies outside every part there), `parts` the number of parts,
    and `first_end` where the first part stops. `parts == -1` means a part never closes.
    `dangling` is True when a `#` has no part after it (only whitespace, then a `,`, a `}`
    or the end of the body): the expression is cut short there and `end` is before the `#`.
    """
    i = start
    first_end = -1
    parts = 0
    while True:
        e = _scan_part(body, i)
        if e == -1:
            return len(body), -1, first_end, False
        parts += 1
        if first_end == -1:
            first_end = e
        k = e
        while k < len(body) and body[k] in " \t\n\r":
            k += 1
        if k < len(body) and body[k] == "#":
            i = k + 1
            while i < len(body) and body[i] in " \t\n\r":
                i += 1
            if i >= len(body) or body[i] in ",}":
                return e, parts, first_end, True
            continue
        return e, parts, first_end, False


_UNREAD_SNIPPET = 30


def _parse_fields(
    body: str,
) -> tuple[dict[str, str], set[str], set[str], set[str], list[str], set[str]]:
    """Parse the fields section of a BibTeX entry body (between key, and }).

    Returns (fields, bare, concat, unterminated, unread, repeated): `bare` names the fields whose value
    starts undelimited (a number, a macro name, or such a name `#`-joined to more parts,
    stored as the whole expression text), `concat` the fields whose value is a `#`
    concatenation starting with a braced or quoted part (only that first part is kept),
    `unterminated` a field with a part that never closes (reading the entry stops there) or
    a `#` with no part after it (reading goes on), `unread` snippets of text between fields
    (or after the last) that is not whitespace or a comma, and `repeated` the names that
    occur more than once. Neither of the last two changes what is read.
    """
    fields_out: dict[str, str] = {}
    bare: set[str] = set()
    concat: set[str] = set()
    unterminated: set[str] = set()
    unread: list[str] = []
    repeated: set[str] = set()
    i = 0
    while i < len(body):
        m = _FIELD_RE.search(body, i)
        gap = body[i:m.start() if m else len(body)].strip(" \t\n\r,")
        if gap:
            unread.append(gap[:_UNREAD_SNIPPET])
        if not m:
            break
        name = m.group("name").lower()
        value_start = m.end()
        # Skip whitespace
        while value_start < len(body) and body[value_start] in " \t\n\r":
            value_start += 1
        if value_start >= len(body):
            break
        end, parts, first_end, dangling = _scan_value(body, value_start)
        if dangling:
            # `jan #` with nothing after the `#`: not a value BibTeX can read, and not one
            # `ri bib` could write back. Keep what precedes the `#` and let the caller refuse.
            unterminated.add(name)
        if parts == -1:
            unterminated.add(name)
            break
        is_bare = body[value_start] not in '{"'
        if is_bare:
            value = body[value_start:end].strip()
        else:
            value = body[value_start + 1:first_end - 1]
            if parts > 1:
                concat.add(name)
        i = end
        # Skip trailing comma
        while i < len(body) and body[i] in ", \t\n\r":
            i += 1
        if name in fields_out:
            repeated.add(name)
        fields_out[name] = value.strip()
        if is_bare and value.strip():
            bare.add(name)
        else:
            bare.discard(name)
    return fields_out, bare, concat, unterminated, unread, repeated


_AT_RE = re.compile(r"@(?P<type>[a-zA-Z]+)\s*(?P<open>[{(])")
_PAREN_KEY_RE = re.compile(r"\(\s*(?P<key>[^,\s]+)\s*,")
_KEY_ONLY_RE = re.compile(r"@[a-zA-Z]+\s*\{\s*(?P<key>[^,\s}]+)\s*\}")

# Entry kinds with no fields of their own. `@comment` carries no meaning and is dropped
# silently; `@string` and `@preamble` DO carry meaning the parser does not model (macro
# definitions, TeX), so `scan_bib` counts them for a caller that must not lose them.
_SKIPPED_TYPES = ("comment", "string", "preamble")


def _find_matching_paren(text: str, open_pos: int) -> int:
    """Index of the `)` closing the `(` at `open_pos`; parentheses inside braces do not
    count. -1 if there is none."""
    depth = braces = 0
    for i in range(open_pos, len(text)):
        ch = text[i]
        if ch == "{":
            braces += 1
        elif ch == "}":
            braces = max(0, braces - 1)
        elif braces == 0:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return i
    return -1


def _holds_brace_opener(text: str, open_pos: int, close: int) -> bool:
    """True when the span from `open_pos` to `close` holds a brace-form opener `@word{`."""
    return any(a.group("open") == "{" for a in _AT_RE.finditer(text, open_pos, close))


def scan_bib(text: str) -> tuple[list[BibEntry], dict[str, int]]:
    """Parse `text`; return (entries, skipped) where `skipped` counts the top-level
    `@string` / `@preamble` entries the parser does not model (type name lower-cased,
    only kinds that occur). `@comment` is not counted: it has no semantic content."""
    entries, skipped = scan_bib_report(text)[:2]
    return entries, skipped


def scan_bib_report(
    text: str,
) -> tuple[list[BibEntry], dict[str, int], list[str], list[str], list[str]]:
    """`scan_bib` plus `unclosed`, `paren` and `nokey`.

    `unclosed` holds the keys of entries whose closing brace is never found.
    `paren` describes each top-level entry written with parentheses (`@misc(k, ...)`),
    which the parser does not read; the `@string(` and `@preamble(` forms are counted in
    `skipped` like the brace forms. An `@word(` inside an entry's value is not at top
    level and is never looked at. A skipped `@comment(` / `@string(` / `@preamble(` block is
    skipped to its matching `)` only when no brace-form `@word{` opener lies inside it and a
    matching `)` exists; otherwise the scan resumes right after the opener, so every brace
    opener the pre-paren parser visited is still visited.
    `nokey` describes each top-level `@type{` entry (not comment/string/preamble) that has no
    key or no fields: the key when there is one, else the type and its first 30 characters.

    Such an entry (and everything after it) is dropped, as `parse_bib` always did for
    malformed input; a caller that must not lose data reads `unclosed` and refuses.
    A field with a part that never closes is on the entry's `unterminated` set instead.
    """
    entries: list[BibEntry] = []
    skipped: dict[str, int] = {}
    unclosed: list[str] = []
    paren: list[str] = []
    nokey: list[str] = []
    pos = 0
    while pos < len(text):
        at = _AT_RE.search(text, pos)
        if not at:
            break
        entry_type = at.group("type").lower()
        is_paren = at.group("open") == "("
        if entry_type in _SKIPPED_TYPES:
            if entry_type != "comment":
                skipped[entry_type] = skipped.get(entry_type, 0) + 1
            open_pos = at.end() - 1
            if is_paren:
                close = _find_matching_paren(text, open_pos)
                if close != -1 and _holds_brace_opener(text, open_pos, close):
                    close = -1  # the quote-blind paren count may have run past real entries
                pos = (close + 1) if close != -1 else at.end()
                continue
            # Brace form: this mirrors main's resume rule exactly. A block with the
            # `@type{key,` shape is jumped over whole (resume at close + 1); if its `}` is
            # missing the scan resumes at the end of that match; a block without the shape
            # is not jumped at all, so an entry opener inside it is still visited.
            mm = _ENTRY_OPEN_RE.match(text, at.start())
            if not mm:
                pos = at.end()
            else:
                close = _find_matching_brace(text, open_pos)
                pos = (close + 1) if close != -1 else mm.end()
            continue
        if is_paren:
            km = _PAREN_KEY_RE.match(text, at.end() - 1)
            paren.append(f"@{entry_type} {km.group('key')!r}" if km else f"@{entry_type}")
            close = _find_matching_paren(text, at.end() - 1)
            pos = (close + 1) if close != -1 else at.end()
            continue
        m = _ENTRY_OPEN_RE.match(text, at.start())
        if not m:
            km = _KEY_ONLY_RE.match(text, at.start())
            nokey.append(f"@{entry_type} {km.group('key')!r}" if km
                         else f"@{entry_type} {text[at.start():at.start() + _UNREAD_SNIPPET]!r}")
            pos = at.end()
            continue
        key = m.group("key")
        # Find the entry's outer { ... } range
        outer_open = text.find("{", m.start())
        outer_close = _find_matching_brace(text, outer_open)
        if outer_close == -1:
            unclosed.append(key)
            break
        # Body is everything after `key,` up to (but not including) outer_close
        body = text[m.end():outer_close]
        fields_dict, bare, concat, unterminated, unread, repeated = _parse_fields(body)
        raw = text[m.start():outer_close + 1]
        entries.append(BibEntry(
            entry_type=entry_type,
            key=key,
            fields=fields_dict,
            raw=raw,
            bare=frozenset(bare),
            concat=frozenset(concat),
            unterminated=frozenset(unterminated),
            unread=tuple(unread),
            repeated=frozenset(repeated),
        ))
        pos = outer_close + 1
    return entries, skipped, unclosed, paren, nokey


def parse_bib(text: str) -> list[BibEntry]:
    """Parse a BibTeX text into a list of BibEntry."""
    return scan_bib(text)[0]


def parse_bib_file(path: Path) -> list[BibEntry]:
    """Parse a `.bib` file into a list of entries. Empty file → empty list."""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    return parse_bib(text)


def existing_keys(path: Path) -> set[str]:
    """Return the set of bibkeys already present in `path`. Empty if file absent."""
    return {e.key for e in parse_bib_file(path)}


# ── Render ────────────────────────────────────────────────────────────────


def _escape(value: str) -> str:
    """Minimal BibTeX escaping for content placed inside { ... } braces.

    Escapes: backslash, & % $ # _, and bare braces.
    """
    if value is None:
        return ""
    text = value.replace("\\", r"\textbackslash ")
    for ch in ("&", "%", "$", "#", "_"):
        text = text.replace(ch, f"\\{ch}")
    text = text.replace("{", r"\{").replace("}", r"\}")
    text = text.replace("\n", " ").replace("\r", " ")
    return text.strip()


# Fields BibTeX styles typeset verbatim (a backslash would be printed and break the
# link). Never escaped. Single source of truth: `escape_field` below.
VERBATIM_FIELDS = frozenset({"url", "doi", "eprint"})


def escape_field(name: str, value: str) -> str:
    """Escape `value` for field `name`; url/doi/eprint (case-insensitive) pass through."""
    if name.lower() in VERBATIM_FIELDS:
        if value is None:
            return ""
        return value.replace("\n", " ").replace("\r", " ").strip()
    return _escape(value)


# Field render order — only fields in this list are emitted, in this order.
_FIELD_ORDER = [
    "author", "title", "year", "month",
    "journal", "booktitle", "publisher",
    "volume", "number", "pages",
    "eprint", "archivePrefix", "primaryClass",
    "doi", "isbn",
    "howpublished", "url", "note",
]


def render_entry(entry: BibEntry, indent: str = "  ", *, escape: bool = True) -> str:
    """Render a BibEntry to canonical multi-line form.

    With `escape=False` the field values are written exactly as stored (they are
    already in BibTeX source form, e.g. as `parse_bib` returns them).
    """
    def esc(name: str, v: str) -> str:
        return escape_field(name, v) if escape else v

    def render_value(name: str, v: str) -> str:
        # a bare field (a number or a macro name) is written without delimiters, as parsed
        if name.lower() in entry.bare and v and v.strip():
            return v.strip()
        return "{" + esc(name, v) + "}"

    lines = [f"@{entry.entry_type}{{{entry.key},"]
    # Width-padded field names for visual alignment.
    field_width = max(
        (len(f) for f in entry.fields.keys()),
        default=0,
    )
    field_width = max(field_width, 12)  # minimum column width
    seen = set()
    for fname in _FIELD_ORDER:
        if fname in entry.fields and (entry.fields[fname] or not escape):
            seen.add(fname)
            value = render_value(fname, entry.fields[fname])
            padded = fname.ljust(field_width)
            lines.append(f"{indent}{padded} = {value},")
    # Emit any extra fields not in the canonical order, in insertion order.
    for fname, fvalue in entry.fields.items():
        if fname in seen or (not fvalue and escape):
            continue
        value = render_value(fname, fvalue)
        padded = fname.ljust(field_width)
        lines.append(f"{indent}{padded} = {value},")
    lines.append("}")
    return "\n".join(lines)


def append_entries(path: Path, entries: list[BibEntry], header: str = "") -> int:
    """Append entries to `path`, skipping any whose key already exists.

    Returns the number of entries actually written. If `path` doesn't exist,
    creates it (with `header` as a top-of-file comment if provided).
    """
    existing = existing_keys(path)
    new_entries = [e for e in entries if e.key not in existing]
    if not new_entries:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    chunks = []
    if not path.exists() and header:
        chunks.append(header.rstrip() + "\n\n")
    for e in new_entries:
        chunks.append(render_entry(e) + "\n\n")
    with path.open("a", encoding="utf-8") as f:
        f.write("".join(chunks))
    return len(new_entries)
