"""Alias normalisation. One paper can carry several ids; they must land on one work.

Identity contract (applied by `store.upsert_work`):
- doi, arxiv and openalex are STRONG aliases: each names one paper. Two records that share a
  strong alias are one paper; one record whose strong aliases sit on two different works is
  refused (`IdentityConflict`), nothing written. A strong alias also bridges two DOIs: an
  arXiv DOI and a publisher DOI that share the arXiv id are one work.
- url is a WEAK alias: a repo, a proceedings page or a project page can name several papers.
  A url never bridges two papers that each carry a strong id: they stay two works and the pair
  is recorded in `maybe_same`. A url still joins a record that has no strong id (a url-only
  entry that later gains a DOI stays one work; a url-only citation of a known paper joins it).
"""

import re
from urllib.parse import urlsplit

from bibtoolkit._openalex import WORK_ID_RE as _OPENALEX

SCHEMES = ("doi", "arxiv", "openalex", "url")

_DOI_PREFIX = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)
_ARXIV_ID = re.compile(r"(?<![\d.])(\d{4}\.\d{4,5})(?:v\d+)?(?![\d.]*\d)")
_ARXIV_URL = re.compile(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})(?:v\d+)?(?!\d)",
                        re.IGNORECASE)
_ARXIV_DOI = re.compile(r"^10\.48550/arxiv\.(\d{4}\.\d{4,5})(?:v\d+)?$", re.IGNORECASE)


def normalize(scheme: str, value: str) -> str:
    """Return the canonical form of one alias value, or '' if it is not valid."""
    v = (value or "").strip()
    if not v:
        return ""
    if scheme == "doi":
        d = _DOI_PREFIX.sub("", v).strip().lower()
        return d if d.startswith("10.") and "/" in d else ""
    if scheme == "arxiv":
        m = _ARXIV_URL.search(v) or _ARXIV_ID.search(v)
        return m.group(1) if m else ""
    if scheme == "openalex":
        m = _OPENALEX.search(v)
        return m.group(1) if m else ""
    if scheme == "url":
        # a bare site root names a site, not a paper: no alias
        if not urlsplit(v).path.strip("/"):
            return ""
        return v.rstrip("/")
    raise ValueError(f"unknown alias scheme: {scheme!r}")


def expand(scheme: str, value: str) -> list[tuple[str, str]]:
    """All aliases implied by one (scheme, value). An arXiv DOI also yields an arxiv alias."""
    norm = normalize(scheme, value)
    if not norm:
        return []
    out = [(scheme, norm)]
    if scheme == "doi":
        m = _ARXIV_DOI.match(norm)
        if m:
            out.append(("arxiv", m.group(1)))
    return out


def aliases_of_record(record: dict) -> list[tuple[str, str]]:
    """Every alias of an incoming record (keys: doi, arxiv, openalex, url), deduplicated."""
    seen: list[tuple[str, str]] = []
    for scheme in SCHEMES:
        for a in expand(scheme, record.get(scheme) or ""):
            if a not in seen:
                seen.append(a)
    return seen


def classify(raw: str) -> list[tuple[str, str]]:
    """Aliases denoted by a user-supplied id string (any accepted form). [] if unrecognised."""
    s = (raw or "").strip()
    if not s:
        return []
    if _OPENALEX.search(s):
        return expand("openalex", s)
    if _ARXIV_URL.search(s) or re.match(r"^arxiv:", s, re.IGNORECASE) or \
            re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", s):
        return expand("arxiv", s)
    d = _DOI_PREFIX.sub("", s).strip()
    if d.startswith("10."):
        return expand("doi", d)
    if re.match(r"^https?://", s, re.IGNORECASE):
        return expand("url", s)
    return []


def normalize_title(title: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).split())
