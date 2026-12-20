"""arxiv API client — minimal metadata fetcher.

API: https://export.arxiv.org/api/query (Atom XML, no auth, generous rate limits).

We only support the metadata we need for BibTeX entries: id, title, authors,
abstract, primary category, published date, updated date, comment field
(often contains journal-ref hints).
"""

import re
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


def normalize_arxiv_id(raw: str) -> Optional[str]:
    """Extract a bare arxiv ID from any of: ID, URL, vN-suffixed form."""
    m = _ARXIV_ID_RE.search(raw)
    return m.group(1) if m else None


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
    try:
        resp = requests.get(_BASE, params=params, headers=headers, timeout=30)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    body = resp.text or ""
    # arxiv returns plain-text "Rate exceeded." (not XML) when throttling.
    # Detect non-XML responses early so callers get a useful error rather
    # than a silent "no entry."
    if not body.lstrip().startswith("<"):
        raise RuntimeError(
            f"arxiv API non-XML response (likely rate limit / throttle): "
            f"{body[:120]!r}"
        )
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return None
    entry = root.find("atom:entry", _NS)
    if entry is None:
        return None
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
        "arxiv_id": bare,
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
