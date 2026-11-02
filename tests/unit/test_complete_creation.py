"""Sequential configuration, retained progress, and shared creation interfaces."""

import asyncio
import io
import json
from dataclasses import replace
from importlib import import_module
from typing import Any, cast

import httpx
import pytest
from mcp import Client, types

from harmony_client.api.client import Invocation
from harmony_client.cli.commands import OperationCommands
from harmony_client.contracts import load_contracts
from harmony_client.contracts.agent_definition import create_agent_input_schema
from harmony_client.mcp.server import create_server
from harmony_client.operations import agents, knowledge
from harmony_client.operations.onboarding import create_definition
from harmony_client.results import ErrorCode, ResultStatus

from .helpers import AGENT_ID, SKILL_ID, make_context
from .helpers import CREATION_POLICY as POLICY
from .helpers import KNOWLEDGE_BASE_ID as KB_ID
from .helpers import CreationStack as Stack
from .helpers import onboarding_definition as definition

cli = import_module("harmony_client.cli.main")
commands = import_module("harmony_client.cli.commands")
HASH = "f0f270ecd08a2550ad012b9e651289ec"


async def create(stack, supplied=None, **options):
    client, _, _ = make_context(stack)
    async with client:
        return await create_definition(
            client, supplied if supplied is not None else definition(), policy=POLICY, **options
        )


async def test_new_resources_use_shared_bindings_and_wait_for_actual_attachment_projection():
    stack = Stack()
    progress = []

    async def report(message):
        progress.append(message)

    result = await create(stack, invocation=Invocation(progress=report, request_id="creation-test"))
    assert result.ok and result.status == ResultStatus.PENDING and result.configuration_submitted is True
    assert result.resource_id == AGENT_ID and result.resources["knowledge_base_id"] == KB_ID
    assert len(cast(list[Any], result.resources["skills"])) == 2
    assert len(cast(list[Any], result.resources["faqs"])) == 3
    assert result.event_ids == tuple(stack.events) and not result.unattempted
    assert all(step.status != ResultStatus.UNATTEMPTED for step in result.steps)
    assert progress == [step.name for step in result.steps]
    assert all(r.headers["x-request-id"] == "creation-test" for r in stack.requests)
    assert len({r.headers["x-event-id"] for r in stack.writes}) == len(stack.writes)
    assert [r.method for r in stack.writes] == ["POST", "POST", "PATCH", "POST", "POST", "POST", "POST", "POST"]
    for item in stack.faqs:
        assert item["chunking_strategy"] == "human_entered" and item["chunk_tags"] == []
    assert all("endpoint" not in r.url.path and r.method != "DELETE" for r in stack.requests)
    assert "controlled-user-token" not in json.dumps(result.as_dict())
    assert "integration_config" not in json.dumps(result.as_dict())
    assert isinstance(result.data, dict) and isinstance(result.data["agent"], dict)
    assert result.data["agent"]["skill_ids"] == stack.agent["skill_ids"]


async def test_existing_and_new_skills_preserve_previous_attachments_and_reuse_knowledge_unchanged():
    supplied = definition()
    supplied["knowledge_base"] = {"existing_id": KB_ID.upper()}
    supplied["skills"].insert(1, {"existing_id": SKILL_ID})
    stack = Stack()
    result = await create(stack, supplied)
    assert result.ok and result.configuration_submitted
    assert len(stack.agent["skill_ids"]) == 3 and SKILL_ID in stack.agent["skill_ids"]
    assert not stack.faqs and not any(r.url.path.endswith("/knowledgeBases") for r in stack.writes)
    patches = [json.loads(r.content) for r in stack.writes if r.method == "PATCH"]
    assert patches[0] == {"knowledge_base_id": KB_ID}
    assert patches[1]["skill_ids"] == [stack.skills[0]["id"], SKILL_ID]


@pytest.mark.parametrize("permissions", [{"harmony:read"}, {"harmony:write"}, set()])
async def test_complete_creation_requires_both_permissions_before_any_request(permissions):
    stack = Stack()
    client, context, sessions = make_context(stack)
    sessions.principal = replace(sessions.principal, permissions=frozenset(permissions))
    async with client:
        result = await agents.create_agent(context, {"definition": definition()})
    assert result.status == ResultStatus.FAILED and result.status_code == 403
    assert not stack.requests and result.configuration_submitted is False


