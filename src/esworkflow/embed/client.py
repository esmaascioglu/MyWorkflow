"""HTTP client for any server with the OpenAI-compatible `/v1/embeddings` route.

EsWorkflow never loads a model itself. Vectors are normalized to unit length here, so the L2
distance of the vector table orders results like cosine similarity:
`cosine = 1 - distance**2 / 2`. The client never logs chunk text or the API key.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable

MAX_TEXT_TOKENS = 2_000
RETRY_WAITS = (1, 4, 10)


class EmbedError(RuntimeError):
    """The server could not embed the texts (after retries)."""


def cosine_from_distance(distance: float) -> float:
    return 1.0 - (distance * distance) / 2.0


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0:
        return [0.0 for _ in vector]
    return [v / norm for v in vector]


def cut(text: str, max_tokens: int = MAX_TEXT_TOKENS) -> str:
    """At most `max_tokens` (estimate: 4 characters per token)."""
    return text[: max_tokens * 4]


class EmbedClient:
    def __init__(
        self,
        model_cfg: dict,
        *,
        batch_size: int = 32,
        timeout: float = 60.0,
        sleep: Callable[[float], None] = time.sleep,
        retry_waits: tuple[float, ...] = RETRY_WAITS,
    ):
        base_url = str(model_cfg.get("base_url") or "").rstrip("/")
        if not base_url:
            raise EmbedError("the model has no base_url")
        if not model_cfg.get("model"):
            raise EmbedError("the model has no model name")
        self.url = base_url + "/embeddings"
        self.model = str(model_cfg["model"])
        # Many embedding models expect a task prefix, different for queries and documents
        # (EmbeddingGemma: "task: search result | query: " and "title: none | text: ").
        self.max_tokens = int(model_cfg.get("max_input_tokens") or MAX_TEXT_TOKENS)
        self.query_prefix = str(model_cfg.get("query_prefix") or "")
        self.document_prefix = str(model_cfg.get("document_prefix") or "")
        self.kind = str(model_cfg.get("kind") or "local")
        self.batch_size = max(1, int(batch_size))
        self.timeout = float(timeout)
        self.sleep = sleep
        self.retry_waits = tuple(retry_waits)
        self.headers = {"Content-Type": "application/json"}
        key_env = model_cfg.get("api_key_env")
        if key_env:
            key = os.environ.get(str(key_env))
            if not key:
                raise EmbedError(
                    f"the environment variable {key_env} is not set; it must hold the API key"
                )
            self.headers["Authorization"] = f"Bearer {key}"
        self.requests = 0

    def embed(self, texts: list[str], *, as_query: bool = False) -> list[list[float]]:
        """Vectors for documents (chunks), or for search queries with `as_query`."""
        prefix = self.query_prefix if as_query else self.document_prefix
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch_size):
            out += self._batch(
                [cut(prefix + t, self.max_tokens) for t in texts[i : i + self.batch_size]]
            )
        dims = {len(v) for v in out}
        if len(dims) > 1:
            raise EmbedError(f"the server returned vectors of different sizes: {sorted(dims)}")
        return out

    def probe(self) -> int:
        """Embed one short text and return the dimension."""
        return len(self.embed(["dimension probe"])[0])

    def _batch(self, texts: list[str]) -> list[list[float]]:
        import httpx

        payload = {"model": self.model, "input": texts}
        last_error = ""
        for attempt in range(len(self.retry_waits) + 1):
            if attempt:
                self.sleep(self.retry_waits[attempt - 1])
            try:
                self.requests += 1
                response = httpx.post(
                    self.url, json=payload, headers=self.headers, timeout=self.timeout
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__} talking to {self.url}"
                continue
            if response.status_code == 429 or response.status_code >= 500:
                last_error = f"HTTP {response.status_code} from {self.url}"
                continue
            if response.status_code >= 400:
                raise EmbedError(
                    f"HTTP {response.status_code} from {self.url}: {response.text[:500]}"
                )
            return self._parse(response, len(texts))
        raise EmbedError(
            f"embedding failed after {len(self.retry_waits) + 1} attempts: {last_error}"
        )

    def _parse(self, response, expected: int) -> list[list[float]]:
        try:
            data = response.json()["data"]
            items = sorted(data, key=lambda item: item["index"])
            vectors = [[float(x) for x in item["embedding"]] for item in items]
        except (ValueError, KeyError, TypeError) as exc:
            raise EmbedError(f"unexpected response from {self.url}: {exc}") from exc
        if len(vectors) != expected:
            raise EmbedError(f"the server returned {len(vectors)} vectors for {expected} texts")
        if len({len(v) for v in vectors}) > 1:
            raise EmbedError("the server returned vectors of different sizes")
        return [normalize(v) for v in vectors]
