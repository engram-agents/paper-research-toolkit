"""bib-snowball — citation-graph snowball search from seed papers.

Given one or more seed papers, fetches the citation graph (references +
papers-that-cite-them) and returns ranked candidates.

Usage:
    bib-snowball [seeds...] [--depth N] [--direction D] [--limit K]
                 [--top N] [--exclude EXISTING.bib]
                 [--topic STR | --topic-file PATH] [--embed-endpoint URL]
                 [--no-embed] [--json]

Where each seed is an arxiv ID, DOI, or OpenAlex Work ID.

Scoring:
    Without --topic:   log(cites + 5) * conn^1.5 / hop
    With --topic:      relevance^2 * log(cites + 5) * conn^1.5 / hop

The +5 cite-smoothing constant gives fresh papers (0 citations) a
non-zero baseline; under the previous +1 they zeroed out entirely
(log(1) = 0) regardless of how connected or close-hop they were.

The relevance^2 exponent makes topic-similarity dominate ranking when
a topic is specified; popularity becomes a tie-breaker among on-topic
candidates rather than the primary axis.
"""

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path
from typing import Optional

from . import _bibtex, _embed, _openalex


CITE_SMOOTHING = 5  # log(cites + CITE_SMOOTHING); was 1 (zeroed fresh papers)
RELEVANCE_EXPONENT = 2.0  # raise relevance to this power in the combined score


def snowball(seeds: list[str],
             depth: int = 1,
             direction: str = "both",
             limit_per_hop: int = 50,
             topic: Optional[str] = None,
             embedder: Optional[_embed.Embedder] = None) -> list[dict]:
    """Run a snowball traversal from one or more seeds.

    Returns: list of candidate dicts. Each candidate carries:
        openalex_id, title, year, authors, cited_by_count, doi, arxiv_id,
        abstract, hop_distance, connection_count (how many seeds reach it),
        relevance (cosine sim to topic, 0.0 if no topic), score.

    Algorithm:
        1. Resolve each seed to an OpenAlex Work; store seeds in a set.
        2. BFS up to `depth` hops, tracking per-paper hop_distance (min)
           and connection_count (how many distinct seeds reached it).
        3. Drop candidates that are themselves seeds.
        4. If `topic` is set, embed (title + abstract) for every candidate
           and compute cosine similarity to the topic embedding.
        5. Score = relevance^2 * log(cites + 5) * conn^1.5 / hop
                   (relevance term defaults to 1.0 when no topic).
        6. Return all candidates sorted by score descending.

    direction:
        'backward' — only traverse references (papers the seed cites)
        'forward'  — only traverse citations (papers that cite the seed)
        'both'     — union (default)

    topic:
        If set, candidates are scored by similarity to this string.
        Requires either an HTTP embed endpoint (BIBTOOLKIT_EMBED_URL or
        passed via embedder) OR sentence-transformers installed locally.
        If no backend is available and topic is set, the function raises
        _embed.EmbedError — caller can choose to fall back to topic=None.

    embedder:
        Optional pre-configured Embedder instance. If None and topic is
        set, a default Embedder() is constructed (auto-detects backend).
    """
    if depth < 1:
        raise ValueError("depth must be >= 1")
    if direction not in ("forward", "backward", "both"):
        raise ValueError("direction must be 'forward', 'backward', or 'both'")

    # Stage 1: resolve seeds.
    seed_works: dict[str, dict] = {}
    for s in seeds:
        try:
            w = _openalex.fetch_work(s)
        except _openalex.OpenAlexError as e:
            print(f"WARN: cannot resolve seed '{s}': {e}", file=sys.stderr)
            continue
        seed_works[w["id"]] = w
    if not seed_works:
        return []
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

    # Stage 3: build candidate list (without scores yet — relevance pass
    # may run next, and we want to embed all candidates in one batch).
    raw = []
    for work_id, cand in candidates.items():
        summary = cand.get("summary")
        if not summary or not summary.get("title"):
            continue  # Drop entries without metadata (failed fetches)
        raw.append({
            **summary,
            "hop_distance": cand["hop_distance"],
            "connection_count": len(cand["connection_seeds"]),
            "relevance": 0.0,  # populated in stage 4 if topic is set
        })

    # Stage 4: relevance scoring (optional, only when topic is provided).
    if topic and raw:
        if embedder is None:
            embedder = _embed.Embedder()
        # Embed the topic + every candidate's (title + abstract) in one
        # batch to amortize HTTP / model setup overhead.
        candidate_texts = [
            (r.get("title") or "") + ". " + (r.get("abstract") or "")
            for r in raw
        ]
        all_texts = [topic] + candidate_texts
        vectors = embedder.embed(all_texts)
        topic_vec = vectors[0]
        for r, vec in zip(raw, vectors[1:]):
            r["relevance"] = round(_embed.cosine_sim(topic_vec, vec), 4)

    # Stage 5: combined score and sort.
    results = []
    for r in raw:
        hop = r["hop_distance"]
        conn = r["connection_count"]
        cites = r.get("cited_by_count") or 0
        # +CITE_SMOOTHING (5) so 0-cite papers don't zero out.
        popularity = math.log(cites + CITE_SMOOTHING) * (conn ** 1.5) / max(hop, 1)
        if topic:
            # relevance^EXP * popularity. Raising relevance to a >1 power
            # makes on-topic candidates dominate; popularity tie-breaks.
            score = (max(r["relevance"], 0.0) ** RELEVANCE_EXPONENT) * popularity
        else:
            score = popularity
        r["score"] = round(score, 3)
        results.append(r)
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


