"""BibTeX import/export and the evidence manifest, built on bibtoolkit._bibtex."""

import json
import re

from bibtoolkit import _bibtex
from bibtoolkit.add import suggest_bibkey
from bibtoolkit.aliases import arxiv_link_id

from . import identity, store

MANIFEST_HEADER = "evidence_id\tbibkey\turl\ttitle"


class ImportRefused(Exception):
    """The whole import was refused; nothing was written."""


def _strip_braces(text: str) -> str:
    return " ".join((text or "").replace("{", "").replace("}", "").split())


_UNESCAPE = re.compile(r"\\([&%_#$])")


def _plain(text: str) -> str:
    """BibTeX source form to display text: strip braces, then unescape \\& \\% \\_ \\# \\$."""
    return _UNESCAPE.sub(r"\1", _strip_braces(text))


# BibTeX's `\url{X}` as the whole of a url value. X holds no brace.
_URL_COMMAND = re.compile(r"\\url\{([^{}]*)\}")


def record_from_entry(entry: _bibtex.BibEntry) -> dict:
    """Derive a work record (with aliases) from a parsed bib entry's fields.

    `title`, `authors` and `venue` are plain text: braces are stripped, then exactly
    `\\&`, `\\%`, `\\_`, `\\#` and `\\$` become the bare character. Any other backslash
    sequence (accents such as `\\"o`, commands) is left as written. `url`, `doi` and
    `eprint` are already verbatim and are not touched. A url that is wholly `\\url{X}`, X an
    arXiv link, also gives that arXiv id; nothing else inside the command is read. The stored
    url stays as written.
    """
    f = entry.fields
    rec: dict = {}
    if f.get("doi"):
        rec["doi"] = f["doi"]
    if f.get("eprint") and (f.get("archiveprefix") or "").strip().lower() == "arxiv":
        rec["arxiv"] = f["eprint"]
    if f.get("url"):
        for scheme, value in identity.classify(f["url"]):
            rec.setdefault(scheme, value)
        command = _URL_COMMAND.fullmatch(f["url"].strip())
        aid = arxiv_link_id(command.group(1).strip()) if command else ""
        if aid:
            rec.setdefault("arxiv", aid)
    authors = [a.strip() for a in _plain(f.get("author", "")).split(" and ") if a.strip()]
    rec.update(
        title=_plain(f.get("title", "")), authors=authors, year=f.get("year", ""),
        venue=_plain(f.get("journal") or f.get("booktitle") or f.get("howpublished") or ""),
        type=entry.entry_type, url=f.get("url", ""))
    return rec


def read_manifest(text: str) -> list[tuple[int, list[str]]]:
    """Return (line_number, [evidence_id, bibkey, url, title]) rows; header optional.

    A row with only the first two columns is padded with an empty url and title. A row with
    more than four columns is returned whole, never cut; `import_bib` refuses it.
    """
    rows = []
    # one line is one `\n`-terminated line (not str.splitlines(), which also splits on
    # U+2028, U+2029, U+0085, form feed and others); one trailing `\r` is stripped.
    for n, line in enumerate(text.split("\n"), 1):
        line = line[:-1] if line.endswith("\r") else line
        if not line.strip():
            continue
        if n == 1 and line.split("\t")[:2] == ["evidence_id", "bibkey"]:
            continue
        cols = line.split("\t")
        rows.append((n, (cols + ["", "", "", ""])[:max(4, len(cols))] if len(cols) >= 2 else cols))
    return rows


