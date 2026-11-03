"""Bounded metadata fetching and per-verifier discovery/signing-key caches."""

import asyncio
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from harmony_client.results import ClientError, ConfigurationError, ErrorCode

_FETCH_TIMEOUT = 5.0
_MAX_DOCUMENT_BYTES = 1024 * 1024
_FALLBACK_TTL = 900.0
_MAX_TTL = 86400.0
_STALE_WINDOW = 86400.0
_FORCE_INTERVAL = 30.0


@dataclass(frozen=True, slots=True)
class FetchResponse:
    status: int
    json: object = field(repr=False)
    headers: Mapping[str, str]


class AsyncFetcher(Protocol):
    async def __call__(self, url: str, *, headers: Mapping[str, str], timeout: float) -> FetchResponse: ...


def trusted_endpoint(issuer: str, value: object) -> str:
    if not isinstance(value, str) or not value or any(char.isspace() or ord(char) < 32 for char in value):
        raise ConfigurationError("Authentication endpoints must use the configured authentication origin.")
    origin, endpoint = urlsplit(issuer), urlsplit(value)
    if (
        (endpoint.scheme, endpoint.hostname, endpoint.port) != (origin.scheme, origin.hostname, origin.port)
        or endpoint.username is not None
        or endpoint.password is not None
        or endpoint.query
        or endpoint.fragment
    ):
        raise ConfigurationError("Authentication endpoints must use the configured authentication origin.")
    return value


async def fetch_metadata(url: str, *, headers: Mapping[str, str], timeout: float) -> FetchResponse:
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as http:
        async with http.stream("GET", url, headers={"Accept": "application/json", **headers}) as response:
            document = None
            if response.status_code == 200:
                body = bytearray()
                async for part in response.aiter_bytes():
                    body.extend(part)
                    if len(body) > _MAX_DOCUMENT_BYTES:
                        raise ValueError("Authentication metadata exceeds its size limit.")
                document = json.loads(body)
            return FetchResponse(response.status_code, document, response.headers)


@dataclass(frozen=True, slots=True)
class _Document[T]:
    url: str
    value: T
    headers: httpx.Headers
    expires_at: float
    stale_until: float


def _lifetimes(headers: httpx.Headers) -> tuple[float, float]:
    controls = {}
    for item in headers.get("cache-control", "").lower().split(","):
        key, _, value = item.strip().partition("=")
        controls[key] = value.strip('"')
    ttl = _FALLBACK_TTL
    try:
        if "max-age" in controls:
            ttl = float(max(0, int(controls["max-age"])))
        elif "expires" in headers:
            expires = parsedate_to_datetime(headers["expires"])
            ttl = max(0.0, (expires.replace(tzinfo=expires.tzinfo or UTC) - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        ttl = _FALLBACK_TTL
    try:
        ttl = max(0.0, ttl - max(0, int(headers.get("age", "0"))))
    except ValueError:
        pass
    if "no-store" in controls or "no-cache" in controls:
        return 0.0, 0.0
    return min(ttl, _MAX_TTL), 0.0 if "must-revalidate" in controls else _STALE_WINDOW


class MetadataCache[T]:
    """Keep one validated document; share in-flight work without sharing cancellation."""

    def __init__(self, fetcher: AsyncFetcher) -> None:
        self._fetcher = fetcher
        self._cached: _Document[T] | None = None
        self._pending: tuple[str, asyncio.Task[T]] | None = None
        self._force_after = 0.0

    async def get(self, url: str, validate: Callable[[object], T], *, force: bool = False) -> T:
        if self._pending is not None:
            pending_url, task = self._pending
            value = await asyncio.shield(task)
            if pending_url == url:
                return value
        cached = self._cached if self._cached is not None and self._cached.url == url else None
        now = monotonic()
        if force and now < self._force_after:
            if cached is not None and now < cached.stale_until:
                return cached.value
            raise ValueError("Authentication key refresh is cooling down.")
        if cached is not None and not force and now < cached.expires_at:
            return cached.value
        if force:
            self._force_after = now + _FORCE_INTERVAL
        task = asyncio.create_task(self._refresh(url, validate, cached))
        self._pending = (url, task)
        task.add_done_callback(self._completed)
        return await asyncio.shield(task)

    def _completed(self, task: asyncio.Task[T]) -> None:
        if self._pending is not None and self._pending[1] is task:
            self._pending = None
        if not task.cancelled():
            task.exception()

    async def _refresh(self, url: str, validate: Callable[[object], T], cached: _Document[T] | None) -> T:
        headers = {}
        if cached is not None:
            for source, target in (("etag", "If-None-Match"), ("last-modified", "If-Modified-Since")):
                if source in cached.headers:
                    headers[target] = cached.headers[source]
        try:
            async with asyncio.timeout(_FETCH_TIMEOUT):
                response = await self._fetcher(url, headers=headers, timeout=_FETCH_TIMEOUT)
            response_headers = httpx.Headers(response.headers)
            if response.status == 304 and cached is not None:
                value = cached.value
                response_headers = httpx.Headers({**dict(cached.headers), **dict(response_headers)})
            elif response.status == 200:
                value = validate(response.json)
            else:
                raise ValueError("Authentication metadata could not be fetched.")
            ttl, stale = _lifetimes(response_headers)
            now = monotonic()
            if "no-store" in response_headers.get("cache-control", "").lower():
                self._cached = None
            else:
                self._cached = _Document(url, value, response_headers, now + ttl, now + ttl + stale)
            return value
        except Exception:
            if cached is not None and monotonic() < cached.stale_until:
                return cached.value
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE,
                "Authentication metadata is unavailable. Try again when the auth service is reachable.",
            ) from None
