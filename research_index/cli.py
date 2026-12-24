"""`ri` command line."""

import argparse
import json
import os
import secrets
import sys
import uuid
from pathlib import Path

from . import bibio, identity, intake, questions, resolve, store, triage
from .errors import CliError


def default_db() -> Path:
    home = os.environ.get("RESEARCH_INDEX_HOME") or str(Path.home() / ".research-index")
    return Path(home) / "index.db"


def _work(conn, raw) -> int:
    wid = store.find_work(conn, raw)
    if wid is None:
        raise CliError(f"no work matches {raw!r}; add it first with `ri add`")
    return wid


def _out(args, obj, text: str) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True) if args.json else text)


def _at_least_one(value, flag):
    if value is not None and value < 1:
        raise CliError(f"{flag} must be at least 1, got {value}")


def _emit(args, conn, wid, kind, data):
    store.add_event(conn, wid, kind, data, args.by, args.run)


def cmd_add(args, conn):
    rec = resolve.resolve(args.id)
    wid = store.upsert_work(conn, rec)
    data = {"source": "manual"}
    if args.note:
        data["note"] = args.note
    _emit(args, conn, wid, "discovered", data)
    conn.commit()
    _out(args, {"work_id": wid, "title": rec.get("title", "")}, f"{wid}\t{rec.get('title', '')}")


def cmd_read(args, conn):
    wid = _work(conn, args.id)
    _emit(args, conn, wid, "read", {"depth": args.depth, "notes": args.notes})
    if args.link:
        _emit(args, conn, wid, "linked", {"refs": args.link})
    conn.commit()
    _out(args, {"work_id": wid, "read": args.depth}, f"read {wid} ({args.depth})")


def cmd_dismiss(args, conn):
    wid = _work(conn, args.id)
    _emit(args, conn, wid, "dismissed", {"reason": args.reason})
    conn.commit()
    _out(args, {"work_id": wid, "dismissed": True}, f"dismissed {wid}")


def cmd_cite(args, conn):
    wid = _work(conn, args.id)
    key, entry = bibio.entry_for_cite(conn, wid, args.bibkey or "")
    if not key:
        raise CliError("cannot derive a bibkey for this work; pass --bibkey")
    holder = bibio.current_citations(conn, args.project).get(key)
    if holder and holder[0] != wid:
        raise CliError(f"bibkey {key!r} in project {args.project!r} is already cited by "
                       f"work {holder[0]}; work {wid} cannot take it")
    _emit(args, conn, wid, "cited", {"project": args.project, "bibkey": key, **entry})
    conn.commit()
    _out(args, {"work_id": wid, "bibkey": key}, f"cited {wid} as {key}")


def cmd_link(args, conn):
    wid = _work(conn, args.id)
    data = {"refs": args.refs}
    if args.project:
        data["project"] = args.project
    _emit(args, conn, wid, "linked", data)
    conn.commit()
    _out(args, {"work_id": wid, "refs": args.refs}, f"linked {wid}: {' '.join(args.refs)}")


def cmd_show(args, conn):
    wid = _work(conn, args.id)
    w = conn.execute("SELECT title, authors_json, year, date, venue, type, abstract, url, "
                     "first_seen_at FROM works WHERE work_id=?", (wid,)).fetchone()
    work = dict(zip(("title", "authors", "year", "date", "venue", "type", "abstract", "url",
                     "first_seen_at"), w))
    work["authors"] = json.loads(work["authors"] or "[]")
    aliases = [{"scheme": s, "value": v} for s, v in conn.execute(
        "SELECT scheme, value FROM aliases WHERE work_id=? ORDER BY rowid", (wid,))]
    events = store.events_of(conn, wid)
    maybe = store.maybe_same_of(conn, wid)
    obj = {"work_id": wid, "work": work, "aliases": aliases, "maybe_same": maybe,
           "events": events}
    lines = [f"work {wid}: {work['title']}"] + [f"  {a['scheme']}:{a['value']}" for a in aliases]
    lines += [f"  maybe same as work {m['work_id']}: {m['title']} ({m['reason']})" for m in maybe]
    lines += [f"  [{e['event_id']}] {e['at']} {e['kind']} {json.dumps(e['data'], sort_keys=True)}"
              for e in events]
    _out(args, obj, "\n".join(lines))


