"""Tests for bibtoolkit.daemon — the embedding HTTP server.

We don't load the real sentence-transformers model in tests (too slow).
Instead, we install a fake model into the daemon's module-global state
and exercise the request handler against it. This validates the
protocol layer (request parsing, response shape, error paths) without
depending on heavyweight ML dependencies.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer

import pytest

from bibtoolkit import daemon


class _FakeModel:
    """Minimal stand-in for SentenceTransformer.encode(...)."""

    def __init__(self, dim: int = 4) -> None:
        self.dim = dim
        self.encode_calls = 0

    def encode(self, texts, convert_to_numpy: bool = False):
        self.encode_calls += 1
        # Deterministic vectors keyed off text content for assertable output.
        return [
            [float(len(t)), float(t.count(" ")), float(ord(t[0]) if t else 0.0), 1.0]
            for t in texts
        ]


@pytest.fixture
def daemon_with_fake_model():
    """Start the daemon with a fake model installed into module state.
    Yields (host, port, fake_model). Tears down on exit.

    Uses port 0 so the kernel assigns a free port — avoids flake from
    fixed-port collisions in parallel test runs.
    """
    fake = _FakeModel()
    with daemon._state_lock:
        prev = dict(daemon._state)
        daemon._state["model"] = fake
        daemon._state["model_name"] = "test-fake"
        daemon._state["loaded"] = True
        daemon._state["dim"] = fake.dim
    server = ThreadingHTTPServer(("127.0.0.1", 0), daemon._Handler)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    # Tiny sleep so serve_forever has actually entered the accept loop
    # before tests fire. Cheaper than a polling probe.
    time.sleep(0.05)
    try:
        yield host, port, fake
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        with daemon._state_lock:
            daemon._state.clear()
            daemon._state.update(prev)


def _post_json(url: str, body: dict, timeout: float = 5.0) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _get_json(url: str, timeout: float = 5.0) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


# ── /health ───────────────────────────────────────────────────────────


def test_health_returns_loaded_state(daemon_with_fake_model):
    host, port, _ = daemon_with_fake_model
    status, body = _get_json(f"http://{host}:{port}/health")
    assert status == 200
    assert body["status"] == "ok"
    assert body["loaded"] is True
    assert body["model"] == "test-fake"
    assert body["dim"] == 4


# ── /embed happy path ────────────────────────────────────────────────


def test_embed_returns_vectors_in_order(daemon_with_fake_model):
    host, port, fake = daemon_with_fake_model
    status, body = _post_json(
        f"http://{host}:{port}/embed",
        {"texts": ["hello world", "x"]},
    )
    assert status == 200
    embeddings = body["embeddings"]
    assert len(embeddings) == 2
    assert all(len(v) == 4 for v in embeddings)
    # FakeModel encodes len(text) into vec[0] — sanity-check ordering.
    assert embeddings[0][0] == float(len("hello world"))
    assert embeddings[1][0] == float(len("x"))
    assert fake.encode_calls == 1


def test_embed_empty_texts_returns_empty(daemon_with_fake_model):
    host, port, fake = daemon_with_fake_model
    status, body = _post_json(
        f"http://{host}:{port}/embed",
        {"texts": []},
    )
    assert status == 200
    assert body["embeddings"] == []
    # Empty short-circuits — model.encode should NOT have been called.
    assert fake.encode_calls == 0


# ── /embed error paths ───────────────────────────────────────────────


def test_embed_rejects_missing_texts_key(daemon_with_fake_model):
    host, port, _ = daemon_with_fake_model
    status, body = _post_json(
        f"http://{host}:{port}/embed",
        {"wrong_key": ["a"]},
    )
    assert status == 400
    assert "texts" in body["error"]


def test_embed_rejects_non_string_texts(daemon_with_fake_model):
    host, port, _ = daemon_with_fake_model
    status, body = _post_json(
        f"http://{host}:{port}/embed",
        {"texts": ["ok", 42, "also ok"]},
    )
    assert status == 400


def test_embed_rejects_non_list_texts(daemon_with_fake_model):
    host, port, _ = daemon_with_fake_model
    status, body = _post_json(
        f"http://{host}:{port}/embed",
        {"texts": "just a string"},
    )
    assert status == 400


def test_embed_rejects_unknown_path(daemon_with_fake_model):
    host, port, _ = daemon_with_fake_model
    status, _ = _post_json(
        f"http://{host}:{port}/wrongpath",
        {"texts": ["a"]},
    )
    assert status == 404


def test_embed_returns_503_when_model_not_loaded(daemon_with_fake_model):
    """If the daemon process is up but model load hasn't finished yet,
    /embed should return 503 rather than crash."""
    host, port, _ = daemon_with_fake_model
    # Temporarily zero out the model to simulate "starting up".
    with daemon._state_lock:
        prev_model = daemon._state["model"]
        daemon._state["model"] = None
    try:
        status, body = _post_json(
            f"http://{host}:{port}/embed",
            {"texts": ["a"]},
        )
        assert status == 503
        assert "not loaded" in body["error"]
    finally:
        with daemon._state_lock:
            daemon._state["model"] = prev_model


# ── CLI smoke ─────────────────────────────────────────────────────────


def test_main_help_returns_nonzero_exit():
    """`bib-daemon` with no subcommand should print help and exit nonzero."""
    rc = daemon.main([])
    assert rc != 0


def test_main_unknown_subcommand_errors():
    """Unknown subcommands trigger argparse error, which calls sys.exit."""
    with pytest.raises(SystemExit):
        daemon.main(["nonsense"])
