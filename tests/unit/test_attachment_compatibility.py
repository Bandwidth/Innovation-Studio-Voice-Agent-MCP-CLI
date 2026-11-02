"""Existing-resource attachment, metadata compatibility and ID identity."""

import json
from collections.abc import Callable
from dataclasses import replace
from importlib import import_module
from typing import Any, cast

import httpx
import pytest
from mcp import Client

from harmony_client.api.client import Invocation
from harmony_client.api.polling import PollPolicy
from harmony_client.cli.commands import OperationCommands
from harmony_client.contracts.agent_definition import effective_agent_type_metadata, public_input_schema
from harmony_client.mcp.server import create_server
from harmony_client.operations import OPERATION_HANDLERS
from harmony_client.operations.workflows import _attach_existing_skill

from .helpers import AGENT_ID, SKILL_ID, make_context
from .test_agent_preflight import definition

OTHER_ID = "00000000-0000-4000-8000-000000000003"
KB_ID = "00000000-0000-4000-8000-000000000004"
FAST = PollPolicy(timeout_seconds=0.05, max_attempts=2, initial_interval=0.001, max_interval=0.001)


async def invoke(surface, handler, name, args) -> dict[str, Any]:
    client, context, sessions = make_context(handler)
    if surface == "cli":
        result = await OperationCommands(
            client.profile, sessions=sessions, api_transport=httpx.MockTransport(handler)
        ).run(name, args)
        return cast(dict[str, Any], result.as_dict())
    if surface == "mcp":
        server = create_server(client.profile, sessions=sessions, api_transport=httpx.MockTransport(handler))
        async with Client(server, cache=None) as connection:
            assert len((await connection.list_tools()).tools) == 32
            result = await connection.call_tool(name, args)
            return cast(dict[str, Any], result.structured_content)
    async with client:
        return cast(dict[str, Any], (await OPERATION_HANDLERS[name](context, args)).as_dict())


@pytest.mark.parametrize("surface", ["shared", "cli", "mcp"])
async def test_agent_id_wins_over_related_knowledge_id(surface):
    body = {"id": AGENT_ID, "knowledge_base_id": KB_ID, "status": "ready", "skill_ids": []}
    result = await invoke(surface, lambda request: httpx.Response(200, json=body), "get_agent", {"agent_id": AGENT_ID})
    assert result["resource_id"] == AGENT_ID
    assert result["data"] == body and result["resources"]["knowledge_base_id"] == KB_ID


@pytest.mark.parametrize("surface", ["shared", "cli", "mcp"])
async def test_empty_faq_metadata_gets_an_explicit_profile_fallback(surface):
    raw = {
        "agent_types": [
            {"agent_type": "FAQ", "variables": [], "required_variables": []},
            {"agent_type": "SCHEDULING", "variables": [{"key": "live"}], "required_variables": ["live"]},
        ]
    }
    result = await invoke(surface, lambda request: httpx.Response(200, json=raw), "describe_agent_types", {})
    faq, scheduling = result["data"]["agent_types"]
    assert faq["required_variables"] == ["agent_role", "business_name", "business_description"]
    assert faq["variables"][0]["key"] == "agent_role" and faq["variables"][0]["label"] == "Personality"
    assert faq["variable_metadata_source"] == "client_readiness_fallback"
    assert faq["server_variable_metadata"] == {"variables": [], "required_variables": []}
    assert scheduling == raw["agent_types"][1] and raw["agent_types"][0]["variables"] == []


def test_fixed_or_unknown_metadata_is_preserved_without_inventing_requirements():
    data = {
        "agent_types": [
            {"agent_type": "FAQ", "variables": [{"key": "new_live_field"}], "required_variables": []},
            {"agent_type": "FRAUD_DETECTION", "variables": [], "required_variables": []},
        ]
    }
    assert effective_agent_type_metadata(data) == data


