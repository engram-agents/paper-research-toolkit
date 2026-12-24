"""OpenAlex API client — fetch works, references, and citations.

API docs: https://docs.openalex.org/

OpenAlex is the canonical free citation graph (300M+ works, no auth).
- Anonymous: ~10 req/s shared bucket.
- Polite pool (mailto in User-Agent): priority queue, same rate but more
  reliable under load. Set OPENALEX_CONTACT_EMAIL.

This module exposes minimal primitives. Higher-level orchestration (BFS,
ranking) lives in snowball.py.
"""

import re
import time
import urllib.parse
from typing import Iterator, Optional

import requests

from . import _config, aliases
from .aliases import WORK_ID_RE  # the one work-id pattern; defined in `aliases`

_BASE = "https://api.openalex.org"
_PER_PAGE = 200  # OpenAlex maximum

# Polite throttle. OpenAlex documents 10 req/s; we run conservatively at ~7/s
# (143ms between calls) to leave headroom for retries + concurrent agents.
_MIN_INTERVAL_SEC = 0.15
_last_call_at: float = 0.0


class OpenAlexError(Exception):
    """API or network failure."""


def _throttle() -> None:
    global _last_call_at
    elapsed = time.monotonic() - _last_call_at
    if elapsed < _MIN_INTERVAL_SEC:
        time.sleep(_MIN_INTERVAL_SEC - elapsed)
    _last_call_at = time.monotonic()


def _get_json(url: str, params: Optional[dict] = None, timeout: int = 30) -> dict:
    _throttle()
    _config.warn_if_anonymous()
    headers = {"User-Agent": _config.user_agent()}
    try:
        resp = requests.get(url, params=params, headers=headers, timeout=timeout)
    except requests.RequestException as e:
        raise OpenAlexError(f"Network error: {e}") from e
    if resp.status_code >= 400:
        raise OpenAlexError(
            f"OpenAlex returned {resp.status_code} for {url}: "
            f"{resp.text[:200]}"
        )
    try:
        return resp.json()
    except ValueError as e:
        raise OpenAlexError(f"Non-JSON response from {url}: {e}") from e


# ── ID resolution ─────────────────────────────────────────────────────────


_DOI_UNSAFE = re.compile(r"[#?\s]")


def _quote_doi(doi: str) -> str:
    """Percent-encode the characters of a DOI that would change the request.

    `#` (a fragment, never sent), `?` (a query) and whitespace each make the URL name another
    identifier than the DOI. `%` is kept as written: a `%XX` in a DOI link is an escape (as in
    a browser, and as before this fix), and encoding it again would break the link. Every
    other character, `/` included, is kept: a
    live check (a real DOI with parentheses, `:`, `<`, `>` and `;`) resolved to one work id
    unencoded and fully encoded alike, so an ordinary DOI's URL stays as it was.
    """
    return _DOI_UNSAFE.sub(lambda m: urllib.parse.quote(m.group(), safe=""), doi)


def normalize_seed(seed: str) -> str:
    """Convert a user-supplied seed into an OpenAlex /works/{id} URL.

    Reads the seed with `aliases.classify`, the grammar the research index uses, and takes the
    first doi, arxiv or openalex alias it yields. So every form the index accepts as one of
    those ids is a seed:
      - OpenAlex Work IDs:   W2741809807
      - OpenAlex work URLs:  https://openalex.org/W2741809807 (http too; the host must be
                             exactly openalex.org, see `aliases.WORK_ID_RE`)
      - arxiv IDs:           2501.13956 (with optional v1 suffix)
      - arxiv URLs:          https://arxiv.org/abs/2501.13956 etc. (any case)
      - arxiv prefix:        arxiv:2501.13956 (any case, optional space after the colon)
      - DOIs:                10.1234/xyz
      - DOI links:           https://doi.org/10.1234/xyz (also dx.doi.org and www.doi.org;
                             http, https or no scheme)
      - DOI prefix:          doi:10.1234/xyz (any case, optional space after the colon)
    A DOI is lowercased, as the index stores it, and any `#`, `?` or whitespace in it is
    percent-encoded in the URL (`_quote_doi`). A seed with no doi, arxiv or openalex id
    (empty, free text, a url that names none) raises OpenAlexError.
    """
    for scheme, value in aliases.classify(seed):
        if scheme == "openalex":
            return f"{_BASE}/works/{value}"
        if scheme == "arxiv":
            return f"{_BASE}/works/https://arxiv.org/abs/{value}"
        if scheme == "doi":
            return f"{_BASE}/works/https://doi.org/{_quote_doi(value)}"
    raise OpenAlexError(
        f"Cannot resolve seed '{seed}' to OpenAlex. "
        "Provide an arxiv ID, DOI, or OpenAlex Work ID."
    )