def import_bib(conn, bib_text: str, project: str, manifest_text: str | None,
               by: str, run: str) -> dict:
    """Import entries (and manifest links) in ONE transaction. Raises on any refusal."""
    entries, skipped, unclosed, paren, nokey = _bibtex.scan_bib_report(bib_text)
    if skipped:
        found = " and ".join(f"{n} @{k}" for k, n in sorted(skipped.items()))
        raise ImportRefused(f"the file holds {found} entries, which `ri` does not model: their "
                            "definitions would be lost from the exported bib (import refused, "
                            "nothing written)")
    if paren:
        raise ImportRefused("an entry delimited by parentheses is not read, so it would be "
                            "lost from the exported bib (import refused, nothing written; "
                            "write it with braces): " + "; ".join(paren))
    bad = [f"{e.key!r} field {f!r}" for e in entries for f in sorted(e.unterminated)]
    bad += [f"{k!r} (the entry is never closed)" for k in unclosed]
    if bad:
        raise ImportRefused("a value holds a { or \" that is never closed, or a # with nothing "
                            "after it, so the entry cannot be read (import refused, "
                            "nothing written): "
                            + "; ".join(bad))
    cat = [f"{e.key!r} field {f!r}" for e in entries for f in sorted(e.concat)]
    if cat:
        raise ImportRefused("a field value is a # concatenation that starts with a braced or "
                            "quoted part, which cannot be kept (import refused, nothing "
                            "written): " + "; ".join(cat))
    if nokey:
        raise ImportRefused("an entry has no key or no fields, so it cannot be read (import "
                            "refused, nothing written): " + "; ".join(nokey))
    lost = [f"{e.key!r}: {t!r}" for e in entries for t in e.unread]
    if lost:
        raise ImportRefused("an entry holds text that is not part of a field (a name with no "
                            "`=`, text after a value), which would be lost from the exported bib "
                            "(import refused, nothing written): " + "; ".join(lost))
    repeats = [f"{e.key!r} field {f!r}" for e in entries for f in sorted(e.repeated)]
    if repeats:
        raise ImportRefused("a field is written more than once in an entry, and only the last "
                            "one is kept (import refused, nothing written): " + "; ".join(repeats))
    rows = read_manifest(manifest_text) if manifest_text is not None else []
    seen_keys, dup_keys = set(), []
    for e in entries:
        if e.key in seen_keys and e.key not in dup_keys:
            dup_keys.append(e.key)
        seen_keys.add(e.key)
    if dup_keys:
        raise ImportRefused("bibkey appears more than once in the file (import refused, "
                            "nothing written): " + ", ".join(repr(k) for k in dup_keys))
    keys = seen_keys
    wide = [f"line {n}: {len(r)} columns" for n, r in rows if len(r) > 4]
    if wide:
        raise ImportRefused("manifest rows with more than 4 tab-separated columns, a stray "
                            "tab in a title? (import refused, nothing written): "
                            + "; ".join(wide))
    bad = [f"line {n}: {r[1] if len(r) > 1 else '(no bibkey column)'!r}"
           for n, r in rows if len(r) < 2 or r[1] not in keys]
    if bad:
        raise ImportRefused("manifest rows whose bibkey is not in the bib (import refused, "
                            "nothing written): " + "; ".join(bad))
    seen_rows, conflicts = {}, []
    for _, r in rows:
        if not r[0]:
            continue
        if seen_rows.setdefault((r[0], r[1]), (r[2], r[3])) != (r[2], r[3]):
            pair = (r[0], r[1])
            if pair not in conflicts:
                conflicts.append(pair)
    if conflicts:
        raise ImportRefused("manifest rows repeat an (evidence_id, bibkey) pair with a "
                            "different url or title (import refused, nothing written): "
                            + ", ".join(f"({e!r}, {b!r})" for e, b in conflicts))
    first_of = {}  # identical duplicate rows count once
    rows = [(n, r) for n, r in rows if not r[0] or first_of.setdefault((r[0], r[1]), n) == n]
    warnings, work_of = [], {}
    prior = current_citations(conn, project)
    try:
        for e in entries:
            rec = record_from_entry(e)
            if rec.get("doi") and not identity.normalize("doi", rec["doi"]):
                warnings.append(f"bibkey {e.key!r}: doi {rec['doi']!r} is not a DOI; ignored")
            into = None
            if not identity.aliases_of_record(rec):
                # a record with NO alias at all: a re-import finds its work through the
                # earlier citation. A record with any alias goes through the identity rule.
                into = prior[e.key][0] if e.key in prior else None
            pairs: list[tuple[int, int]] = []
            wid = store.upsert_work(conn, rec, into=into, notes=pairs)
            for other, mine in pairs:
                names = [k for k, w in work_of.items() if w == other]
                left = " and ".join(repr(k) for k in names) if names else f"work {other}"
                warnings.append(
                    f"bibkey {e.key!r} (work {mine}) and {left} (work {other}) share a url "
                    f"but have different ids: kept as two papers; ri show {mine} lists the pair")
            for k, w in work_of.items():
                if w == wid:
                    warnings.append(f"bibkeys {k!r} and {e.key!r} resolve to the same work {wid}")
            work_of[e.key] = wid
            before = prior.get(e.key)
            if before and before[0] != wid:
                warnings.append(
                    f"bibkey {e.key!r} moved from work {before[0]} to work {wid}; its "
                    f"evidence rows are left out of `ri manifest` until the manifest is "
                    f"re-imported, which relinks them to work {wid}")
            if before and before[0] == wid:
                if (before[1]["entry_type"] == e.entry_type and before[1]["fields"] == e.fields
                        and sorted(before[1].get("bare_fields", [])) == sorted(e.bare)):
                    continue  # unchanged since the last import: write nothing
            else:
                store.add_event(conn, wid, "discovered",
                                {"source": "bib-import", "project": project}, by, run)
            cited = {"project": project, "bibkey": e.key, "entry_type": e.entry_type,
                     "fields": e.fields}
            if e.bare:  # absent means none: an event written before this key renders braced
                cited["bare_fields"] = sorted(e.bare)
            store.add_event(conn, wid, "cited", cited, by, run)
        state = linked_state(conn, project)
        cited_by_work = _keys_by_work(current_citations(conn, project))
        for _, r in rows:
            if not r[0]:
                continue
            link = {"project": project, "refs": [r[0]], "bibkey": r[1], "url": r[2], "title": r[3]}
            wid = work_of[r[1]]
            want = (r[0], r[1], _one_line(r[2]), _one_line(r[3]))
            if want in _rows_for(conn, wid, r[0], state, cited_by_work):
                continue  # the effective state already equals the row: write nothing
            store.add_event(conn, wid, "linked", link, by, run)
            _fold_linked(state, wid, link, project)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"entries": len(entries), "links": sum(1 for _, r in rows if r[0]),
            "warnings": warnings}


