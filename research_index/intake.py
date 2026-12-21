"""Intake: `ri fetch` (topic queries over OpenAlex and arXiv) and `ri snowball`.

Exit status of `ri fetch`: 0 when clean; 3 when the run had any source failure or shortfall
(everything fetched is still written, unless --dry); 2 for a usage error. Rows skipped or
dropped for having no usable id or date are reported but do not change the exit status."""

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bibtoolkit import _arxiv, _openalex
from bibtoolkit import snowball as _snowball

from . import resolve, store
from .errors import CliError

EXIT_PARTIAL = 3


def default_since() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()


ARXIV_GRAMMAR = ("arxiv: phrases joined by ' AND '; each phrase is searched in all fields as an "
                 "exact phrase")


def arxiv_search_query(text: str) -> str:
    """The arXiv `search_query` for a topic's `arxiv` string (the research watch's translation):
    split on the literal ' AND ', strip each part; a part with a space becomes `all:"<part>"`,
    any other part `all:<part>`; the parts are joined by ' AND '."""
    parts = [p.strip() for p in text.split(" AND ")]
    return " AND ".join(f'all:"{p}"' if " " in p else f"all:{p}" for p in parts)


def load_topics(path) -> list[dict]:
    """Read the topics file: a JSON list of {name, why, openalex, arxiv}.
    Grammar: arxiv: phrases joined by ' AND '; each phrase is searched in all fields as an exact phrase.
    Refused: an openalex value that is blank (only spaces); an arxiv value that is blank, has an
    empty phrase, holds a double quote, or holds whitespace or a control character other than
    the plain space. "" and null (or a missing key) mean "no query for that source"."""
    try:
        topics = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CliError(f"cannot read topics file {str(path)!r}: {e}") from e
    if not isinstance(topics, list):
        raise CliError("topics file must be a JSON list of {name, why, openalex, arxiv}")
    for i, t in enumerate(topics, 1):
        if not isinstance(t, dict) or not isinstance(t.get("name"), str) or not t["name"].strip():
            raise CliError(f"topic {i}: needs a non-empty 'name'")
        for key in ("openalex", "arxiv"):
            if t.get(key) is not None and not isinstance(t[key], str):
                raise CliError(f"topic {t['name']!r}: {key!r} must be a string")
        if t.get("openalex") and not t["openalex"].strip():    # "" and null: no OpenAlex query
            raise CliError(f"topic {t['name']!r}: the openalex query is empty")
        if t.get("arxiv"):                  # "" and null mean "no arxiv query": fetch skips them
            ax = t["arxiv"].strip()
            if not ax or any(not p.strip() for p in f" {ax} ".split(" AND ")):
                raise CliError(f"topic {t['name']!r}: the arxiv query is empty or has an empty "
                               "phrase around AND")
            if any(c != " " and (c.isspace() or not c.isprintable()) for c in t["arxiv"]):
                raise CliError(f"topic {t['name']!r}: the arxiv query may hold plain spaces only "
                               "(no tab, newline or other control character)")
            if '"' in ax:
                raise CliError(f"topic {t['name']!r}: the arxiv query must not contain a double "
                               "quote (phrases are quoted for you)")
        if "," in (t.get("openalex") or ""):
            raise CliError(f"topic {t['name']!r}: the openalex query must not contain a comma "
                           "(a comma ends the OpenAlex filter value)")
    return topics


def _count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM works").fetchone()[0]


class _Found:
    """The works one run has seen, and which of them were new to the index."""

    def __init__(self, conn):
        self.conn = conn
        self.found: dict[int, dict] = {}      # work_id -> {"topics": [...], "query": first query}
        self.new: set[int] = set()

    def ingest(self, rec, source, name, query):
        """Add one record. Returns a failure entry (identity conflict), or None."""
        before = _count(self.conn)
        try:
            wid = store.upsert_work(self.conn, rec)
        except store.IdentityConflict as e:
            print(f"SKIPPED {source} [{name}]: {e}", file=sys.stderr)
            return {"source": source, "topic": name, "error": str(e)}
        if _count(self.conn) > before:
            self.new.add(wid)
        slot = self.found.setdefault(wid, {"topics": [], "query": query})
        if name not in slot["topics"]:
            slot["topics"].append(name)
        return None


