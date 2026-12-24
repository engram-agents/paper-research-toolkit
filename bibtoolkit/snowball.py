"""bib-snowball — citation-graph snowball search from seed papers.

Given one or more seed papers, fetches the citation graph (references +
papers-that-cite-them) and returns ranked candidates.

Usage:
    bib-snowball [seeds...] [--depth N] [--direction D] [--limit K]
                 [--top N] [--exclude EXISTING.bib] [--json | --markdown]

Where each seed is an arxiv ID, DOI, or OpenAlex Work ID.
"""

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

from . import _bibtex, _openalex

# Added to the citation count before the log, so a paper with 0 citations still
# scores above 0 and ranks by hop and connection count.
CITE_SMOOTHING = 5


def popularity_score(cites: int, conn: int, hop: int) -> float:
    """Rank score: log(cites + CITE_SMOOTHING) * conn**1.5 / max(hop, 1)."""
    return math.log(cites + CITE_SMOOTHING) * (conn ** 1.5) / max(hop, 1)


def snowball(seeds: list[str],
             depth: int = 1,
             direction: str = "both",
             limit_per_hop: int = 50,
             skipped: list | None = None) -> list[dict]:
    """Run a snowball traversal from one or more seeds.

    Returns: list of candidate dicts. Each candidate carries:
        openalex_id, title, year, authors, cited_by_count, doi, arxiv_id,
        hop_distance, connection_count (how many seeds reach it),
        score (combined relevance metric).

    Algorithm:
        1. Resolve each seed to an OpenAlex Work; store seeds in a set.
        2. BFS up to `depth` hops, tracking per-paper hop_distance (min)
           and connection_count (how many distinct seeds reached it).
        3. Drop candidates that are themselves seeds.
        4. Score = popularity_score(): log(cited_by_count + CITE_SMOOTHING)
           * connection_count^1.5 / hop_distance.
        5. Return all candidates (caller can take top N).

    A seed that cannot be followed (OpenAlex refuses it, or the work comes back without an
    OpenAlex work id) is skipped with a WARN line on stderr. If `skipped` is a list, each
    skipped seed is appended to it as {"seed": <as given>, "reason": <one line>}, in seed
    order. If NO seed can be followed, this raises `_openalex.OpenAlexError` naming every
    seed and its reason (it never returns an empty list for that). No seeds at all is a
    ValueError.

    direction:
        'backward' — only traverse references (papers the seed cites)
        'forward'  — only traverse citations (papers that cite the seed)
        'both'     — union (default)
    """
    if depth < 1:
        raise ValueError("depth must be >= 1")
    if direction not in ("forward", "backward", "both"):
        raise ValueError("direction must be 'forward', 'backward', or 'both'")

    if not seeds:
        raise ValueError("no seeds given")

    # Stage 1: resolve seeds.
    seed_works: dict[str, dict] = {}
    skips: list[dict] = []
    for s in seeds:
        try:
            w = _openalex.fetch_work(s)
        except _openalex.OpenAlexError as e:
            print(f"WARN: cannot resolve seed '{s}': {e}", file=sys.stderr)
            skips.append({"seed": s, "reason": " ".join(str(e).split())})
            continue
        if not _openalex.has_work_id(w):
            print(f"WARN: seed '{s}' came back without an OpenAlex work id; skipping", file=sys.stderr)
            skips.append({"seed": s, "reason": "came back without an OpenAlex work id"})
            continue
        seed_works[w["id"]] = w
    if skipped is not None:
        skipped.extend(skips)
    if not seed_works:
        raise _openalex.OpenAlexError(
            "no seed could be followed: "
            + "; ".join(f"{k['seed']!r}: {k['reason']}" for k in skips))
    seed_ids = set(seed_works.keys())

    # Stage 2: BFS.
    # candidates[work_id] = {"hop_distance": int, "connection_seeds": set[seed_id]}
    candidates: dict[str, dict] = defaultdict(
        lambda: {"hop_distance": math.inf, "connection_seeds": set(), "summary": None}
    )

    # Track which (seed, work) pairs we've already processed to avoid re-traversal.
    visited_at_depth: dict[tuple[str, str], int] = {}

    # Frontier per hop, partitioned by which seed they descend from.
    # Initial frontier: each seed itself, at hop 0.
    frontier: list[tuple[str, str]] = [
        (seed_id, seed_id) for seed_id in seed_ids
    ]
    for d in range(1, depth + 1):
        next_frontier: list[tuple[str, str]] = []
        # Collect work IDs to look up in batch (for backward references).
        backward_targets: dict[str, list[tuple[str, str]]] = defaultdict(list)

        if direction in ("backward", "both"):
            # For each (seed, current) pair, fetch the current's references.
            # We already have seed Works; for non-seed currents we need to fetch.
            current_ids_to_fetch = []
            for seed_id, current_id in frontier:
                if current_id in seed_works:
                    refs = _openalex.referenced_works(seed_works[current_id])
                    for ref_id in refs:
                        backward_targets[ref_id].append((seed_id, current_id))
                else:
                    current_ids_to_fetch.append(current_id)
            # Fetch non-seed Works in batches and harvest their references.
            if current_ids_to_fetch:
                fetched = _openalex.fetch_works_batch(current_ids_to_fetch)
                fetched_by_id = {w["id"]: w for w in fetched}
                for seed_id, current_id in frontier:
                    if current_id in fetched_by_id:
                        refs = _openalex.referenced_works(fetched_by_id[current_id])
                        for ref_id in refs:
                            backward_targets[ref_id].append((seed_id, current_id))

        if direction in ("forward", "both"):
            # For each (seed, current), find papers that cite current.
            # cited_by is paginated; respect limit_per_hop.
            for seed_id, current_id in frontier:
                count = 0
                for summary in _openalex.cited_by(current_id, max_results=limit_per_hop):
                    target = summary["openalex_url"]
                    if target in seed_ids or target == current_id:
                        continue
                    cand = candidates[target]
                    if d < cand["hop_distance"]:
                        cand["hop_distance"] = d
                    cand["connection_seeds"].add(seed_id)
                    if cand["summary"] is None:
                        cand["summary"] = summary
                    next_frontier.append((seed_id, target))
                    count += 1
                    if count >= limit_per_hop:
                        break

        # Process backward results: we know the IDs but not the summaries yet.
        if backward_targets:
            ref_ids = list(backward_targets.keys())
            # Don't re-fetch IDs we already have summaries for.
            need_summary = [r for r in ref_ids
                            if r not in candidates or candidates[r]["summary"] is None]
            if need_summary:
                fetched = _openalex.fetch_works_batch(need_summary)
                summary_by_id = {w["id"]: _openalex.work_summary(w) for w in fetched}
            else:
                summary_by_id = {}
            for ref_id, parents in backward_targets.items():
                if ref_id in seed_ids:
                    continue
                cand = candidates[ref_id]
                for seed_id, current_id in parents:
                    if d < cand["hop_distance"]:
                        cand["hop_distance"] = d
                    cand["connection_seeds"].add(seed_id)
                if cand["summary"] is None:
                    cand["summary"] = summary_by_id.get(ref_id)
                # Add to next frontier (one entry per (seed, ref_id) pair).
                seen_seeds = set()
                for seed_id, _ in parents:
                    if seed_id in seen_seeds:
                        continue
                    seen_seeds.add(seed_id)
                    next_frontier.append((seed_id, ref_id))

        if d == depth:
            break
        # Dedup next_frontier so we don't re-traverse the same (seed, work)
        seen = set()
        deduped = []
        for pair in next_frontier:
            if pair in seen:
                continue
            seen.add(pair)
            deduped.append(pair)
        frontier = deduped

    # Stage 3: build output list.
    results = []
    for work_id, cand in candidates.items():
        summary = cand.get("summary")
        if not summary or not summary.get("title"):
            continue  # Drop entries without metadata (failed fetches)
        hop = cand["hop_distance"]
        conn = len(cand["connection_seeds"])
        cites = summary.get("cited_by_count") or 0
        score = popularity_score(cites, conn, hop)
        results.append({
            **summary,
            "hop_distance": hop,
            "connection_count": conn,
            "score": round(score, 3),
        })
    results.sort(key=lambda r: r["score"], reverse=True)
    return results