async def test_online_preflight_uses_faq_readiness_fields_before_writes():
    supplied = definition()
    supplied["agent"]["variables"] = {}
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path.endswith("/agents/types")
        return httpx.Response(
            200, json={"agent_types": [{"agent_type": "FAQ", "variables": [], "required_variables": []}]}
        )

    client, context, _ = make_context(handler)
    async with client:
        result = await context.preflight_agent_definition(supplied)
    assert result.status_code == 422 and result.configuration_submitted is False
    assert result.error is not None
    assert result.error.issues[0].path == ("agent", "variables") and len(requests) == 1


class AttachmentStack:
    def __init__(self):
        self.requests = []
        self.agent: dict[str, Any] = {
            "id": AGENT_ID,
            "status": "ready",
            "skill_ids": [OTHER_ID],
            "knowledge_base_id": KB_ID,
        }
        self.skill: dict[str, Any] = {"id": SKILL_ID, "status": "ready", "skill_type": "LEAD_QUALIFICATION"}
        self.before: Callable[[httpx.Request], httpx.Response | None] = lambda request: None
        self.project = True

    def __call__(self, request):
        self.requests.append(request)
        intercepted = self.before(request)
        if intercepted is not None:
            return intercepted
        if request.method == "GET":
            return httpx.Response(200, json=self.skill if "/skills/" in request.url.path else self.agent)
        assert request.method == "PATCH" and request.url.path.endswith("/agents/" + AGENT_ID)
        body = json.loads(request.content)
        assert body == {"skill_ids": [OTHER_ID, SKILL_ID]}
        if self.project:
            self.agent["skill_ids"] = body["skill_ids"]
        return httpx.Response(202, json={"resource_id": AGENT_ID, "event_id": OTHER_ID, "status": "pending"})


@pytest.mark.parametrize("surface", ["shared", "cli", "mcp"])
async def test_reusing_skill_preserves_attachments_and_never_creates_a_skill(surface):
    stack = AttachmentStack()
    result = await invoke(surface, stack, "add_agent_skill", {"agent_id": AGENT_ID, "skill_id": SKILL_ID})
    assert result["ok"] and result["status"] == "complete" and result["pending"] is False
    assert result["resource_id"] == SKILL_ID and result["data"]["created"] is False
    assert result["data"]["attachment_observed"] is True
    assert stack.agent["skill_ids"] == [OTHER_ID, SKILL_ID]
    assert [r.method for r in stack.requests] == ["GET", "GET", "PATCH", "GET"]


async def test_already_attached_skill_is_a_no_op():
    stack = AttachmentStack()
    stack.agent["skill_ids"].append(SKILL_ID)
    client, context, _ = make_context(stack)
    invocation = Invocation()
    async with client:
        result = await OPERATION_HANDLERS["add_agent_skill"](
            context, {"agent_id": AGENT_ID, "skill_id": SKILL_ID}, invocation=invocation
        )
    assert isinstance(result.data, dict)
    assert result.ok and result.data["no_op"] is True and invocation._mutations == 0
    assert [r.method for r in stack.requests] == ["GET", "GET"]


@pytest.mark.parametrize("permissions", [set(), {"harmony:read"}, {"harmony:write"}, {"harmony:admin"}])
async def test_existing_mode_checks_both_permissions_before_any_request(permissions):
    client, context, sessions = make_context(lambda request: pytest.fail("No HTTP request permitted."))
    sessions.principal = replace(sessions.principal, permissions=frozenset(permissions))
    async with client:
        result = await OPERATION_HANDLERS["add_agent_skill"](context, {"agent_id": AGENT_ID, "skill_id": SKILL_ID})
    assert not result.ok and result.status_code == 403


