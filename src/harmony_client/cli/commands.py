"""CLI dispatch through shared authentication and domain operations."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType

import httpx

from harmony_client.api.client import ProvisioningClient
from harmony_client.auth.manager import SessionManager, SessionStatus
from harmony_client.auth.oauth_client import OAuthClient
from harmony_client.auth.policy import has_tool_permission
from harmony_client.auth.session import AccessTokenVerifier, UserSession, UserSessionProvider
from harmony_client.auth.store import CredentialStore
from harmony_client.config import Profile
from harmony_client.operations import OperationContext, agents, calls, connections, knowledge, skills
from harmony_client.registry import PUBLIC_TOOLS_BY_NAME
from harmony_client.results import ApiResult, ClientError, ErrorCode, JsonValue, OperationResult, ResultStatus

type OperationHandler = Callable[[OperationContext, Mapping[str, JsonValue]], Awaitable[OperationResult]]

_HANDLERS: Mapping[str, OperationHandler] = MappingProxyType(
    {
        handler.__name__: handler
        for handler in (
            agents.describe_agent_types,
            agents.get_agent,
            agents.create_agent,
            agents.route_calls_to_agent,
            agents.find_agents,
            agents.update_agent,
            agents.go_live_agent,
            agents.pause_agent,
            agents.retire_agent,
            skills.get_skill,
            skills.describe_skill_configuration,
            skills.add_agent_skill,
            skills.update_skill,
            skills.find_skills,
            knowledge.create_knowledge_base,
            knowledge.get_knowledge_base,
            knowledge.list_faqs,
            knowledge.remove_faq,
            knowledge.find_knowledge_bases,
            knowledge.add_faq,
            knowledge.replace_faq,
            connections.list_connections,
            connections.list_calendars,
            connections.list_call_routes,
            connections.connect_calendar,
            calls.find_calls,
            calls.get_call_recordings,
            calls.find_leads,
            calls.inspect_call,
            calls.get_call_analytics,
            calls.set_call_feedback,
            calls.set_lead_reviewed,
        )
    }
)


class OperationCommands:
    def __init__(
        self,
        profile: Profile,
        *,
        sessions: UserSessionProvider | None = None,
        api_transport: httpx.AsyncBaseTransport | None = None,
        progress: Callable[[str], None] = lambda message: None,
    ) -> None:
        self._profile = profile
        self._sessions = sessions
        self._transport = api_transport
        self._progress = progress

    async def run(self, operation: str, arguments: Mapping[str, JsonValue]) -> OperationResult:
        if operation not in PUBLIC_TOOLS_BY_NAME or operation not in _HANDLERS:
            return OperationResult(
                "unknown",
                ResultStatus.FAILED,
                error=ClientError(ErrorCode.UNKNOWN_TOOL, "Unknown Harmony operation."),
            )
        sessions = self._sessions if self._sessions is not None else SessionManager(self._profile)
        self._progress(f"Running Harmony operation: {operation}")
        async with ProvisioningClient(self._profile, sessions, transport=self._transport) as client:
            return await _HANDLERS[operation](OperationContext(client), arguments)


@dataclass(frozen=True, slots=True)
class _VerifiedSessionProvider:
    session: UserSession = field(repr=False)

    async def get_session(self, profile: Profile) -> UserSession:
        if self.session.profile != profile or self.session.expires_at <= datetime.now(UTC):
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED, "The login session is no longer usable. Sign in again."
            )
        return self.session


class AuthCommands:
    def __init__(
        self,
        profile: Profile,
        *,
        store: CredentialStore | None = None,
        verifier: AccessTokenVerifier | None = None,
        oauth_client: OAuthClient | None = None,
        api_transport: httpx.AsyncBaseTransport | None = None,
        progress: Callable[[str], None] = lambda message: None,
    ) -> None:
        self._profile = profile
        verifier = verifier if verifier is not None else AccessTokenVerifier(profile)
        self._oauth = oauth_client if oauth_client is not None else OAuthClient(profile, verifier=verifier)
        self._sessions = SessionManager(profile, store=store, verifier=verifier, oauth_client=self._oauth)
        self._transport = api_transport
        self._progress = progress

    async def run(self, command: str, *, verify: bool = False, timeout: float = 180) -> OperationResult:
        data: dict[str, JsonValue] = {"profile": self._profile.name, "authenticated": None, "api_verified": None}
        try:
            if command == "logout":
                result = await self._sessions.logout()
                data.update(authenticated=False, session_removed=result.removed, revocation=result.revocation)
                return OperationResult("auth logout", ResultStatus.COMPLETE, data=data)
            if command in {"setup", "login"}:
                data["session_saved"] = False
                self._progress("Starting Harmony browser sign-in...")
                login = await self._oauth.login(timeout=timeout)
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
                tuple(sorted(session.principal.permissions)),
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
                try:
                    await self._sessions.save_login(login)
                except Exception:
                    # Revoke the unsaved login without touching an older stored session.
                    if login.refresh_token is not None:
                        with suppress(Exception):
                            async with asyncio.timeout(30):
                                await self._oauth.revoke(login.refresh_token)
                    raise
                data["session_saved"] = True
            return OperationResult(_operation(command), ResultStatus.COMPLETE, data=data)
        except ClientError as error:
            if error.code == ErrorCode.AUTHENTICATION_REQUIRED and data["authenticated"] is None:
                data["authenticated"] = False
            return OperationResult(_operation(command), ResultStatus.FAILED, data=data, error=error)

    async def _verify_api(self, session: UserSession) -> ApiResult:
        if not has_tool_permission(session.principal, "harmony:read"):
            if not session.principal.permissions and "profile" not in session.principal.scopes:
                raise ClientError(
                    ErrorCode.INSUFFICIENT_PERMISSIONS,
                    "No Harmony permissions were included. Allow the profile OAuth scope on the client, add it to the local profile's scopes, and sign in again.",
                )
            raise ClientError(
                ErrorCode.INSUFFICIENT_PERMISSIONS,
                "API verification requires the Harmony account permission harmony:read.",
            )
        provider = _VerifiedSessionProvider(session)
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