def cmd_import_bib(args, conn):
    man = Path(args.manifest).read_text(encoding="utf-8") if args.manifest else None
    try:
        res = bibio.import_bib(conn, Path(args.file).read_text(encoding="utf-8"),
                               args.project, man, args.by, args.run)
    except (bibio.ImportRefused, store.IdentityConflict) as e:
        raise CliError(str(e)) from e
    for w in res["warnings"]:
        print(f"WARNING: {w}", file=sys.stderr)
    _out(args, res, f"imported {res['entries']} entries, {res['links']} links")


def _write(args, text: str, obj) -> None:
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    elif args.json:
        print(json.dumps(obj, indent=2))
    else:
        sys.stdout.write(text)


def cmd_bib(args, conn):
    text = bibio.render_bib(conn, args.project)
    _write(args, text, {"bib": text})


def cmd_manifest(args, conn):
    text = bibio.render_manifest(conn, args.project)
    _write(args, text, {"rows": [list(r) for r in bibio.manifest_rows(conn, args.project)]})
    left_out = bibio.manifest_left_out(conn, args.project)
    if left_out:
        print(f"ri manifest: {left_out} evidence row(s) left out: their bibkey moved to "
              "another work; re-import the manifest to relink them", file=sys.stderr)


def cmd_stats(args, conn):
    one = lambda q: conn.execute(q).fetchone()[0]
    obj = {"works": one("SELECT COUNT(*) FROM works"), "aliases": one("SELECT COUNT(*) FROM aliases"),
           "maybe_same": one("SELECT COUNT(*) FROM maybe_same"),
           "events": {k: n for k, n in conn.execute(
               "SELECT kind, COUNT(*) FROM events GROUP BY kind ORDER BY kind")},
           "funnel": questions.funnel(conn)}
    fun = lambda c: " ".join(f"{k} {v}" for k, v in c.items())
    _out(args, obj, f"works {obj['works']}\naliases {obj['aliases']}\n"
         f"maybe_same {obj['maybe_same']}\n" +
         "\n".join(f"events[{k}] {n}" for k, n in obj["events"].items()) +
         f"\nfunnel: {fun(obj['funnel']['overall'])}" +
         "".join(f"\nfunnel[{t}]: {fun(c)}" for t, c in obj["funnel"]["topics"].items()))


def cmd_alias_check(args, conn):
    res = store.alias_check(conn)
    # a stored url, and so the doi read from it, can hold a tab or a line break
    lines = ["\t".join((str(i["work_id"]), bibio._one_line(i["url"]), bibio._one_line(i["doi"]),
                        i["status"], ",".join(map(str, i["other_work_ids"])) or "-"))
             for i in res["items"]]
    lines.append(f"url aliases read: {res['url_aliases']}; items: {len(res['items'])}")
    _out(args, res, "\n".join(lines))


def cmd_fetch(args, conn):
    topics = intake.load_topics(args.topics)
    res = intake.fetch(conn, topics, args.since or intake.default_since(), args.run, args.by,
                       args.dry)
    _out(args, res, intake.fetch_text(res))
    return intake.exit_code(res)


def cmd_snowball(args, conn):
    _at_least_one(args.depth, "--depth")
    _at_least_one(args.limit_per_hop, "--limit-per-hop")
    _at_least_one(args.top, "--top")
    res = intake.snowball(conn, args.seeds, args.depth, args.direction, args.limit_per_hop,
                          args.top, args.run, args.by)
    conn.commit()
    row = lambda r: f"  {r['work_id']}\t{r['title']}"
    _out(args, res, "\n".join(
        [f"added {len(res['added'])}, already known {len(res['known'])} "
         f"(of {res['candidates']} candidates)"] +
        [f"seed added: {r['work_id']}\t{r['title']}" for r in res["seeds_added"]] +
        ["added:"] * bool(res["added"]) + [row(r) for r in res["added"]] +
        ["already known:"] * bool(res["known"]) + [row(r) for r in res["known"]] +
        [f"seed skipped: {k['seed']}\t{k['reason']}" for k in res["seeds_skipped"]]))
    return intake.EXIT_PARTIAL if res["seeds_skipped"] else 0


