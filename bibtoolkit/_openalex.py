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

from . import _config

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


_ARXIV_ID_RE = re.compile(r"^(\d{4}\.\d{4,5})(?:v\d+)?$")
_DOI_RE = re.compile(r"^10\.\d{4,9}/[\w.()/:-]+$", re.IGNORECASE)
# The `arxiv:` and `doi:` prefixes, spelled as `research_index.identity` spells them
# (`classify` and `_DOI_PREFIX` there); tests/test_openalex_work_id.py checks they agree.
_ARXIV_PREFIX_RE = re.compile(r"^arxiv:", re.IGNORECASE)
_ARXIV_ID_ANYWHERE_RE = re.compile(r"(?<![\d.])(\d{4}\.\d{4,5})(?:v\d+)?(?![\d.]*\d)")
_DOI_PREFIX_RE = re.compile(r"^doi:\s*(.*)$", re.IGNORECASE | re.DOTALL)


def normalize_seed(seed: str) -> str:
    """Convert a user-supplied seed into an OpenAlex /works/{id} URL.

    Accepts every form `research_index.identity.classify` reads as a doi, arxiv or openalex id:
      - OpenAlex Work IDs:   W2741809807
      - OpenAlex work URLs:  https://openalex.org/W2741809807 (http too; the host must be
                             exactly openalex.org, see `WORK_ID_RE`)
      - arxiv IDs:           2501.13956 (with optional v1 suffix)
      - arxiv URLs:          https://arxiv.org/abs/2501.13956 etc.
      - arxiv prefix:        arxiv:2501.13956 (any case, optional space after the colon)
      - DOIs:                10.1234/xyz
      - DOI URLs:            https://doi.org/10.1234/xyz
      - DOI prefix:          doi:10.1234/xyz (any case, optional space after the colon)
    """
    s = seed.strip()
    # OpenAlex Work ID, bare or as an openalex.org url
    m = WORK_ID_RE.match(s)
    if m:
        return f"{_BASE}/works/{m.group(1)}"
    # arxiv URL → extract ID
    m = re.search(r"arxiv\.org/(?:abs|html|pdf)/(\d{4}\.\d{4,5})", s)
    if m:
        return f"{_BASE}/works/https://arxiv.org/abs/{m.group(1)}"
    # bare arxiv ID
    if _ARXIV_ID_RE.match(s):
        # Strip vN suffix
        bare = _ARXIV_ID_RE.match(s).group(1)
        return f"{_BASE}/works/https://arxiv.org/abs/{bare}"
    # `arxiv:` prefix: the id is searched for anywhere in the string, as `classify` does
    if _ARXIV_PREFIX_RE.match(s):
        m = _ARXIV_ID_ANYWHERE_RE.search(s)
        if m:
            return f"{_BASE}/works/https://arxiv.org/abs/{m.group(1)}"
    # `doi:` prefix: what follows (after optional whitespace) must start with 10.
    m = _DOI_PREFIX_RE.match(s)
    if m and m.group(1).strip().startswith("10."):
        return f"{_BASE}/works/https://doi.org/{m.group(1).strip()}"
    # DOI URL → DOI
    m = re.search(r"doi\.org/(.+)$", s, re.IGNORECASE)
    if m:
        return f"{_BASE}/works/https://doi.org/{m.group(1)}"
    # Bare DOI
    if _DOI_RE.match(s):
        return f"{_BASE}/works/https://doi.org/{s}"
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


# An OpenAlex work id, anchored at the start of the string: `W` and digits (`W123`), optionally
# preceded by exactly `https://openalex.org/` or `http://openalex.org/`, then optional
# trailing whitespace. Any other prefix or host is refused. `research_index.identity` uses
# this same object for the `openalex` alias.
WORK_ID_RE = re.compile(r"^(?:https?://openalex\.org/)?(W\d+)\s*$")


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
        # Try to extract arxiv ID from the source URL
        m = re.search(r"arxiv\.org/abs/(\d{4}\.\d{4,5})", landing)
        if m:
            arxiv_id = m.group(1)
    if not arxiv_id:
        # Sometimes the ID lives in ids.arxiv
        m = re.search(r"(\d{4}\.\d{4,5})", _str(ids.get("arxiv")))
        if m:
            arxiv_id = m.group(1)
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