def filter_existing(results: list[dict], bib_path: Path) -> list[dict]:
    """Drop candidates whose suggested bibkey already exists in `bib_path`.

    Suggested bibkey scheme:
        arxiv-2501.13956 if arxiv_id is set
        doi-{slug}       if doi is set
        oa-{Wxxxx}       fallback
    """
    if not bib_path.exists():
        return results
    keys = _bibtex.existing_keys(bib_path)
    out = []
    for r in results:
        suggested = _suggested_bibkey(r)
        if suggested in keys:
            continue
        out.append(r)
    return out


_NONALNUM = __import__("re").compile(r"[^a-zA-Z0-9_-]")


def _suggested_bibkey(summary: dict) -> str:
    arxiv_id = summary.get("arxiv_id")
    if arxiv_id:
        return f"arxiv-{arxiv_id}"
    doi = summary.get("doi")
    if doi:
        slug = _NONALNUM.sub("-", doi.lower()).strip("-")[:40]
        return f"doi-{slug}"
    oa = summary.get("openalex_id") or "unknown"
    return f"oa-{oa}"


# ── CLI rendering ─────────────────────────────────────────────────────────


def render_markdown(results: list[dict], top: int) -> str:
    if not results:
        return "_No candidates found._\n"
    lines = [
        f"# Snowball candidates (top {min(top, len(results))} of {len(results)})",
        "",
        "| # | hop | conn | year | cites | title | bibkey | url |",
        "|---|---:|---:|---:|---:|---|---|---|",
    ]
    for i, r in enumerate(results[:top], 1):
        title = (r.get("title") or "")[:80].replace("|", "\\|")
        bibkey = _suggested_bibkey(r)
        url = r.get("landing_page") or r.get("openalex_url") or ""
        year = r.get("year") or ""
        lines.append(
            f"| {i} | {r['hop_distance']} | {r['connection_count']} | "
            f"{year} | {r.get('cited_by_count', 0)} | {title} | "
            f"`{bibkey}` | {url} |"
        )
    return "\n".join(lines) + "\n"


