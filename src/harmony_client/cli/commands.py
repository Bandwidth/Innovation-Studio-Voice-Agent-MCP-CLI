"""CLI dispatch through shared authentication and domain operations."""

import asyncio
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import cast

import httpx

from harmony_client.api.client import Invocation, ProvisioningClient
from harmony_client.auth.manager import SessionManager, SessionStatus
from harmony_client.auth.oauth_client import OAuthClient
from harmony_client.auth.policy import has_tool_permission
from harmony_client.auth.session import AccessTokenVerifier, UserSession, UserSessionProvider
from harmony_client.auth.store import CredentialStore
from harmony_client.config import Profile
from harmony_client.contracts.agent_definition import (
    load_agent_definition_schema,
    public_input_schema,
    validate_agent_definition,
)
from harmony_client.operations import OPERATION_HANDLERS as _HANDLERS
from harmony_client.operations import OperationContext
from harmony_client.registry import PUBLIC_TOOLS, PUBLIC_TOOLS_BY_NAME
from harmony_client.results import ApiResult, ClientError, ErrorCode, JsonValue, OperationResult, ResultStatus


@dataclass(frozen=True, slots=True)
class CommandSpec:
    path: tuple[str, ...]
    operation: str
    positional: str | None = None


CLI_COMMANDS = (
    CommandSpec(("agents", "types"), "describe_agent_types"),
    CommandSpec(("agents", "get"), "get_agent", "agent_id"),
    CommandSpec(("agents", "create-basic"), "create_agent"),
    CommandSpec(("agents", "route"), "route_calls_to_agent", "agent_id"),
    CommandSpec(("agents", "skills", "add"), "add_agent_skill", "agent_id"),
    CommandSpec(("agents", "find"), "find_agents"),
    CommandSpec(("agents", "update"), "update_agent", "agent_id"),
    CommandSpec(("agents", "go-live"), "go_live_agent", "agent_id"),
    CommandSpec(("agents", "pause"), "pause_agent", "agent_id"),
    CommandSpec(("agents", "retire"), "retire_agent", "agent_id"),
    CommandSpec(("skills", "get"), "get_skill", "skill_id"),
    CommandSpec(("skills", "schema"), "describe_skill_configuration", "skill_type"),
    CommandSpec(("skills", "update"), "update_skill", "skill_id"),
    CommandSpec(("skills", "find"), "find_skills"),
    CommandSpec(("knowledge", "create"), "create_knowledge_base"),
    CommandSpec(("knowledge", "get"), "get_knowledge_base", "knowledge_base_id"),
    CommandSpec(("knowledge", "find"), "find_knowledge_bases"),
    CommandSpec(("faqs", "list"), "list_faqs", "knowledge_base_id"),
    CommandSpec(("faqs", "remove"), "remove_faq", "chunk_id"),
    CommandSpec(("faqs", "add"), "add_faq", "knowledge_base_id"),
    CommandSpec(("faqs", "replace"), "replace_faq", "chunk_id"),
    CommandSpec(("connections", "list"), "list_connections"),
    CommandSpec(("calendars", "list"), "list_calendars", "credential_id"),
    CommandSpec(("calendars", "connect"), "connect_calendar", "provider"),
    CommandSpec(("routes", "list"), "list_call_routes"),
    CommandSpec(("calls", "find"), "find_calls"),
    CommandSpec(("calls", "recordings"), "get_call_recordings"),
    CommandSpec(("calls", "inspect"), "inspect_call", "call_sid"),
    CommandSpec(("calls", "analytics"), "get_call_analytics"),
    CommandSpec(("calls", "feedback", "set"), "set_call_feedback", "call_sid"),
    CommandSpec(("leads", "find"), "find_leads"),
    CommandSpec(("leads", "reviewed", "set"), "set_lead_reviewed", "call_sid"),
)


class DiscoveryCommands:
    def run(self, command: str, *, tool: str | None = None) -> OperationResult:
        if command == "tools list":
            paths = {spec.operation: ["harmony", *spec.path] for spec in CLI_COMMANDS}
            tools = cast(
                list[JsonValue],
                [
                    {
                        "name": spec.name,
                        "description": spec.description,
                        "category": spec.category,
                        "required_permissions": list(spec.required_permissions),
                        "annotations": spec.annotations.as_dict(),
                        "cli_command": paths[spec.name],
                    }
                    for spec in PUBLIC_TOOLS
                ],
            )
            return OperationResult(command, ResultStatus.COMPLETE, data={"count": len(tools), "tools": tools})
        if command == "schema" and tool == "agent-definition":
            return OperationResult(
                command, ResultStatus.COMPLETE, data={"tool": tool, "input_schema": load_agent_definition_schema()}
            )
        if command == "schema" and tool is not None and tool in PUBLIC_TOOLS_BY_NAME:
            return OperationResult(
                command,
                ResultStatus.COMPLETE,
                data={"tool": tool, "input_schema": public_input_schema(tool)},
            )
        return OperationResult(
            command,
            ResultStatus.FAILED,
            error=ClientError(ErrorCode.UNKNOWN_TOOL, "Choose a public tool name from 'harmony tools list'."),
        )


class DefinitionCommands:
    @staticmethod
    def validate(document: object) -> OperationResult:
        from harmony_client.operations.onboarding import definition_summary

        definition = validate_agent_definition(document)
        return OperationResult(
            "agents validate",
            ResultStatus.COMPLETE,
            data={"valid": True, "online": False, "summary": definition_summary(definition)},
            configuration_submitted=False,
        )

    def __init__(
        self,
        profile: Profile,
        *,
        sessions: UserSessionProvider | None = None,
        api_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._profile = profile
        self._sessions = sessions
        self._transport = api_transport

    async def preflight(self, document: object) -> OperationResult:
        definition = validate_agent_definition(document)
        sessions = self._sessions if self._sessions is not None else SessionManager(self._profile)
        async with ProvisioningClient(self._profile, sessions, transport=self._transport) as client:
            return await OperationContext(client).preflight_agent_definition(definition)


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

        async def report(message: str) -> None:
            self._progress(f"Harmony creation: {message}")

        async with ProvisioningClient(self._profile, sessions, transport=self._transport) as client:
            return await _HANDLERS[operation](
                OperationContext(client), arguments, invocation=Invocation(progress=report)
            )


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
