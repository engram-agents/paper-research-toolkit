"""`ri` command line."""

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

from . import bibio, identity, resolve, store


def default_db() -> Path:
    home = os.environ.get("RESEARCH_INDEX_HOME") or str(Path.home() / ".research-index")
    return Path(home) / "index.db"


class CliError(Exception):
    pass


def _work(conn, raw) -> int:
    wid = store.find_work(conn, raw)
    if wid is None:
        raise CliError(f"no work matches {raw!r}; add it first with `ri add`")
    return wid


def _out(args, obj, text: str) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True) if args.json else text)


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
               "SELECT kind, COUNT(*) FROM events GROUP BY kind ORDER BY kind")}}
    _out(args, obj, f"works {obj['works']}\naliases {obj['aliases']}\n"
         f"maybe_same {obj['maybe_same']}\n" +
         "\n".join(f"events[{k}] {n}" for k, n in obj["events"].items()))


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
    mk("stats", cmd_stats, help="counts of works, aliases and events")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    args.run = uuid.uuid4().hex[:12]
    conn = store.connect(args.db or default_db())
    try:
        args.fn(args, conn)
        return 0
    except (CliError, store.IdentityConflict, resolve.ResolveError, ValueError) as e:
        conn.rollback()
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
