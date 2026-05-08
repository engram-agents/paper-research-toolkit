# bibtoolkit

Agent-friendly paper-research CLI: snowball search, BibTeX append, citation-graph traversal.

Built for AI agents (Claude Code, Gemini CLI, Codex, anything that can shell out) to do paper research with provenance — discover candidates from a citation graph, capture metadata into a flat `.bib` file, and stay out of the agent's way.

## Why

Most citation managers (Zotero, Mendeley, EndNote, Paperpile) optimize for **human UX**: GUIs, web clippers, sync apps. Their agent surfaces are bolted-on — REST APIs with auth, opaque local SQLite databases.

`bibtoolkit` inverts that: the canonical store is a **plain BibTeX file** in your repo, version-controlled like any other source. The CLI does the work an agent actually needs done — fetch metadata, append-with-dedup, traverse citation graphs — and gets out of the way. No accounts, no API keys (for the basics), no GUI dependencies.

## Install

```bash
pip install -e .
```

Two CLIs are installed: `bib-snowball` and `bib-add`.

## Configuration

Optional environment variable:

- `OPENALEX_CONTACT_EMAIL` — your project email. When set, OpenAlex routes requests through the polite-pool (priority queue, more reliable). Without it, calls go anonymous (still works, lower priority + tighter rate limits). Recommended.

## Tools

### `bib-snowball` — citation-graph search

Given seed papers, returns ranked candidates from the citation graph:

```bash
# Top 20 candidates from a single seed (depth=1 = direct refs + cites)
bib-snowball 2501.13956

# Multiple seeds, depth=2, drop entries already in our .bib
bib-snowball 2501.13956 2502.12110 \
    --depth 2 \
    --exclude paper_research/citations.bib \
    --top 30

# JSON for agent consumption
bib-snowball 2501.13956 --json
```

Seed forms accepted:
- arxiv ID: `2501.13956` (with or without `vN` suffix)
- arxiv URL: `https://arxiv.org/abs/2501.13956`
- DOI: `10.1234/xyz` or `https://doi.org/10.1234/xyz`
- OpenAlex Work ID: `W2741809807`

Ranking score: `log(cited_by_count + 1) × connection_count^1.5 / hop_distance`. Papers reached from multiple seeds outrank singly-connected ones; high-cited papers outrank rarely-cited; close-hop outranks far-hop.

### `bib-add` — fetch metadata + append

```bash
# Append an arxiv paper to ./citations.bib
bib-add 2501.13956

# Custom bib path + manifest + ENGRAM evidence ID
bib-add 2501.13956 \
    --bib paper_research/citations.bib \
    --manifest paper_research/citations.manifest \
    --evidence-id ev_0058

# Override the auto-derived bibkey
bib-add 2501.13956 --bibkey "Zep2025"
```

Idempotent — running `bib-add` twice with the same input writes the entry once.

Bibkey scheme (default):
- arxiv → `arxiv-2501.13956`
- DOI → `doi-{slug}`
- OpenAlex → `oa-W12345`

## Architecture

The toolkit is **ENGRAM-agnostic**: it operates on plain `.bib` files and the OpenAlex / arxiv APIs. ENGRAM-specific glue (e.g. `ev_id ↔ bibkey` manifests, ENGRAM evidence-node updates) lives in the ENGRAM project's own `tools/` directory and calls these CLIs.

```
bibtoolkit/
├── _config.py        # OPENALEX_CONTACT_EMAIL handling
├── _bibtex.py        # parse / render / append-with-dedup
├── _arxiv.py         # arxiv API client
├── _openalex.py      # OpenAlex API client + citation graph primitives
├── snowball.py       # bib-snowball CLI: citation-graph BFS + ranking
└── add.py            # bib-add CLI: fetch + append-with-dedup
```

## Development

```bash
pip install -e ".[dev]"
pytest
```

Network-dependent tests (against arxiv / OpenAlex) are gated separately so the unit-test layer runs in a few seconds without hitting the network.

## License

Apache-2.0. See `LICENSE`.
