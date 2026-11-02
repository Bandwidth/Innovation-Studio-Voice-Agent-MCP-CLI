"""MCP catalog, session visibility, shared dispatch, and result boundaries."""

import asyncio
import json
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from typing import Any, cast

import httpx
import pytest
from jsonschema import Draft202012Validator
from mcp import Client, MCPError, types
from mcp.server.context import ServerRequestContext

from harmony_client.auth.session import VerifiedSession
from harmony_client.cli.commands import _HANDLERS
from harmony_client.contracts.agent_definition import public_input_schema, public_tool_description
from harmony_client.mcp.server import MCPRuntime, create_server
from harmony_client.mcp.tools import MCPTools, tool_result
from harmony_client.operations import OPERATION_HANDLERS
from harmony_client.registry import PUBLIC_TOOLS_BY_NAME
from harmony_client.results import ClientError, ErrorCode, OperationResult, OperationStep, ResultStatus

from .helpers import AGENT_ID, SKILL_ID, make_context

tools_module = import_module("harmony_client.mcp.tools")


def setup(handler=lambda request: httpx.Response(200, json={})):
    client, operations, sessions = make_context(handler)
    context = ServerRequestContext(
        session=cast(Any, None),
        lifespan_context=MCPRuntime(client.profile, sessions, operations),
        protocol_version="2025-11-25",
        method="tools/list",
        request_id=1,
    )
    return client, context, sessions


def assert_result(result: types.CallToolResult):
    body = result.structured_content
    assert isinstance(body, dict)
    assert isinstance(result.content[0], types.TextContent)
    assert isinstance(result.content[1], types.TextContent)
    assert json.loads(result.content[1].text) == body
    schema = MCPTools()._tools["get_agent"].output_schema
    assert schema is not None
    Draft202012Validator(schema).validate(body)
    return body


def test_cli_and_mcp_use_the_same_fixed_function_table() -> None:
    assert _HANDLERS is OPERATION_HANDLERS
    assert set(OPERATION_HANDLERS) == set(PUBLIC_TOOLS_BY_NAME) and len(OPERATION_HANDLERS) == 32


async def test_catalog_preserves_all_public_schemas_annotations_and_metadata() -> None:
    client, context, sessions = setup()
    async with client:
        result = await MCPTools().list_tools(context, None)
    assert len(result.tools) == 32 and result.next_cursor is None and sessions.calls == 1
    assert {tool.name for tool in result.tools} == set(PUBLIC_TOOLS_BY_NAME)
    for tool in result.tools:
        spec = PUBLIC_TOOLS_BY_NAME[tool.name]
        assert tool.input_schema == public_input_schema(tool.name)
        assert tool.description == public_tool_description(spec.name) and tool.annotations is not None
        assert tool.annotations.model_dump(by_alias=True, exclude_none=True) == spec.annotations.as_dict()
        assert tool.meta == {
            "harmony/category": spec.category,
            "harmony/requiredPermissions": list(spec.required_permissions),
        }
        assert tool.output_schema is not None
        Draft202012Validator.check_schema(tool.input_schema)
        Draft202012Validator.check_schema(tool.output_schema)
        assert not set(spec.hidden_parameters) & set(tool.input_schema.get("properties", {}))


@pytest.mark.parametrize(
    "permissions,present,absent",
    [
        ({"harmony:read"}, {"get_agent", "find_agents", "get_skill"}, {"create_agent", "pause_agent", "update_skill"}),
        ({"harmony:write"}, {"create_agent", "add_faq", "update_skill"}, {"get_agent", "find_agents", "pause_agent"}),
        ({"harmony:admin", "harmony:*"}, set(), set(PUBLIC_TOOLS_BY_NAME)),
    ],
)
async def test_permission_visibility_uses_exact_current_grants(permissions, present, absent) -> None:
    client, context, sessions = setup()
    sessions.principal = replace(sessions.principal, permissions=frozenset(permissions))
    async with client:
        names = {tool.name for tool in (await MCPTools().list_tools(context, None)).tools}
    assert present <= names and not absent & names


async def test_list_visibility_changes_without_restarting_and_copies_schema_objects() -> None:
    client, context, sessions = setup()
    adapter = MCPTools()
    async with client:
        first = await adapter.list_tools(context, None)
        first.tools[0].input_schema["properties"] = {"private-input": {}}
        sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:read"}))
        second = await adapter.list_tools(context, None)
    assert len(first.tools) == 32 and len(second.tools) < 32 and sessions.calls == 2
    assert "create_agent" not in {tool.name for tool in second.tools}
    assert "private-input" not in json.dumps([tool.model_dump() for tool in second.tools])