# ── Single work fetch ─────────────────────────────────────────────────────


def fetch_work(seed: str) -> dict:
    """Fetch a single OpenAlex Work by any seed form `normalize_seed` accepts."""
    url = normalize_seed(seed)
    return _get_json(url)


def _dict(x) -> dict:
    """`x` if it is a dict, else {}: OpenAlex sends some keys as null, not absent."""
    return x if isinstance(x, dict) else {}


def has_work_id(w) -> bool:
    """True for a dict work whose `id` is a str naming an OpenAlex work (`WORK_ID_RE`).

    A work with any other id (null, empty, a root URL, free text) is not a work: callers key
    works by that id and derive the strong `openalex` alias from it.
    """
    return isinstance(w, dict) and isinstance(w.get("id"), str) \
        and WORK_ID_RE.search(w["id"]) is not None


def _str(x) -> str:
    """`x` if it is a str, else "" (a null or odd-typed value reads as empty)."""
    return x if isinstance(x, str) else ""


def _abstract_from_index(index) -> str:
    """Rebuild the abstract from OpenAlex's {word: [positions]} inverted index.

    Words come back in position order, one space apart; a word at two positions
    appears twice. A missing/null/odd index gives "". Entries whose value is not
    a list, and positions that are not ints, are skipped.
    """
    if not isinstance(index, dict):
        return ""
    placed = []
    for word, positions in index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and not isinstance(pos, bool):
                placed.append((pos, word))
    placed.sort(key=lambda t: t[0])
    return " ".join(w for _, w in placed)


def work_summary(work: dict) -> dict:
    """Extract a compact summary dict from an OpenAlex Work response.

    Safe when any key is missing OR present with a null value, at every level.
    String fields are always str; `year` is an int or None; `authors` holds only
    non-empty names.
    """
    work = _dict(work)
    ids = _dict(work.get("ids"))
    loc = _dict(work.get("primary_location"))
    source = _dict(loc.get("source"))
    landing = _str(loc.get("landing_page_url"))
    arxiv_id = ""
    if _str(source.get("display_name")).lower() == "arxiv":
        try:    # the landing page is any url: the link rule decides whether it is arXiv's
            arxiv_id = dict(aliases.classify(landing)).get("arxiv", "")
        except ValueError:    # `urlsplit` refuses a malformed url, e.g. an unclosed "["
            pass
    if not arxiv_id:
        # `ids.arxiv` is declared to be an arXiv id, so it is read leniently
        arxiv_id = aliases.normalize("arxiv", _str(ids.get("arxiv")))
    work_url = _str(work.get("id"))
    year = work.get("publication_year")
    count = work.get("cited_by_count")
    authors = []
    for a in work.get("authorships") if isinstance(work.get("authorships"), list) else []:
        name = _str(_dict(_dict(a).get("author")).get("display_name"))
        if name:
            authors.append(name)
    return {
        "openalex_id": work_url.rsplit("/", 1)[-1],  # e.g. W12345
        "doi": _str(ids.get("doi")).replace("https://doi.org/", ""),
        "arxiv_id": arxiv_id,
        "title": _str(work.get("title")),
        "abstract": _abstract_from_index(work.get("abstract_inverted_index")),
        "year": year if isinstance(year, int) and not isinstance(year, bool) else None,
        "authors": authors,
        "cited_by_count": count if isinstance(count, int) and not isinstance(count, bool) else 0,
        "venue": _str(source.get("display_name")),
        "publication_date": _str(work.get("publication_date")),
        "openalex_url": work_url,
        "landing_page": landing,
    }