def _fetch_openalex(seen: _Found, name: str, q: str, since: str):
    """One topic on OpenAlex. Returns (report entry, shortfalls, failures). Reporting rules for
    this source: a failed call is a failure; rows without a work id are skipped and counted; a
    page shorter than the total OpenAlex holds is a shortfall."""
    try:
        works, count = _openalex.search_works(
            f"title_and_abstract.search:{q},from_publication_date:{since}")
    except _openalex.OpenAlexError as e:
        print(f"SOURCE FAILED openalex [{name}]: {e}", file=sys.stderr)
        return ({"failed": True}, [],
                [{"source": "openalex", "topic": name, "error": str(e)}])
    skipped, failures = 0, []
    for w in works:
        if not _openalex.has_work_id(w):
            skipped += 1
            continue
        failure = seen.ingest(resolve.record_from_openalex(w), "openalex", name, q)
        if failure:
            failures.append(failure)
    entry = {"got": len(works), "kept": len(works) - skipped, "count": count, "skipped": skipped}
    if skipped:
        print(f"SKIPPED openalex [{name}]: {skipped} {'row' if skipped == 1 else 'rows'} "
              "without a work id", file=sys.stderr)
    shortfalls = []
    if count > len(works):
        print(f"TRUNCATED openalex [{name}]: {len(works)} of {count}", file=sys.stderr)
        shortfalls.append({"topic": name, "source": "openalex", "got": len(works), "count": count})
    return entry, shortfalls, failures


def _fetch_arxiv(seen: _Found, name: str, q: str, since: str):
    """One topic on arXiv. Returns (report entry, shortfalls, failures). Reporting rules for this
    source: a failed call is a failure; entries without a usable id or date are dropped and
    counted by reason (an entry dated before `since` is the stop rule, not a drop); a walk ended
    by the page cap with nothing older than `since` seen is a shortfall."""
    sent = arxiv_search_query(q)
    try:
        res = _arxiv.search(sent, since)
    except Exception as e:                     # any source failure is listed, never swallowed
        print(f"SOURCE FAILED arxiv [{name}]: {e}", file=sys.stderr)
        return ({"failed": True}, [], [{"source": "arxiv", "topic": name, "error": str(e)}])
    kept = [m for m in res.entries if m["published"] >= since]
    failures = []
    for m in kept:
        failure = seen.ingest(resolve.record_from_arxiv(m), "arxiv", name, sent)
        if failure:
            failures.append(failure)
    entry = {"got": len(res.entries), "kept": len(kept), "pages": res.pages,
             "dropped": dict(res.dropped)}
    for reason, k in res.dropped.items():
        print(f"SKIPPED arxiv [{name}]: {k} {'entry' if k == 1 else 'entries'} "
              f"{_ARXIV_DROP_PHRASE.get(reason, reason)}", file=sys.stderr)
    shortfalls = []
    if res.truncated:
        s = {"topic": name, "source": "arxiv", "kind": "truncated", "got": res.read,
             "at_least": _arxiv.ARXIV_MAX_PAGES * _arxiv.ARXIV_PAGE_SIZE}
        print(shortfall_line(s), file=sys.stderr)
        shortfalls.append(s)
    if res.short:
        s = {"topic": name, "source": "arxiv", "kind": "short page", **res.short}
        print(shortfall_line(s), file=sys.stderr)
        shortfalls.append(s)
    return entry, shortfalls, failures


_ARXIV_DROP_PHRASE = {_arxiv.DROP_OLD_STYLE_ID: "with an old-style id",
                      _arxiv.DROP_NO_DATE: "without a published date"}


def shortfall_line(s: dict) -> str:
    if s.get("kind") == "short page":
        total = "no total" if s["total"] is None else s["total"]
        return (f"SHORT arxiv [{s['topic']}]: page at {s['start']} returned {s['got']} of "
                f"{_arxiv.ARXIV_PAGE_SIZE}; the feed reports {total}")
    if s["source"] == "arxiv":
        return f"TRUNCATED arxiv [{s['topic']}]: {s['at_least']}+ in window, read {s['got']}"
    return f"TRUNCATED {s['source']} [{s['topic']}]: {s['got']} of {s['count']}"


