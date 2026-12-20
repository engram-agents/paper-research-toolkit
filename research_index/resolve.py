"""Metadata resolution through the bibtoolkit clients (one copy of each client)."""

from bibtoolkit import _arxiv, _openalex

from . import identity


class ResolveError(Exception):
    pass


def resolve(raw: str) -> dict:
    """Turn an arXiv id / DOI / OpenAlex id / url into a work record (upsert_work input)."""
    aliases = identity.classify(raw)
    schemes = {s: v for s, v in aliases}
    if "arxiv" in schemes:
        try:
            meta = _arxiv.fetch_metadata(schemes["arxiv"])
        except RuntimeError as e:
            raise ResolveError(f"arxiv fetch failed: {e}") from e
        if not meta:
            raise ResolveError(f"arxiv API returned no entry for {schemes['arxiv']}")
        pub = meta.get("published") or ""
        return {"arxiv": meta["arxiv_id"], "title": meta.get("title", ""),
                "authors": meta.get("authors", []), "year": pub[:4], "date": pub,
                "abstract": meta.get("abstract", ""), "type": "preprint",
                "url": f"https://arxiv.org/abs/{meta['arxiv_id']}"}
    if "doi" in schemes or "openalex" in schemes:
        seed = schemes.get("openalex") or schemes["doi"]
        try:
            work = _openalex.fetch_work(seed)
        except _openalex.OpenAlexError as e:
            raise ResolveError(str(e)) from e
        if not _openalex.has_work_id(work):
            raise ResolveError(f"OpenAlex returned a work without an OpenAlex work id for {raw!r}")
        summary = _openalex.work_summary(work)
        year = summary.get("year")
        return {"openalex": summary.get("openalex_id", ""), "doi": summary.get("doi", ""),
                "arxiv": summary.get("arxiv_id", ""), "title": summary.get("title", ""),
                "authors": summary.get("authors", []), "year": str(year) if year else "",
                "abstract": summary.get("abstract", ""), "venue": summary.get("venue", ""),
                "url": summary.get("landing_page") or summary.get("openalex_url", "")}
    raise ResolveError(f"cannot resolve {raw!r}: give an arXiv id, DOI or OpenAlex id")