async def test_preflight_failure_prevents_all_writes():
    stack = Stack()
    stack.before = lambda r: httpx.Response(200, json={"valid": False}) if r.url.path.endswith("/validate") else None
    result = await create(stack)
    assert not result.ok and not stack.writes and result.configuration_submitted is False
    assert result.unattempted == {"faqs": (0, 1, 2), "skills": (0, 1)}


@pytest.mark.parametrize("failure", ["denied", "timeout", "missing_id"])
async def test_faq_failure_retains_resources_and_stops_without_rollback_or_retry(failure):
    stack = Stack()

    def intercept(request):
        if request.url.path.endswith("/chunks") and len(stack.faqs) == 1:
            if failure == "timeout":
                raise httpx.ReadTimeout("private-detail", request=request)
            return (
                httpx.Response(403, json={"detail": "private-detail"})
                if failure == "denied"
                else httpx.Response(202, json={"status": "pending"})
            )

    stack.before = intercept
    result = await create(stack)
    assert result.status == ResultStatus.PARTIAL_FAILURE and result.pending
    assert result.has_unknown_outcome == (failure in {"timeout", "missing_id"})
    assert result.resources["agent_id"] == AGENT_ID and result.resources["knowledge_base_id"] == KB_ID
    assert len(cast(list[Any], result.resources["faqs"])) == 1
    assert result.unattempted == {"faqs": (2,), "skills": (0, 1)}
    assert not result.configuration_submitted and not stack.skills
    assert len([r for r in stack.writes if r.url.path.endswith("/chunks")]) == 2
    assert not any(r.method == "DELETE" for r in stack.requests)
    assert "private-detail" not in json.dumps(result.as_dict())


async def test_projection_deadline_stops_before_dependent_writes():
    stack = Stack()
    stack.before = lambda r: (
        httpx.Response(200, json={"id": AGENT_ID, "status": "pending"})
        if r.method == "GET" and r.url.path.endswith(AGENT_ID)
        else None
    )
    result = await create(stack)
    assert result.status == ResultStatus.INCOMPLETE and result.pending and not result.configuration_submitted
    assert len(stack.writes) == 1 and result.resource_id == AGENT_ID
    assert next(step for step in result.steps if step.name == "wait_agent").status == ResultStatus.PENDING


async def test_revoked_write_permission_is_checked_on_projection_reads():
    stack = Stack()
    client, _, sessions = make_context(stack)

    def revoke(request):
        if request.method == "POST" and request.url.path.endswith("/agents"):
            sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:read"}))

    stack.before = revoke
    async with client:
        result = await create_definition(client, definition(), policy=POLICY)
    assert result.status == ResultStatus.PARTIAL_FAILURE and result.error is not None
    assert result.error.code == ErrorCode.INSUFFICIENT_PERMISSIONS
    assert len(stack.writes) == 1
    assert not any(r.method == "GET" and r.url.path.endswith(AGENT_ID) for r in stack.requests)


async def test_overall_deadline_during_write_marks_unknown_and_retains_prior_ids():
    stack = Stack()

    async def handler(request):
        if request.url.path.endswith("/chunks"):
            await asyncio.sleep(60)
        return stack(request)

    client, _, _ = make_context(handler)
    async with client:
        result = await create_definition(client, definition(), policy=POLICY, timeout_seconds=0.2)
    assert result.status == ResultStatus.PARTIAL_FAILURE and result.has_unknown_outcome
    assert result.resources["agent_id"] == AGENT_ID and result.resources["knowledge_base_id"] == KB_ID
    assert result.unattempted == {"faqs": (1, 2), "skills": (0, 1)}


async def test_unknown_first_create_has_no_fake_id_and_suggests_discovery():
    stack = Stack()

    def intercept(request):
        if request.method == "POST" and request.url.path.endswith("/agents"):
            raise httpx.ReadTimeout("private-detail", request=request)

    stack.before = intercept
    result = await create(stack)
    assert result.status == ResultStatus.OUTCOME_UNKNOWN and result.resource_id is None
    assert result.has_unknown_outcome and result.pending is None and not result.configuration_submitted
    assert isinstance(result.data, dict) and result.data["follow_up_tools"] == ["find_agents"]
    assert len(stack.writes) == 1


