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
_OPENALEX_WORK_RE = re.compile(r"^W\d+$")
_DOI_RE = re.compile(r"^10\.\d{4,9}/[\w.()/:-]+$", re.IGNORECASE)


def normalize_seed(seed: str) -> str:
    """Convert a user-supplied seed into an OpenAlex /works/{id} URL.

    Accepts:
      - OpenAlex Work IDs:   W2741809807
      - arxiv IDs:           2501.13956 (with optional v1 suffix)
      - arxiv URLs:          https://arxiv.org/abs/2501.13956 etc.
      - DOIs:                10.1234/xyz
      - DOI URLs:            https://doi.org/10.1234/xyz
    """
    s = seed.strip()
    # OpenAlex Work ID
    if _OPENALEX_WORK_RE.match(s):
        return f"{_BASE}/works/{s}"
    # arxiv URL → extract ID
    m = re.search(r"arxiv\.org/(?:abs|html|pdf)/(\d{4}\.\d{4,5})", s)
    if m:
        return f"{_BASE}/works/https://arxiv.org/abs/{m.group(1)}"
    # bare arxiv ID
    if _ARXIV_ID_RE.match(s):
        # Strip vN suffix
        bare = _ARXIV_ID_RE.match(s).group(1)
        return f"{_BASE}/works/https://arxiv.org/abs/{bare}"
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
    """Fetch a single OpenAlex Work by arxiv ID, DOI, or OpenAlex ID."""
    url = normalize_seed(seed)
    return _get_json(url)


def _reconstruct_abstract(inverted_index: Optional[dict]) -> str:
    """OpenAlex serves abstracts as inverted indices ({word: [pos, ...]}).

    Reconstruct the abstract as a plain string for embedding/display.
    Returns empty string if the index is missing or empty.
    """
    if not inverted_index:
        return ""
    positions: list[tuple[int, str]] = []
    for word, idx_list in inverted_index.items():
        if not isinstance(idx_list, list):
            continue
        for pos in idx_list:
            if isinstance(pos, int):
                positions.append((pos, word))
    if not positions:
        return ""
    positions.sort(key=lambda p: p[0])
    return " ".join(word for _, word in positions)


def work_summary(work: dict) -> dict:
    """Extract a compact summary dict from an OpenAlex Work response.

    Note: every `.get("primary_location", {})` use must guard for the API
    returning `primary_location: null` — the default-empty-dict argument to
    `.get()` only catches MISSING keys, not present-but-None values.
    """
    ids = work.get("ids") or {}
    primary_location = work.get("primary_location") or {}
    primary_source = primary_location.get("source") or {}
    arxiv_id = ""
    if primary_source.get("display_name", "").lower() == "arxiv":
        # Try to extract arxiv ID from the source URL
        url = primary_location.get("landing_page_url") or ""
        m = re.search(r"arxiv\.org/abs/(\d{4}\.\d{4,5})", url)
        if m:
            arxiv_id = m.group(1)
    if not arxiv_id:
        # Sometimes the ID lives in ids.arxiv
        arxiv_url = ids.get("arxiv") or ""
        m = re.search(r"(\d{4}\.\d{4,5})", arxiv_url) if arxiv_url else None
        if m:
            arxiv_id = m.group(1)
    return {
        "openalex_id": (work.get("id") or "").rsplit("/", 1)[-1],  # e.g. W12345
        "doi": (ids.get("doi") or "").replace("https://doi.org/", ""),
        "arxiv_id": arxiv_id,
        "title": work.get("title") or "",
        "abstract": _reconstruct_abstract(work.get("abstract_inverted_index")),
        "year": work.get("publication_year"),
        "authors": [
            (a.get("author") or {}).get("display_name", "")
            for a in (work.get("authorships") or [])
        ],
        "cited_by_count": work.get("cited_by_count") or 0,
        "venue": primary_source.get("display_name", ""),
        "openalex_url": work.get("id") or "",
        "landing_page": primary_location.get("landing_page_url") or "",
    }


# ── Citation graph traversal ──────────────────────────────────────────────


def referenced_works(work: dict) -> list[str]:
    """Return list of OpenAlex Work IDs that this work CITES (backward)."""
    return list(work.get("referenced_works") or [])


def cited_by(work_id: str, max_results: int = 200) -> Iterator[dict]:
    """Yield Work summaries for papers that cite `work_id` (forward).

    work_id format: 'W12345' or full URL.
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
        data = _get_json(f"{_BASE}/works", params=params)
        results = data.get("results", [])
        if not results:
            break
        for w in results:
            yield work_summary(w)
            fetched += 1
            if fetched >= max_results:
                return
        cursor = data.get("meta", {}).get("next_cursor")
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
        data = _get_json(f"{_BASE}/works", params=params)
        out.extend(data.get("results", []))
    return out