@pytest.mark.parametrize("kind", ["missing", "unavailable", "unexpected", "other_profile"])
async def test_list_errors_are_actionable_without_leaking_or_returning_an_empty_account(kind, monkeypatch) -> None:
    client, context, sessions = setup()
    if kind == "missing":
        sessions.error = ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Sign in first.")
    elif kind == "unavailable":
        sessions.error = ClientError(ErrorCode.AUTHENTICATION_UNAVAILABLE, "Session verification unavailable.")
    elif kind == "unexpected":

        async def fail(profile):
            raise RuntimeError("private-bearer-token")

        monkeypatch.setattr(sessions, "get_session", fail)
    else:

        async def wrong(profile):
            return VerifiedSession(
                replace(profile, name="other"),
                "private-bearer-token",
                sessions.principal,
                datetime.now(UTC) + timedelta(hours=1),
            )

        monkeypatch.setattr(sessions, "get_session", wrong)
    async with client:
        with pytest.raises(MCPError) as caught:
            await MCPTools().list_tools(context, None)
    assert caught.value.code == (-32001 if kind in {"missing", "other_profile"} else -32002)
    if kind in {"missing", "other_profile"}:
        assert "harmony --profile unit setup" in caught.value.message
    assert "private-bearer-token" not in str(caught.value) + json.dumps(caught.value.data)


async def test_catalog_rejects_unneeded_cursors_without_session_access() -> None:
    client, context, sessions = setup()
    async with client:
        with pytest.raises(MCPError) as caught:
            await MCPTools().list_tools(context, types.PaginatedRequestParams(cursor="private-cursor"))
    assert caught.value.code == -32602 and sessions.calls == 0 and "private-cursor" not in str(caught.value)


@pytest.mark.parametrize("name", ["list_agents", "allocate_endpoint", "delete_skill", "private-secret-tool"])
async def test_private_unknown_names_never_reach_sessions_or_http(name) -> None:
    def unexpected(request):
        pytest.fail("Private names must not reach HTTP.")

    client, context, sessions = setup(unexpected)
    async with client:
        result = await MCPTools().call_tool(context, types.CallToolRequestParams(name=name, arguments={}))
    body = assert_result(result)
    assert result.is_error and body["error"]["code"] == "unknown_tool" and sessions.calls == 0
    assert name not in json.dumps(body)


async def test_direct_read_returns_the_shared_envelope_and_never_exposes_the_token() -> None:
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET" and request.url.path == f"/custom/v1/agents/{AGENT_ID}"
        assert request.headers["authorization"] == "Bearer controlled-user-token"
        return httpx.Response(200, json={"id": AGENT_ID, "name": "Example", "status": "ready"})

    client, context, sessions = setup(handler)
    async with client:
        result = await MCPTools().call_tool(
            context, types.CallToolRequestParams(name="get_agent", arguments={"agent_id": AGENT_ID})
        )
    body = assert_result(result)
    assert not result.is_error and body["data"]["name"] == "Example" and body["resource_id"] == AGENT_ID
    assert body["status_code"] == 200 and len(requests) == sessions.calls == 1
    assert "controlled-user-token" not in result.model_dump_json()


async def test_accepted_write_is_success_with_pending_ids_and_no_automatic_polling() -> None:
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "POST" and request.url.path == "/custom/v1/knowledgeBases"
        assert json.loads(request.content) == {"name": "Sales"}
        return httpx.Response(202, json={"resource_id": AGENT_ID, "event_id": SKILL_ID, "status": "pending"})

    client, context, _ = setup(handler)
    async with client:
        result = await MCPTools().call_tool(
            context, types.CallToolRequestParams(name="create_knowledge_base", arguments={"name": "Sales"})
        )
    body = assert_result(result)
    assert not result.is_error and body["pending"] is True and body["event_ids"] == [SKILL_ID]
    assert body["request_event_id"] and len(requests) == 1
    assert isinstance(result.content[0], types.TextContent)
    assert "confirm readiness" in result.content[0].text


@pytest.mark.parametrize("kind", ["denied_after_list", "revoked_after_list", "missing_required", "hidden_parameter"])
async def test_calls_recheck_the_outbound_session_and_public_schema(kind) -> None:
    def unexpected(request):
        pytest.fail("Rejected invocations must not reach HTTP.")

    client, context, sessions = setup(unexpected)
    adapter = MCPTools()
    async with client:
        await adapter.list_tools(context, None)
        if kind == "denied_after_list":
            sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:read"}))
            name, args = "create_knowledge_base", {"name": "Sales"}
        elif kind == "revoked_after_list":
            sessions.error = ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Run harmony setup.")
            name, args = "get_agent", {"agent_id": AGENT_ID}
        elif kind == "missing_required":
            name, args = "get_agent", {}
        else:
            name, args = (
                "route_calls_to_agent",
                {"agent_id": AGENT_ID, "endpoint_id": "+15555550100", "processing_config_id": "private-hidden-input"},
            )
        result = await adapter.call_tool(context, types.CallToolRequestParams(name=name, arguments=args))
    body = assert_result(result)
    expected = {"denied_after_list": 403, "revoked_after_list": 401, "missing_required": 422, "hidden_parameter": 422}[
        kind
    ]
    assert result.is_error and body["status_code"] == expected
    assert "private-hidden-input" not in result.model_dump_json()
    if kind in {"missing_required", "hidden_parameter"}:
        assert sessions.calls == 1


