"""Explicit MCP login with one bounded browser attempt per server process."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace

import httpx
from mcp import types

from harmony_client.auth.service import AuthService
from harmony_client.config import Profile
from harmony_client.results import ClientError, ErrorCode, JsonValue, OperationResult, ResultStatus, ValidationIssue

SIGN_IN_TOOL = types.Tool(
    name="sign_in",
    description=(
        "Sign in to Harmony on this machine. Use only when the user requests sign-in or agrees to it. "
        "No existing session is required. Start with action='start', let the user complete browser login, "
        "then check action='status' after the returned delay. If the browser did not open, show the returned "
        "authorization_url for the user to open on this machine. Never ask for passwords, tokens or callback "
        "codes. action='cancel' stops this pending login without logging out an existing session. "
        "After success refresh tool discovery; up to 32 business tools become available in addition to sign_in."
    ),
    input_schema={
        "type": "object",
        "properties": {"action": {"type": "string", "enum": ["start", "status", "cancel"], "default": "start"}},
        "additionalProperties": False,
    },
    annotations=types.ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    ),
    _meta={"harmony/category": "authentication", "harmony/requiredPermissions": []},
)


class MCPSignIn:
    def __init__(
        self,
        profile: Profile,
        *,
        service: AuthService | None = None,
        api_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._profile = profile
        self._url: str | None = None
        self._opened = False
        self._task: asyncio.Task[None] | None = None
        self._result: OperationResult | None = None
        self._lock = asyncio.Lock()
        self._service = service or AuthService(profile, api_transport=api_transport, browser_ready=self.browser_ready)

    def browser_ready(self, url: str, opened: bool) -> None:
        self._url, self._opened = url, opened

    async def run(
        self,
        arguments: dict[str, JsonValue],
        *,
        notify: Callable[[], Awaitable[None]] | None = None,
    ) -> OperationResult:
        action = arguments.get("action", "start")
        if set(arguments) - {"action"} or action not in ("start", "status", "cancel"):
            return OperationResult(
                "sign_in",
                ResultStatus.FAILED,
                status_code=422,
                error=ClientError(
                    ErrorCode.INVALID_ARGUMENTS,
                    "Use only action: start, status or cancel. No credentials or URLs are accepted.",
                    issues=(ValidationIssue((), "sign_in_arguments"),),
                ),
            )
        async with self._lock:
            if action == "cancel":
                await self.close()
                self._result = OperationResult(
                    "sign_in", ResultStatus.COMPLETE, data={"profile": self._profile.name, "cancelled": True}
                )
                return self._result
            if self._task is not None and not self._task.done():
                return self._pending()
            if action == "status" and self._result is not None and not self._result.ok:
                return self._result
            current = await self._service.run("status", verify=True)
            if (
                action == "status"
                or current.ok
                or current.error is None
                or current.error.code != ErrorCode.AUTHENTICATION_REQUIRED
            ):
                return replace(current, operation="sign_in")
            self._result = None
            self._url, self._opened = None, False
            self._task = asyncio.create_task(self._login(notify))
            return self._pending()

    def _pending(self) -> OperationResult:
        data: dict[str, JsonValue] = {
            "profile": self._profile.name,
            "login_in_progress": True,
            "browser_opened": self._opened,
            "retry_after_seconds": 2,
            "message": "Let the user finish browser sign-in, then call sign_in with action=status.",
        }
        if self._url is not None:
            data["authorization_url"] = self._url
        return OperationResult("sign_in", ResultStatus.PENDING, data=data)

    async def _login(self, notify: Callable[[], Awaitable[None]] | None) -> None:
        try:
            async with asyncio.timeout(240):
                self._result = replace(await self._service.run("setup", timeout=180), operation="sign_in")
        except asyncio.CancelledError:
            raise
        except Exception:
            self._result = OperationResult(
                "sign_in",
                ResultStatus.FAILED,
                error=ClientError(
                    ErrorCode.AUTHENTICATION_UNAVAILABLE,
                    "Sign-in could not complete. Check browser and native credential-store access, then start again.",
                ),
            )
        finally:
            self._url = None
        if notify is not None:
            try:
                await asyncio.wait_for(notify(), timeout=2)
            except Exception:
                pass

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        self._url = None
