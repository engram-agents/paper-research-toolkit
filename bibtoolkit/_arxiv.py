"""arxiv API client — minimal metadata fetcher.

API: https://export.arxiv.org/api/query (Atom XML, no auth, generous rate limits).

We only support the metadata we need for BibTeX entries: id, title, authors,
abstract, primary category, published date, updated date, comment field
(often contains journal-ref hints).
"""

import re
import time
import xml.etree.ElementTree as ET
from typing import Optional

import requests

from . import _config

_BASE = "https://export.arxiv.org/api/query"

_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
}


_ARXIV_ID_RE = re.compile(r"(\d{4}\.\d{4,5})(?:v\d+)?")

# arXiv asks for one request every 3 seconds.
_MIN_INTERVAL_SEC = 3.0
_last_call_at: float = 0.0


def _throttle() -> None:
    global _last_call_at
    elapsed = time.monotonic() - _last_call_at
    if elapsed < _MIN_INTERVAL_SEC:
        time.sleep(_MIN_INTERVAL_SEC - elapsed)
    _last_call_at = time.monotonic()


def normalize_arxiv_id(raw: str) -> Optional[str]:
    """Extract a bare arxiv ID from any of: ID, URL, vN-suffixed form."""
    m = _ARXIV_ID_RE.search(raw)
    return m.group(1) if m else None


def _root(body: str):
    """Parse an Atom response body to its root element, or None if it is not parseable XML.

    arxiv returns plain-text "Rate exceeded." (not XML) when throttling. Detect non-XML
    responses early so callers get a useful error rather than a silent "no entry."
    """
    if not body.lstrip().startswith("<"):
        raise RuntimeError(
            f"arxiv API non-XML response (likely rate limit / throttle): "
            f"{body[:120]!r}"
        )
    try:
        return ET.fromstring(body)
    except ET.ParseError:
        return None


def _parse_entry(entry, arxiv_id: str) -> dict:
    """The one parser for an Atom <entry>: the dict `fetch_metadata` and `search` return."""
    title_el = entry.find("atom:title", _NS)
    summary_el = entry.find("atom:summary", _NS)
    published_el = entry.find("atom:published", _NS)
    updated_el = entry.find("atom:updated", _NS)
    comment_el = entry.find("arxiv:comment", _NS)
    primary_cat_el = entry.find("arxiv:primary_category", _NS)
    authors = [
        (a.find("atom:name", _NS).text or "").strip()
        for a in entry.findall("atom:author", _NS)
        if a.find("atom:name", _NS) is not None
    ]
    return {
        "arxiv_id": arxiv_id,
        "title": (title_el.text or "").strip() if title_el is not None else "",
        "authors": authors,
        "abstract": (summary_el.text or "").strip() if summary_el is not None else "",
        "primary_category": (
            (primary_cat_el.get("term") or "") if primary_cat_el is not None else ""
        ),
        "published": (
            (published_el.text or "")[:10] if published_el is not None else ""
        ),
        "updated": (
            (updated_el.text or "")[:10] if updated_el is not None else ""
        ),
        "comment": (comment_el.text or "").strip() if comment_el is not None else "",
    }


def fetch_metadata(arxiv_id: str) -> Optional[dict]:
    """Fetch metadata for a single arxiv ID. Returns dict or None on miss.

    Returned dict keys: arxiv_id, title, authors (list[str]), abstract,
    primary_category, published (YYYY-MM-DD), updated (YYYY-MM-DD), comment.
    """
    bare = normalize_arxiv_id(arxiv_id)
    if not bare:
        return None
    headers = {"User-Agent": _config.user_agent()}
    params = {"id_list": bare}
    _throttle()
    try:
        resp = requests.get(_BASE, params=params, headers=headers, timeout=30)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    root = _root(resp.text or "")
    if root is None:
        return None
    entry = root.find("atom:entry", _NS)
    if entry is None:
        return None
    return _parse_entry(entry, bare)


def search(query: str, max_results: int = 40) -> list[dict]:
    """Search arXiv (newest submissions first). Returns the `fetch_metadata` dict per entry.

    `query` is an arXiv `search_query` string (e.g. `all:"agent memory"`). Entries whose id is
    not a new-style `YYMM.NNNNN` id are skipped. Raises RuntimeError on a network error, a
    non-200 status or a throttled (non-XML) response: a silent empty list would read as
    "nothing new".
    """
    headers = {"User-Agent": _config.user_agent()}
    params = {"search_query": query, "max_results": max_results,
              "sortBy": "submittedDate", "sortOrder": "descending"}
    _throttle()
    try:
        resp = requests.get(_BASE, params=params, headers=headers, timeout=30)
    except requests.RequestException as e:
        raise RuntimeError(f"arxiv network error: {e}") from e
    if resp.status_code != 200:
        raise RuntimeError(f"arxiv API returned {resp.status_code}")
    root = _root(resp.text or "")
    if root is None:
        raise RuntimeError("arxiv API returned unparseable XML")
    out = []
    for entry in root.findall("atom:entry", _NS):
        id_el = entry.find("atom:id", _NS)
        bare = normalize_arxiv_id((id_el.text or "") if id_el is not None else "")
        if bare:
            out.append(_parse_entry(entry, bare))
    return out
