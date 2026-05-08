"""Embedding backend with three-mode fallback.

Modes (selected at construction time):
    1. external_http  — POST to an HTTP endpoint speaking the toolkit's
                        embedding protocol. Set BIBTOOLKIT_EMBED_URL or
                        pass endpoint=URL to Embedder. ENGRAM's own
                        embedding daemon happens to satisfy the protocol;
                        this module does not depend on ENGRAM.
    2. in_process     — load `sentence-transformers/all-MiniLM-L6-v2` into
                        the calling process. Slow first call (3-5s cold),
                        fast subsequent. Optional dependency.
    3. disabled       — embeddings unavailable; relevance ranking degrades
                        to popularity-only. Caller is responsible for
                        falling back gracefully.

Embedding protocol (for external_http mode):
    POST {endpoint}
    Request:  {"texts": [str, ...]}
    Response: {"embeddings": [[float, ...], ...]}
    The endpoint must return embeddings in the SAME ORDER as the input
    texts. Embedding dimensionality is implicit (the caller compares
    cosines so any consistent dim works); we do not validate.
"""

from __future__ import annotations

import math
import os
import sys
from typing import Optional

import requests


_EMBED_URL_KEY = "BIBTOOLKIT_EMBED_URL"
_DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
_HTTP_TIMEOUT_SEC = 30


class EmbedError(RuntimeError):
    """Backend-level embedding failure."""


class Embedder:
    """Lazy, three-mode embedder. Construct cheap; resolve mode on first
    embed() call so we don't pay model-load cost when --topic isn't used.

    Args:
        endpoint: explicit HTTP endpoint URL. Falls back to
                  $BIBTOOLKIT_EMBED_URL, then to in-process loading.
        prefer_http: if True (default) and endpoint is resolvable, use it
                  instead of in-process even when sentence-transformers
                  is also available. The whole point of the daemon is to
                  avoid repeated cold loads.
    """

    def __init__(self,
                 endpoint: Optional[str] = None,
                 prefer_http: bool = True) -> None:
        self._endpoint = endpoint or os.environ.get(_EMBED_URL_KEY) or None
        self._prefer_http = prefer_http
        self._mode: Optional[str] = None  # 'external_http' | 'in_process' | 'disabled'
        self._st_model = None  # populated lazily on in-process mode

    # ── Mode selection ────────────────────────────────────────────────

    def _resolve_mode(self) -> str:
        if self._mode is not None:
            return self._mode
        if self._endpoint and self._prefer_http:
            self._mode = "external_http"
            return self._mode
        # Try in-process.
        try:
            import sentence_transformers  # noqa: F401
            self._mode = "in_process"
            return self._mode
        except ImportError:
            pass
        # If we have an endpoint but didn't prefer it, try it now.
        if self._endpoint:
            self._mode = "external_http"
            return self._mode
        self._mode = "disabled"
        return self._mode

    @property
    def mode(self) -> str:
        return self._resolve_mode()

    @property
    def available(self) -> bool:
        return self._resolve_mode() != "disabled"

    # ── Embedding API ─────────────────────────────────────────────────

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one embedding vector per input text (same order)."""
        if not texts:
            return []
        mode = self._resolve_mode()
        if mode == "external_http":
            return self._embed_via_http(texts)
        if mode == "in_process":
            return self._embed_in_process(texts)
        # disabled
        raise EmbedError(
            "No embedding backend available. Set BIBTOOLKIT_EMBED_URL to "
            "an HTTP embedding endpoint, OR install with `pip install "
            "sentence-transformers` for in-process embedding."
        )

    def _embed_via_http(self, texts: list[str]) -> list[list[float]]:
        try:
            resp = requests.post(
                self._endpoint,
                json={"texts": texts},
                timeout=_HTTP_TIMEOUT_SEC,
            )
        except requests.RequestException as e:
            raise EmbedError(f"HTTP embed call failed: {e}") from e
        if resp.status_code >= 400:
            raise EmbedError(
                f"HTTP embed endpoint returned {resp.status_code}: "
                f"{resp.text[:200]}"
            )
        try:
            data = resp.json()
        except ValueError as e:
            raise EmbedError(f"Non-JSON response from embed endpoint: {e}") from e
        embeddings = data.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise EmbedError(
                f"Embed endpoint returned malformed response: expected "
                f"{len(texts)} embeddings, got "
                f"{len(embeddings) if isinstance(embeddings, list) else type(embeddings).__name__}"
            )
        return embeddings

    def _embed_in_process(self, texts: list[str]) -> list[list[float]]:
        if self._st_model is None:
            from sentence_transformers import SentenceTransformer
            print(
                f"[bibtoolkit] loading {_DEFAULT_MODEL} in-process "
                "(first call only; cold load is 3-5s). For faster "
                f"subsequent runs, start the daemon and set ${_EMBED_URL_KEY}.",
                file=sys.stderr,
            )
            self._st_model = SentenceTransformer(_DEFAULT_MODEL)
        vectors = self._st_model.encode(texts, convert_to_numpy=False)
        # Normalize to plain Python lists for protocol parity with HTTP mode.
        return [list(map(float, v)) for v in vectors]


# ── Cosine similarity ─────────────────────────────────────────────────


def cosine_sim(a: list[float], b: list[float]) -> float:
    """Cosine similarity between two equal-dim vectors. Returns 0.0 on
    empty/zero-norm inputs rather than raising."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)
