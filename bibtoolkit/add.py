"""bib-add — fetch paper metadata and append to a BibTeX file.

Usage:
    bib-add <id-or-url> [--bib path/to/citations.bib]
                        [--bibkey explicit-key]
                        [--manifest path/to/citations.manifest]
                        [--evidence-id ev_NNNN]
                        [--source-tag tag]
                        [--quiet]

Where <id-or-url> is one of:
  - arxiv ID (e.g. 2501.13956)
  - arxiv URL (abs/html/pdf)
  - DOI (e.g. 10.1234/xyz)
  - DOI URL
  - OpenAlex Work ID (e.g. W12345)

Behaviour:
  1. Resolve via arxiv API (fastest for arxiv IDs) or OpenAlex.
  2. Build a BibEntry with normalized bibkey (auto: arxiv-X / doi-slug / oa-W…
     unless --bibkey overrides).
  3. Append to --bib if the bibkey is not already present (idempotent).
  4. If --manifest is set, append a TSV row.

Out of scope: pulling PDFs (separate concern; defer to a download tool).
"""

import argparse
import re
import sys
from pathlib import Path
from typing import Optional

from . import _arxiv, _bibtex, _openalex, aliases


_NONALNUM = re.compile(r"[^a-zA-Z0-9_-]")


def suggest_bibkey(arxiv_id: str = "", doi: str = "", openalex_id: str = "",
                   evidence_id: str = "") -> str:
    if arxiv_id:
        return f"arxiv-{arxiv_id}"
    if doi:
        slug = _NONALNUM.sub("-", doi.lower()).strip("-")[:40]
        return f"doi-{slug}"
    if openalex_id:
        return f"oa-{openalex_id}"
    if evidence_id:
        return evidence_id
    return ""


def build_entry_from_arxiv(meta: dict, bibkey: str, evidence_id: str) -> _bibtex.BibEntry:
    fields = {
        "title": meta.get("title", ""),
        "author": " and ".join(meta.get("authors", [])) or "",
        "year": (meta.get("published") or "")[:4],
        "month": _month_from_date(meta.get("published") or ""),
        "eprint": meta.get("arxiv_id", ""),
        "archivePrefix": "arXiv",
        "primaryClass": meta.get("primary_category", ""),
        "url": f"https://arxiv.org/abs/{meta.get('arxiv_id', '')}",
        "note": _note(evidence_id, meta.get("comment", "")),
    }
    # month is a macro name (jan..dec): written bare so a BibTeX style expands it
    bare = frozenset({"month"}) if fields["month"] else frozenset()
    return _bibtex.BibEntry(entry_type="misc", key=bibkey, fields=fields, bare=bare)


def build_entry_from_openalex(summary: dict, bibkey: str, evidence_id: str) -> _bibtex.BibEntry:
    """Build BibEntry from an OpenAlex work_summary dict."""
    year = summary.get("year")
    fields = {
        "title": summary.get("title", ""),
        "author": " and ".join(summary.get("authors", [])) or "",
        "year": str(year) if year else "",
        "doi": summary.get("doi", ""),
        "howpublished": summary.get("venue", ""),
        "url": summary.get("landing_page") or summary.get("openalex_url", ""),
        "note": _note(evidence_id, ""),
    }
    if summary.get("arxiv_id"):
        fields["eprint"] = summary["arxiv_id"]
        fields["archivePrefix"] = "arXiv"
    return _bibtex.BibEntry(entry_type="misc", key=bibkey, fields=fields)


def _month_from_date(date_str: str) -> str:
    if len(date_str) < 7:
        return ""
    try:
        m = int(date_str[5:7])
    except ValueError:
        return ""
    months = ["jan", "feb", "mar", "apr", "may", "jun",
              "jul", "aug", "sep", "oct", "nov", "dec"]
    return months[m - 1] if 1 <= m <= 12 else ""


def _note(evidence_id: str, extra: str) -> str:
    parts = []
    if evidence_id:
        parts.append(f"ENGRAM evidence {evidence_id}")
    if extra:
        parts.append(extra)
    return "; ".join(parts)