async def test_partial_faq_replacement_retains_accepted_delete_and_stops_without_retry() -> None:
    requests = []

    def handler(request):
        requests.append(request)
        if request.method == "DELETE":
            return httpx.Response(202, json={"resource_id": "old-faq", "event_id": SKILL_ID, "status": "pending"})
        return httpx.Response(403, json={"detail": "private-backend-detail"})

    client, context, _ = setup(handler)
    async with client:
        result = await MCPTools().call_tool(
            context,
            types.CallToolRequestParams(
                name="replace_faq",
                arguments={"knowledge_base_id": AGENT_ID, "chunk_id": "old-faq", "question": "Q?", "answer": "A."},
            ),
        )
    body = assert_result(result)
    assert result.is_error and body["status"] == "partial_failure" and body["pending"] is True
    assert body["event_ids"] == [SKILL_ID] and len(body["steps"]) == 2
    assert [r.method for r in requests] == ["DELETE", "POST"]
    assert "private-backend-detail" not in result.model_dump_json()


async def test_uncertain_mutation_keeps_error_marker_and_does_not_retry() -> None:
    requests = []

    def handler(request):
        requests.append(request)
        raise httpx.ReadTimeout("private-transport-error", request=request)

    client, context, _ = setup(handler)
    async with client:
        result = await MCPTools().call_tool(
            context, types.CallToolRequestParams(name="create_knowledge_base", arguments={"name": "Sales"})
        )
    body = assert_result(result)
    assert result.is_error and body["outcome_unknown"] is True and body["status"] == "outcome_unknown"
    assert len(requests) == 1 and "private-transport-error" not in result.model_dump_json()


@pytest.mark.parametrize("status", list(ResultStatus))
def test_result_mapping_preserves_every_shared_status_and_progress(status) -> None:
    result = OperationResult(
        "create_agent",
        status,
        data={"nested": {"value": "data"}},
        resource_id=AGENT_ID,
        event_ids=(SKILL_ID,),
        resources={"agent_id": AGENT_ID},
        unattempted={"skills": (1, 2)},
        configuration_submitted=False,
    )
    mapped = tool_result(result)
    body = assert_result(mapped)
    assert body == result.as_dict() and mapped.is_error == (not result.ok)


def test_unknown_nested_step_and_terminal_characters_survive_as_safe_json() -> None:
    original = OperationResult(
        "replace_faq",
        ResultStatus.PARTIAL_FAILURE,
        resource_id="value\x1b[31m",
        steps=(OperationStep("create", ResultStatus.OUTCOME_UNKNOWN),),
    )
    mapped = tool_result(original)
    assert assert_result(mapped)["outcome_unknown"] is True and mapped.is_error
    assert all(isinstance(part, types.TextContent) and "\x1b" not in part.text for part in mapped.content)


@pytest.mark.parametrize(
    "name,arguments,unknown",
    [("get_agent", {"agent_id": AGENT_ID}, False), ("create_knowledge_base", {"name": "Sales"}, True)],
)
async def test_unexpected_errors_do_not_expose_exception_text(name, arguments, unknown, monkeypatch) -> None:
    async def fail(context, arguments, *, invocation=None):
        raise RuntimeError("private-bearer-token")

    monkeypatch.setattr(tools_module, "OPERATION_HANDLERS", {**OPERATION_HANDLERS, name: fail})
    client, context, _ = setup()
    async with client:
        result = await MCPTools().call_tool(context, types.CallToolRequestParams(name=name, arguments=arguments))
    body = assert_result(result)
    assert result.is_error and body["outcome_unknown"] == unknown and body["request_event_id"]
    assert "private-bearer-token" not in result.model_dump_json()


async def test_cancellation_propagates_without_a_false_success(monkeypatch) -> None:
    async def cancel(context, arguments, *, invocation=None):
        raise asyncio.CancelledError()

    monkeypatch.setattr(tools_module, "OPERATION_HANDLERS", {**OPERATION_HANDLERS, "get_agent": cancel})
    client, context, _ = setup()
    async with client:
        with pytest.raises(asyncio.CancelledError):
            await MCPTools().call_tool(
                context, types.CallToolRequestParams(name="get_agent", arguments={"agent_id": AGENT_ID})
            )


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_sdk_client_lists_and_calls_shared_tools_in_both_protocol_modes(mode) -> None:
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"id": AGENT_ID, "name": "SDK Example", "status": "ready"})

    client, _, sessions = setup(handler)
    server = create_server(client.profile, sessions=sessions, api_transport=httpx.MockTransport(handler))
    async with Client(server, mode=mode, cache=None) as connection:
        assert sessions.calls == 0
        catalog = await connection.list_tools()
        assert len(catalog.tools) == 32 and sessions.calls == 1
        result = await connection.call_tool("get_agent", {"agent_id": AGENT_ID})
        assert assert_result(result)["data"]["name"] == "SDK Example" and not result.is_error
    assert len(requests) == 1 and sessions.calls == 2


