"""Local MCP dispatch/argument boundaries with outbound requests forbidden."""

import json

import pytest
from mcp import types

from harmony_client.mcp.tools import MCPTools

from .helpers import AGENT_ID
from .helpers import mcp_context as setup


async def test_unadvertised_names_never_dispatch_to_internal_operations():
    client, context, sessions = setup(lambda request: pytest.fail("No backend request permitted."))
    async with client:
        for name in [
            "list_agents",
            "allocate_endpoint",
            "delete_skill",
            "private-secret-tool",
            "execute",
            "raw_request",
            "get_credential",
            "delete_agent",
            "update_agent_configuration",
            "get_skill_integration_config_schema",
            "/v1/agents",
            "../credentials",
            "https://unreviewed.test/admin",
        ]:
            result = await MCPTools().call_tool(
                context, types.CallToolRequestParams(name=name, arguments={"url": "https://unreviewed.test"})
            )
            assert result.is_error and sessions.calls == 0, name
            assert result.structured_content["error"]["code"] == "unknown_tool", name
            assert name not in json.dumps(result.structured_content), name
            assert "unreviewed.test" not in result.model_dump_json(), name


async def test_routing_identity_and_hidden_fields_are_not_tool_overrides():
    client, context, sessions = setup(lambda request: pytest.fail("No backend request permitted."))
    async with client:
        for field, value in [
            ("url", "https://unreviewed.test"),
            ("api_url", "http://127.0.0.1/admin"),
            ("path", "/internal/credentials"),
            ("method", "DELETE"),
            ("tenant_id", "another-account"),
            ("Authorization", "private-marker"),
            ("operation", "delete_agent"),
            ("processing_config_id", "private-marker"),
        ]:
            result = await MCPTools().call_tool(
                context, types.CallToolRequestParams(name="get_agent", arguments={"agent_id": AGENT_ID, field: value})
            )
            assert result.is_error and sessions.calls == 0, field
            assert result.structured_content["error"]["code"] == "invalid_arguments", field
            assert (
                "private-marker" not in result.model_dump_json() and "unreviewed.test" not in result.model_dump_json()
            ), field


async def test_identifiers_cannot_become_paths_or_headers():
    client, context, sessions = setup(lambda request: pytest.fail("No backend request permitted."))
    async with client:
        for identifier in [
            "../credentials",
            "%2e%2e%2fcredentials",
            "https://unreviewed.test",
            "00000000-0000-4000-8000-000000000001?tenant_id=other",
            "00000000-0000-4000-8000-000000000001\nX-Extra: value",
        ]:
            result = await MCPTools().call_tool(
                context, types.CallToolRequestParams(name="get_agent", arguments={"agent_id": identifier})
            )
            assert result.is_error and sessions.calls == 0, identifier
            assert result.structured_content["error"]["code"] == "invalid_arguments", identifier
            assert identifier not in json.dumps(result.structured_content), identifier
