"""Configuration discovery and diagnostics through shared CLI/MCP dispatch."""

import json
from copy import deepcopy
from typing import Any, cast

import httpx
import pytest
from jsonschema import Draft202012Validator, FormatChecker
from mcp import Client

from harmony_client.cli.commands import OperationCommands
from harmony_client.contracts.skill_configuration import lead_configuration_payload
from harmony_client.mcp.server import create_server
from harmony_client.operations import skills

from .helpers import make_context
from .test_agent_preflight import definition, reply


def metadata():
    common = [
        {"key": "label", "input": "text", "required": True, "max_length": 120},
        {"key": "question", "input": "textarea", "required": True, "max_length": 500},
        {"key": "required", "input": "boolean", "required": True},
    ]
    kinds = ["full_name", "email_address", "date_of_birth", "phone_number", "boolean", "free_text", "single_choice"]
    types = []
    for kind in kinds:
        fields = deepcopy(common)
        if kind == "single_choice":
            fields.append(
                {
                    "key": "choices",
                    "input": "list",
                    "required": True,
                    "min_items": 2,
                    "max_items": 10,
                    "item_max_length": 120,
                }
            )
        types.append({"type": kind, "fields": fields})
    return {
        "skill_type": "LEAD_QUALIFICATION",
        "version": 1,
        "display_label": "Lead Qualification",
        "information_gathering": {"min_items": 1, "max_items": 20, "supported_types": types},
    }


@pytest.mark.parametrize("surface", ["shared", "cli", "mcp"])
async def test_describe_preserves_live_metadata_and_adds_usable_payload(surface):
    source = metadata()
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET" and request.url.path.endswith(
            "/skills/types/LEAD_QUALIFICATION/integration-config-schema"
        )
        return httpx.Response(200, json=source)

    client, context, sessions = make_context(handler)
    args = {"skill_type": "LEAD_QUALIFICATION"}
    if surface == "cli":
        result = await OperationCommands(
            client.profile, sessions=sessions, api_transport=httpx.MockTransport(handler)
        ).run("describe_skill_configuration", args)
        data = result.data
    elif surface == "mcp":
        server = create_server(client.profile, sessions=sessions, api_transport=httpx.MockTransport(handler))
        async with Client(server, cache=None) as connection:
            assert len((await connection.list_tools()).tools) == 32
            result = await connection.call_tool("describe_skill_configuration", args)
            assert not result.is_error
            data = result.structured_content["data"]
    else:
        async with client:
            result = await skills.describe_skill_configuration(context, args)
            assert result.ok and result.status_code == 200
            data = result.data
    assert isinstance(data, dict)
    assert all(data[key] == value for key, value in source.items())
    schema = cast(dict[str, Any], data["integration_config_schema"])
    Draft202012Validator.check_schema(schema)
    example = cast(dict[str, Any], data["integration_config_example"])
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    validator.validate(example)
    assert not validator.is_valid({"information_gathering": example["information_gathering"]["items"]})
    assert not validator.is_valid({"schema_version": 1, "information_gathering": {"some-uuid": {}}})
    assert len(requests) == 1


def test_schema_uses_server_types_fields_limits_and_optional_questions():
    source = metadata()
    source["information_gathering"]["max_items"] = 3
    source["information_gathering"]["supported_types"][0]["fields"][0]["max_length"] = 4
    guidance = lead_configuration_payload(source)
    validator = Draft202012Validator(guidance["integration_config_schema"], format_checker=FormatChecker())
    example = lead_configuration_payload(metadata())["integration_config_example"]
    assert not validator.is_valid(example)
    example["information_gathering"]["items"][0]["label"] = "Name"
    assert validator.is_valid(example)
    assert example["information_gathering"]["items"][1]["required"] is False
    for kind in [item["type"] for item in source["information_gathering"]["supported_types"]]:
        question = deepcopy(example["information_gathering"]["items"][0])
        question.update(type=kind)
        if kind == "single_choice":
            question["choices"] = ["One", "Two"]
        validator.validate({"schema_version": 1, "information_gathering": {"items": [question]}})
    bad = deepcopy(example)
    bad["information_gathering"]["items"][1]["choices"] = ["Same", "Same"]
    assert not validator.is_valid(bad)
    bad = deepcopy(example)
    bad["information_gathering"]["items"][0]["question"] = " padded "
    assert not validator.is_valid(bad)
    assert "integration_config_example" not in guidance


