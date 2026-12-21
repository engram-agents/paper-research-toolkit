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

# The alias grammar lives in `bibtoolkit.aliases` (one home, shared with the seed reader of
# `bibtoolkit._openalex`); these are its names, re-exported unchanged.
from bibtoolkit.aliases import (  # noqa: F401
    SCHEMES, WORK_ID_RE as _OPENALEX, _ARXIV_DOI, _ARXIV_ID, _ARXIV_URL, _DOI_PREFIX,
    classify, expand, normalize,
)


def aliases_of_record(record: dict) -> list[tuple[str, str]]:
    """Every alias of an incoming record (keys: doi, arxiv, openalex, url), deduplicated."""
    seen: list[tuple[str, str]] = []
    for scheme in SCHEMES:
        for a in expand(scheme, record.get(scheme) or ""):
            if a not in seen:
                seen.append(a)
    return seen


def normalize_title(title: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).split())
