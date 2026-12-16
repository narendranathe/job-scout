"""Thin Ollama HTTP wrapper used by the embedder and the reranker.

Ollama is a local runtime (not a third-party site), but the requests still go
through :class:`direct.http.PoliteClient` (R3: the one HTTP client, honest
generic User-Agent, request budget accounting).  For a local daemon the client
is configured with robots.txt checks off, no inter-request delay, one attempt
and no disk cache (embeddings / rerank results have their own caches).

The wrapper is a *circuit breaker*: after the first transport failure it stays
down for the rest of the run so a missing daemon costs one failed request, not
one per role.  Tests inject a ``PoliteClient`` over ``FakeTransport``.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 60.0


class OllamaError(RuntimeError):
    """Ollama answered with an error or could not be reached."""


class OllamaDown(OllamaError):
    """The daemon is unreachable / timed out / refused (breaker open)."""


class OllamaHTTP:
    def __init__(self, host: str, client: Any = None, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.host = host.rstrip("/")
        self._client = client
        self.timeout = float(timeout)
        self.down: Optional[str] = None  # reason once the breaker opened
        self.requests = 0

    @property
    def client(self):
        if self._client is None:
            from direct.http import PoliteClient  # lazy: keeps 'import direct.scoring' light

            self._client = PoliteClient(
                respect_robots=False, min_interval=0.0, max_attempts=1, cache=False, timeout=self.timeout
            )
        return self._client

    def post_json(self, path: str, payload: dict, timeout: Optional[float] = None) -> dict:
        """POST ``payload`` to ``{host}{path}`` and return the decoded JSON body.

        Raises :class:`OllamaDown` for transport failures / timeouts (and on
        every later call), :class:`OllamaError` for HTTP errors / bad JSON.
        """
        if self.down:
            raise OllamaDown(self.down)
        self.requests += 1
        res = self.client.post(self.host + path, json=payload, timeout=timeout or self.timeout, use_cache=False)
        if res.timed_out:
            self.down = "ollama timed out"
            raise OllamaDown(self.down)
        if res.status == 0:
            self.down = "ollama unreachable"
            raise OllamaDown(self.down)
        if not res.ok:
            # 404 = model not pulled; keep the breaker closed for other models
            raise OllamaError(f"ollama HTTP {res.status} on {path}")
        try:
            data = res.json()
        except ValueError as exc:
            raise OllamaError(f"ollama returned non-JSON on {path}") from exc
        if not isinstance(data, dict):
            raise OllamaError(f"ollama returned {type(data).__name__} on {path}")
        return data


def get_ollama(ctx: Any, host: str) -> OllamaHTTP:
    """The run-wide :class:`OllamaHTTP` (shared by embedder and rerank).

    ``ctx.run_flags["ollama_client"]`` injects a ``PoliteClient`` (tests);
    otherwise a private local client is built on first use.
    """
    flags = ctx.run_flags
    http = flags.get("_ollama_http")
    if http is None or http.host != host.rstrip("/"):
        http = OllamaHTTP(host, client=flags.get("ollama_client"))
        flags["_ollama_http"] = http
    return http
