"""Curated MCP schemas, current-session visibility, and shared-operation dispatch."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import TYPE_CHECKING, Any

from mcp import MCPError, types
from mcp.server.context import ServerRequestContext

from harmony_client.api.client import Invocation
from harmony_client.api.errors import client_error_result
from harmony_client.config import Profile
from harmony_client.contracts import load_contracts
from harmony_client.contracts.agent_definition import public_input_schema, public_tool_description
from harmony_client.mcp.auth import SIGN_IN_TOOL, sign_in_tool
from harmony_client.mcp.instructions import login_required_message
from harmony_client.operations import OPERATION_HANDLERS
from harmony_client.registry import PUBLIC_TOOLS, PUBLIC_TOOLS_BY_NAME
from harmony_client.results import ClientError, ErrorCode, OperationResult, ResultStatus

if TYPE_CHECKING:
    from harmony_client.mcp.server import MCPRuntime

_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "operation": {"type": "string"},
        "ok": {"type": "boolean"},
        "status": {"type": "string", "enum": [status.value for status in ResultStatus]},
        "data": {},
        "pending": {"type": ["boolean", "null"]},
        "outcome_unknown": {"type": "boolean"},
    },
    "required": ["operation", "ok", "status", "data", "pending", "outcome_unknown"],
    "additionalProperties": True,
}


_MODE_GUIDANCE = {
    "create_agent": (
        "Use either primitive fields (name, voice and greeting are required) or definition alone. "
        "Do not mix definition with other fields. The server validates the selected mode before any API call."
    ),
    "add_agent_skill": (
        "Use either agent_id, skill_name, description and skill_type with optional creation fields, "
        "or only agent_id and skill_id to attach an existing skill. "
        "The server rejects mixed modes and validates required fields before any API call."
    ),
}


def _input_schema(name: str) -> dict[str, Any]:
    schema = deepcopy(public_input_schema(name))
    if name in _MODE_GUIDANCE:
        # Hosts can reject root unions; dispatch still validates the complete schema.
        schema.pop("oneOf", None)
        schema["description"] = _MODE_GUIDANCE[name]
        if name == "add_agent_skill":
            schema["required"] = ["agent_id"]
    return schema


def tool_result(result: OperationResult, *, profile: Profile | None = None) -> types.CallToolResult:
    envelope = result.as_dict()
    summary = f"{result.operation}: {result.status.value.replace('_', ' ')}."
    if result.resource_id is not None:
        summary += f" Resource ID: {json.dumps(result.resource_id, ensure_ascii=True)}."
    if result.has_unknown_outcome:
        summary += " Inspect current state before another write; the mutation may have been accepted."
    elif result.status == ResultStatus.PARTIAL_FAILURE:
        summary += " Inspect retained steps and resource IDs before continuing."
    elif result.status in {ResultStatus.INCOMPLETE, ResultStatus.UNATTEMPTED}:
        summary += " Inspect retained progress; submission is incomplete."
    elif result.pending and result.operation == "sign_in":
        summary += " Let the user complete the returned sign-in instructions, then call sign_in with action=status after the returned delay."
    elif result.pending:
        summary += " Backend processing is pending; read the resource to confirm readiness."
    elif result.status == ResultStatus.REQUIRES_BROWSER_AUTHORIZATION:
        summary += " Open the authorization URL in the result and complete browser consent."
    if result.error is not None:
        summary += " " + (
            login_required_message(profile)
            if profile is not None
            and result.error.code == ErrorCode.AUTHENTICATION_REQUIRED
            and result.operation != "sign_in"
            else result.error.message
        )
    return types.CallToolResult(
        content=[
            types.TextContent(type="text", text=summary),
            types.TextContent(type="text", text=json.dumps(envelope, ensure_ascii=True, allow_nan=False)),
        ],
        structured_content=envelope,
        is_error=not result.ok,
    )


class MCPTools:
    def __init__(self) -> None:
        schemas = load_contracts()["tools"]
        self._tools = {
            spec.name: types.Tool(
                name=spec.name,
                description=" ".join(filter(None, (public_tool_description(spec.name), _MODE_GUIDANCE.get(spec.name)))),
                input_schema=_input_schema(spec.name)
                if spec.name in {"create_agent", "update_agent", "add_agent_skill"}
                else deepcopy(schemas[spec.name]["input_schema"]),
                output_schema=deepcopy(_OUTPUT_SCHEMA),
                annotations=types.ToolAnnotations.model_validate(spec.annotations.as_dict()),
                _meta={
                    "harmony/category": spec.category,
                    "harmony/requiredPermissions": list(spec.required_permissions),
                },
            )
            for spec in PUBLIC_TOOLS
        }

    async def list_tools(
        self, context: ServerRequestContext[MCPRuntime], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        if params is not None and params.cursor is not None:
            raise MCPError(-32602, "The Harmony tool catalog is returned in one page; omit cursor.")
        runtime = context.lifespan_context
        try:
            session = await runtime.sessions.get_session(runtime.profile)
            if session.profile != runtime.profile:
                raise ClientError(
                    ErrorCode.AUTHENTICATION_REQUIRED, "The available session belongs to another profile."
                )
        except ClientError as error:
            if error.code == ErrorCode.AUTHENTICATION_REQUIRED:
                return types.ListToolsResult(tools=[sign_in_tool(runtime.profile)])
            raise MCPError(-32002, error.message, data=error.as_dict()) from None
        except Exception:
            raise MCPError(
                -32002,
                "Harmony session verification is unavailable. Try again later.",
                data={"code": ErrorCode.AUTHENTICATION_UNAVAILABLE.value},
            ) from None
        return types.ListToolsResult(
            tools=[
                sign_in_tool(runtime.profile),
                *[self._tools[spec.name].model_copy(deep=True) for spec in PUBLIC_TOOLS],
            ]
        )

    async def call_tool(
        self, context: ServerRequestContext[MCPRuntime], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        if params.name == SIGN_IN_TOOL.name:
            runtime = context.lifespan_context
            if runtime.sign_in is None:
                return tool_result(
                    OperationResult(
                        "sign_in",
                        ResultStatus.FAILED,
                        error=ClientError(
                            ErrorCode.AUTHENTICATION_UNAVAILABLE, "Sign-in is unavailable in this server context."
                        ),
                    )
                )
            notify = context.session.send_tool_list_changed if context.protocol_version < "2026-07-28" else None
            try:
                result = await runtime.sign_in.run(params.arguments or {}, notify=notify)
            except ClientError as error:
                result = OperationResult("sign_in", ResultStatus.FAILED, error=error)
            except Exception:
                result = OperationResult(
                    "sign_in",
                    ResultStatus.FAILED,
                    error=ClientError(
                        ErrorCode.AUTHENTICATION_UNAVAILABLE, "Harmony sign-in is unavailable. Try again later."
                    ),
                )
            return tool_result(result, profile=runtime.profile)
        spec = PUBLIC_TOOLS_BY_NAME.get(params.name)
        if spec is None:
            return tool_result(
                OperationResult(
                    "unknown",
                    ResultStatus.FAILED,
                    status_code=404,
                    error=ClientError(ErrorCode.UNKNOWN_TOOL, "Unknown Harmony tool. Use a name from tools/list."),
                )
            )
        invocation = Invocation()
        progress_count = 0

        async def report(message: str) -> None:
            nonlocal progress_count
            progress_count += 1
            await context.session.report_progress(progress_count, message=message)

        invocation.progress = report
        try:
            result = await OPERATION_HANDLERS[spec.name](
                context.lifespan_context.operations, params.arguments or {}, invocation=invocation
            )
        except ClientError as error:
            response = client_error_result(error, event_id=str(invocation.event_id), request_id=None)
            result = OperationResult(
                spec.name,
                ResultStatus.FAILED,
                data=response.data,
                status_code=response.status_code,
                request_event_id=response.request_event_id,
                error=error,
            )
        except Exception:
            may_write = not spec.annotations.read_only_hint
            result = OperationResult(
                spec.name,
                ResultStatus.OUTCOME_UNKNOWN if may_write else ResultStatus.FAILED,
                status_code=500,
                outcome_unknown=may_write,
                request_event_id=str(invocation.event_id),
                error=ClientError(
                    ErrorCode.OUTCOME_UNKNOWN if may_write else ErrorCode.PROVISIONING_ERROR,
                    "The tool could not complete. Inspect current state before another write.",
                ),
            )
        return tool_result(result, profile=context.lifespan_context.profile)
