# bibtoolkit

Agent-friendly paper-research tools. The package installs three command-line tools:

- `ri`: the research index, the main tool. A per-user local index of papers with a weekly fetch, triage and read loop.
- `bib-add`: fetch a paper's metadata and append it to a `.bib` file.
- `bib-snowball`: rank candidate papers from the citation graph around seed papers.

Built for AI agents (Claude Code, Gemini CLI, Codex, anything that can shell out) to do paper research with provenance, and stay out of the agent's way.

## Why

Most citation managers (Zotero, Mendeley, EndNote, Paperpile) optimize for **human UX**: GUIs, web clippers, sync apps. Their agent surfaces are bolted-on — REST APIs with auth, opaque local SQLite databases.

`bibtoolkit` inverts that: the canonical store is a **plain BibTeX file** in your repo, version-controlled like any other source. The CLI does the work an agent actually needs done — fetch metadata, append-with-dedup, traverse citation graphs — and gets out of the way. No accounts, no API keys (for the basics), no GUI dependencies.

## Install

```bash
pip install -e .
```

`pip install -e .` installs all three CLIs: `ri`, `bib-snowball` and `bib-add` (the `[project.scripts]` table in `pyproject.toml`).

## Configuration

Optional environment variables (the code reads these three and no others):

- `OPENALEX_CONTACT_EMAIL` — your project email. When set, OpenAlex routes requests through the polite-pool (priority queue, more reliable). Without it, calls go anonymous (still works, lower priority + tighter rate limits). Recommended.
- `RESEARCH_INDEX_HOME` — the directory that holds the `ri` index file. Default: `~/.research-index`. The index is `$RESEARCH_INDEX_HOME/index.db`; `--db PATH` on any `ri` command overrides it.
- `RESEARCH_INDEX_BY` — the default for the `--by` flag of `ri`, the name recorded on the events a command writes. Default: empty.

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
- arXiv link: `https://arxiv.org/abs/2501.13956`, also `/pdf/` and `/html/` (`https://`, `http://` or no scheme; any case). The host must be exactly `arxiv.org`, `www.arxiv.org`, `export.arxiv.org`, `browse.arxiv.org` or `ar5iv.labs.arxiv.org`; a link on any other host is not an arXiv link. One exception: an archived copy of the paper's page counts as the paper, so such a link may follow `https://web.archive.org/web/<one path segment>/` (`http://` too; this prefix needs its scheme)
- arxiv with a prefix: `arxiv:2501.13956` (any case; a space after the colon is allowed)
- DOI: `10.1234/xyz`, or a DOI link such as `https://doi.org/10.1234/xyz` (the hosts `doi.org`, `dx.doi.org` and `www.doi.org`; `https://`, `http://` or no scheme; any case)
- DOI with a prefix: `doi:10.1234/xyz` (any case; a space after the colon is allowed)
- OpenAlex Work ID: `W2741809807`
- OpenAlex work URL: `https://openalex.org/W2741809807` (`http://` too; the host must be exactly `openalex.org`)

Any string the alias grammar reads as a DOI (`10.` followed by a registrant, a `/` and a suffix) is tried as one, whatever the suffix holds; `#`, `?` and whitespace in it are percent-encoded in the request, and a `%XX` escape in a DOI link is kept as written. A DOI OpenAlex does not know costs one lookup and is then reported as skipped (the `WARN:` line below).

A DOI link must begin with the host `doi.org`, `dx.doi.org` or `www.doi.org`, with or without `https://` or `http://` in front, the same rule the research index applies (the seed reader and the research index both read ids through the one alias grammar in `bibtoolkit/aliases.py`). A trailing `/` on a DOI link is dropped. A link on any other host is not read as a DOI.

A seed that cannot be followed (OpenAlex refuses it, or the work it returns has no OpenAlex work id) is skipped with a `WARN:` line on stderr. If no seed can be followed, `bib-snowball` prints `ERROR:` with every seed and its reason and exits 2. If only some seeds are skipped, it warns and exits 0.

Ranking score: `log(cited_by_count + 1) × connection_count^1.5 / hop_distance`. Papers reached from multiple seeds outrank singly-connected ones; high-cited papers outrank rarely-cited; close-hop outranks far-hop.

### `bib-add` — fetch metadata + append

