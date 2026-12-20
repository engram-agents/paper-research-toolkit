# FROZEN ORACLE: main b2398550 `bibtoolkit/_bibtex.py`, copied verbatim below this header from
# `git show b2398550:bibtoolkit/_bibtex.py`. It is the reference parser for the generated
# differential in test_generated_differential.py. Do not edit it.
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


def _parse_fields(body: str) -> dict[str, str]:
    """Parse the fields section of a BibTeX entry body (between key, and })."""
    fields_out: dict[str, str] = {}
    i = 0
    while i < len(body):
        m = _FIELD_RE.search(body, i)
        if not m:
            break
        name = m.group("name").lower()
        value_start = m.end()
        # Skip whitespace
        while value_start < len(body) and body[value_start] in " \t\n\r":
            value_start += 1
        if value_start >= len(body):
            break
        delim = body[value_start]
        if delim == "{":
            close = _find_matching_brace(body, value_start)
            if close == -1:
                break
            value = body[value_start + 1:close]
            i = close + 1
        elif delim == '"':
            close = body.find('"', value_start + 1)
            if close == -1:
                break
            value = body[value_start + 1:close]
            i = close + 1
        else:
            # Unquoted (could be a number or string-name reference)
            j = value_start
            while j < len(body) and body[j] not in ",\n":
                j += 1
            value = body[value_start:j].strip()
            i = j
        # Skip trailing comma
        while i < len(body) and body[i] in ", \t\n\r":
            i += 1
        fields_out[name] = value.strip()
    return fields_out


def parse_bib(text: str) -> list[BibEntry]:
    """Parse a BibTeX text into a list of BibEntry."""
    entries: list[BibEntry] = []
    pos = 0
    while pos < len(text):
        m = _ENTRY_OPEN_RE.search(text, pos)
        if not m:
            break
        entry_type = m.group("type").lower()
        # Skip @comment / @string / @preamble — we don't model these.
        if entry_type in ("comment", "string", "preamble"):
            # Find the matching close brace and continue.
            open_brace = text.find("{", m.start())
            close = _find_matching_brace(text, open_brace) if open_brace != -1 else -1
            pos = (close + 1) if close != -1 else m.end()
            continue
        key = m.group("key")
        # Find the entry's outer { ... } range
        outer_open = text.find("{", m.start())
        outer_close = _find_matching_brace(text, outer_open)
        if outer_close == -1:
            break
        # Body is everything after `key,` up to (but not including) outer_close
        body = text[m.end():outer_close]
        fields_dict = _parse_fields(body)
        raw = text[m.start():outer_close + 1]
        entries.append(BibEntry(
            entry_type=entry_type,
            key=key,
            fields=fields_dict,
            raw=raw,
        ))
        pos = outer_close + 1
    return entries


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
            value = esc(fname, entry.fields[fname])
            padded = fname.ljust(field_width)
            lines.append(f"{indent}{padded} = {{{value}}},")
    # Emit any extra fields not in the canonical order, in insertion order.
    for fname, fvalue in entry.fields.items():
        if fname in seen or (not fvalue and escape):
            continue
        value = esc(fname, fvalue)
        padded = fname.ljust(field_width)
        lines.append(f"{indent}{padded} = {{{value}}},")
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