# ── Search ────────────────────────────────────────────────────────────────


def search_works(filter_str: str, per_page: int = _PER_PAGE,
                 sort: str = "publication_date:desc") -> tuple[list[dict], int]:
    """One page of raw Work dicts matching an OpenAlex `filter`, plus `meta.count`.

    The count is the total the API holds for the filter: a caller compares it with the
    rows returned to see that a page was truncated. Callers parse rows with `work_summary`.
    Raises OpenAlexError when a 200 response has no `results` list (an error payload) or no
    `meta.count` that is a non-negative integer: that is a failure, not an empty result.
    """
    data = _dict(_get_json(f"{_BASE}/works", params={
        "filter": filter_str, "per-page": min(per_page, _PER_PAGE), "sort": sort}))
    results = data.get("results")
    if not isinstance(results, list):
        raise OpenAlexError(f"OpenAlex response has no results list: {str(data)[:200]}")
    count = _dict(data.get("meta")).get("count")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise OpenAlexError(f"OpenAlex response has no usable meta.count: {str(data)[:200]}")
    return [w for w in results if isinstance(w, dict)], count


# ── Citation graph traversal ──────────────────────────────────────────────


def referenced_works(work: dict) -> list[str]:
    """Return list of OpenAlex Work IDs that this work CITES (backward)."""
    refs = _dict(work).get("referenced_works")
    return [r for r in refs if isinstance(r, str) and r] if isinstance(refs, list) else []


def cited_by(work_id: str, max_results: int = 200) -> Iterator[dict]:
    """Yield Work summaries for papers that cite `work_id` (forward).

    work_id format: 'W12345' or full URL.

    `max_results` counts every fetched work, including works without an
    OpenAlex work id that are skipped, so a caller can receive fewer than `max_results` results.
    """
    if work_id.startswith("http"):
        # Extract just the W12345 part
        work_id = work_id.rsplit("/", 1)[-1]
    cursor = "*"
    fetched = 0
    while fetched < max_results:
        params = {
            "filter": f"cites:{work_id}",
            "per-page": min(_PER_PAGE, max_results - fetched),
            "cursor": cursor,
        }
        data = _dict(_get_json(f"{_BASE}/works", params=params))
        results = data.get("results")
        if not isinstance(results, list) or not results:
            break
        for w in results:
            fetched += 1
            if has_work_id(w):
                yield work_summary(w)
            if fetched >= max_results:
                return
        cursor = _dict(data.get("meta")).get("next_cursor")
        if not cursor:
            break


def fetch_works_batch(work_ids: list[str], chunk_size: int = 50) -> list[dict]:
    """Fetch multiple Works in one call using OpenAlex's filter syntax.

    work_ids: list of 'W12345' strings (or full URLs — we'll strip).
    Returns list of Work dicts (not summaries — caller calls work_summary).
    """
    out = []
    bare_ids = [w.rsplit("/", 1)[-1] for w in work_ids]
    for i in range(0, len(bare_ids), chunk_size):
        batch = bare_ids[i:i + chunk_size]
        params = {
            "filter": "ids.openalex:" + "|".join(batch),
            "per-page": chunk_size,
        }
        data = _dict(_get_json(f"{_BASE}/works", params=params))
        results = data.get("results")
        # Keep only dict works with an OpenAlex work id: callers index them by w["id"].
        out.extend(w for w in (results if isinstance(results, list) else [])
                   if has_work_id(w))
    return out