def render_json(results: list[dict], top: int) -> str:
    out = []
    for r in results[:top]:
        out.append({
            **r,
            "suggested_bibkey": _suggested_bibkey(r),
        })
    return json.dumps(out, indent=2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bib-snowball",
        description="Citation-graph snowball search from seed papers.",
    )
    parser.add_argument(
        "seeds", nargs="+",
        help="Seed papers: arxiv ID or URL, DOI or DOI link (doi.org, dx.doi.org or "
             "www.doi.org, with or without http(s)://), or OpenAlex Work ID or "
             "openalex.org work URL (an arxiv: or doi: prefix is also accepted).",
    )
    parser.add_argument(
        "--depth", type=int, default=1,
        help="BFS depth (default 1; 2 explodes API calls fast).",
    )
    parser.add_argument(
        "--direction", choices=["forward", "backward", "both"], default="both",
        help="Traverse forward (cites), backward (refs), or both (default).",
    )
    parser.add_argument(
        "--limit", type=int, default=50, dest="limit_per_hop",
        help="Max candidates per (seed, hop) pair (default 50).",
    )
    parser.add_argument(
        "--top", type=int, default=20,
        help="Return top N by score (default 20).",
    )
    parser.add_argument(
        "--exclude", type=Path, default=None,
        help="Path to existing .bib; drops candidates whose suggested key is already present.",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="Emit JSON instead of markdown.",
    )
    args = parser.parse_args(argv)

    try:
        results = snowball(
            seeds=args.seeds,
            depth=args.depth,
            direction=args.direction,
            limit_per_hop=args.limit_per_hop,
        )
    except _openalex.OpenAlexError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    if args.exclude:
        before = len(results)
        results = filter_existing(results, args.exclude)
        print(
            f"[bib-snowball] {before - len(results)} candidate(s) "
            f"filtered (already in {args.exclude})",
            file=sys.stderr,
        )

    if args.json:
        print(render_json(results, args.top))
    else:
        print(render_markdown(results, args.top))
    return 0


if __name__ == "__main__":
    sys.exit(main())
