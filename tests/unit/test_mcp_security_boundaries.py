"""Local MCP dispatch/argument boundaries with outbound requests forbidden."""

import json

import pytest
from mcp import types

from harmony_client.mcp.tools import MCPTools

from .helpers import AGENT_ID
from .test_mcp_tools import setup


@pytest.mark.parametrize(
    "name",
    [
        "execute",
        "raw_request",
        "get_credential",
        "delete_agent",
        "update_agent_configuration",
        "get_skill_integration_config_schema",
        "/v1/agents",
        "../credentials",
        "https://unreviewed.test/admin",
    ],
)
async def test_unadvertised_names_never_dispatch_to_internal_operations(name):
    client, context, sessions = setup(lambda request: pytest.fail("No backend request permitted."))
    async with client:
        result = await MCPTools().call_tool(
            context, types.CallToolRequestParams(name=name, arguments={"url": "https://unreviewed.test"})
        )
    assert result.is_error and sessions.calls == 0
    body = result.structured_content
    assert body["error"]["code"] == "unknown_tool"
    assert "unreviewed.test" not in result.model_dump_json()


@pytest.mark.parametrize(
    "field,value",
    [
        ("url", "https://unreviewed.test"),
        ("api_url", "http://127.0.0.1/admin"),
        ("path", "/internal/credentials"),
        ("method", "DELETE"),
        ("tenant_id", "another-account"),
        ("Authorization", "private-marker"),
        ("operation", "delete_agent"),
        ("processing_config_id", "private-marker"),
    ],
)
async def test_routing_identity_and_hidden_fields_are_not_tool_overrides(field, value):
    client, context, sessions = setup(lambda request: pytest.fail("No backend request permitted."))
    async with client:
        result = await MCPTools().call_tool(
            context, types.CallToolRequestParams(name="get_agent", arguments={"agent_id": AGENT_ID, field: value})
        )
    assert result.is_error and sessions.calls == 0
    assert result.structured_content["error"]["code"] == "invalid_arguments"
    assert "private-marker" not in result.model_dump_json() and "unreviewed.test" not in result.model_dump_json()


@pytest.mark.parametrize(
    "identifier",
    [
        "../credentials",
        "%2e%2e%2fcredentials",
        "https://unreviewed.test",
        "00000000-0000-4000-8000-000000000001?tenant_id=other",
        "00000000-0000-4000-8000-000000000001\nX-Extra: value",
    ],
)
async def test_identifiers_cannot_become_paths_or_headers(identifier):
    client, context, sessions = setup(lambda request: pytest.fail("No backend request permitted."))
    async with client:
        result = await MCPTools().call_tool(
            context, types.CallToolRequestParams(name="get_agent", arguments={"agent_id": identifier})
        )
    assert result.is_error and sessions.calls == 0
    assert result.structured_content["error"]["code"] == "invalid_arguments"
    assert identifier not in json.dumps(result.structured_content)
