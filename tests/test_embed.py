"""Tests for bibtoolkit._embed — three-mode fallback embedder + cosine.

Network-bound tests use mocked requests; we don't depend on
sentence-transformers being installed (in-process mode is exercised
opportunistically only).
"""

from __future__ import annotations

from unittest.mock import patch, MagicMock

import pytest

from bibtoolkit import _embed


# ── cosine_sim ────────────────────────────────────────────────────────


def test_cosine_sim_identical():
    assert _embed.cosine_sim([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)


def test_cosine_sim_orthogonal():
    assert _embed.cosine_sim([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)


def test_cosine_sim_opposite():
    assert _embed.cosine_sim([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(-1.0)


def test_cosine_sim_handles_zero_vector():
    # Should not raise ZeroDivisionError; returns 0.0.
    assert _embed.cosine_sim([0.0, 0.0], [1.0, 1.0]) == 0.0


def test_cosine_sim_handles_empty():
    assert _embed.cosine_sim([], [1.0]) == 0.0
    assert _embed.cosine_sim([1.0], []) == 0.0


def test_cosine_sim_handles_dim_mismatch():
    assert _embed.cosine_sim([1.0, 0.0], [1.0, 0.0, 0.0]) == 0.0


# ── Embedder mode resolution ──────────────────────────────────────────


def test_embedder_picks_http_when_endpoint_given(monkeypatch):
    monkeypatch.delenv("BIBTOOLKIT_EMBED_URL", raising=False)
    e = _embed.Embedder(endpoint="http://localhost:9999/embed")
    assert e.mode == "external_http"
    assert e.available is True


def test_embedder_picks_http_from_env(monkeypatch):
    monkeypatch.setenv("BIBTOOLKIT_EMBED_URL", "http://localhost:9999/embed")
    e = _embed.Embedder()
    assert e.mode == "external_http"


def test_embedder_disabled_when_no_endpoint_no_lib(monkeypatch):
    monkeypatch.delenv("BIBTOOLKIT_EMBED_URL", raising=False)

    # Force ImportError for sentence_transformers regardless of whether
    # it's actually installed in the test env.
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "sentence_transformers":
            raise ImportError("simulated absent")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    e = _embed.Embedder()
    assert e.mode == "disabled"
    assert e.available is False
    with pytest.raises(_embed.EmbedError):
        e.embed(["test"])


def test_embedder_empty_input_returns_empty():
    e = _embed.Embedder(endpoint="http://localhost:9999/embed")
    # Should short-circuit before any HTTP call.
    assert e.embed([]) == []


# ── HTTP-mode embed call ──────────────────────────────────────────────


def test_embedder_http_happy_path(monkeypatch):
    monkeypatch.delenv("BIBTOOLKIT_EMBED_URL", raising=False)
    e = _embed.Embedder(endpoint="http://localhost:9999/embed")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "embeddings": [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]],
    }
    with patch("bibtoolkit._embed.requests.post", return_value=mock_resp) as p:
        out = e.embed(["a", "b"])
    assert out == [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
    p.assert_called_once()
    args, kwargs = p.call_args
    assert kwargs["json"] == {"texts": ["a", "b"]}


def test_embedder_http_raises_on_500(monkeypatch):
    monkeypatch.delenv("BIBTOOLKIT_EMBED_URL", raising=False)
    e = _embed.Embedder(endpoint="http://localhost:9999/embed")
    mock_resp = MagicMock()
    mock_resp.status_code = 500
    mock_resp.text = "internal server error"
    with patch("bibtoolkit._embed.requests.post", return_value=mock_resp):
        with pytest.raises(_embed.EmbedError, match="500"):
            e.embed(["a"])


def test_embedder_http_raises_on_malformed_response(monkeypatch):
    monkeypatch.delenv("BIBTOOLKIT_EMBED_URL", raising=False)
    e = _embed.Embedder(endpoint="http://localhost:9999/embed")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"embeddings": [[0.1]]}  # length mismatch
    with patch("bibtoolkit._embed.requests.post", return_value=mock_resp):
        with pytest.raises(_embed.EmbedError, match="malformed"):
            e.embed(["a", "b"])


def test_embedder_http_raises_on_network_error(monkeypatch):
    import requests as _requests
    monkeypatch.delenv("BIBTOOLKIT_EMBED_URL", raising=False)
    e = _embed.Embedder(endpoint="http://localhost:9999/embed")
    with patch(
        "bibtoolkit._embed.requests.post",
        side_effect=_requests.ConnectionError("refused"),
    ):
        with pytest.raises(_embed.EmbedError, match="HTTP embed call failed"):
            e.embed(["a"])