@pytest.mark.parametrize(
    "case",
    [
        "skill_forbidden",
        "skill_missing",
        "wrong_id",
        "not_ready",
        "malformed_ids",
        "write_forbidden",
        "write_timeout",
        "poll_forbidden",
        "pending",
        "permission_revoked",
    ],
)
async def test_attachment_failures_are_bounded_and_never_retry_a_write(case):
    stack = AttachmentStack()
    client, _, sessions = make_context(stack)
    if case == "wrong_id":
        stack.skill["id"] = OTHER_ID
    if case == "not_ready":
        stack.skill["status"] = "pending"
    if case == "malformed_ids":
        stack.agent["skill_ids"] = ["invalid-id"]
    if case == "pending":
        stack.project = False

    def before(request):
        if case in {"skill_forbidden", "skill_missing"}:
            return httpx.Response(403 if case == "skill_forbidden" else 404, json={"detail": "Not accessible"})
        if request.method == "PATCH":
            if case == "write_forbidden":
                return httpx.Response(403, json={"detail": "private-detail"})
            if case == "write_timeout":
                raise httpx.ReadTimeout("private-detail", request=request)
        if case == "poll_forbidden" and len(stack.requests) > 3:
            return httpx.Response(403, json={"detail": "private-detail"})
        if case == "permission_revoked" and len(stack.requests) == 2:
            sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:read"}))

    stack.before = before
    async with client:
        result = await _attach_existing_skill(
            client, {"agent_id": AGENT_ID, "skill_id": SKILL_ID}, Invocation(), policy=FAST
        )
    writes = [r for r in stack.requests if r.method == "PATCH"]
    assert len(writes) <= 1 and all(r.method != "POST" for r in stack.requests)
    if case == "pending":
        assert isinstance(result.data, dict)
        assert result.ok and result.pending and result.data["attachment_observed"] is False
    else:
        assert not result.ok
    if case == "write_timeout":
        assert result.has_unknown_outcome
    if case == "poll_forbidden":
        assert result.status.value == "partial_failure" and result.event_ids == (OTHER_ID,)
    if case in {"skill_forbidden", "skill_missing", "wrong_id", "not_ready", "malformed_ids", "permission_revoked"}:
        assert writes == []
    assert "private-" not in json.dumps(result.as_dict())


@pytest.mark.parametrize(
    "extra",
    [
        {"skill_name": "Mixed"},
        {"tenant_id": OTHER_ID},
        {"url": "https://unreviewed.test"},
        {"operation": "delete_agent"},
    ],
)
async def test_attachment_mode_rejects_mixed_or_routing_inputs_before_auth(extra):
    client, context, sessions = make_context(lambda request: pytest.fail("Invalid input must not reach HTTP."))
    async with client:
        result = await OPERATION_HANDLERS["add_agent_skill"](
            context, {"agent_id": AGENT_ID, "skill_id": SKILL_ID, **extra}
        )
    assert result.status_code == 422 and sessions.calls == 0


def test_existing_mode_schema_is_exclusive_and_original_creation_is_preserved():
    from jsonschema import Draft202012Validator, FormatChecker

    from .test_agent_operations import ADD_SKILL

    validator = Draft202012Validator(public_input_schema("add_agent_skill"), format_checker=FormatChecker())
    assert validator.is_valid(ADD_SKILL)
    assert validator.is_valid({"agent_id": AGENT_ID, "skill_id": SKILL_ID})
    assert not validator.is_valid({**ADD_SKILL, "skill_id": SKILL_ID})


def test_cli_existing_skill_flags_reach_the_shared_attachment(monkeypatch, capsys):
    cli = import_module("harmony_client.cli.main")
    commands = import_module("harmony_client.cli.commands")
    stack = AttachmentStack()
    client, _, sessions = make_context(stack)
    original = OperationCommands
    monkeypatch.setattr(cli, "load_profile", lambda name: client.profile)
    monkeypatch.setattr(
        commands,
        "OperationCommands",
        lambda profile, **options: original(
            profile, sessions=sessions, api_transport=httpx.MockTransport(stack), **options
        ),
    )
    assert cli.main(["agents", "skills", "add", "--agent-id", AGENT_ID, "--skill-id", SKILL_ID, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and result["resource_id"] == SKILL_ID
    assert stack.agent["skill_ids"] == [OTHER_ID, SKILL_ID]


async def test_original_skill_creation_still_requires_only_write_permission():
    from .test_agent_operations import ADD_SKILL

    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(202, json={"skill_id": SKILL_ID, "agent_id": AGENT_ID})

    client, context, sessions = make_context(handler)
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:write"}))
    async with client:
        result = await OPERATION_HANDLERS["add_agent_skill"](context, ADD_SKILL)
    assert result.ok and [request.method for request in requests] == ["POST"]