@pytest.mark.parametrize(
    "change", ["other_skill", "new_version", "boolean_version", "no_types", "unknown_input", "bad_limit"]
)
def test_unrecognized_metadata_does_not_invent_a_payload(change):
    source = metadata()
    if change == "other_skill":
        source["skill_type"] = "SCHEDULING"
    elif change == "new_version":
        source["version"] = 2
    elif change == "boolean_version":
        source["version"] = True
    elif change == "no_types":
        source["information_gathering"]["supported_types"] = []
    elif change == "unknown_input":
        source["information_gathering"]["supported_types"][0]["fields"][0]["input"] = {"unexpected": True}
    else:
        source["information_gathering"]["max_items"] = -1
    assert lead_configuration_payload(source) == {}


@pytest.mark.parametrize("surface", ["shared", "cli", "mcp"])
@pytest.mark.parametrize("status", [200, 422])
async def test_preflight_reports_specific_skill_paths_without_writes_or_input(surface, status):
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/validate"):
            issue = {
                "path": "information_gathering.items.0.question",
                "code": "required",
                "message": "private-message",
                "input": "private-value",
                "params": {"secret": "private-value"},
            }
            body = (
                {"valid": False, "errors": [issue], "integration_config": {"secret": "private-value"}}
                if status == 200
                else {"detail": {"errors": [issue]}}
            )
            return httpx.Response(status, json=body)
        return reply(request)

    client, context, sessions = make_context(handler)
    args: dict[str, Any] = {"definition": definition()}
    if surface == "cli":
        result = await OperationCommands(
            client.profile, sessions=sessions, api_transport=httpx.MockTransport(handler)
        ).run("create_agent", args)
        body = result.as_dict()
    elif surface == "mcp":
        server = create_server(client.profile, sessions=sessions, api_transport=httpx.MockTransport(handler))
        async with Client(server, cache=None) as connection:
            result = await connection.call_tool("create_agent", args)
            assert result.is_error
            body = result.structured_content
    else:
        async with client:
            result = await context.preflight_agent_definition(args["definition"])
            body = result.as_dict()
            assert result.steps[-1].error is not None and result.steps[-1].status.value == "failed"
    assert body["status_code"] == 422 and not body["ok"] and body["configuration_submitted"] is False
    assert cast(dict[str, Any], body["error"])["details"] == [
        {
            "path": ["skills", 0, "create", "integration_config", "information_gathering", "items", 0, "question"],
            "rule": "required",
        }
    ]
    assert "private-" not in json.dumps(body)
    assert len(requests) == 2
    assert all(
        request.method == "GET" or request.url.path.endswith("/integration-config/validate") for request in requests
    )


@pytest.mark.parametrize("shape", ["domain", "pydantic", "malformed"])
async def test_validation_details_prefix_the_correct_skill_and_preserve_multiple_rules(shape):
    count = 0

    def handler(request):
        nonlocal count
        if not request.url.path.endswith("/validate"):
            return reply(request)
        count += 1
        if count == 1:
            return reply(request)
        if shape == "domain":
            return httpx.Response(
                200,
                json={
                    "valid": False,
                    "errors": [
                        {"path": "schema_version", "code": "unsupported_schema_version"},
                        {"path": "information_gathering.items.1.key", "code": "duplicate_key"},
                    ],
                },
            )
        if shape == "pydantic":
            return httpx.Response(
                422,
                json={
                    "detail": [
                        {
                            "loc": ["body", "integration_config", "information_gathering", "items", 1, "key"],
                            "type": "value_error",
                            "msg": "private-message",
                            "input": "private-value",
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "valid": False,
                "errors": [
                    "private-value",
                    {"path": {"private": True}, "code": "required"},
                    {"path": "private-path", "code": {"private": True}},
                ],
            },
        )

    client, context, _ = make_context(handler)
    async with client:
        result = await context.preflight_agent_definition(definition())
    assert result.error is not None and result.status_code == 422
    issues = result.error.issues
    prefix = ("skills", 1, "create", "integration_config")
    if shape == "domain":
        assert [(issue.path, issue.rule) for issue in issues] == [
            (prefix + ("schema_version",), "unsupported_schema_version"),
            (prefix + ("information_gathering", "items", 1, "key"), "duplicate_key"),
        ]
    elif shape == "pydantic":
        assert issues[0].path == prefix + ("information_gathering", "items", 1, "key")
        assert issues[0].rule == "value_error"
    else:
        assert issues[0].path == prefix and issues[0].rule == "server_configuration"
    assert "private-" not in json.dumps(result.as_dict())