```bash
# Append an arxiv paper to ./citations.bib
bib-add 2501.13956

# Custom bib path + manifest + ENGRAM evidence ID
bib-add 2501.13956 \
    --bib paper_research/citations.bib \
    --manifest paper_research/citations.manifest \
    --evidence-id src-0058

# Override the auto-derived bibkey
bib-add 2501.13956 --bibkey "Zep2025"
```

`bib-add` accepts the seed forms listed under `bib-snowball` above. A seed that names an arXiv id (an arXiv DOI included) is fetched from arXiv, any other from OpenAlex; a string that names no id is refused and nothing is written.

Idempotent — running `bib-add` twice with the same input writes the entry once.

Bibkey scheme (default):
- arxiv → `arxiv-2501.13956`
- DOI → `doi-{slug}`
- OpenAlex → `oa-W12345`

## research-index (ri)

`ri` is a per-user local index of papers, installed with this package. It keeps one record per paper and an append-only log of events (discovered, cited, linked, read, dismissed, triaged, shown). Current state is always computed from the events. A BibTeX file and an evidence manifest are outputs of the index.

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

`import-bib` keeps undelimited BibTeX values undelimited (`month = may`, `year = 2020`), and `bib-add` writes `month` that way, because `{may}` is the literal text and not the month macro. It refuses a file that holds an `@string` or `@preamble` entry (in braces or in parentheses), an entry delimited by parentheses (`@misc(key, ...)`), a value that is a `#` concatenation starting with a braced or quoted part (`"x" # jan`), a `#` with nothing after it (`month = jan #`), or a `{` or `"` that is never closed, because `ri bib` could not write those back. It also refuses an entry without a key or without fields (`@misc{key}`), text inside an entry that is not part of a field (a name with no `=`, text after a value), and a field written twice in one entry, because each would be lost or silently overridden; nothing is written. A `#` concatenation that starts undelimited (`month = jan # " 1, 2026"`) is read as one expression, commas and newlines inside its parts included, and comes back verbatim. A quoted `"..."` value comes back braced, which BibTeX treats the same. A `url` that is wholly `\url{...}` around an arXiv link gives the entry that arXiv id, and the url stays as written; nothing else inside `\url{...}` is read for ids, so a DOI there is not read.

Every command accepts `--json` and `--db PATH`. `--json` switches the output to JSON, except for `triage export`, which always prints JSON lines, and for `bib` and `manifest` when `--out` is given (they write the file and print nothing). The manifest is a TSV with the header `evidence_id`, `bibkey`, `url`, `title`; `import-bib` writes a link event for each row that has an evidence id whose current state differs from the row. A row with only the `evidence_id` and `bibkey` columns is read with an empty url and title and is written back with all four columns.

Storage: one SQLite file at `$RESEARCH_INDEX_HOME/index.db` (default `~/.research-index/index.db`). The data never lives in this repository.

### The weekly loop

One pass, in order. `RUN` is the id of the fetch run: `ri fetch` prints it on its first line (`run <id> (since ...)`), and with `--json` it is the `run` key of the output. Every command except `triage import` stamps the events it writes with its own run id (`fetch` stamps its `discovered` events with the fetch run's id; `surprise` stamps its `shown` events with the draw's own id). `triage import` stamps its `triaged` events with the fetch run's id, the one you give in `--run`; `triage export` also takes the fetch run's id in `--run` and writes nothing.

```bash
# 1. fetch: query OpenAlex and arXiv for each topic (see topics.json below)
ri fetch --topics topics.json --by my-agent --json > fetch.json     # RUN is the "run" key
ri fetch --topics topics.json --dry                                  # same, writes no works or events

# 2. hand the new, untriaged papers to a triage reader (any agent or script)
ri triage export --run RUN > batch.jsonl

# 3. the reader writes one verdict per exported paper (the contract is below), then:
ri triage import --run RUN --by triage-reader verdicts.jsonl

# 4. look at what is worth reading
ri backlog
ri surprise

# 5. act on it
ri read 42 --depth skim --notes "worth a second pass"
ri dismiss 43 --reason "off topic"

# 6. when a paper goes into a project
ri cite 42 --project paper-a
ri bib --project paper-a --out refs.bib
```

`read`, `dismiss`, `cite`, `link` and `show` name a paper by work id (the number `backlog` and `surprise` print) or by any alias (DOI, arXiv id, OpenAlex id, url). `add` takes an arXiv id, DOI or OpenAlex id, not a work id. `ri fetch` also takes `--since YYYY-MM-DD`.

