"""Intake: `ri fetch` (topic queries over OpenAlex and arXiv) and `ri snowball`."""

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from bibtoolkit import _arxiv, _openalex
from bibtoolkit import snowball as _snowball

from . import resolve, store
from .errors import CliError


def default_since() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=7)).date().isoformat()


def load_topics(path) -> list[dict]:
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
        if "," in (t.get("openalex") or ""):
            raise CliError(f"topic {t['name']!r}: the openalex query must not contain a comma "
                           "(a comma ends the OpenAlex filter value)")
    return topics


def _count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM works").fetchone()[0]


def fetch(conn, topics: list[dict], since: str, run: str, by: str = "", dry: bool = False) -> dict:
    """Query every topic; add what comes back; one `discovered` event per work. With `dry` the
    same work happens inside the transaction, and is rolled back at the end."""
    try:
        date.fromisoformat(since)
    except ValueError:
        raise CliError(f"--since must be YYYY-MM-DD, got {since!r}") from None
    found: dict[int, dict] = {}      # work_id -> {"topics": [...], "query": first query}
    new: set[int] = set()
    report, shortfalls, failures = [], [], []

    def ingest(rec, source, name, query):
        before = _count(conn)
        try:
            wid = store.upsert_work(conn, rec)
        except store.IdentityConflict as e:
            print(f"SKIPPED {source} [{name}]: {e}", file=sys.stderr)
            failures.append({"source": source, "topic": name, "error": str(e)})
            return
        if _count(conn) > before:
            new.add(wid)
        slot = found.setdefault(wid, {"topics": [], "query": query})
        if name not in slot["topics"]:
            slot["topics"].append(name)

    for t in topics:
        name = t["name"]
        entry = {"name": name, "openalex": None, "arxiv": None}
        report.append(entry)
        q = t.get("openalex") or ""
        if q:
            try:
                works, count = _openalex.search_works(
                    f"title_and_abstract.search:{q},from_publication_date:{since}")
            except _openalex.OpenAlexError as e:
                print(f"SOURCE FAILED openalex [{name}]: {e}", file=sys.stderr)
                failures.append({"source": "openalex", "topic": name, "error": str(e)})
                entry["openalex"] = {"failed": True}
            else:
                skipped = 0
                for w in works:
                    if not _openalex.has_work_id(w):
                        skipped += 1
                        continue
                    ingest(resolve.record_from_openalex(w), "openalex", name, q)
                entry["openalex"] = {"got": len(works), "count": count, "skipped": skipped}
                if count > len(works):
                    print(f"TRUNCATED openalex [{name}]: {len(works)} of {count}", file=sys.stderr)
                    shortfalls.append({"topic": name, "source": "openalex",
                                       "got": len(works), "count": count})
        q = t.get("arxiv") or ""
        if q:
            try:
                metas = _arxiv.search(q)
            except Exception as e:                 # any source failure is listed, never swallowed
                print(f"SOURCE FAILED arxiv [{name}]: {e}", file=sys.stderr)
                failures.append({"source": "arxiv", "topic": name, "error": str(e)})
                entry["arxiv"] = {"failed": True}
            else:
                kept = [m for m in metas if (m.get("published") or "") >= since]
                for m in kept:
                    ingest(resolve.record_from_arxiv(m), "arxiv", name, q)
                entry["arxiv"] = {"got": len(metas), "kept": len(kept)}
    for wid, slot in found.items():
        store.add_event(conn, wid, "discovered",
                        {"source": "fetch", "topics": slot["topics"], "query": slot["query"]},
                        by, run)
    result = {"run": run, "since": since, "dry": dry, "topics": report,
              "new": len(new), "refound": len(found) - len(new),
              "shortfalls": shortfalls, "failures": failures}
    if dry:
        conn.rollback()
    else:
        conn.commit()
    return result


def fetch_text(res: dict) -> str:
    lines = [f"run {res['run']} (since {res['since']}{', dry run: nothing written' if res['dry'] else ''})"]
    for t in res["topics"]:
        parts = []
        for src in ("openalex", "arxiv"):
            r = t[src]
            if r is None:
                continue
            parts.append(f"{src} FAILED" if r.get("failed") else
                         f"{src} {r['got']}" + (f" of {r['count']}" if "count" in r else ""))
        lines.append(f"  {t['name']}: " + (", ".join(parts) or "no query"))
    lines.append(f"new works {res['new']}, re-found {res['refound']}")
    lines += [f"TRUNCATED {s['source']} [{s['topic']}]: {s['got']} of {s['count']}"
              for s in res["shortfalls"]]
    lines += [f"SOURCE FAILED {f['source']} [{f['topic']}]: {f['error']}" for f in res["failures"]]
    return "\n".join(lines)


def snowball(conn, seeds: list[str], depth: int, direction: str, limit_per_hop: int, top: int,
             run: str, by: str = "") -> dict:
    """Seeds not in the index are added first; the traversal and its score are
    `bibtoolkit.snowball.snowball`; the top candidates are added as `discovered` / snowball."""
    seeds_added = []
    for s in seeds:
        if store.find_work(conn, s) is None:
            rec = resolve.resolve(s)
            wid = store.upsert_work(conn, rec)
            store.add_event(conn, wid, "discovered",
                            {"source": "manual", "note": "snowball seed"}, by, run)
            seeds_added.append({"work_id": wid, "title": rec.get("title", "")})
    try:
        results = _snowball.snowball(seeds, depth=depth, direction=direction,
                                     limit_per_hop=limit_per_hop)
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
            "added": added, "known": known}
