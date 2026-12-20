"""Helpers for the phase 2 research-index tests: store seeding and faked API payloads."""

import io
import itertools
import json
from contextlib import redirect_stderr, redirect_stdout

import pytest

from research_index import cli, store

_counter = itertools.count(1)


def run_cli(*argv):
    """Run `ri` in-process. Returns (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.main([str(a) for a in argv])
    return rc, out.getvalue(), err.getvalue()


def help_text(*argv):
    """The `--help` output of `ri <argv>`, whitespace collapsed to single spaces."""
    out = io.StringIO()
    with redirect_stdout(out), pytest.raises(SystemExit):
        cli.main([*map(str, argv), "--help"])
    return " ".join(out.getvalue().split())


def run_json(*argv):
    rc, out, err = run_cli(*argv, "--json")
    assert rc == 0, err
    return json.loads(out)


def add_work(conn, title, date="2026-01-01", abstract="", topics=None, run="R0",
             source="fetch", doi=None, **rec):
    """Insert a work plus one discovered event. Commits. Returns work_id."""
    n = next(_counter)
    record = {"title": title, "doi": doi or f"10.1/t{n}", "date": date,
              "year": date[:4], "abstract": abstract, "url": f"https://example.org/p{n}"}
    record.update(rec)
    wid = store.upsert_work(conn, record)
    data = {"source": source}
    if topics is not None:
        data["topics"] = topics
    store.add_event(conn, wid, "discovered", data, "t", run)
    conn.commit()
    return wid


def triage(conn, wid, on_target=True, rank=None, why="", topic="T", by="reader", run="TR"):
    store.add_event(conn, wid, "triaged",
                    {"on_target": on_target, "rank": rank, "why": why, "topic": topic}, by, run)
    conn.commit()


def read(conn, wid, notes=""):
    store.add_event(conn, wid, "read", {"depth": "full", "notes": notes}, "t", "RR")
    conn.commit()


def dismiss(conn, wid):
    store.add_event(conn, wid, "dismissed", {"reason": "no"}, "t", "RD")
    conn.commit()


def counts(conn):
    return (conn.execute("SELECT COUNT(*) FROM works").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])


# ---- faked API payloads ----

def oa_work(n, title, doi=None, date="2026-01-10", words=("alpha", "beta"), **extra):
    w = {"id": f"https://openalex.org/W{n}", "title": title,
         "ids": {"doi": f"https://doi.org/{doi}"} if doi else {},
         "publication_year": int(date[:4]), "publication_date": date,
         "abstract_inverted_index": {wd: [i] for i, wd in enumerate(words)},
         "primary_location": {"landing_page_url": f"https://example.org/oa{n}",
                              "source": {"display_name": "Venue"}},
         "authorships": [{"author": {"display_name": "Ann A"}}], "cited_by_count": 3}
    w.update(extra)
    return w


def arxiv_meta(aid, title, published="2026-01-12", abstract="gamma delta"):
    return {"arxiv_id": aid, "title": title, "authors": ["Bob B"], "abstract": abstract,
            "primary_category": "cs.AI", "published": published, "updated": published,
            "comment": ""}