### topics.json

`--topics` is a JSON list of objects with the fields `name`, `why`, `openalex` and `arxiv`:

```json
[
  {
    "name": "retrieval-evaluation",
    "why": "How retrieval systems are benchmarked",
    "openalex": "retrieval benchmark",
    "arxiv": "retrieval AND benchmark"
  }
]
```

- `name` (required, a non-empty string): the topic's name. It is recorded on each `discovered` event the topic finds, shown in the fetch report, and matched by `ri search --topic`.
- `why`: a note for you. It may hold any value; `ri` ignores it and does not check it.
- `openalex` (a string): the query, passed to OpenAlex as a `title_and_abstract.search` filter, together with a `from_publication_date` filter set to `--since`. It may not contain a comma. An empty or missing value skips OpenAlex for this topic; a value of only spaces is refused, like `arxiv`. One call is made per topic: it reads the newest 200 matches (OpenAlex's page maximum).
- `arxiv` (a string): phrases joined by ` AND `. Each phrase is searched in all fields, as an exact phrase. It may not hold a double quote (`ri` quotes the phrases for you), an empty phrase, or any whitespace other than the plain space. An empty or missing value skips arXiv for this topic. `ri` reads at most 5 pages of 40 results per topic.

A topics file that breaks these rules is refused before any query is made (exit status 2).

### What `ri fetch` does

- **`--since`** is a date, `YYYY-MM-DD`; the default is 7 days ago (UTC). It filters **by publication date**: the papers kept are those published on or after it.
- **A paper already in the index** (matched by the identity rules above) is counted as re-found (`refound` in the JSON, `re-found` in the text), not added again. Its run still gets a `discovered` event, so a re-found paper that was never triaged appears in that run's export.
- **`--dry`** fetches and reports, and writes no works or events. It still opens the index, so on a home with no index yet it creates an empty `index.db` (the schema, no rows).
- **Exit status:** 0 when clean; 3 when any source failed or fell short; what was fetched is still written (unless `--dry`). A failure is a failed call, or a paper whose ids clash with two papers already in the index. A shortfall is one of three things. OpenAlex: an answer with more matches than the page held. arXiv: a walk that read all 5 pages without seeing a paper older than `--since`, when the feed's own total does not show that the walk reached the end (`TRUNCATED arxiv ...`); or a page shorter than 40 with no paper older than `--since` seen, when the feed's total does not explain the short page, or the feed gave no total (`SHORT arxiv ...`). A walk that hits the page cap but saw an older paper, or whose total shows it reached the end, is clean. 2 is a usage error or any other `ERROR:` the command prints. Rows skipped or dropped for having no usable id or date are reported but do not change the status.
- **Advice: overlap your windows.** The sources can index a paper some time after its publication date, so a window that starts exactly where the last one ended can miss it. Start each window a few days before the last one ended. The overlap costs no triage work: `ri triage export` skips every paper that already has a verdict.

### The triage contract

`ri` does no triage itself. It exports papers, a triage reader (an agent, a script, a person) judges them, and `ri` imports the verdicts. What `ri triage export` and `ri triage import` accept is exact:

- **Export rows** are JSON lines with the keys `work_id`, `title`, `abstract`, `date`, `venue`, `url` and `topics`. They hold the works discovered in the run `--run` names that have no triage verdict in any run, in work-id order. A run with no `discovered` events is an error.
- **Verdict lines** are JSON objects, one per line, each with the keys `work_id`, `on_target`, `rank`, `why` and `topic`. (A line with extra keys is accepted and the extra keys are dropped.)
  - `work_id`: an integer from that run's export set.
  - `on_target`: a JSON boolean, `true` or `false`.
  - `rank`: a positive integer or `null`. It must be `null` when `on_target` is `false`. Among the on-target lines of one file, no two may share a rank. Uniqueness is per file, not across imports: two imports may each give rank 1, and `ri backlog` then orders equal ranks by work id.
  - `why` and `topic`: strings.
- **Every exported work needs exactly one verdict.** A missing verdict, a repeated `work_id` or a `work_id` outside the export set is an error.
- **All or nothing.** One problem anywhere refuses the whole file and writes nothing. The errors are listed one per line, each naming a line number or a work id.
- **No re-triage.** A paper that already has a verdict cannot be triaged again; export skips it and import refuses it.
- **`--by NAME` is required** on import (or set `RESEARCH_INDEX_BY`): it records who the triage reader was.
- **Lines split on `\n` only** (one trailing `\r` is removed, blank lines are skipped), so a `why` that holds the Unicode line separator U+2028 stays on one line.

A valid two-line verdict file for an export of two papers (work ids 7 and 9):

```json
{"work_id": 7, "on_target": true, "rank": 1, "why": "Introduces a benchmark for the topic.", "topic": "retrieval-evaluation"}
{"work_id": 9, "on_target": false, "rank": null, "why": "About ranking in search ads, not the topic.", "topic": "retrieval-evaluation"}
```

A verdict is the triage reader's direction for what to read, not a finding about the paper.

### The other commands

- **`ri snowball SEED...`** adds papers from the citation graph around the seeds. A seed is an arXiv id or arXiv link (the hosts and the web archive exception are listed under `bib-snowball`), a DOI or DOI link, or an OpenAlex work id or openalex.org work url (`W2741809807`, `https://openalex.org/W2741809807`); an `arxiv:` or `doi:` prefix is accepted too. A DOI link must begin with the host `doi.org`, `dx.doi.org` or `www.doi.org`, with or without `https://` or `http://` in front, the rule the index applies to every id it reads; a trailing `/` on such a link is dropped. A seed not yet in the index is added first. Exit status: 2 and nothing written when no seed can be followed (the run is rolled back, so a seed that was to be added first is not added); 3 when some seeds were skipped, named in `seeds_skipped` (JSON), on a `seed skipped:` line (text output) and in a `WARN:` line on stderr, with the rest of the run kept (a skipped seed that `ri` added to the index stays there); 0 otherwise. `--depth N` (default 1), `--direction forward|backward|both` (default `both`), `--limit-per-hop N` (default 50) and `--top N` (default 30, how many of the ranked candidates are added). `--depth`, `--limit-per-hop` and `--top` must each be at least 1. The ranking is the one `bib-snowball` uses. Added papers get a `discovered` event with source `snowball`.
- **`ri search QUERY`** is a full-text search of titles, abstracts and your notes (the notes of `read`, `dismiss`, `add --note` and triage `why`). Terms are whole words, matched without regard to case, with no prefix or wildcard matching. Every term must match in the title and abstract taken together, or every term must match inside one single note; terms split between a title and a note, or between two notes, match nothing. `--topic NAME` keeps works discovered under that topic or given it by triage. `--stage` keeps one stage: `cited`, `read`, `dismissed`, `on-target`, `off-target` or `discovered`. `--limit N` defaults to 20. Results are newest first and show which fields matched.
- **`ri backlog`** lists the papers triaged on target and not yet read or dismissed: ranked ones first, by rank, then unranked ones, newest first. `--topic NAME` keeps papers whose triage topic is that name (the topics fetch found them under do not count). `--limit N` caps the list.
- **`ri surprise`** draws papers from the backlog, spread over topics and weighted toward the better ranks, so a long backlog does not always show the same few. `--n N` is how many (default 3); `--seed N` fixes the random choices of the draw (without it, a random seed is chosen and printed). The same seed gives the same picks only on the same index state: each pick is recorded as a `shown` event, and papers shown in the last four draws (a draw that picked nothing records no `shown` event and does not count) come last, so a second draw with the same seed on the same index can return other papers. Papers shown in the last four draws are shown again only to fill the draw. The topic spread and the rank weights apply to the papers not shown recently; the papers that fill the draw are taken in order of how long ago they were shown.
- **`ri show ID`** prints a work, its aliases, any possibly-same pairs and its full event history.
- **`ri stats`** prints counts of works, aliases, possibly-same pairs and events, and the funnel: how many works were discovered, triaged on target, read and cited, overall and per topic.
- **`ri alias-check`** reads the stored url aliases that are DOI links and lists those whose record does not hold that DOI, or whose ids another record holds. An index made before schemeless and `www.doi.org` links were read as DOIs can hold such links. Each item has one of three statuses: `other-work` (another record holds the DOI, or the arXiv id an arXiv DOI implies), `second-doi` (no other record holds them, and this record has a different DOI) or `new-doi` (no other record holds them, and this record has no DOI). The text output is one tab-separated line per item (work id, url, DOI, status, the other records' work ids joined with `,`, or `-` when there are none; a tab or line break inside a url or DOI prints as a space), then a line with the number of url aliases read and the number of items. `--json` gives `url_aliases` and `items`, each item with the list `other_work_ids` and the exact url. It changes no work, alias, event or possibly-same pair, and exits 0 whether or not there are items. Run it after upgrading an older index; it can report newer records too, because the url `ri fetch` stores is not read as a DOI.

  **Re-importing a bib after the upgrade.** A `www.doi.org` or schemeless DOI link in a `url` or `doi` field now counts as the DOI. So a re-import can be refused, with nothing written, when one entry then names two papers the index keeps apart; or it can move a bibkey to the record that holds the DOI, or to a new record when none does, with a warning, while `read` and triage events stay on the old record. Older versions also kept the final `/` of an `http(s)://` DOI link as part of the DOI; a re-import now reads that link without it, so it can create a second record and move the bibkey to it in the same way. It can also add the DOI to a record that held only the link, without a message; a query on the link (`?utm_source=x`) then becomes part of that DOI, as it already did for `https://doi.org/` links. `ri alias-check` reads stored url aliases only: it does not see a link that sat in a `doi` field, nor that two entries share one link (the url is stored for one record only). So a re-import can still be refused or move a bibkey when the check lists 0 items. To see the effect first, run the import on a copy of the index (`--db`). After a refusal, correct the entry in the bib that names two papers; `ri` has no command to merge two records or to remove an alias. Looking up such a record can change too: when a DOI was stored with the final `/` and the record does not also hold the link as a url (as when it sat in a `doi` field), the link no longer finds it in `ri show`, `ri read` and the other commands; use the DOI as stored (`10.x/abc/`) or the work id.

  **arXiv ids an older version took from other links.** An index made by an older version may hold an arXiv id taken from a link on a host that is not in the arXiv list above, or from a DOI link whose DOI contains an arXiv link. What a re-import of the same bib does depends on the case:
  - A link on another host in `url` (`https://notarxiv.org/abs/<id>`): nothing changes. The record holds the link, so the entry lands on it again, and it keeps the arXiv id; the arXiv paper with that id, imported later, lands on that record too. The exception seen: when an earlier entry in the file has the same link and a different `eprint` (two records in the old index), the re-import moves the later entry's bibkey to the earlier entry's record, with warnings (in the other file order nothing changed). `ri alias-check` lists nothing.
  - `https://doi.org/10.1234/arxiv.org/abs/<id>` in `url`, with no `doi` field: the link now reads as the DOI. The re-import creates a second record and moves the bibkey to it, with warnings; `read` events and the arXiv id stay on the old record. Before the re-import, `ri alias-check` lists the link (`new-doi`).
  - The same link in `url` with its DOI in the `doi` field too: nothing changes, the record keeps the arXiv id, and `ri alias-check` lists nothing.

### Privacy

The index is one local SQLite file, outside this repository. Notes, dismiss reasons, triage `why` text and link refs may hold private references, so treat the file as private data, and do not commit or share it.

### Limits

What `ri` does not do:

- It downloads no PDFs and stores no full text; it keeps a paper's metadata and abstract.
- It has no embedding or semantic search; `ri search` matches words.
- It has no web UI.
- It has no shared team index; the index is per user.
- It never merges two papers on a matching title alone: such pairs are flagged as possibly the same, and `ri show` lists them.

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

research_index/       # the `ri` CLI; reuses the bibtoolkit clients
├── cli.py            # the `ri` command line: parser and one function per command
├── store.py          # SQLite schema, work upsert with alias identity, append-only events
├── identity.py       # alias normalisation and the identity contract
├── resolve.py        # metadata resolution through the bibtoolkit clients
├── intake.py         # `ri fetch` (topic queries) and `ri snowball`
├── triage.py         # triage export and the all-or-nothing verdict import
├── questions.py      # search, backlog, surprise and the funnel
├── bibio.py          # BibTeX import/export and the evidence manifest
└── errors.py         # the error `ri` reports as `ERROR: ...` with exit code 2
```

## Development

```bash
pip install -e ".[dev]"
pytest
```

Network-dependent tests (against arxiv / OpenAlex) are gated separately so the unit-test layer runs in a few seconds without hitting the network.

## License

Apache-2.0. See `LICENSE`.
