"""Short-lived, loopback-only OAuth callback; never an MCP HTTP listener."""

import asyncio
import hmac
import math
from dataclasses import dataclass, field
from types import TracebackType
from typing import Self
from urllib.parse import parse_qs, urlsplit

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


class LoopbackReceiver:
    """Bind before launching the browser, accept one matching response, close.

    Invalid requests cannot consume a login. State/code/error values are never
    reflected in responses or logged. The port is fixed by client registration;
    only the listener's lifetime is temporary. localhost binds IPv4 loopback.
    """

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

    async def wait(self, *, timeout: float = 180) -> AuthorizationCallback:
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