def add_paper(seed: str,
              bib_path: Path,
              bibkey_override: Optional[str] = None,
              manifest_path: Optional[Path] = None,
              evidence_id: str = "",
              quiet: bool = False) -> dict:
    """Fetch + append. Returns a dict with status and details.

    status values:
        'added'      — new entry written to bib_path
        'duplicate'  — bibkey already present; nothing written
        'error'      — nothing written; the fetch failed, the source returned
                       no usable work (no arXiv entry, or an OpenAlex work
                       without an OpenAlex work id), or no bibkey could be derived;
                       details in 'error' field
    """
    # the grammar `ri` and the traversal use: arXiv is asked only when the seed names an arXiv id
    arxiv_id = dict(aliases.classify(seed)).get("arxiv")

    if arxiv_id:
        try:
            meta = _arxiv.fetch_metadata(arxiv_id)
        except RuntimeError as e:
            return {"status": "error", "error": f"arxiv fetch failed: {e}"}
        if not meta:
            return {"status": "error", "error": f"arxiv API returned no entry for {arxiv_id}"}
        bibkey = bibkey_override or suggest_bibkey(arxiv_id=arxiv_id, evidence_id=evidence_id)
        entry = build_entry_from_arxiv(meta, bibkey, evidence_id)
        url = entry.fields.get("url", "")
    else:
        # everything else: OpenAlex, which refuses a seed that names nothing
        try:
            work = _openalex.fetch_work(seed)
        except _openalex.OpenAlexError as e:
            return {"status": "error", "error": str(e)}
        if not _openalex.has_work_id(work):
            return {"status": "error",
                    "error": f"OpenAlex returned a work without an OpenAlex work id for {seed!r}"}
        summary = _openalex.work_summary(work)
        bibkey = bibkey_override or suggest_bibkey(
            arxiv_id=summary.get("arxiv_id", ""),
            doi=summary.get("doi", ""),
            openalex_id=summary.get("openalex_id", ""),
            evidence_id=evidence_id,
        )
        entry = build_entry_from_openalex(summary, bibkey, evidence_id)
        url = entry.fields.get("url", "")

    if not bibkey:
        return {"status": "error", "error": "could not derive a bibkey"}

    written = _bibtex.append_entries(bib_path, [entry])
    if written == 0:
        if not quiet:
            print(f"[bib-add] '{bibkey}' already in {bib_path} — no change.", file=sys.stderr)
        return {"status": "duplicate", "bibkey": bibkey, "url": url}

    if manifest_path:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        # Append a TSV row matching kg/paper_research/citations.manifest format:
        # evidence_id\tbibkey\turl\ttitle
        title = entry.fields.get("title", "").replace("\t", " ")
        ev = evidence_id or ""
        with manifest_path.open("a", encoding="utf-8") as f:
            f.write(f"{ev}\t{bibkey}\t{url}\t{title}\n")

    if not quiet:
        print(f"[bib-add] added '{bibkey}' → {bib_path}", file=sys.stderr)
    return {"status": "added", "bibkey": bibkey, "url": url, "title": entry.fields.get("title", "")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bib-add",
        description="Fetch paper metadata and append to a BibTeX file.",
    )
    parser.add_argument("seed", help=f"The paper to add. {aliases.ACCEPTED_FORMS}")
    parser.add_argument("--bib", type=Path, default=Path("citations.bib"),
                        help="BibTeX file to append to (default: ./citations.bib)")
    parser.add_argument("--bibkey", default=None,
                        help="Explicit bibkey to use (overrides auto-derivation)")
    parser.add_argument("--manifest", type=Path, default=None,
                        help="Append TSV row to this manifest (evidence_id\\tbibkey\\turl\\ttitle)")
    parser.add_argument("--evidence-id", default="", dest="evidence_id",
                        help="ENGRAM evidence ID to record in the entry's note + manifest")
    parser.add_argument("--quiet", action="store_true",
                        help="Suppress informational stderr output")
    args = parser.parse_args(argv)

    result = add_paper(
        seed=args.seed,
        bib_path=args.bib,
        bibkey_override=args.bibkey,
        manifest_path=args.manifest,
        evidence_id=args.evidence_id,
        quiet=args.quiet,
    )
    if result["status"] == "error":
        print(f"ERROR: {result['error']}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
