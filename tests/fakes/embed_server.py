"""A fake OpenAI-compatible embedding server for tests (no model, no network).

`words` mode hashes each lowercase word to one of `dim` dimensions and sums, so texts that share
words are close. `random` mode returns a random vector seeded by the text (a bad model).
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_WORD = re.compile(r"[a-z0-9]+")


def word_vector(text: str, dim: int = 64) -> list[float]:
    vec = [0.0] * dim
    for word in _WORD.findall(text.lower()):
        vec[int(hashlib.sha1(word.encode()).hexdigest(), 16) % dim] += 1.0
    if not any(vec):
        vec[0] = 1.0
    return vec


def random_vector(text: str, dim: int = 64) -> list[float]:
    rng = random.Random(hashlib.sha1(text.encode()).hexdigest())
    return [rng.uniform(-1, 1) for _ in range(dim)]


class FakeEmbedServer:
    def __init__(self, *, dim: int = 64, mode: str = "words", require_key: str | None = None):
        self.dim = dim
        self.mode = mode
        self.require_key = require_key
        self.fail_next = 0  # answer this many requests with HTTP 500
        self.status_next: int | None = None  # answer the next request with this status
        self.requests = 0
        self.texts = 0
        self.inputs: list[str] = []  # every text received, in order
        self.reverse = True  # return items in reverse order (clients must sort by index)
        self._httpd: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        assert self._httpd is not None
        return f"http://127.0.0.1:{self._httpd.server_address[1]}/v1"

    def start(self, port: int = 0) -> FakeEmbedServer:
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep test output clean
                pass

            def do_POST(self):  # noqa: N802
                server.requests += 1
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if server.status_next is not None:
                    status, server.status_next = server.status_next, None
                    return self._send(status, {"error": "forced"})
                if server.fail_next > 0:
                    server.fail_next -= 1
                    return self._send(500, {"error": "temporary"})
                if server.require_key and self.headers.get("Authorization") != (
                    f"Bearer {server.require_key}"
                ):
                    return self._send(401, {"error": "bad key"})
                if self.path != "/v1/embeddings":
                    return self._send(404, {"error": "no route"})
                texts = body.get("input") or []
                if isinstance(texts, str):
                    texts = [texts]
                server.texts += len(texts)
                server.inputs += texts
                make = word_vector if server.mode == "words" else random_vector
                data = [
                    {"object": "embedding", "index": i, "embedding": make(t, server.dim)}
                    for i, t in enumerate(texts)
                ]
                if server.reverse:
                    data.reverse()
                self._send(200, {"object": "list", "data": data, "model": body.get("model")})

            def _send(self, status, payload):
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


def _main(argv: list[str]) -> None:
    """`python embed_server.py PORT PIDFILE`: serve on 127.0.0.1:PORT until killed (tests of
    `start_command`)."""
    import os
    import time

    port, pid_file = int(argv[0]), argv[1]
    FakeEmbedServer().start(port)
    with open(pid_file, "w") as fh:
        fh.write(str(os.getpid()))
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    import sys

    _main(sys.argv[1:])