async def test_sdk_list_missing_login_returns_protocol_error_not_empty_catalog() -> None:
    client, _, sessions = setup()
    sessions.error = ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Run harmony setup.")
    server = create_server(
        client.profile, sessions=sessions, api_transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))
    )
    async with Client(server, mode="legacy", cache=None) as connection:
        with pytest.raises(MCPError) as caught:
            await connection.list_tools()
        assert caught.value.code == -32001 and "harmony --profile unit setup" in caught.value.message


_STDIO_BOOTSTRAP = """
import sys
from datetime import UTC, datetime, timedelta
import httpx
from labs_auth import Principal
from harmony_client.auth.session import VerifiedSession
from harmony_client.cli import main as cli
from harmony_client.config import Profile
from harmony_client.mcp import server
from harmony_client.results import ClientError, ErrorCode

profile = Profile(name="unit", api_url="https://provisioning.unit.test", api_prefix="/custom/v1")
cli.load_profile = lambda name: profile
class Sessions:
    async def get_session(self, selected):
        assert selected == profile
        if "signed-out" in sys.argv:
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Run harmony setup.")
        principal = Principal(subject="offline-user", subject_type="user",
                              permissions=frozenset({"harmony:read", "harmony:write"}))
        return VerifiedSession(profile, "offline-test-token", principal,
                               datetime.now(UTC) + timedelta(hours=1))
server.SessionManager = lambda selected: Sessions()
def handler(request):
    assert request.method == "GET" and request.url.path.endswith("/agents/00000000-0000-4000-8000-000000000001")
    assert request.headers["authorization"] == "Bearer offline-test-token"
    return httpx.Response(200, json={"id": "00000000-0000-4000-8000-000000000001", "name": "Wire Example"})
original = server.ProvisioningClient
class Client(original):
    def __init__(self, selected, sessions, **kwargs):
        super().__init__(selected, sessions, transport=httpx.MockTransport(handler))
server.ProvisioningClient = Client
sys.exit(cli.main(["--profile", "unit", "mcp", "serve"]))
"""


@pytest.mark.parametrize("signed_in", [True, False])
async def test_actual_stdio_catalog_and_dispatch_without_user_credentials(signed_in) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        "-c",
        _STDIO_BOOTSTRAP,
        *([] if signed_in else ["signed-out"]),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=1024 * 1024,
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None

    async def request(identifier, method, params=None):
        assert process.stdin is not None and process.stdout is not None
        message = {"jsonrpc": "2.0", "id": identifier, "method": method}
        if params is not None:
            message["params"] = params
        process.stdin.write(json.dumps(message).encode() + b"\n")
        await process.stdin.drain()
        response = json.loads(await asyncio.wait_for(process.stdout.readline(), 5))
        assert response["id"] == identifier and "offline-test-token" not in json.dumps(response)
        return response

    try:
        initialized = await request(
            1,
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "offline-wire-test", "version": "1"},
            },
        )
        assert "tools" in initialized["result"]["capabilities"]
        process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        catalog = await request(2, "tools/list")
        called = await request(3, "tools/call", {"name": "get_agent", "arguments": {"agent_id": AGENT_ID}})
        if signed_in:
            assert {tool["name"] for tool in catalog["result"]["tools"]} == set(PUBLIC_TOOLS_BY_NAME)
            assert called["result"].get("isError", False) is False
            assert called["result"]["structuredContent"]["data"]["name"] == "Wire Example"
            assert json.loads(called["result"]["content"][1]["text"]) == called["result"]["structuredContent"]
        else:
            assert catalog["error"]["code"] == -32001 and "harmony --profile unit setup" in catalog["error"]["message"]
            assert called["result"]["isError"] is True
            assert called["result"]["structuredContent"]["error"]["code"] == "authentication_required"
        rejected = await request(4, "tools/call", {"name": "allocate_endpoint", "arguments": {}})
        assert rejected["result"]["isError"] is True
        assert rejected["result"]["structuredContent"]["error"]["code"] == "unknown_tool"
        process.stdin.close()
        await asyncio.wait_for(process.wait(), 5)
        assert process.returncode == 0 and not await process.stdout.read()
        assert b"offline-test-token" not in await process.stderr.read()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