def cmd_triage_export(args, conn):
    for row in triage.export_rows(conn, args.target_run):
        print(json.dumps(row, sort_keys=True))


def cmd_triage_import(args, conn):
    try:
        text = Path(args.file).read_text(encoding="utf-8")
    except OSError as e:
        raise CliError(f"cannot read {args.file!r}: {e}") from e
    n = triage.import_verdicts(conn, text, args.target_run, args.by)
    conn.commit()
    _out(args, {"run": args.target_run, "triaged": n}, f"triaged {n} papers")


def cmd_search(args, conn):
    _at_least_one(args.limit, "--limit")
    if args.stage and args.stage not in questions.STAGES:
        raise CliError(f"--stage must be one of {', '.join(questions.STAGES)}")
    rows = questions.search(conn, args.query, args.topic, args.stage, args.limit)
    _out(args, {"results": rows}, "\n".join(
        f"{r['work_id']}\t{r['stage']}\t{r['year'] or ''}\t{r['title']}\t[{', '.join(r['matched'])}]"
        for r in rows) or "no matches")


def cmd_backlog(args, conn):
    _at_least_one(args.limit, "--limit")
    rows = questions.backlog(conn, args.topic)[:args.limit]
    _out(args, {"backlog": rows}, "\n".join(
        f"{r['work_id']}\t{r['rank'] if r['rank'] is not None else '-'}\t{r['topic']}\t"
        f"{r['title']}\t{r['url']}" for r in rows) or "backlog is empty")