def fetch(conn, topics: list[dict], since: str, run: str, by: str = "", dry: bool = False) -> dict:
    """Query every topic; add what comes back; one `discovered` event per work. With `dry` the
    same work happens inside the transaction, and is rolled back at the end. Each source's
    reporting rules live in its own function (`_fetch_openalex`, `_fetch_arxiv`)."""
    try:
        date.fromisoformat(since)
    except ValueError:
        raise CliError(f"--since must be YYYY-MM-DD, got {since!r}") from None
    seen = _Found(conn)
    report, shortfalls, failures = [], [], []
    for t in topics:
        name = t["name"]
        entry = {"name": name, "openalex": None, "arxiv": None}
        report.append(entry)
        for source, fn in (("openalex", _fetch_openalex), ("arxiv", _fetch_arxiv)):
            q = t.get(source) or ""
            if q:
                entry[source], short, fail = fn(seen, name, q, since)
                shortfalls += short
                failures += fail
    for wid, slot in seen.found.items():
        store.add_event(conn, wid, "discovered",
                        {"source": "fetch", "topics": slot["topics"], "query": slot["query"]},
                        by, run)
    result = {"run": run, "since": since, "dry": dry, "topics": report,
              "new": len(seen.new), "refound": len(seen.found) - len(seen.new),
              "shortfalls": shortfalls, "failures": failures}
    if dry:
        conn.rollback()
    else:
        conn.commit()
    return result


def exit_code(res: dict) -> int:
    """3 when the run had any failure or shortfall; 0 otherwise. Skipped or dropped rows are
    reported but are not failures."""
    return EXIT_PARTIAL if res["failures"] or res["shortfalls"] else 0


def _source_text(src: str, r: dict) -> str:
    if r.get("failed"):
        return f"{src} FAILED"
    if src == "openalex":
        text = f"openalex {r['kept']} of {r['count']}"
        return text + (f" ({r['skipped']} skipped: no work id)" if r["skipped"] else "")
    text = f"arxiv {r['kept']}"
    k = sum(r["dropped"].values())
    if k:
        text += f" ({k} dropped: " + ", ".join(f"{n} {why}" for why, n in r["dropped"].items()) + ")"
    return text


def fetch_text(res: dict) -> str:
    lines = [f"run {res['run']} (since {res['since']}{', dry run: nothing written' if res['dry'] else ''})"]
    for t in res["topics"]:
        parts = [_source_text(src, t[src]) for src in ("openalex", "arxiv") if t[src] is not None]
        lines.append(f"  {t['name']}: " + (", ".join(parts) or "no query"))
    lines.append(f"new works {res['new']}, re-found {res['refound']}")
    lines += [shortfall_line(s) for s in res["shortfalls"]]
    lines += [f"SOURCE FAILED {f['source']} [{f['topic']}]: {f['error']}" for f in res["failures"]]
    return "\n".join(lines)


def snowball(conn, seeds: list[str], depth: int, direction: str, limit_per_hop: int, top: int,
             run: str, by: str = "") -> dict:
    """Seeds not in the index are added first; the traversal and its score are
    `bibtoolkit.snowball.snowball`; the top candidates are added as `discovered` / snowball.
    A seed the traversal cannot follow is listed in `seeds_skipped` (a seed this call added to
    the index stays there). If no seed can be followed the traversal raises and this raises
    `CliError`; the caller's `main` rolls the connection back, so nothing is written."""
    seeds_added = []
    for s in seeds:
        if store.find_work(conn, s) is None:
            rec = resolve.resolve(s)
            wid = store.upsert_work(conn, rec)
            store.add_event(conn, wid, "discovered",
                            {"source": "manual", "via": "snowball seed"}, by, run)
            seeds_added.append({"work_id": wid, "title": rec.get("title", "")})
    seeds_skipped: list[dict] = []
    try:
        results = _snowball.snowball(seeds, depth=depth, direction=direction,
                                     limit_per_hop=limit_per_hop, skipped=seeds_skipped)
    except (_openalex.OpenAlexError, ValueError) as e:
        raise CliError(f"snowball failed: {e}") from e
    added, known = [], []
    for c in results[:top]:
        before = _count(conn)
        wid = store.upsert_work(conn, resolve.record_from_summary(c))
        store.add_event(conn, wid, "discovered",
                        {"source": "snowball", "seeds": list(seeds), "hop": c.get("hop_distance"),
                         "conn": c.get("connection_count"), "score": c.get("score")}, by, run)
        (added if _count(conn) > before else known).append(
            {"work_id": wid, "title": c.get("title", ""), "score": c.get("score")})
    return {"run": run, "seeds_added": seeds_added, "candidates": len(results),
            "added": added, "known": known, "seeds_skipped": seeds_skipped}
