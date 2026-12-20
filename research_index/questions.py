"""Questions the index answers: search, backlog, surprise, and the funnel in `ri stats`."""

import random
import sqlite3

from . import store
from .errors import CliError

STAGES = ("cited", "read", "dismissed", "on-target", "off-target", "discovered")
RECENT_DRAWS = 4


def stage_of(state: dict) -> str:
    """The one stage a work shows, from `store.current_state`: the first that applies."""
    if state["cited_in"]:
        return "cited"
    if state["read"]:
        return "read"
    if state["dismissed"]:
        return "dismissed"
    if state["triage"]:
        return "on-target" if state["triage"]["on_target"] else "off-target"
    return "discovered"


# ---------------- search ----------------

def fts_query(text: str) -> str:
    """Quote every whitespace-separated term as an FTS5 string (a `"` doubled), so user text is
    only ever data to MATCH, never query syntax. Terms are ANDed."""
    terms = (text or "").replace("\x00", "").split()
    if not terms:
        raise CliError("empty search query")
    return " ".join('"' + t.replace('"', '""') + '"' for t in terms)


def search(conn, query: str, topic: str | None = None, stage: str | None = None,
           limit: int = 20) -> list[dict]:
    match = fts_query(query)
    hits: dict[int, list[str]] = {}
    try:
        for (wid,) in conn.execute("SELECT rowid FROM fts WHERE fts MATCH ?", (match,)):
            hits.setdefault(wid, []).append("title/abstract")
        for (wid,) in conn.execute(
                "SELECT DISTINCT e.work_id FROM fts_notes n JOIN events e ON e.event_id = n.rowid "
                "WHERE fts_notes MATCH ?", (match,)):
            hits.setdefault(wid, []).append("notes")
    except sqlite3.Error as e:
        raise CliError(f"search could not run that query: {e}") from e
    rows = []
    for wid, matched in hits.items():
        title, year, date, url = conn.execute(
            "SELECT title, year, date, url FROM works WHERE work_id=?", (wid,)).fetchone()
        state = store.current_state(conn, wid)
        st = stage_of(state)
        if (stage and st != stage) or (topic and topic not in state["topics"]):
            continue
        rows.append({"work_id": wid, "title": title or "", "year": year, "date": date or "",
                     "url": url or "", "stage": st, "matched": matched})
    rows.sort(key=lambda r: (r["date"], r["work_id"]), reverse=True)
    return rows[:limit]


# ---------------- backlog, surprise ----------------

def backlog(conn, topic: str | None = None) -> list[dict]:
    """On-target (latest triage), not read, not dismissed. Ranked first, rank ascending; then
    unranked, newest first."""
    states = store.all_states(conn)
    rows = []
    for wid, st in states.items():
        tr = st["triage"]
        if not tr or not tr.get("on_target") or st["read"] or st["dismissed"]:
            continue
        if topic and tr.get("topic") != topic:
            continue
        title, date, url = conn.execute("SELECT title, date, url FROM works WHERE work_id=?",
                                        (wid,)).fetchone()
        rows.append({"work_id": wid, "rank": tr.get("rank"), "topic": tr.get("topic") or "",
                     "title": title or "", "date": date or "", "url": url or ""})
    unranked = sorted((r for r in rows if r["rank"] is None),
                      key=lambda r: (r["date"], r["work_id"]), reverse=True)
    ranked = sorted((r for r in rows if r["rank"] is not None),
                    key=lambda r: (r["rank"], r["work_id"]))
    return ranked + unranked


def weights(rows: list[dict]) -> dict[int, float]:
    """Ranked: 1 / rank. Unranked: the lowest ranked weight in `rows` (1 when none is ranked)."""
    ranked = [r["rank"] for r in rows if r["rank"] is not None]
    floor = 1.0 / max(ranked) if ranked else 1.0
    return {r["work_id"]: (1.0 / r["rank"] if r["rank"] is not None else floor) for r in rows}


def _recently_shown(conn) -> set[int]:
    runs = [r[0] for r in conn.execute(
        "SELECT run FROM events WHERE kind='shown' GROUP BY run "
        "ORDER BY MAX(event_id) DESC LIMIT ?", (RECENT_DRAWS,))]
    if not runs:
        return set()
    marks = ",".join("?" * len(runs))
    return {r[0] for r in conn.execute(
        f"SELECT DISTINCT work_id FROM events WHERE kind='shown' AND run IN ({marks})", runs)}


def surprise(conn, n: int, seed: int, run: str, by: str = "") -> dict:
    """Draw up to `n` backlog papers: weighted by rank, spread over topics (a topic repeats only
    after every topic that still has candidates has been used), none shown in the last
    RECENT_DRAWS draws. Records one `shown` event per pick. Does not commit."""
    rng = random.Random(seed)
    rows = backlog(conn)
    w = weights(rows)
    recent = _recently_shown(conn)
    pool = sorted((r for r in rows if r["work_id"] not in recent), key=lambda r: r["work_id"])
    skipped = len(rows) - len(pool)
    picks, used = [], set()
    while pool and len(picks) < n:
        topics = {r["topic"] for r in pool}
        fresh = topics - used
        if not fresh:                       # every topic with candidates has had its turn
            used, fresh = set(), topics
        cand = [r for r in pool if r["topic"] in fresh]
        pick = rng.choices(cand, weights=[w[r["work_id"]] for r in cand])[0]
        picks.append(pick)
        pool.remove(pick)
        used.add(pick["topic"])
    for p in picks:
        store.add_event(conn, p["work_id"], "shown", {"seed": seed, "draw": run}, by, run)
    return {"seed": seed, "draw": run, "requested": n, "picks": picks,
            "backlog": len(rows), "skipped_recently_shown": skipped}


# ---------------- funnel ----------------

def funnel(conn) -> dict:
    """Works (not events) at each step, overall and per topic."""
    def blank():
        return {"discovered": 0, "triaged_on_target": 0, "read": 0, "cited": 0}

    def add(c, st):
        c["discovered"] += st["discovered"]
        c["triaged_on_target"] += bool(st["triage"] and st["triage"].get("on_target"))
        c["read"] += st["read"]
        c["cited"] += bool(st["cited_in"])

    overall, topics = blank(), {}
    for st in store.all_states(conn).values():
        add(overall, st)
        for t in st["topics"]:
            add(topics.setdefault(t, blank()), st)
    return {"overall": overall, "topics": dict(sorted(topics.items()))}
