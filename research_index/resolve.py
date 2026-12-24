"""Metadata resolution through the bibtoolkit clients (one copy of each client)."""

from bibtoolkit import _arxiv, _openalex
from bibtoolkit.aliases import ACCEPTED_FORMS

from . import identity


class ResolveError(Exception):
    pass


def record_from_arxiv(meta: dict) -> dict:
    """The `upsert_work` input for one arXiv metadata dict (`_arxiv.fetch_metadata` shape)."""
    pub = meta.get("published") or ""
    return {"arxiv": meta["arxiv_id"], "title": meta.get("title", ""),
            "authors": meta.get("authors", []), "year": pub[:4], "date": pub,
            "abstract": meta.get("abstract", ""), "type": "preprint",
            "url": f"https://arxiv.org/abs/{meta['arxiv_id']}"}


def record_from_summary(summary: dict) -> dict:
    """The `upsert_work` input for one `_openalex.work_summary` dict (snowball candidates
    are summaries already)."""
    year = summary.get("year")
    return {"openalex": summary.get("openalex_id", ""), "doi": summary.get("doi", ""),
            "arxiv": summary.get("arxiv_id", ""), "title": summary.get("title", ""),
            "authors": summary.get("authors", []), "year": str(year) if year else "",
            "date": summary.get("publication_date", ""),
            "abstract": summary.get("abstract", ""), "venue": summary.get("venue", ""),
            "url": summary.get("landing_page") or summary.get("openalex_url", "")}


def record_from_openalex(work: dict) -> dict:
    """The `upsert_work` input for one raw OpenAlex Work (parsed by `work_summary` only)."""
    return record_from_summary(_openalex.work_summary(work))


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
        return record_from_arxiv(meta)
    if "doi" in schemes or "openalex" in schemes:
        seed = schemes.get("openalex") or schemes["doi"]
        try:
            work = _openalex.fetch_work(seed)
        except _openalex.OpenAlexError as e:
            raise ResolveError(str(e)) from e
        if not _openalex.has_work_id(work):
            raise ResolveError(f"OpenAlex returned a work without an OpenAlex work id for {raw!r}")
        return record_from_openalex(work)
    raise ResolveError(f"cannot resolve {raw!r}. {ACCEPTED_FORMS}")
