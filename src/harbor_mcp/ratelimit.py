"""Rate limiting for the MCP endpoint: a token bucket per caller, plus one for the whole server.

Why: the endpoint is on the public internet (Lambda Function URL, Container Apps ingress), and every call can reach the
database. A caller who floods it, with a valid token or without one, gets HTTP 429 and a Retry-After header instead of
using up the free-tier capacity.

Who is a caller: the bearer token's scope plus the client IP, so one flooding client cannot lock out another. A request
with a wrong or missing token is keyed by IP alone (a different made-up token does not get a fresh allowance).
The limiter is in memory, per process. On Lambda that means per warm instance; on several replicas, per replica.
"""

from __future__ import annotations

import hmac
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from harbor_mcp.audit import AUDIT_LOGGER_NAME

audit_logger = logging.getLogger(AUDIT_LOGGER_NAME)

DEFAULT_PER_MINUTE = 120
DEFAULT_BURST = 40
MAX_BUCKETS = 10_000  # bounds memory; callers past this share one "overflow" bucket
IDLE_SECONDS = 600


@dataclass
class _Bucket:
    tokens: float
    updated: float


class TokenBuckets:
    """Thread-safe enough for one event loop: each check is a few arithmetic steps with no await in between."""

    def __init__(self, per_minute: float, burst: int, clock: Callable[[], float] = time.monotonic) -> None:
        if per_minute <= 0 or burst < 1:
            raise ValueError("per_minute must be above 0 and burst at least 1")
        self.rate = per_minute / 60.0
        self.burst = float(burst)
        self._clock = clock
        self._buckets: dict[str, _Bucket] = {}
        self._last_sweep = clock()

    def _sweep(self, now: float) -> None:
        if now - self._last_sweep < 60:
            return
        self._last_sweep = now
        for key in [k for k, b in self._buckets.items() if now - b.updated > IDLE_SECONDS]:
            del self._buckets[key]

    def take(self, key: str) -> float:
        """Spend one token. Returns 0.0 if allowed, else the seconds until one is available."""
        now = self._clock()
        self._sweep(now)
        if key not in self._buckets and len(self._buckets) >= MAX_BUCKETS:
            key = "overflow"
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = self._buckets[key] = _Bucket(self.burst, now)
        bucket.tokens = min(self.burst, bucket.tokens + (now - bucket.updated) * self.rate)
        bucket.updated = now
        if bucket.tokens >= 1.0:
            bucket.tokens -= 1.0
            return 0.0
        return (1.0 - bucket.tokens) / self.rate


def client_ip(scope: Scope) -> str:
    """The address to rate-limit on. Behind a proxy (Lambda Function URL, Container Apps) the proxy appends the real
    client address as the LAST X-Forwarded-For entry; earlier entries are whatever the caller sent, so they are ignored."""
    forwarded = Headers(scope=scope).get("x-forwarded-for")
    if forwarded:
        last = forwarded.split(",")[-1].strip()
        if last:
            return last
    client = scope.get("client")
    return client[0] if client else "unknown"


class RateLimitMiddleware:
    """ASGI middleware. `exempt_paths` (health checks) are never limited."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        per_minute: float = DEFAULT_PER_MINUTE,
        burst: int = DEFAULT_BURST,
        global_per_minute: float | None = None,
        known_tokens: dict[str, str] | None = None,
        exempt_paths: frozenset[str] = frozenset({"/healthz"}),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.per_caller = TokenBuckets(per_minute, burst, clock)
        gpm = global_per_minute if global_per_minute is not None else per_minute * 10
        self.overall = TokenBuckets(gpm, max(burst * 5, 1), clock)
        self.known = known_tokens or {}  # token -> label ("read"/"write"); never logged
        self.exempt = exempt_paths

    def _caller(self, scope: Scope) -> str:
        auth = Headers(scope=scope).get("authorization", "")
        label = "anon"
        if auth.lower().startswith("bearer "):
            presented = auth[7:].encode()
            for token, name in self.known.items():
                if hmac.compare_digest(presented, token.encode()):
                    label = name
        return f"{label}:{client_ip(scope)}"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") in self.exempt:
            await self.app(scope, receive, send)
            return
        caller = self._caller(scope)
        wait = max(self.per_caller.take(caller), self.overall.take("all"))
        if wait <= 0:
            await self.app(scope, receive, send)
            return
        retry_after = max(1, int(wait) + 1)
        audit_logger.warning(json.dumps({"event": "rate_limited", "caller": caller.split(":")[0], "retry_after_s": retry_after}))
        body = json.dumps({"error": "rate_limited", "retry_after_seconds": retry_after}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", str(retry_after).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def settings_from_env(env: dict[str, str]) -> dict[str, Any]:
    """HARBOR_MCP_RATE_PER_MINUTE and HARBOR_MCP_RATE_BURST; 0 per minute turns the limiter off (tests only)."""
    return {
        "per_minute": float(env.get("HARBOR_MCP_RATE_PER_MINUTE", DEFAULT_PER_MINUTE)),
        "burst": int(env.get("HARBOR_MCP_RATE_BURST", DEFAULT_BURST)),
    }
