"""CLI dispatch through shared authentication and domain operations."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast

import httpx

from harmony_client.api.client import Invocation, ProvisioningClient
from harmony_client.auth.manager import SessionManager
from harmony_client.auth.service import AuthService
from harmony_client.auth.session import UserSessionProvider
from harmony_client.config import Profile
from harmony_client.contracts.agent_definition import (
    load_agent_definition_schema,
    public_input_schema,
    public_tool_description,
    validate_agent_definition,
)
from harmony_client.operations import OPERATION_HANDLERS as _HANDLERS
from harmony_client.operations import OperationContext
from harmony_client.registry import PUBLIC_TOOLS, PUBLIC_TOOLS_BY_NAME
from harmony_client.results import ClientError, ErrorCode, JsonValue, OperationResult, ResultStatus

AuthCommands = AuthService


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
                        "description": public_tool_description(spec.name),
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
