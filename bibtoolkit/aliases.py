"""The alias grammar: how an id string, in any accepted form, becomes a canonical alias.

One paper can be named by a DOI, an arXiv id, an OpenAlex work id or a url, each in several
spellings. This module is the single home of the rules that read them: `classify` (a
user-supplied id string), `normalize` and `expand` (one alias value). `research_index.identity`
applies the aliases to the index and re-exports these names; `bibtoolkit._openalex.normalize_seed`
is built on `classify`, so the index and the traversal read a seed with one grammar.

Every pattern here is `re.ASCII`: without it `re.IGNORECASE` matches a few non-ASCII characters
as `i`, `s` and `k`, and the digit class matches non-ASCII digits.

This module imports nothing from `bibtoolkit` or `research_index`, so both can import it.
"""

import re
from urllib.parse import urlsplit

SCHEMES = ("doi", "arxiv", "openalex", "url")

# What a refusal shows a user who gave a string that names no paper.
ACCEPTED_FORMS = ("Give an arXiv id as 2501.13956 or arxiv:2501.13956, an arXiv link "
                  "(https://arxiv.org/abs/2501.13956), a DOI (10.1234/xyz) or DOI link "
                  "(https://doi.org/10.1234/xyz), or an OpenAlex id as W123.")

# A DOI link (scheme optional; the host exactly doi.org, dx.doi.org or www.doi.org) or `doi:`.
_DOI_PREFIX = re.compile(r"^(?:(?:https?://)?(?:dx\.|www\.)?doi\.org/|doi:\s*)",
                         re.IGNORECASE | re.ASCII)
_ARXIV_ID = re.compile(r"(?<![\d.])(\d{4}\.\d{4,5})(?:v\d+)?(?![\d.]*\d)", re.ASCII)
# An arXiv link, anchored at the start: an optional `http(s)://`, one of the listed arXiv hosts
# exactly, `/abs/`, `/pdf/` or `/html/`, then the id. One named exception: an archived copy of the
# paper's page counts as the paper, so the whole may follow one web archive prefix,
# `http(s)://web.archive.org/web/<one path segment>/` (its scheme is required).
_ARXIV_URL = re.compile(
    r"^(?:https?://web\.archive\.org/web/[^/?#]+/)?"
    r"(?:https?://)?"
    r"(?:(?:www\.|export\.|browse\.)?arxiv\.org|ar5iv\.labs\.arxiv\.org)"
    r"/(?:abs|pdf|html)/(\d{4}\.\d{4,5})(?:v\d+)?(?!\d)",
    re.IGNORECASE | re.ASCII)
_ARXIV_DOI = re.compile(r"^10\.48550/arxiv\.(\d{4}\.\d{4,5})(?:v\d+)?$",
                        re.IGNORECASE | re.ASCII)


# An OpenAlex work id, anchored at the start of the string: `W` and digits (`W123`), optionally
# preceded by exactly `https://openalex.org/` or `http://openalex.org/`, then optional
# trailing whitespace. Any other prefix or host is refused. `aliases` uses this same object for the
# `openalex` alias, and `bibtoolkit._openalex` re-exports it.
WORK_ID_RE = re.compile(r"^(?:https?://openalex\.org/)?(W\d+)\s*$", re.ASCII)


def _strip_doi_prefix(text: str) -> str:
    """`text` without its DOI prefix. What followed a link also loses its trailing slashes
    (they belong to the url); a bare DOI and a `doi:` one are kept as written."""
    m = _DOI_PREFIX.match(text)
    if not m:
        return text
    rest = text[m.end():]
    return rest if m.group().lower().startswith("doi:") else rest.rstrip("/")


def arxiv_link_id(text: str) -> str:
    """The arXiv id when `text` is an arXiv link (`_ARXIV_URL`), else "". A bare id, an
    `arxiv:` prefix and an arXiv DOI are not links."""
    m = _ARXIV_URL.match(text)
    return m.group(1) if m else ""


def normalize(scheme: str, value: str) -> str:
    """Return the canonical form of one alias value, or '' if it is not valid."""
    v = (value or "").strip()
    if not v:
        return ""
    if scheme == "doi":
        d = _strip_doi_prefix(v).strip().lower()
        return d if d.startswith("10.") and "/" in d else ""
    if scheme == "arxiv":
        m = _ARXIV_URL.search(v) or _ARXIV_ID.search(v)
        return m.group(1) if m else ""
    if scheme == "openalex":
        m = WORK_ID_RE.search(v)
        return m.group(1) if m else ""
    if scheme == "url":
        try:
            path = urlsplit(v).path
        except ValueError:    # not readable as a url, e.g. an unclosed "[": not valid
            return ""
        # a bare site root names a site, not a paper: no alias
        if not path.strip("/"):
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


def classify(raw: str) -> list[tuple[str, str]]:
    """Aliases denoted by a user-supplied id string (any accepted form). [] if unrecognised."""
    s = (raw or "").strip()
    if not s:
        return []
    if WORK_ID_RE.search(s):
        return expand("openalex", s)
    if _ARXIV_URL.search(s) or re.match(r"^arxiv:", s, re.IGNORECASE | re.ASCII) or \
            re.fullmatch(r"\d{4}\.\d{4,5}(?:v\d+)?", s, re.ASCII):
        return expand("arxiv", s)
    d = _strip_doi_prefix(s).strip()
    if d.startswith("10."):
        return expand("doi", d)
    if re.match(r"^https?://", s, re.IGNORECASE | re.ASCII):
        return expand("url", s)
    return []
