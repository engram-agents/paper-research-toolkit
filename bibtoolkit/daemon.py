"""bib-daemon — embedding HTTP daemon.

Loads sentence-transformers/all-MiniLM-L6-v2 on startup and serves
embeddings via the toolkit's HTTP protocol. The whole point is to
amortize the 3-5s cold model load across many requests, so users
running interactive `bib-snowball --topic` calls don't pay the cost
on every invocation.

ENGRAM users with their own embedding daemon don't need this — point
`BIBTOOLKIT_EMBED_URL` at the existing daemon and the toolkit will
reuse it (the protocol is intentionally minimal and shared).

Protocol:
    POST /embed   {"texts": [str, ...]} → {"embeddings": [[float, ...], ...]}
    GET  /health  → {"status": "ok", "model": "...", "loaded": bool, "dim": int|null}

Usage:
    bib-daemon serve --port 8765
    bib-daemon serve --host 127.0.0.1 --port 8765 --model all-MiniLM-L6-v2

Then in another shell or future fairy invocations:
    export BIBTOOLKIT_EMBED_URL=http://127.0.0.1:8765/embed
    bib-snowball SEED --topic "your claim here"

The daemon binds to 127.0.0.1 by default. Use --host 0.0.0.0 to expose
it on a network interface (only do this on a trusted network — there
is no auth on the embedding endpoint).
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional


_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8765
_DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"

_state: dict[str, Any] = {
    "model": None,
    "model_name": _DEFAULT_MODEL,
    "loaded": False,
    "dim": None,
}
_state_lock = threading.Lock()


class _Handler(BaseHTTPRequestHandler):
    """Minimal request handler. Uses ThreadingHTTPServer so the
    embedding model — which holds the GIL during inference — can serve
    one request while another deserializes the next request body."""

    server_version = "bib-daemon/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Send access log to stderr instead of stdout (which may be piped).
        sys.stderr.write(
            f"[bib-daemon {self.log_date_time_string()}] "
            f"{self.address_string()} - {fmt % args}\n"
        )

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler API)
        if self.path == "/health":
            with _state_lock:
                self._send_json(200, {
                    "status": "ok",
                    "model": _state["model_name"],
                    "loaded": _state["loaded"],
                    "dim": _state["dim"],
                })
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/embed":
            self._send_json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "invalid Content-Length"})
            return
        if length <= 0:
            self._send_json(400, {"error": "empty body"})
            return
        try:
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            self._send_json(400, {"error": f"invalid JSON: {e}"})
            return
        texts = body.get("texts")
        if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
            self._send_json(400, {
                "error": "request must be {\"texts\": [str, ...]}"
            })
            return
        if not texts:
            self._send_json(200, {"embeddings": []})
            return
        with _state_lock:
            model = _state["model"]
        if model is None:
            self._send_json(503, {"error": "model not loaded yet"})
            return
        try:
            vectors = model.encode(texts, convert_to_numpy=False)
        except Exception as e:  # noqa: BLE001 (defensive boundary)
            self._send_json(500, {"error": f"embed failed: {e}"})
            return
        embeddings = [list(map(float, v)) for v in vectors]
        if _state["dim"] is None and embeddings:
            with _state_lock:
                _state["dim"] = len(embeddings[0])
        self._send_json(200, {"embeddings": embeddings})


def _load_model(model_name: str) -> None:
    """Load model into module-global state. Called once on startup."""
    print(
        f"[bib-daemon] loading model: {model_name}",
        file=sys.stderr, flush=True,
    )
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        print(
            "[bib-daemon] FATAL: sentence-transformers not installed. "
            "Install with `pip install bibtoolkit[embed]` or "
            "`pip install sentence-transformers`.",
            file=sys.stderr,
        )
        sys.exit(2)
    model = SentenceTransformer(model_name)
    # Run a tiny warm-up encode to materialize the model's lazy init.
    warmup = model.encode(["warmup"], convert_to_numpy=False)
    with _state_lock:
        _state["model"] = model
        _state["model_name"] = model_name
        _state["loaded"] = True
        _state["dim"] = len(list(warmup[0])) if len(warmup) else None
    print(
        f"[bib-daemon] model loaded; dim={_state['dim']}",
        file=sys.stderr, flush=True,
    )


def serve(host: str = _DEFAULT_HOST,
          port: int = _DEFAULT_PORT,
          model_name: str = _DEFAULT_MODEL) -> int:
    """Start the daemon. Blocks until SIGINT/SIGTERM."""
    _load_model(model_name)
    server = ThreadingHTTPServer((host, port), _Handler)

    def _shutdown(signum: int, frame: Any) -> None:
        print(
            f"[bib-daemon] received signal {signum}; shutting down",
            file=sys.stderr, flush=True,
        )
        # ThreadingHTTPServer.shutdown() must be called from a thread
        # other than the one running serve_forever — fire it off.
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    print(
        f"[bib-daemon] serving on http://{host}:{port}  "
        f"(POST /embed, GET /health)",
        file=sys.stderr, flush=True,
    )
    print(
        f"[bib-daemon] point clients at: "
        f"BIBTOOLKIT_EMBED_URL=http://{host}:{port}/embed",
        file=sys.stderr, flush=True,
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


# ── CLI ───────────────────────────────────────────────────────────────


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bib-daemon",
        description="Embedding HTTP daemon for the paper-research toolkit.",
    )
    sub = parser.add_subparsers(dest="cmd")

    p_serve = sub.add_parser("serve", help="Start the embedding daemon.")
    p_serve.add_argument("--host", default=_DEFAULT_HOST,
                         help=f"Bind host (default {_DEFAULT_HOST}; use 0.0.0.0 to expose)")
    p_serve.add_argument("--port", type=int, default=_DEFAULT_PORT,
                         help=f"Bind port (default {_DEFAULT_PORT})")
    p_serve.add_argument("--model", default=_DEFAULT_MODEL,
                         help=f"sentence-transformers model name (default {_DEFAULT_MODEL})")

    args = parser.parse_args(argv)
    if args.cmd == "serve":
        return serve(host=args.host, port=args.port, model_name=args.model)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