@pytest.mark.parametrize("stdin", [False, True])
def test_cli_complete_file_and_stdin_use_same_operation_with_definition_wrapper(stdin, tmp_path, monkeypatch, capsys):
    supplied = definition()
    path = tmp_path / "agent.json"
    path.write_text(json.dumps(supplied))
    if stdin:
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(supplied)))
    stack = Stack()
    client, _, sessions = make_context(stack)
    monkeypatch.setattr(cli, "load_profile", lambda name: client.profile)
    original = OperationCommands
    monkeypatch.setattr(
        commands,
        "OperationCommands",
        lambda profile, **options: original(
            profile, sessions=sessions, api_transport=httpx.MockTransport(stack), **options
        ),
    )
    assert cli.main(["agents", "create", "--file", "-" if stdin else str(path), "--json"]) == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["configuration_submitted"] and result["resources"]["agent_id"] == AGENT_ID
    assert "Harmony creation: preflight" in output.err and "Harmony creation:" not in output.out


def test_create_basic_rejects_complete_mode_and_help_describes_new_command(monkeypatch, capsys):
    client, _, _ = make_context(Stack())
    monkeypatch.setattr(cli, "load_profile", lambda name: client.profile)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"definition": definition()})))
    assert cli.main(["agents", "create-basic", "--file", "-", "--json"]) == 2
    assert "agents create --file" in json.loads(capsys.readouterr().out)["error"]["message"]
    with pytest.raises(SystemExit) as caught:
        cli.main(["agents", "create", "--help"])
    assert caught.value.code == 0 and "--file" in capsys.readouterr().out


async def test_sdk_mcp_complete_mode_uses_same_workflow_and_keeps_catalog_at_32():
    stack = Stack()
    progress_updates = []

    async def report(progress: float, total: float | None, message: str | None):
        progress_updates.append((progress, message))

    client, _, sessions = make_context(stack)
    server = create_server(client.profile, sessions=sessions, api_transport=httpx.MockTransport(stack))
    async with Client(server, mode="auto", cache=None) as connection:
        catalog = await connection.list_tools()
        assert len(catalog.tools) == 32
        schema = next(tool.input_schema for tool in catalog.tools if tool.name == "create_agent")
        assert schema == create_agent_input_schema()
        result = await connection.call_tool("create_agent", {"definition": definition()}, progress_callback=report)
    body = result.structured_content
    assert body["configuration_submitted"] and body["resources"]["agent_id"] == AGENT_ID and not result.is_error
    assert json.loads(cast(types.TextContent, result.content[1]).text) == body
    assert len(load_contracts()["tools"]) == 32
    assert progress_updates[0] == (1, "preflight") and progress_updates[-1][1] == "read_final_agent"


@pytest.mark.parametrize("stage", ["agent", "faq", "skill"])
async def test_known_identifiers_from_uncertain_backend_responses_are_retained(stage):
    stack = Stack()
    known_id = "40000000-0000-4000-8000-000000000001"
    event_id = "50000000-0000-4000-8000-000000000001"

    def intercept(request):
        if request.method != "POST":
            return None
        suffix = {"agent": "/agents", "faq": "/chunks", "skill": "/skills"}[stage]
        if request.url.path.endswith(suffix):
            key = "skill_id" if stage == "skill" else "resource_id"
            return httpx.Response(500, json={key: known_id, "event_id": event_id, "detail": "private-detail"})

    stack.before = intercept
    result = await create(stack)
    assert result.has_unknown_outcome and not result.configuration_submitted
    assert event_id in result.event_ids and "private-detail" not in json.dumps(result.as_dict())
    if stage == "agent":
        assert result.resource_id == known_id and result.resources["agent_id"] == known_id
    else:
        resources = cast(list[dict[str, Any]], result.resources["faqs" if stage == "faq" else "skills"])
        assert resources[-1]["chunk_id" if stage == "faq" else "skill_id"] == known_id


