"""Temporary OAuth callback listener on loopback."""

import asyncio
import hmac
import math
from dataclasses import dataclass, field
from types import TracebackType
from typing import Self
from urllib.parse import parse_qs, urlsplit

import httpx

from harmony_client.config import DEFAULT_LOGIN_TIMEOUT
from harmony_client.results import ClientError, ConfigurationError, ErrorCode


@dataclass(frozen=True, slots=True)
class AuthorizationCallback:
    code: str | None = field(default=None, repr=False)
    denied: bool = False


def validate_callback_url(callback_url: str) -> None:
    """The exact registered URL is reused; this listener does not serve TLS."""
    parsed = urlsplit(callback_url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
        or not parsed.port
        or not parsed.path.startswith("/")
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ConfigurationError("Browser login requires a registered HTTP loopback callback with an explicit port.")


async def relay_callback(callback_url: str, redirect_url: str) -> None:
    """Relay a user-pasted redirect only to the registered local listener, which validates state."""
    validate_callback_url(callback_url)
    try:
        expected, supplied = urlsplit(callback_url), urlsplit(redirect_url)
        if (
            not redirect_url
            or len(redirect_url) > 8192
            or any(ord(char) <= 32 or ord(char) == 127 for char in redirect_url)
            or (supplied.scheme, supplied.netloc, supplied.path) != (expected.scheme, expected.netloc, expected.path)
            or supplied.fragment
            or not supplied.query
        ):
            raise ValueError
    except ValueError:
        raise ClientError(
            ErrorCode.INVALID_ARGUMENTS, "Paste the full redirect URL for the selected profile's callback."
        ) from None
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client:
            response = await client.get(redirect_url)
    except httpx.HTTPError:
        raise ClientError(
            ErrorCode.AUTHENTICATION_REQUIRED,
            "No reachable login callback. Keep a sign-in attempt running on this host and try again before it expires.",
        ) from None
    if response.status_code != 200:
        raise ClientError(
            ErrorCode.AUTHENTICATION_REQUIRED,
            "The pending login rejected this callback. Use its current redirect URL or start a new sign-in attempt.",
        )


class LoopbackReceiver:
    """Accept one matching callback while invalid attempts leave login active."""

    def __init__(self, callback_url: str, state: str, issuer: str, *, require_issuer: bool = False) -> None:
        validate_callback_url(callback_url)
        if not state:
            raise ValueError("A callback requires an expected state.")
        self._url = urlsplit(callback_url)
        self._state = state
        self._issuer = issuer
        self._require_issuer = require_issuer
        self._server: asyncio.Server | None = None
        self._result: asyncio.Future[AuthorizationCallback] | None = None
        self._handlers: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Self:
        self._result = asyncio.get_running_loop().create_future()
        host = "127.0.0.1" if self._url.hostname == "localhost" else self._url.hostname
        try:
            self._server = await asyncio.start_server(self._accept, host, self._url.port, limit=8192)
        except OSError:
            raise ConfigurationError(
                "Could not open the registered login callback port. Close another login attempt and try again."
            ) from None
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
        handlers = tuple(self._handlers)
        for handler in handlers:
            handler.cancel()
        await asyncio.gather(*handlers, return_exceptions=True)
        if self._result is not None and not self._result.done():
            self._result.cancel()

    async def wait(self, *, timeout: float = DEFAULT_LOGIN_TIMEOUT) -> AuthorizationCallback:
        if self._result is None:
            raise RuntimeError("The callback listener must be open before waiting.")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("The login timeout must be positive and finite.")
        try:
            return await asyncio.wait_for(asyncio.shield(self._result), timeout)
        except TimeoutError:
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED, "Browser login timed out. Start login again to continue."
            ) from None

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._handle(reader, writer))
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        status = "400 Bad Request"
        message = "Invalid login callback. Return to the original sign-in window."
        try:
            async with asyncio.timeout(5):
                head = await reader.readuntil(b"\r\n\r\n")
                callback = self._parse(head)
                if callback is not None and self._result is not None and not self._result.done():
                    self._result.set_result(callback)
                    status = "200 OK"
                    message = "Sign-in response received. You may close this window and return to Harmony."
                body = f"<!doctype html><title>Harmony sign-in</title><p>{message}</p>".encode("ascii")
                writer.write(
                    f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n"
                    f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                    "Referrer-Policy: no-referrer\r\nContent-Security-Policy: default-src 'none'\r\n"
                    "Connection: close\r\n\r\n".encode("ascii")
                    + body
                )
                await writer.drain()
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    def _parse(self, head: bytes) -> AuthorizationCallback | None:
        if len(head) > 8192:
            return None
        lines = head.decode("ascii").split("\r\n")
        method, target, version = lines[0].split(" ")
        headers = [line.split(":", 1) for line in lines[1:] if line]
        hosts = [value.strip().lower() for key, value in headers if key.lower() == "host"]
        parsed = urlsplit(target)
        if (
            method != "GET"
            or version != "HTTP/1.1"
            or not target.startswith("/")
            or parsed.scheme
            or parsed.netloc
            or parsed.fragment
            or parsed.path != self._url.path
            or hosts != [self._url.netloc.lower()]
        ):
            return None
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=16, errors="strict")
        if any(len(values) != 1 for values in query.values()):
            return None
        state = query.get("state", [""])[0]
        if not hmac.compare_digest(state.encode("utf-8"), self._state.encode("utf-8")):
            return None
        issuer = query.get("iss", [None])[0]
        if (issuer is not None and issuer != self._issuer) or (self._require_issuer and issuer is None):
            return None
        code = query.get("code", [""])[0]
        error = query.get("error", [""])[0]
        if bool(code) == bool(error):
            return None
        return AuthorizationCallback(code=code or None, denied=bool(error))
