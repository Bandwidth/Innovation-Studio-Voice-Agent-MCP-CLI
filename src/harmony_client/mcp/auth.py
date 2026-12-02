"""Explicit MCP login with one bounded browser or device attempt per server process."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import ceil
from time import monotonic

import httpx
from mcp import types

from harmony_client.auth.oauth_client import DeviceAuthorization
from harmony_client.auth.service import AuthService
from harmony_client.auth.session import UserSessionProvider
from harmony_client.config import DEFAULT_DEVICE_LOGIN_TIMEOUT, DEFAULT_LOGIN_TIMEOUT, Profile, login_profile
from harmony_client.results import ClientError, ErrorCode, JsonValue, OperationResult, ResultStatus, ValidationIssue

SIGN_IN_TOOL = types.Tool(
    name="sign_in",
    description=(
        "Sign in to Harmony on this machine. Use only when the user requests sign-in or agrees to it. "
        "No existing session is required. Start with action='start', let the user complete the configured login, "
        "then check action='status' after the returned delay. Set method='device' on start for remote or "
        "sandboxed browsers that cannot reach this machine's localhost. Show verification_uri and user_code "
        "while awaiting_device_approval; the user enters that code in the browser, never in this tool. "
        "Omit method to use the configured profile's login method. Browser login uses loopback PKCE. "
        "An explicit method selects the matching bundled OAuth client and saved session. Always show the returned "
        "authorization_url for the user to open in a browser that can reach this machine's localhost. "
        "Preparing responses have no URL yet; awaiting_browser responses include authorization_url and expiry. "
        "For an isolated browser the user can run harmony auth complete in a host terminal. "
        "Never ask for passwords, tokens or callback "
        "codes. action='cancel' stops this pending login without logging out an existing session. "
        "After success refresh tool discovery; all 32 business tools become available in addition to sign_in."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["start", "status", "cancel"], "default": "start"},
            "method": {"type": "string", "enum": ["browser", "device"]},
        },
        "additionalProperties": False,
    },
    annotations=types.ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
    ),
    _meta={"harmony/category": "authentication", "harmony/requiredPermissions": []},
)


def sign_in_tool(profile: Profile) -> types.Tool:
    tool = SIGN_IN_TOOL.model_copy(deep=True)
    tool.input_schema["properties"]["method"]["default"] = profile.login_method
    tool.description = (
        tool.description or ""
    ) + f" Current profile: {profile.name}; default method: {profile.login_method}."
    return tool


class MCPSignIn:
    def __init__(
        self,
        profile: Profile,
        *,
        service: AuthService | None = None,
        api_transport: httpx.AsyncBaseTransport | None = None,
        select_profile: Callable[[Profile, UserSessionProvider], Awaitable[None]] | None = None,
    ) -> None:
        self._profile = profile
        self._url: str | None = None
        self._opened: bool | None = None
        self._deadline: float | None = None
        self._expires_at: str | None = None
        self._method = profile.login_method
        self._select_profile = select_profile
        self._device: DeviceAuthorization | None = None
        self._task: asyncio.Task[None] | None = None
        self._result: OperationResult | None = None
        self._lock = asyncio.Lock()
        self._service = service or AuthService(
            profile, api_transport=api_transport, browser_ready=self.browser_ready, device_ready=self.device_ready
        )

    def browser_ready(self, url: str, opened: bool) -> None:
        if self._url != url:
            self._deadline = monotonic() + DEFAULT_LOGIN_TIMEOUT
            self._expires_at = (datetime.now(UTC) + timedelta(seconds=DEFAULT_LOGIN_TIMEOUT)).isoformat()
        self._url, self._opened = url, opened

    def device_ready(self, instructions: DeviceAuthorization) -> None:
        self._device = instructions
        self._deadline = monotonic() + instructions.expires_in
        self._expires_at = (datetime.now(UTC) + timedelta(seconds=instructions.expires_in)).isoformat()

    async def run(
        self,
        arguments: dict[str, JsonValue],
        *,
        notify: Callable[[], Awaitable[None]] | None = None,
    ) -> OperationResult:
        action = arguments.get("action", "start")
        method = arguments.get("method", self._profile.login_method)
        if (
            set(arguments) - {"action", "method"}
            or action not in ("start", "status", "cancel")
            or method not in ("browser", "device")
            or ("method" in arguments and action != "start")
        ):
            return OperationResult(
                "sign_in",
                ResultStatus.FAILED,
                status_code=422,
                error=ClientError(
                    ErrorCode.INVALID_ARGUMENTS,
                    "Use action: start, status or cancel; start optionally accepts method: browser or device. No credentials or URLs are accepted.",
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
                return self._result if self._result is not None else self._pending()
            if action == "status" and self._result is not None and not self._result.ok:
                return self._result
            if action == "start":
                assert isinstance(method, str)
                selected = login_profile(self._profile, method)
                if selected != self._profile:
                    service = self._service.with_profile(selected)
                    if self._select_profile is not None:
                        await self._select_profile(selected, service.session_provider)
                    self._profile, self._service = selected, service
                    self._result = None
                    await self._notify(notify)
                self._method = method
            current = await self._service.run("status", verify=True)
            if (
                action == "status"
                or current.ok
                or current.error is None
                or current.error.code != ErrorCode.AUTHENTICATION_REQUIRED
            ):
                return replace(current, operation="sign_in")
            self._result = None
            self._url, self._opened = None, None
            self._deadline, self._expires_at = None, None
            self._device = None
            assert isinstance(method, str)
            self._method = method
            self._task = asyncio.create_task(self._login(notify))
            return self._pending()

    def _pending(self) -> OperationResult:
        data: dict[str, JsonValue] = {
            "profile": self._profile.name,
            "issuer": self._profile.issuer,
            "client_id": self._profile.client_id,
            "method": self._method,
            "phase": "awaiting_browser" if self._url is not None else "preparing",
            "login_in_progress": True,
            "browser_opened": self._opened if self._url is not None else None,
            "retry_after_seconds": 2,
            "message": (
                "Open authorization_url in a browser that can reach this machine's localhost. "
                "The browser launch result does not confirm a visible window. Then call sign_in with action=status."
                if self._url is not None
                else "Preparing sign-in. Call sign_in with action=status after retry_after_seconds."
            ),
        }
        if self._method == "browser":
            data["callback_url"] = self._profile.callback_url
        if self._device is not None:
            data.update(
                phase="awaiting_device_approval",
                verification_uri=self._device.verification_uri,
                user_code=self._device.user_code,
                expires_at=self._expires_at,
                message="Open verification_uri in any browser and enter user_code to approve Harmony sign-in. Then call sign_in with action=status.",
            )
            if self._device.verification_uri_complete is not None:
                data["verification_uri_complete"] = self._device.verification_uri_complete
        if self._url is not None:
            data["authorization_url"] = self._url
        if self._deadline is not None:
            data["expires_at"] = self._expires_at
            data["expires_in_seconds"] = max(0, ceil(self._deadline - monotonic()))
        return OperationResult("sign_in", ResultStatus.PENDING, data=data)

    async def _login(self, notify: Callable[[], Awaitable[None]] | None) -> None:
        try:
            timeout = DEFAULT_DEVICE_LOGIN_TIMEOUT if self._method == "device" else DEFAULT_LOGIN_TIMEOUT
            async with asyncio.timeout(timeout + 120):
                self._result = replace(
                    await self._service.run("setup", timeout=timeout, method=self._method), operation="sign_in"
                )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            self._result = OperationResult(
                "sign_in",
                ResultStatus.FAILED,
                data={"profile": self._profile.name, "login_in_progress": False, "expires_in_seconds": 0},
                error=ClientError(
                    ErrorCode.AUTHENTICATION_REQUIRED,
                    "Sign-in timed out. Start sign_in again and use the new sign-in instructions.",
                ),
            )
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
            self._device = None
        await self._notify(notify)

    async def _notify(self, notify: Callable[[], Awaitable[None]] | None) -> None:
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
        self._device = None
        self._opened = None
        self._deadline, self._expires_at = None, None