async def test_pending_existing_reference_preserves_pending_without_attempting_writes():
    stack = Stack()
    stack.before = lambda r: (
        httpx.Response(200, json={"id": SKILL_ID, "status": "pending"}) if r.url.path.endswith(SKILL_ID) else None
    )
    supplied = definition()
    supplied["skills"] = [{"existing_id": SKILL_ID}]
    result = await create(stack, supplied)
    assert result.status == ResultStatus.INCOMPLETE and result.pending is True
    assert not stack.writes and not result.configuration_submitted


async def test_configuration_acceptance_is_preserved_when_final_read_fails():
    stack = Stack()
    reads = 0

    def intercept(request):
        nonlocal reads
        if request.method == "GET" and request.url.path.endswith(AGENT_ID) and len(stack.skills) == 2:
            reads += 1
            if reads == 3:
                return httpx.Response(403, json={"detail": "private-detail"})

    stack.before = intercept
    result = await create(stack)
    assert result.configuration_submitted is True and result.status == ResultStatus.PARTIAL_FAILURE
    assert result.pending is True and len(stack.skills) == 2 and len(stack.faqs) == 3
    assert isinstance(result.data, dict) and result.data["failed_steps"] == ["read_final_agent"]


async def test_mixed_primitive_and_complete_inputs_never_acquire_session():
    stack = Stack()
    client, context, sessions = make_context(stack)
    async with client:
        result = await agents.create_agent(context, {"definition": definition(), "name": "conflicting"})
    assert not result.ok and result.status_code == 422 and sessions.calls == 0 and not stack.requests


@pytest.mark.parametrize("operation", ["remove_faq", "replace_faq"])
async def test_created_opaque_faq_id_can_be_used_directly_for_follow_up(operation):
    stack = Stack()
    supplied = definition()
    supplied["skills"] = []
    supplied["knowledge_base"]["create"]["faqs"] = supplied["knowledge_base"]["create"]["faqs"][:1]
    deletions = []

    def handler(request):
        if request.method == "POST" and request.url.path.endswith("/chunks"):
            return httpx.Response(202, json={"resource_id": HASH})
        if request.method == "DELETE":
            deletions.append(request.url.path.rsplit("/", 1)[1])
            return httpx.Response(202 if deletions[-1] == HASH else 404, json={"resource_id": HASH})
        return stack(request)

    client, context, _ = make_context(handler)
    async with client:
        created = await create_definition(client, supplied, policy=POLICY)
        identifier = cast(list[dict[str, Any]], created.resources["faqs"])[0]["chunk_id"]
        assert identifier == HASH
        args = {"knowledge_base_id": created.resources["knowledge_base_id"], "chunk_id": identifier}
        if operation == "replace_faq":
            args.update(question="Updated question?", answer="Updated answer.")
        result = await getattr(knowledge, operation)(context, args)
    assert result.ok and deletions == [HASH]


async def test_opaque_faq_id_is_retained_in_uncertain_response():
    stack = Stack()
    stack.before = lambda r: httpx.Response(500, json={"resource_id": HASH}) if r.url.path.endswith("/chunks") else None
    client, _, _ = make_context(stack)
    async with client:
        result = await create_definition(client, definition(), policy=POLICY)
    assert result.has_unknown_outcome and cast(list[dict[str, Any]], result.resources["faqs"])[0]["chunk_id"] == HASH


@pytest.mark.parametrize("failure", ["http_timeout", "workflow_deadline"])
async def test_later_uncertain_write_preserves_actual_outbound_correlation(failure):
    stack = Stack()
    headers = []

    async def handler(request):
        if request.url.path.endswith("/chunks"):
            headers.append(request.headers["x-event-id"])
            if failure == "http_timeout":
                raise httpx.ReadTimeout("private-transport-detail", request=request)
            await asyncio.sleep(60)
        return stack(request)

    client, _, _ = make_context(handler)
    async with client:
        result = await create_definition(client, definition(), policy=POLICY, timeout_seconds=0.2)
    step = next(step for step in result.steps if step.name == "faq_0")
    assert result.has_unknown_outcome and step.request_event_id == headers[0]
    assert result.request_event_id != headers[0]
    assert headers[0] in json.dumps(result.as_dict())
