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

## research-index (preview)

`ri` is a per-user local index of papers, installed with this package. It keeps one record per paper and an append-only log of events (discovered, cited, linked, read, dismissed). Current state is always computed from the events. A BibTeX file and an evidence manifest are outputs of the index.

Papers are identified by aliases (DOI, arXiv id, OpenAlex id, url). The same paper under different id forms lands on one record; an arXiv DOI (`10.48550/arxiv.<id>`) also counts as the arXiv id. DOI, arXiv id and OpenAlex id each name one paper; a url is weaker, because a repo or project page can name several papers. A url never joins two papers that each have a DOI, arXiv id or OpenAlex id: they stay two records and are flagged as possibly the same. A url still joins a record that has none of those ids. Two papers that only share a title are never merged; they are flagged as possibly the same, and `ri show` lists those pairs.

```bash
ri add 2501.13956                       # resolve and add
ri read 2501.13956 --depth full --notes "..." --link ref_1
ri dismiss 10.1234/abc --reason "off topic"
ri cite 2501.13956 --project paper-a    # bibkey defaults to bib-add's scheme
ri link 2501.13956 ref_1 ref_2 --project paper-a
ri show 2501.13956                      # work, aliases, full event history
ri import-bib refs.bib --project paper-a --manifest refs.tsv
ri bib --project paper-a --out refs.bib
ri manifest --project paper-a --out refs.tsv
ri stats
```

A `linked` event with no project is about the paper itself, so it appears in the manifest of every project that cites that paper. "Append-only" means no `ri` code path updates or deletes events and the schema refuses UPDATE and DELETE; it is not a defence against someone writing to the SQLite file directly. The `url`, `doi` and `eprint` fields are written verbatim, braces included, because BibTeX styles typeset them verbatim.

`import-bib` keeps undelimited BibTeX values undelimited (`month = may`, `year = 2020`), and `bib-add` writes `month` that way, because `{may}` is the literal text and not the month macro. It refuses a file that holds an `@string` or `@preamble` entry (in braces or in parentheses), an entry delimited by parentheses (`@misc(key, ...)`), a value that is a `#` concatenation starting with a braced or quoted part (`"x" # jan`), a `#` with nothing after it (`month = jan #`), or a `{` or `"` that is never closed, because `ri bib` could not write those back. It also refuses an entry without a key or without fields (`@misc{key}`), text inside an entry that is not part of a field (a name with no `=`, text after a value), and a field written twice in one entry, because each would be lost or silently overridden; nothing is written. A `#` concatenation that starts undelimited (`month = jan # " 1, 2026"`) is read as one expression, commas and newlines inside its parts included, and comes back verbatim. A quoted `"..."` value comes back braced, which BibTeX treats the same.

Every command takes `--json` and `--db PATH`. The manifest is a TSV with the header `evidence_id`, `bibkey`, `url`, `title`; `import-bib` writes a link event for each row that has an evidence id whose current state differs from the row. A row with only the `evidence_id` and `bibkey` columns is read with an empty url and title and is written back with all four columns.

Storage: one SQLite file at `$RESEARCH_INDEX_HOME/index.db` (default `~/.research-index/index.db`). The data never lives in this repository.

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
