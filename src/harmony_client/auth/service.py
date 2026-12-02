"""Shared explicit login, API verification and native credential persistence."""

from collections.abc import Callable
from copy import copy
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

from harmony_client.api.client import ProvisioningClient
from harmony_client.auth.loopback import relay_callback
from harmony_client.auth.manager import SessionManager, SessionStatus
from harmony_client.auth.oauth_client import DeviceAuthorization, OAuthClient
from harmony_client.auth.session import UserSession, UserSessionProvider
from harmony_client.auth.store import CredentialStore
from harmony_client.config import DEFAULT_DEVICE_LOGIN_TIMEOUT, DEFAULT_LOGIN_TIMEOUT, Profile, login_profile
from harmony_client.results import ApiResult, ClientError, ErrorCode, JsonValue, OperationResult, ResultStatus


@dataclass(frozen=True, slots=True)
class _LoginSessionProvider:
    session: UserSession = field(repr=False)

    async def get_session(self, profile: Profile) -> UserSession:
        if self.session.profile != profile or self.session.expires_at <= datetime.now(UTC):
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED, "The login session is no longer usable. Sign in again."
            )
        return self.session


class AuthService:
    def __init__(
        self,
        profile: Profile,
        *,
        store: CredentialStore | None = None,
        oauth_client: OAuthClient | None = None,
        api_transport: httpx.AsyncBaseTransport | None = None,
        progress: Callable[[str], None] = lambda message: None,
        browser_ready: Callable[[str, bool], None] | None = None,
        device_ready: Callable[[DeviceAuthorization], None] | None = None,
    ) -> None:
        self._profile = profile
        self._store = store
        self._progress = progress
        self._browser_ready = browser_ready
        self._device_ready = device_ready
        self._oauth = (
            oauth_client
            if oauth_client is not None
            else OAuthClient(profile, browser_ready=self._report_browser, device_ready=self._report_device)
        )
        self._sessions = SessionManager(profile, store=store, oauth_client=self._oauth)
        self._transport = api_transport

    def with_profile(self, profile: Profile) -> "AuthService":
        """Keep storage and transport dependencies while changing the OAuth registration."""
        if profile == self._profile:
            return self
        service = copy(self)
        service._profile = profile
        service._oauth = self._oauth.with_profile(
            profile, browser_ready=service._report_browser, device_ready=service._report_device
        )
        service._sessions = SessionManager(profile, store=self._store, oauth_client=service._oauth)
        return service

    @property
    def session_provider(self) -> UserSessionProvider:
        return self._sessions

    def _report_browser(self, url: str, opened: bool) -> None:
        if self._browser_ready is not None:
            self._browser_ready(url, opened)
        elif not opened:
            self._progress("Open this sign-in link in a browser that can reach this machine's localhost:")
            self._progress(url)
            self._progress(f"Auth issuer: {self._profile.issuer}")
            self._progress(
                f"If the browser cannot reach localhost, run harmony --profile {self._profile.name} auth complete in another host terminal."
            )

    def _report_device(self, instructions: DeviceAuthorization) -> None:
        if self._device_ready is not None:
            self._device_ready(instructions)
        else:
            self._progress("Open this link in any browser and enter the user code:")
            self._progress(instructions.verification_uri)
            self._progress(f"User code: {instructions.user_code}")
            self._progress(f"Waiting up to {instructions.expires_in:g} seconds for approval...")

    async def complete_login(self, redirect_url: str) -> OperationResult:
        try:
            await relay_callback(self._profile.callback_url, redirect_url)
        except ClientError as error:
            return OperationResult("auth complete", ResultStatus.FAILED, error=error)
        return OperationResult(
            "auth complete",
            ResultStatus.COMPLETE,
            data={
                "profile": self._profile.name,
                "callback_received": True,
                "message": "Callback delivered. Check the original login command or MCP sign_in status for completion.",
            },
        )

    async def run(
        self, command: str, *, verify: bool = False, timeout: float | None = None, method: str | None = None
    ) -> OperationResult:
        method = self._profile.login_method if method is None else method
        if command in {"setup", "login"} and method in ("browser", "device"):
            selected = login_profile(self._profile, method)
            if selected != self._profile:
                return await self.with_profile(selected).run(command, verify=verify, timeout=timeout, method=method)
        data: dict[str, JsonValue] = {
            "profile": self._profile.name,
            "client_id": self._profile.client_id,
            "method": method,
            "authenticated": None,
            "api_verified": None,
        }
        login = None
        handed_off = False
        try:
            if command == "logout":
                result = await self._sessions.logout()
                data.update(authenticated=False, session_removed=result.removed, revocation=result.revocation)
                return OperationResult("auth logout", ResultStatus.COMPLETE, data=data)
            if command in {"setup", "login"}:
                data["session_saved"] = False
                if method == "device":
                    self._progress("Starting Harmony device sign-in...")
                    login = await self._oauth.device_login(
                        timeout=DEFAULT_DEVICE_LOGIN_TIMEOUT if timeout is None else timeout
                    )
                elif method == "browser":
                    self._progress("Starting Harmony browser sign-in...")
                    login = await self._oauth.login(timeout=DEFAULT_LOGIN_TIMEOUT if timeout is None else timeout)
                else:
                    raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Sign-in method must be browser or device.")
                session = login.session
            elif command == "status":
                session = await self._sessions.get_session(self._profile)
                login = None
            else:
                raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Unknown authentication command.")
            status = SessionStatus(
                self._profile.name,
                True,
                session.principal.subject,
                session.expires_at,
            )
            data.update(status.as_dict())
            if login is not None or verify:
                data["api_verified"] = False
                self._progress("Checking Harmony API access...")
                probe = await self._verify_api(session)
                data["verification"] = {
                    "operation": "list_agents",
                    "status_code": probe.status_code,
                    "request_event_id": probe.request_event_id,
                }
                error = _verification_error(probe)
                if error is not None:
                    return OperationResult(
                        _operation(command), ResultStatus.FAILED, data=data, status_code=probe.status_code, error=error
                    )
                data["api_verified"] = True
            if login is not None:
                handed_off = True
                await self._sessions.save_login(login)
                data["session_saved"] = True
            return OperationResult(_operation(command), ResultStatus.COMPLETE, data=data)
        except ClientError as error:
            if error.code == ErrorCode.AUTHENTICATION_REQUIRED and data["authenticated"] is None:
                data["authenticated"] = False
            return OperationResult(_operation(command), ResultStatus.FAILED, data=data, error=error)
        finally:
            if login is not None and not handed_off:
                await self._oauth.revoke_unsaved(login.refresh_token)

    async def _verify_api(self, session: UserSession) -> ApiResult:
        provider = _LoginSessionProvider(session)
        async with ProvisioningClient(self._profile, provider, transport=self._transport) as client:
            return await client.execute("list_agents", {"limit": 1})


def _operation(command: str) -> str:
    return "setup" if command == "setup" else f"auth {command}"


def _verification_error(result: ApiResult) -> ClientError | None:
    if result.status_code == 401:
        return ClientError(
            ErrorCode.AUTHENTICATION_REQUIRED, "Harmony rejected the session. Sign in again to continue."
        )
    if result.status_code == 403:
        return ClientError(ErrorCode.INSUFFICIENT_PERMISSIONS, "The signed-in account cannot read Harmony agents.")
    if result.status_code != 200:
        return ClientError(
            ErrorCode.PROVISIONING_ERROR,
            "Could not verify Harmony API access. Check the API endpoint and connectivity.",
        )
    data = result.data
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return ClientError(ErrorCode.INVALID_RESPONSE, "Harmony returned an unexpected account-verification response.")
    if data.get("next_cursor") is not None and not isinstance(data["next_cursor"], str):
        return ClientError(ErrorCode.INVALID_RESPONSE, "Harmony returned an unexpected account-verification response.")
    return None
