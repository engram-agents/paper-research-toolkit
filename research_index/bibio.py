"""BibTeX import/export and the evidence manifest, built on bibtoolkit._bibtex."""

import json
import re

from bibtoolkit import _bibtex
from bibtoolkit.add import suggest_bibkey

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


def record_from_entry(entry: _bibtex.BibEntry) -> dict:
    """Derive a work record (with aliases) from a parsed bib entry's fields.

    `title`, `authors` and `venue` are plain text: braces are stripped, then exactly
    `\\&`, `\\%`, `\\_`, `\\#` and `\\$` become the bare character. Any other backslash
    sequence (accents such as `\\"o`, commands) is left as written. `url`, `doi` and
    `eprint` are already verbatim and are not touched.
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
    authors = [a.strip() for a in _plain(f.get("author", "")).split(" and ") if a.strip()]
    rec.update(
        title=_plain(f.get("title", "")), authors=authors, year=f.get("year", ""),
        venue=_plain(f.get("journal") or f.get("booktitle") or f.get("howpublished") or ""),
        type=entry.entry_type, url=f.get("url", ""))
    return rec


def read_manifest(text: str) -> list[tuple[int, list[str]]]:
    """Return (line_number, [evidence_id, bibkey, url, title]) rows; header optional."""
    rows = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if n == 1 and line.split("\t")[:2] == ["evidence_id", "bibkey"]:
            continue
        cols = line.split("\t")
        rows.append((n, (cols + ["", "", "", ""])[:4] if len(cols) >= 2 else cols))
    return rows


def _already_linked(conn, work_id: int, link: dict) -> bool:
    """True when a `linked` event with the same project, refs, bibkey, url and title exists."""
    keys = ("project", "refs", "bibkey", "url", "title")
    for (raw,) in conn.execute("SELECT data_json FROM events WHERE work_id=? AND kind='linked'",
                               (work_id,)):
        d = json.loads(raw)
        if all(d.get(k) == link[k] for k in keys):
            return True
    return False


def import_bib(conn, bib_text: str, project: str, manifest_text: str | None,
               by: str, run: str) -> dict:
    """Import entries (and manifest links) in ONE transaction. Raises on any refusal."""
    entries = _bibtex.parse_bib(bib_text)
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
    bad = [f"line {n}: {r[1] if len(r) > 1 else '(no bibkey column)'!r}"
           for n, r in rows if len(r) < 2 or r[1] not in keys]
    if bad:
        raise ImportRefused("manifest rows whose bibkey is not in the bib (import refused, "
                            "nothing written): " + "; ".join(bad))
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
            wid = store.upsert_work(conn, rec, into=into)
            for k, w in work_of.items():
                if w == wid:
                    warnings.append(f"bibkeys {k!r} and {e.key!r} resolve to the same work {wid}")
            work_of[e.key] = wid
            before = prior.get(e.key)
            if before and before[0] != wid:
                warnings.append(f"bibkey {e.key!r} moved from work {before[0]} to work {wid}")
            if before and before[0] == wid:
                if before[1]["entry_type"] == e.entry_type and before[1]["fields"] == e.fields:
                    continue  # unchanged since the last import: write nothing
            else:
                store.add_event(conn, wid, "discovered",
                                {"source": "bib-import", "project": project}, by, run)
            store.add_event(conn, wid, "cited", {"project": project, "bibkey": e.key,
                                                 "entry_type": e.entry_type,
                                                 "fields": e.fields}, by, run)
        for _, r in rows:
            link = {"project": project, "refs": [r[0]], "bibkey": r[1], "url": r[2], "title": r[3]}
            if r[0] and not _already_linked(conn, work_of[r[1]], link):
                store.add_event(conn, work_of[r[1]], "linked", link, by, run)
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
        _bibtex.BibEntry(d["entry_type"], key, d["fields"]), escape=False) + "\n"
              for key, (_, d) in sorted(cites.items())]
    return "\n".join(chunks)


def _one_line(text: str) -> str:
    """A manifest cell is one line: a tab, CR or LF becomes a single space."""
    return re.sub(r"[\t\r\n]", " ", text or "")


def manifest_rows(conn, project: str) -> list[tuple[str, str, str, str]]:
    """(evidence_id, bibkey, url, title) rows, plain text, for the project's cited works.

    Per (evidence_id, work) the LATEST `linked` event decides. A row written by
    `import-bib` carries its own bibkey, url and title and is emitted verbatim; an event
    without row data (`ri link`, or written before rows carried data) takes the work's
    url and title from the works table, one row per citing bibkey. When one evidence id
    is linked to the work under several bibkeys, the latest event of each bibkey counts,
    so no (evidence_id, bibkey) pair is lost; an event without a bibkey ends them all.
    """
    cites = current_citations(conn, project)
    by_work: dict[int, list[str]] = {}
    for key, (wid, _) in cites.items():
        by_work.setdefault(wid, []).append(key)
    # (ref, work) -> None (latest event has no row data) | {bibkey-or-None: (url, title)}
    state: dict[tuple[str, int], dict | None] = {}
    for wid, raw in conn.execute("SELECT work_id, data_json FROM events WHERE kind='linked' "
                                 "ORDER BY event_id"):
        d = json.loads(raw)
        if wid not in by_work or d.get("project") not in (None, "", project):
            continue
        for ref in d.get("refs", []):
            if "url" not in d and "title" not in d:
                state[(ref, wid)] = None
                continue
            cur = state.get((ref, wid)) or {}
            cur[d.get("bibkey")] = (d.get("url", ""), d.get("title", ""))
            state[(ref, wid)] = cur
    rows = set()
    for (ref, wid), per_key in state.items():
        if per_key is None:
            w = conn.execute("SELECT url, title FROM works WHERE work_id=?", (wid,)).fetchone()
            for key in by_work[wid]:
                rows.add((ref, key, _one_line(w[0]), _one_line(w[1])))
            continue
        for bk, (url, title) in per_key.items():
            for key in ([bk] if bk in by_work[wid] else by_work[wid]):
                rows.add((ref, key, _one_line(url), _one_line(title)))
    return sorted(rows, key=lambda t: (t[1], t[0]))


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
    # Invariant: a `cited` event always holds BibTeX SOURCE form (as parse_bib returns it).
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
    return bibkey or d["bibkey"], {"entry_type": d["entry_type"], "fields": dict(d["fields"])}