def cmd_surprise(args, conn):
    _at_least_one(args.n, "--n")
    seed = args.seed if args.seed is not None else secrets.randbelow(2 ** 31)
    res = questions.surprise(conn, args.n, seed, args.run, args.by)
    conn.commit()
    def line(p):
        text = f"{p['work_id']}\t{p['topic']}\t{p['title']}\t{p['url']}"
        if p["repeat"]:
            ago = p["shown_draws_ago"]
            text += f"\tagain (shown {ago} draw{'s' * (ago != 1)} ago)"
        return text

    lines = [f"seed {seed}"] + [line(p) for p in res["picks"]]
    if res["picks"]:
        lines.append(f"{len(res['picks'])} of {args.n}: {res['fresh']} fresh, "
                     f"{res['repeats']} repeats; the backlog holds {res['backlog']}")
    _out(args, res, "\n".join(lines))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", type=Path, default=None, help="index file (default: under "
                        "$RESEARCH_INDEX_HOME or ~/.research-index)")
    common.add_argument("--json", action="store_true", help="machine-readable output")
    common.add_argument("--by", default=os.environ.get("RESEARCH_INDEX_BY", ""),
                        help="who is acting (recorded on events)")
    p = argparse.ArgumentParser(prog="ri", description="Per-user paper index.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def mk(name, fn, **kw):
        sp = sub.add_parser(name, parents=[common], **kw)
        sp.set_defaults(fn=fn)
        return sp

    s = mk("add", cmd_add, help="resolve and add a paper")
    s.add_argument("id"); s.add_argument("--note", default="")
    s = mk("read", cmd_read, help="record that a paper was read")
    s.add_argument("id"); s.add_argument("--depth", choices=store.READ_DEPTHS, default="full")
    s.add_argument("--notes", default=""); s.add_argument("--link", nargs="+", action="extend")
    s = mk("dismiss", cmd_dismiss, help="dismiss a paper")
    s.add_argument("id"); s.add_argument("--reason", required=True)
    s = mk("cite", cmd_cite, help="cite a paper in a project")
    s.add_argument("id"); s.add_argument("--project", required=True); s.add_argument("--bibkey")
    s = mk("link", cmd_link, help="link a paper to opaque refs")
    s.add_argument("id"); s.add_argument("refs", nargs="+"); s.add_argument("--project")
    s = mk("show", cmd_show, help="show a work, aliases and event history")
    s.add_argument("id")
    s = mk("import-bib", cmd_import_bib, help="import a .bib (and manifest) into a project")
    s.add_argument("file"); s.add_argument("--project", required=True)
    s.add_argument("--manifest")
    s = mk("bib", cmd_bib, help="render a project's citations as BibTeX")
    s.add_argument("--project", required=True); s.add_argument("--out")
    s = mk("manifest", cmd_manifest, help="render a project's evidence manifest")
    s.add_argument("--project", required=True); s.add_argument("--out")
    mk("stats", cmd_stats, help="counts of works, aliases, events, and the funnel")
    mk("alias-check", cmd_alias_check,
       help="list url aliases that read as a DOI and conflict with another work, or name a "
            "DOI their work does not hold (read-only)")
    s = mk("fetch", cmd_fetch, help="query OpenAlex and arXiv for each topic and add the results",
           description="Query OpenAlex and arXiv for each topic and add the results. "
           "Exit status: 0 clean; 3 when any source failed or fell short (what was fetched is "
           "still written); 2 usage error. Skipped or dropped rows do not change it.")
    s.add_argument("--topics", required=True, help="JSON list of {name, why, openalex, arxiv}; "
                  + intake.ARXIV_GRAMMAR)
    s.add_argument("--since", help="YYYY-MM-DD (default: 7 days ago, UTC)")
    s.add_argument("--dry", action="store_true", help="fetch and report; write nothing")
    s = mk("snowball", cmd_snowball, help="citation-graph snowball from seed papers")
    s.add_argument("seeds", nargs="+"); s.add_argument("--depth", type=int, default=1)
    s.add_argument("--direction", choices=["forward", "backward", "both"], default="both")
    s.add_argument("--limit-per-hop", type=int, default=50, dest="limit_per_hop")
    s.add_argument("--top", type=int, default=30)
    tp = sub.add_parser("triage", help="export papers for a triage reader; import the verdicts")
    tsub = tp.add_subparsers(dest="triage_cmd", required=True)

    def mkt(name, fn, **kw):
        sp = tsub.add_parser(name, parents=[common], **kw)
        sp.set_defaults(fn=fn)
        return sp

    s = mkt("export", cmd_triage_export, help="untriaged papers discovered in a run, as JSONL")
    s.add_argument("--run", required=True, dest="target_run")
    s = mkt("import", cmd_triage_import, help="record triage verdicts (all or nothing)",
            description="Record triage verdicts (all or nothing). A rank must be unique per "
            "file, not across imports. A paper already triaged cannot be triaged again in this "
            "phase (export and import both refuse it): there is no re-triage path.")
    s.add_argument("file"); s.add_argument("--run", required=True, dest="target_run")
    s = mk("search", cmd_search, help="full-text search of titles, abstracts and your notes")
    s.add_argument("query")
    s.add_argument("--topic", help="only works discovered under this topic, or whose triage "
                   "topic it is")
    s.add_argument("--stage")
    s.add_argument("--limit", type=int, default=20)
    s = mk("backlog", cmd_backlog, help="on-target papers not yet read or dismissed")
    s.add_argument("--topic", help="only works whose triage topic is this (discovery topics "
                   "do not count)")
    s.add_argument("--limit", type=int, default=None)
    s = mk("surprise", cmd_surprise, help="draw a few backlog papers, spread over topics")
    s.add_argument("--n", type=int, default=3); s.add_argument("--seed", type=int)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    args.run = uuid.uuid4().hex[:12]
    conn = store.connect(args.db or default_db())
    try:
        return args.fn(args, conn) or 0
    except (CliError, store.IdentityConflict, resolve.ResolveError, ValueError) as e:
        conn.rollback()
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
