"""Minimal HTTP transport, rate limiting, and bounded retries."""

from __future__ import annotations

import http.client
import math
import ssl
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode, urlsplit


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


class TransportError(Exception):
    """Transport-level failure with a stable failure category."""

    def __init__(self, message: str, *, category: str) -> None:
        super().__init__(message)
        self.category = category


class HttpTransport(Protocol):
    def get(self, url: str, params: Mapping[str, str], timeout: float) -> HttpResponse:
        """Perform a GET request and return the response."""


class HttpClientTransport:
    """Standard-library GET transport built on :mod:`http.client`."""

    def __init__(self, *, ssl_context: ssl.SSLContext | None = None) -> None:
        self._ssl_context = ssl_context

    def get(self, url: str, params: Mapping[str, str], timeout: float) -> HttpResponse:
        try:
            parts = urlsplit(url)
            scheme = parts.scheme.lower()
            host = parts.hostname
            port = parts.port
            if host is None:
                raise TransportError("invalid URL host", category="invalid url")
            if scheme not in ("http", "https"):
                raise TransportError("unsupported URL scheme", category="invalid url")
            path = parts.path or "/"
            query = urlencode(list(params.items()))
            if query:
                path = f"{path}?{query}"
            headers = {
                "Accept": "application/json",
                "User-Agent": "subshim-doctor",
                "Connection": "close",
            }
            if scheme == "https":
                context = self._ssl_context or ssl.create_default_context()
                connection: http.client.HTTPConnection = http.client.HTTPSConnection(
                    host, port, timeout=timeout, context=context
                )
            else:
                connection = http.client.HTTPConnection(host, port, timeout=timeout)
            try:
                connection.request("GET", path, headers=headers)
                response = connection.getresponse()
                body = response.read()
                status = response.status
                response_headers = {
                    key.lower(): value for key, value in response.getheaders()
                }
            finally:
                connection.close()
        except TransportError:
            raise
        except TimeoutError as exc:
            raise TransportError("request timed out", category="timeout") from exc
        except (OSError, ssl.SSLError, http.client.HTTPException, ValueError) as exc:
            raise TransportError(
                f"connection error: {type(exc).__name__}", category="connection error"
            ) from exc
        return HttpResponse(status=status, headers=response_headers, body=body)


class RateLimiter:
    """Thread-safe minimum-interval rate limiter."""

    def __init__(
        self,
        max_requests_per_second: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_requests_per_second <= 0:
            raise ValueError("max_requests_per_second must be positive")
        self._interval = 1.0 / max_requests_per_second
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_at: float | None = None

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            if self._next_at is None or now >= self._next_at:
                wait = 0.0
                self._next_at = now + self._interval
            else:
                wait = self._next_at - now
                self._next_at += self._interval
        if wait > 0:
            self._sleep(wait)


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 2
    base_backoff_seconds: float = 0.5
    max_backoff_seconds: float = 5.0


class RequestFailure(Exception):
    """A request failed after bounded retries or as a non-retryable error."""

    def __init__(
        self, category: str, message: str, *, status: int | None = None
    ) -> None:
        super().__init__(message)
        self.category = category
        self.status = status


def _header_value(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def parse_retry_after(value: str | None) -> float | None:
    """Parse numeric Retry-After seconds, capped to a bounded delay."""

    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, 300.0)


def get_with_retries(
    transport: HttpTransport,
    limiter: RateLimiter,
    url: str,
    params: Mapping[str, str],
    timeout: float,
    *,
    sleep: Callable[[float], None] = time.sleep,
    policy: RetryPolicy = RetryPolicy(),
) -> HttpResponse:
    """GET with rate limiting and bounded retry on 429/5xx."""

    attempt = 0
    while True:
        limiter.acquire()
        try:
            response = transport.get(url, params, timeout)
        except TransportError as exc:
            raise RequestFailure(exc.category, str(exc)) from exc
        if response.status == 429 or 500 <= response.status <= 599:
            if attempt < policy.max_retries:
                retry_after = parse_retry_after(
                    _header_value(response.headers, "retry-after")
                )
                if retry_after is not None:
                    delay = retry_after
                else:
                    delay = min(
                        policy.base_backoff_seconds * (2**attempt),
                        policy.max_backoff_seconds,
                    )
                if delay > 0:
                    sleep(delay)
                attempt += 1
                continue
            if response.status == 429:
                category = "rate limited"
            else:
                category = f"http {response.status}"
            raise RequestFailure(
                category,
                f"HTTP {response.status} after {attempt + 1} attempts",
                status=response.status,
            )
        if response.status != 200:
            raise RequestFailure(
                f"http {response.status}",
                f"HTTP {response.status}",
                status=response.status,
            )
        return response
