"""Triage export / import. The import is all-or-nothing: every line is checked first, and a
file with any problem writes nothing."""

import json

from . import store
from .errors import CliError

KEYS = ("work_id", "on_target", "rank", "why", "topic")


def _run_topics(conn, run: str) -> dict[int, set]:
    """work_id -> topics named by the `discovered` events of one run."""
    out: dict[int, set] = {}
    for wid, raw in conn.execute("SELECT work_id, data_json FROM events WHERE kind='discovered' "
                                 "AND run=? ORDER BY event_id", (run,)):
        out.setdefault(wid, set()).update(
            t for t in json.loads(raw or "{}").get("topics") or [] if isinstance(t, str))
    return out


def export_set(conn, run: str) -> list[int]:
    """Works discovered in `run` with no `triaged` event in any run, by work_id."""
    found = _run_topics(conn, run)
    if not found:
        raise CliError(f"run {run!r} has no discovered events; nothing to export")
    done = {r[0] for r in conn.execute("SELECT DISTINCT work_id FROM events WHERE kind='triaged'")}
    return sorted(w for w in found if w not in done)


def export_rows(conn, run: str) -> list[dict]:
    topics = _run_topics(conn, run)
    rows = []
    for wid in export_set(conn, run):
        title, abstract, date, venue, url = conn.execute(
            "SELECT title, abstract, date, venue, url FROM works WHERE work_id=?", (wid,)).fetchone()
        rows.append({"work_id": wid, "title": title or "", "abstract": abstract or "",
                     "date": date or "", "venue": venue or "", "url": url or "",
                     "topics": sorted(topics[wid])})
    return rows


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def check_import(conn, text: str, run: str) -> tuple[list[tuple[int, dict]], list[str]]:
    """Validate a verdict file. Returns (accepted (line, row) pairs, every problem found).

    Decisions for this phase: rank uniqueness is checked per file only (two imports may each
    give rank 1; `backlog` then orders equal ranks by work_id). A paper that already has a
    `triaged` event in any run is not in the export set, so export and import both refuse it:
    re-triage of an already-triaged paper is not supported, and there is no path for it here.
    Lines are split on "\\n" only, one trailing "\\r" stripped, so a `why` holding U+2028 is
    one line."""
    expected = set(export_set(conn, run))
    known = {r[0] for r in conn.execute("SELECT work_id FROM works")}
    errors: list[str] = []
    rows: list[tuple[int, dict]] = []
    first_line: dict[int, int] = {}
    ranks: dict[int, list[int]] = {}
    for n, raw in enumerate(text.split("\n"), 1):
        raw = raw[:-1] if raw.endswith("\r") else raw
        if not raw.strip():
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            errors.append(f"line {n}: not valid JSON")
            continue
        if not isinstance(d, dict):
            errors.append(f"line {n}: not a JSON object")
            continue
        missing = [k for k in KEYS if k not in d]
        if missing:
            errors.append(f"line {n}: missing key(s) {', '.join(missing)}")
            continue
        bad = []
        wid = d["work_id"]
        if not _is_int(wid) or wid not in known:
            bad.append(f"unknown work_id {wid!r}")
        elif wid not in expected:
            bad.append(f"work_id {wid} is not in the export set of run {run!r}")
        elif wid in first_line:
            bad.append(f"duplicate work_id {wid} (an earlier line already gives its verdict)")
        if _is_int(wid):
            first_line.setdefault(wid, n)
        if not isinstance(d["on_target"], bool):
            bad.append("on_target must be true or false")
        if d["rank"] is not None and (not _is_int(d["rank"]) or d["rank"] < 1):
            bad.append("rank must be a positive integer or null")
        elif d["rank"] is not None and d["on_target"] is False:
            bad.append("rank is set but on_target is false")
        if not isinstance(d["why"], str) or not isinstance(d["topic"], str):
            bad.append("why and topic must be strings")
        if _is_int(d["rank"]) and d["rank"] >= 1 and d["on_target"] is True:
            ranks.setdefault(d["rank"], []).append(n)
        errors.extend(f"line {n}: {b}" for b in bad)
        if not bad:
            rows.append((n, d))
    for rank, lines in sorted(ranks.items()):
        if len(lines) > 1:
            for n in lines:
                others = ", ".join(str(x) for x in lines if x != n)
                errors.append(f"line {n}: rank {rank} is also given on line {others}")
    seen = {d["work_id"] for _, d in rows}
    errors.extend(f"work_id {w}: sent in the export of run {run!r} but no line gives its verdict"
                  for w in sorted(expected - seen - set(first_line)))
    errors.sort(key=lambda e: (0, int(e.split(":")[0].split()[1])) if e.startswith("line ")
                else (1, 0))
    return rows, errors


def import_verdicts(conn, text: str, run: str, by: str) -> int:
    """Write one `triaged` event per line, or refuse the whole file. Does not commit."""
    if not by:
        raise CliError("triage import needs --by NAME (the triage reader)")
    rows, errors = check_import(conn, text, run)
    if errors:
        raise CliError("triage import refused, nothing written:\n  " + "\n  ".join(errors))
    for _, d in rows:
        store.add_event(conn, d["work_id"], "triaged",
                        {"on_target": d["on_target"], "rank": d["rank"], "why": d["why"],
                         "topic": d["topic"]}, by, run)
    return len(rows)