def current_citations(conn, project: str) -> dict[str, tuple[int, dict]]:
    """bibkey -> (work_id, cited data) for a project; the latest cited event wins."""
    out: dict[str, tuple[int, dict]] = {}
    for r in conn.execute("SELECT work_id, kind, data_json FROM events WHERE kind='cited' "
                          "ORDER BY event_id"):
        d = json.loads(r[2])
        if d.get("project") == project:
            out[d["bibkey"]] = (r[0], d)
    return out


def render_bib(conn, project: str) -> str:
    cites = current_citations(conn, project)
    chunks = [_bibtex.render_entry(
        _bibtex.BibEntry(d["entry_type"], key, d["fields"],
                         bare=frozenset(d.get("bare_fields", ()))), escape=False) + "\n"
              for key, (_, d) in sorted(cites.items())]
    return "\n".join(chunks)


def _one_line(text: str) -> str:
    """A manifest cell is one line: a tab, CR or LF becomes a single space."""
    return re.sub(r"[\t\r\n]", " ", text or "")


def _keys_by_work(cites: dict[str, tuple[int, dict]]) -> dict[int, list[str]]:
    by_work: dict[int, list[str]] = {}
    for key, (wid, _) in cites.items():
        by_work.setdefault(wid, []).append(key)
    return by_work


def _fold_linked(state: dict, wid: int, d: dict, project: str) -> None:
    """Apply one `linked` event to `state`. THE rule for what the latest event means.

    state maps (evidence_id, work) to None (the latest event has no row data) or to
    {bibkey-or-None: (url, title)}, the latest event of each bibkey. An event without row
    data supersedes every bibkey of that (evidence_id, work).
    """
    if d.get("project") not in (None, "", project):
        return
    for ref in d.get("refs", []):
        if "url" not in d and "title" not in d:
            state[(ref, wid)] = None
            continue
        cur = state.get((ref, wid)) or {}
        cur[d.get("bibkey")] = (d.get("url", ""), d.get("title", ""))
        state[(ref, wid)] = cur


def linked_state(conn, project: str) -> dict:
    """The effective `linked` state of a project, folded from the events in order."""
    state: dict = {}
    for wid, raw in conn.execute("SELECT work_id, data_json FROM events WHERE kind='linked' "
                                 "ORDER BY event_id"):
        _fold_linked(state, wid, json.loads(raw), project)
    return state


def _rows_for(conn, wid: int, ref: str, state: dict,
              by_work: dict[int, list[str]]) -> set[tuple[str, str, str, str]]:
    """The manifest rows (evidence_id, bibkey, url, title) one (evidence_id, work) renders as."""
    if wid not in by_work or (ref, wid) not in state:
        return set()
    per_key = state[(ref, wid)]
    if per_key is None:
        w = conn.execute("SELECT url, title FROM works WHERE work_id=?", (wid,)).fetchone()
        return {(ref, key, _one_line(w[0]), _one_line(w[1])) for key in by_work[wid]}
    # a row is a statement about ONE (evidence_id, bibkey) pair: a row whose bibkey no longer
    # cites this work renders nothing (re-importing the manifest relinks it to the new work)
    return {(ref, bk, _one_line(url), _one_line(title))
            for bk, (url, title) in per_key.items() if bk in by_work[wid]}


