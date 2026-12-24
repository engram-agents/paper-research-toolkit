"""arxiv API client — minimal metadata fetcher.

API: https://export.arxiv.org/api/query (Atom XML, no auth, generous rate limits).

We only support the metadata we need for BibTeX entries: id, title, authors,
abstract, primary category, published date, updated date, comment field
(often contains journal-ref hints).
"""

import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlsplit

import requests

from . import _config, aliases

_BASE = "https://export.arxiv.org/api/query"

_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
}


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
    """Extract a bare arxiv ID from any of: ID, URL, vN-suffixed form. None on a miss.

    For a value already known to be an arXiv id (`aliases.normalize("arxiv", ...)`): it does not
    check what surrounds the id. To ask whether a string names an arXiv paper, use
    `aliases.classify`."""
    return aliases.normalize("arxiv", raw) or None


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


def _error_message(root) -> Optional[str]:
    """The message of an arXiv error feed, or None when `root` is not one. arXiv reports a bad
    request as a feed with an entry whose `<id>` is the errors URL and whose `<summary>` is the
    message; it is never a paper. The id is parsed as a URL and only its PATH is compared (with a
    trailing "/" removed, it must end `/api/errors`), so a fragment or query string, as in
    `https://arxiv.org/api/errors#start_must_be_an_integer`, is ignored."""
    for entry in root.findall("atom:entry", _NS):
        id_el = entry.find("atom:id", _NS)
        if id_el is None:
            continue
        try:
            path = urlsplit((id_el.text or "").strip()).path
        except ValueError:    # not readable as a url, so not the errors url
            continue
        if path.rstrip("/").endswith("/api/errors"):
            summary_el = entry.find("atom:summary", _NS)
            return ((summary_el.text or "").strip() if summary_el is not None else "") or "no message"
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
    if root is None or _error_message(root) is not None:
        return None
    entry = root.find("atom:entry", _NS)
    if entry is None:
        return None
    return _parse_entry(entry, bare)


# `search` reads this many entries per request, at most this many requests.
ARXIV_PAGE_SIZE = 40
ARXIV_MAX_PAGES = 5

DROP_OLD_STYLE_ID = "old-style id"
DROP_NO_DATE = "no published date"


@dataclass
class SearchResult:
    """What `search` read. `entries` are `fetch_metadata` dicts, newest first, and include any
    entry dated before `since` (the entry that ended the walk). `dropped` counts, by reason,
    entries that could not be used. `read` counts every entry the feed returned. `truncated` is
    True when the page cap stopped the walk with nothing older than `since` seen: more entries
    in the window may exist. `short` is set (to {"start", "got", "total"}) when a page came back
    shorter than `page_size`, `since` was given, nothing older than `since` was seen and the
    feed's own `opensearch:totalResults` does not say the walk reached its end (`total` is None
    when the feed gave none or not an integer): the read may be short."""
    entries: list = field(default_factory=list)
    dropped: dict = field(default_factory=dict)
    read: int = 0
    pages: int = 0
    truncated: bool = False
    short: Optional[dict] = None


_OPENSEARCH_TOTAL = "{http://a9.com/-/spec/opensearch/1.1/}totalResults"


def _page(query: str, start: int, size: int) -> tuple[list[dict], int, int, Optional[int]]:
    """One request. Returns (usable entries, entries dropped for an old-style id, raw entry
    count, the feed's `opensearch:totalResults` or None when missing or not an integer). Raises RuntimeError on a network error, a non-200 status, a throttled (non-XML)
    response or an arXiv error feed (whatever the status; the message is carried): a silent
    empty list would read as "nothing new"."""
    headers = {"User-Agent": _config.user_agent()}
    params = {"search_query": query, "start": start, "max_results": size,
              "sortBy": "submittedDate", "sortOrder": "descending"}
    _throttle()
    try:
        resp = requests.get(_BASE, params=params, headers=headers, timeout=30)
    except requests.RequestException as e:
        raise RuntimeError(f"arxiv network error: {e}") from e
    if resp.status_code != 200:
        try:
            error = _error_message(_root(resp.text or ""))
        except (RuntimeError, AttributeError):    # a body that is not a feed: the status alone
            error = None
        raise RuntimeError(f"arxiv API returned {resp.status_code}"
                           + (f": {error}" if error is not None else ""))
    root = _root(resp.text or "")
    if root is None:
        raise RuntimeError("arxiv API returned unparseable XML")
    error = _error_message(root)
    if error is not None:
        raise RuntimeError(f"arxiv API error: {error}")
    out, old_style, raw = [], 0, 0
    for entry in root.findall("atom:entry", _NS):
        raw += 1
        id_el = entry.find("atom:id", _NS)
        bare = normalize_arxiv_id((id_el.text or "") if id_el is not None else "")
        if bare:
            out.append(_parse_entry(entry, bare))
        else:
            old_style += 1
    total_el = root.find(_OPENSEARCH_TOTAL)
    try:
        total = int((total_el.text or "").strip()) if total_el is not None else None
    except ValueError:
        total = None
    return out, old_style, raw, total


def search(query: str, since: Optional[str] = None, page_size: int = ARXIV_PAGE_SIZE,
           max_pages: int = ARXIV_MAX_PAGES) -> SearchResult:
    """Search arXiv, newest submissions first, page by page (`start` = 0, page_size, ...).

    `query` is an arXiv `search_query` string (e.g. `all:"agent memory"`). The walk ends when a
    page holds an entry published before `since` (YYYY-MM-DD), when a page is shorter than
    `page_size`, or after `max_pages` pages; in the last case with no older entry seen,
    `truncated` is set, unless the last page's feed total shows the read reached the end
    (`start + got >= total`). A short page with `since` given and nothing older seen ends the walk as
    complete only when the feed's total says so (`start + got >= total`); otherwise `short` is set. Entries without a new-style `YYMM.NNNNN` id or without a `published`
    date are counted in `dropped`, not returned. Each request waits for `_throttle`.
    Raises RuntimeError as `_page` does.
    """
    res = SearchResult()
    complete = False
    for page in range(max_pages):
        entries, old_style, raw, total = _page(query, page * page_size, page_size)
        res.pages += 1
        res.read += raw
        if old_style:
            res.dropped[DROP_OLD_STYLE_ID] = res.dropped.get(DROP_OLD_STYLE_ID, 0) + old_style
        older = False
        for m in entries:
            if not m["published"]:
                res.dropped[DROP_NO_DATE] = res.dropped.get(DROP_NO_DATE, 0) + 1
                continue
            res.entries.append(m)
            older = older or bool(since and m["published"] < since)
        if older:
            return res
        start = page * page_size
        if raw < page_size:
            if since and not (total is not None and start + raw >= total):
                res.short = {"start": start, "got": raw, "total": total}
            return res
        complete = total is not None and start + raw >= total
    res.truncated = not complete
    return res