def render_markdown(results: list[dict], top: int, with_relevance: bool = False) -> str:
    if not results:
        return "_No candidates found._\n"
    lines = [
        f"# Snowball candidates (top {min(top, len(results))} of {len(results)})",
        "",
    ]
    if with_relevance:
        lines += [
            "| # | hop | conn | year | cites | rel | score | title | bibkey | url |",
            "|---|---:|---:|---:|---:|---:|---:|---|---|---|",
        ]
    else:
        lines += [
            "| # | hop | conn | year | cites | score | title | bibkey | url |",
            "|---|---:|---:|---:|---:|---:|---|---|---|",
        ]
    for i, r in enumerate(results[:top], 1):
        title = (r.get("title") or "")[:80].replace("|", "\\|")
        bibkey = _suggested_bibkey(r)
        url = r.get("landing_page") or r.get("openalex_url") or ""
        year = r.get("year") or ""
        if with_relevance:
            lines.append(
                f"| {i} | {r['hop_distance']} | {r['connection_count']} | "
                f"{year} | {r.get('cited_by_count', 0)} | "
                f"{r.get('relevance', 0.0):.3f} | {r.get('score', 0.0):.2f} | "
                f"{title} | `{bibkey}` | {url} |"
            )
        else:
            lines.append(
                f"| {i} | {r['hop_distance']} | {r['connection_count']} | "
                f"{year} | {r.get('cited_by_count', 0)} | "
                f"{r.get('score', 0.0):.2f} | {title} | `{bibkey}` | {url} |"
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
        help="Seed papers: arxiv ID, DOI, or OpenAlex Work ID.",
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
        "--topic", type=str, default=None,
        help="Claim/keyword string; ranks candidates by cosine similarity "
             "to this topic. Requires an embedding backend "
             "(BIBTOOLKIT_EMBED_URL or sentence-transformers).",
    )
    parser.add_argument(
        "--topic-file", type=Path, default=None,
        help="Read --topic from a file (use for multi-line claims).",
    )
    parser.add_argument(
        "--embed-endpoint", type=str, default=None,
        help="HTTP URL of an embedding service speaking the toolkit "
             "protocol (POST {texts:[...]} → {embeddings:[[...]]}). "
             "Falls back to $BIBTOOLKIT_EMBED_URL if unset.",
    )
    parser.add_argument(
        "--no-embed", action="store_true",
        help="Disable embedding even if --topic is set (returns to "
             "popularity-only scoring; useful for regression sanity).",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="Emit JSON instead of markdown.",
    )
    args = parser.parse_args(argv)

    # Resolve topic text from --topic-file if set.
    topic_text: Optional[str] = args.topic
    if args.topic_file:
        if topic_text:
            print(
                "ERROR: pass --topic OR --topic-file, not both.",
                file=sys.stderr,
            )
            return 2
        try:
            topic_text = args.topic_file.read_text().strip()
        except OSError as e:
            print(f"ERROR: cannot read --topic-file: {e}", file=sys.stderr)
            return 2

    if args.no_embed:
        topic_text = None  # disable relevance ranking

    embedder: Optional[_embed.Embedder] = None
    if topic_text:
        embedder = _embed.Embedder(endpoint=args.embed_endpoint)
        if not embedder.available:
            print(
                "ERROR: --topic given but no embedding backend available. "
                "Either set --embed-endpoint / $BIBTOOLKIT_EMBED_URL to a "
                "running embedding service, OR install with "
                "`pip install sentence-transformers` for in-process mode, "
                "OR drop --topic for popularity-only ranking.",
                file=sys.stderr,
            )
            return 2
        print(
            f"[bib-snowball] embedding mode: {embedder.mode}",
            file=sys.stderr,
        )

    try:
        results = snowball(
            seeds=args.seeds,
            depth=args.depth,
            direction=args.direction,
            limit_per_hop=args.limit_per_hop,
            topic=topic_text,
            embedder=embedder,
        )
    except _openalex.OpenAlexError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except _embed.EmbedError as e:
        print(f"ERROR (embedding): {e}", file=sys.stderr)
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
        print(render_markdown(results, args.top, with_relevance=bool(topic_text)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
