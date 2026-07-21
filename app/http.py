"""Shared HTTP client with deterministic rate limiting and SSRF guards.

Rate limiting is a fixed minimum interval between requests (token-bucket
style), optionally with small bounded jitter. It is deliberately *not* a
random sleep used as a stand-in for pacing.
"""

from __future__ import annotations

import asyncio
import ipaddress
import random
import socket
import time
from types import TracebackType
from urllib.parse import urlsplit

import httpx

from app.logging import get_logger

logger = get_logger(__name__)


class BlockedRequestError(Exception):
    """Raised when a provider signals that we are being blocked/throttled."""


class ResponseTooLargeError(Exception):
    """Raised when a response exceeds the configured size cap."""


class SSRFError(Exception):
    """Raised when a URL resolves somewhere we refuse to talk to."""


class RateLimiter:
    """Allows at most `rate_per_minute` requests, evenly spaced."""

    def __init__(self, rate_per_minute: float, jitter_seconds: float = 0.0) -> None:
        if rate_per_minute <= 0:
            raise ValueError("rate_per_minute must be positive")
        self._min_interval = 60.0 / rate_per_minute
        self._jitter = max(0.0, jitter_seconds)
        self._next_allowed = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._next_allowed - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = time.monotonic()
            # Bounded jitter only smooths bursts; pacing itself is deterministic.
            extra = random.uniform(0, self._jitter) if self._jitter else 0.0
            self._next_allowed = now + self._min_interval + extra


def assert_url_allowed(url: str, allowed_hosts: set[str]) -> None:
    """Reject non-HTTPS, off-allowlist, and internal-address URLs (SSRF guard)."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise SSRFError(f"refusing non-https URL: {parts.scheme}://")

    host = parts.hostname
    if not host:
        raise SSRFError("URL has no host")

    if host not in allowed_hosts:
        raise SSRFError(f"host {host!r} is not in the provider allowlist")

    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise SSRFError(f"cannot resolve {host!r}: {exc}") from exc

    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
        if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
            raise SSRFError(f"{host!r} resolves to non-public address {addr}")


class HttpFetcher:
    """Rate-limited HTTP client scoped to one provider's allowlisted hosts."""

    def __init__(
        self,
        *,
        user_agent: str,
        allowed_hosts: set[str],
        requests_per_minute: float,
        timeout_seconds: float = 20.0,
        max_response_bytes: int = 8 * 1024 * 1024,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._allowed_hosts = allowed_hosts
        self._max_bytes = max_response_bytes
        self._limiter = RateLimiter(requests_per_minute, jitter_seconds=0.25)
        self.requests_made = 0
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            headers={"User-Agent": user_agent, "Accept-Language": "fr-CH,fr;q=0.9,en;q=0.8"},
            timeout=httpx.Timeout(timeout_seconds, connect=10.0),
            follow_redirects=True,
            # Bound redirects so a redirect loop cannot hang a cycle.
            max_redirects=5,
        )

    async def __aenter__(self) -> HttpFetcher:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def get(self, url: str, params: dict[str, object] | None = None) -> httpx.Response:
        assert_url_allowed(url, self._allowed_hosts)
        await self._limiter.acquire()
        self.requests_made += 1

        response = await self._client.get(url, params=params)

        # Treat explicit blocking signals as terminal for this provider.
        if response.status_code in (401, 403, 429):
            raise BlockedRequestError(
                f"provider returned {response.status_code} for {response.request.url.host}; stopping"
            )
        response.raise_for_status()

        body = response.content
        if len(body) > self._max_bytes:
            raise ResponseTooLargeError(f"response of {len(body)} bytes exceeds cap {self._max_bytes}")
        return response

    async def get_json(self, url: str, params: dict[str, object] | None = None) -> object:
        response = await self.get(url, params=params)
        return response.json()

    async def get_text(self, url: str, params: dict[str, object] | None = None) -> str:
        response = await self.get(url, params=params)
        return response.text