def manifest_rows(conn, project: str) -> list[tuple[str, str, str, str]]:
    """(evidence_id, bibkey, url, title) rows, plain text, for the project's cited works.

    Per (evidence_id, work) the LATEST `linked` event decides (`_fold_linked`, the same
    state `import_bib` compares a row against). A row written by `import-bib` carries its
    own bibkey, url and title and is emitted verbatim; an event without row data
    (`ri link`, or written before rows carried data) takes the work's url and title from
    the works table, one row per citing bibkey. When one evidence id is linked to the work
    under several bibkeys, the latest event of each bibkey counts, so no (evidence_id,
    bibkey) pair is lost; an event without row data ends them all. A row-data event whose
    bibkey no longer cites the work renders nothing, so no (evidence_id, bibkey) pair is
    ever emitted twice. Sorted on the whole row, so the output is byte-deterministic.
    """
    by_work = _keys_by_work(current_citations(conn, project))
    state = linked_state(conn, project)
    rows = set()
    for ref, wid in state:
        rows |= _rows_for(conn, wid, ref, state, by_work)
    return sorted(rows, key=lambda t: (t[1], t[0], t[2], t[3]))


def manifest_left_out(conn, project: str) -> int:
    """How many (evidence_id, bibkey) rows `manifest_rows` leaves out because that bibkey no
    longer cites the work the row was linked under (re-importing the manifest relinks them).
    A sibling of `manifest_rows`, which keeps its return type."""
    by_work = _keys_by_work(current_citations(conn, project))
    return sum(1 for (_, wid), per_key in linked_state(conn, project).items()
               if per_key is not None
               for bk in per_key if bk not in by_work.get(wid, ()))


def render_manifest(conn, project: str) -> str:
    lines = [MANIFEST_HEADER] + ["\t".join(r) for r in manifest_rows(conn, project)]
    return "\n".join(lines) + "\n"


def entry_from_work(conn, work_id: int, bibkey: str = "") -> tuple[str, dict]:
    """Build (bibkey, BibEntry-ish dict) from the work's stored PLAIN-TEXT metadata."""
    w = conn.execute("SELECT title, authors_json, year, url FROM works WHERE work_id=?",
                     (work_id,)).fetchone()
    al = {}
    for s, v in conn.execute("SELECT scheme, value FROM aliases WHERE work_id=?", (work_id,)):
        al.setdefault(s, v)
    key = bibkey or suggest_bibkey(arxiv_id=al.get("arxiv", ""), doi=al.get("doi", ""),
                                   openalex_id=al.get("openalex", ""))
    fields = {"title": w[0] or "", "author": " and ".join(json.loads(w[1] or "[]")),
              "year": str(w[2] or ""), "url": w[3] or ""}
    if al.get("arxiv"):
        fields.update(eprint=al["arxiv"], archiveprefix="arXiv")
    if al.get("doi"):
        fields["doi"] = al["doi"]
    # Invariant: a `cited` event always holds BibTeX SOURCE form (as parse_bib returns it):
    # `fields` holds the values, and `bare_fields` (absent = none) names the ones that are
    # undelimited in the source, which `ri bib` writes without braces.
    # Stored metadata is plain text, so escape it here, once, at store time; `ri bib`
    # then renders the stored fields verbatim. This is used only for a work with NO `cited`
    # event at all; a work that was ever cited reuses that event's source form
    # (`entry_for_cite`), because escaping a second time would corrupt it.
    return key, {"entry_type": "misc",
                 "fields": {k: _bibtex.escape_field(k, v) for k, v in fields.items() if v}}


def entry_for_cite(conn, work_id: int, bibkey: str = "") -> tuple[str, dict]:
    """(bibkey, entry) for `ri cite`: the LATEST `cited` event's source form if the work has
    one (any project), else the escaped plain metadata from `entry_from_work`."""
    row = conn.execute("SELECT data_json FROM events WHERE work_id=? AND kind='cited' "
                       "ORDER BY event_id DESC LIMIT 1", (work_id,)).fetchone()
    if row is None:
        return entry_from_work(conn, work_id, bibkey)
    d = json.loads(row[0])
    entry = {"entry_type": d["entry_type"], "fields": dict(d["fields"])}
    if d.get("bare_fields"):
        entry["bare_fields"] = list(d["bare_fields"])
    return bibkey or d["bibkey"], entry
