"""BibTeX import/export and the evidence manifest, built on bibtoolkit._bibtex."""

from bibtoolkit import _bibtex
from bibtoolkit.add import suggest_bibkey

from . import identity, store

MANIFEST_HEADER = "evidence_id\tbibkey\turl\ttitle"


class ImportRefused(Exception):
    """The whole import was refused; nothing was written."""


def _strip_braces(text: str) -> str:
    return " ".join((text or "").replace("{", "").replace("}", "").split())


def record_from_entry(entry: _bibtex.BibEntry) -> dict:
    """Derive a work record (with aliases) from a parsed bib entry's fields."""
    f = entry.fields
    rec: dict = {}
    if f.get("doi"):
        rec["doi"] = f["doi"]
    if f.get("eprint") and (f.get("archiveprefix") or "").strip().lower() == "arxiv":
        rec["arxiv"] = f["eprint"]
    if f.get("url"):
        for scheme, value in identity.classify(f["url"]):
            rec.setdefault(scheme, value)
    authors = [a.strip() for a in _strip_braces(f.get("author", "")).split(" and ") if a.strip()]
    rec.update(
        title=_strip_braces(f.get("title", "")), authors=authors, year=f.get("year", ""),
        venue=_strip_braces(f.get("journal") or f.get("booktitle") or f.get("howpublished") or ""),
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


def _already_linked(conn, work_id: int, project: str, refs: list[str]) -> bool:
    import json
    for (raw,) in conn.execute("SELECT data_json FROM events WHERE work_id=? AND kind='linked'",
                               (work_id,)):
        d = json.loads(raw)
        if d.get("project") == project and d.get("refs") == refs:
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
            if r[0] and not _already_linked(conn, work_of[r[1]], project, [r[0]]):
                store.add_event(conn, work_of[r[1]], "linked",
                                {"project": project, "refs": [r[0]]}, by, run)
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
        import json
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


def manifest_rows(conn, project: str) -> list[tuple[str, str, str, str]]:
    import json
    cites = current_citations(conn, project)
    by_work: dict[int, list[str]] = {}
    for key, (wid, _) in cites.items():
        by_work.setdefault(wid, []).append(key)
    rows = set()
    for r in conn.execute("SELECT work_id, data_json FROM events WHERE kind='linked' "
                          "ORDER BY event_id"):
        d = json.loads(r[1])
        if r[0] not in by_work or d.get("project") not in (None, "", project):
            continue
        for key in by_work[r[0]]:
            f = cites[key][1]["fields"]
            for ref in d.get("refs", []):
                rows.add((ref, key, f.get("url", ""), f.get("title", "").replace("\t", " ")))
    return sorted(rows, key=lambda t: (t[1], t[0]))


def render_manifest(conn, project: str) -> str:
    lines = [MANIFEST_HEADER] + ["\t".join(r) for r in manifest_rows(conn, project)]
    return "\n".join(lines) + "\n"


def entry_from_work(conn, work_id: int, bibkey: str = "") -> tuple[str, dict]:
    """Build (bibkey, BibEntry-ish dict) for `ri cite` from the work's stored metadata."""
    import json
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
    # then renders the stored fields verbatim.
    return key, {"entry_type": "misc",
                 "fields": {k: _bibtex.escape_field(k, v) for k, v in fields.items() if v}}
