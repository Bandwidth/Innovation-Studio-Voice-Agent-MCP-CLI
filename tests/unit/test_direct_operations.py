"""Direct-operation inventory, shared failures, and private-boundary regressions."""

import inspect
import json

import httpx
import pytest

from harmony_client.api.catalog import load_catalog
from harmony_client.api.client import Invocation
from harmony_client.operations import agents, calls, connections, knowledge, skills
from harmony_client.registry import PUBLIC_TOOLS, PUBLIC_TOOLS_BY_NAME
from harmony_client.results import ClientError, ErrorCode, ResultStatus

from .helpers import AGENT_ID, SKILL_ID, make_context

MODULES = (agents, skills, knowledge, connections, calls)
FAILURE_CASES = [
    (agents.get_agent, {"agent_id": AGENT_ID}, False),
    (knowledge.create_knowledge_base, {"name": "Support"}, True),
    (connections.list_calendars, {"credential_id": SKILL_ID}, True),
    (calls.get_call_recordings, {"call_sids": ["owned-call"]}, False),
]


def test_named_implementations_cover_exactly_the_direct_facade() -> None:
    names = [
        name
        for module in MODULES
        for name, function in inspect.getmembers(module, inspect.iscoroutinefunction)
        if function.__module__ == module.__name__
        and name in PUBLIC_TOOLS_BY_NAME
        and PUBLIC_TOOLS_BY_NAME[name].operation is not None
    ]
    direct_names = {spec.name for spec in PUBLIC_TOOLS if spec.operation is not None}
    assert len(names) == len(set(names)) == len(direct_names) == 18
    assert set(names) == direct_names
    assert len(PUBLIC_TOOLS) == 32


async def test_private_only_bindings_and_composed_tools_cannot_bypass_direct_boundary() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Only an implemented public direct operation may reach HTTP.")

    private_names = set(load_catalog()) - set(PUBLIC_TOOLS_BY_NAME)
    composed_names = {spec.name for spec in PUBLIC_TOOLS if spec.workflow is not None}
    assert private_names and len(composed_names) == 14
    client, context, sessions = make_context(handler)
    async with client:
        for name in private_names | composed_names | {"unregistered_tool"}:
            result = await context.execute_direct(name, {})
            assert result.status_code == 404 and result.error is not None
            assert result.error.code == ErrorCode.UNKNOWN_TOOL
    assert sessions.calls == 0


@pytest.mark.parametrize(
    "code,status",
    [(ErrorCode.AUTHENTICATION_REQUIRED, 401), (ErrorCode.AUTHENTICATION_UNAVAILABLE, 503)],
)
async def test_session_failure_retains_safe_error_and_reserves_mutation_id(code, status) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Session failure must not reach the provisioning API.")

    client, context, sessions = make_context(handler)
    sessions.error = ClientError(code, "Controlled session failure.")
    invocation = Invocation(request_id="session-failure")
    async with client:
        result = await knowledge.create_knowledge_base(context, {"name": "Support"}, invocation=invocation)
    assert result.status == ResultStatus.FAILED and result.status_code == status
    assert result.error is not None and result.error.code == code
    assert not result.outcome_unknown and not result.event_ids and result.resource_id is None
    assert result.request_event_id == str(invocation.event_id) and result.request_id == "session-failure"
    assert invocation._mutations == 0 and sessions.calls == 1


@pytest.mark.parametrize("operation,arguments,consequential", FAILURE_CASES)
@pytest.mark.parametrize("kind", ["server", "invalid_json", "redirect"])
async def test_unusable_responses_keep_side_effect_classification_and_never_retry(
    operation, arguments, consequential, kind
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if kind == "server":
            return httpx.Response(
                503, json={"resource_id": AGENT_ID, "event_id": "known-event", "stack": "private-stack"}
            )
        if kind == "invalid_json":
            return httpx.Response(200, content=b'{"private-input":', headers={"content-type": "application/json"})
        return httpx.Response(307, headers={"location": "https://unreviewed.test/?code=private-code"})

    client, context, _ = make_context(handler)
    async with client:
        result = await operation(context, arguments)
    assert len(requests) == 1 and not result.ok and result.outcome_unknown is consequential
    assert result.status == (ResultStatus.OUTCOME_UNKNOWN if consequential else ResultStatus.FAILED)
    assert result.status_code == (503 if kind == "server" else 502)
    assert result.pending is None
    if kind == "server":
        assert result.resource_id == AGENT_ID and result.event_ids == ("known-event",)
    else:
        assert result.resource_id is None and result.event_ids == ()
    rendered = json.dumps(result.as_dict())
    assert all(
        value not in rendered for value in ("private-stack", "private-input", "private-code", "controlled-user-token")
    )


@pytest.mark.parametrize("operation", [skills.add_agent_skill, skills.update_skill])
async def test_skill_domain_rejection_retains_field_and_rule_without_messages_or_input(operation) -> None:
    arguments = {"skill_id": SKILL_ID, "integration_config": {}}
    if operation is skills.add_agent_skill:
        arguments = {
            "agent_id": AGENT_ID,
            "skill_name": "Qualification",
            "description": "Collect lead information.",
            "skill_type": "LEAD_QUALIFICATION",
            "integration_config": {},
        }
    backend_issue = {
        "path": "information_gathering.items",
        "code": "required",
        "user_message": "private-message",
        "developer_message": "private-message",
        "field_label": "private-label",
        "params": {"submitted": "private-input"},
        "input": "private-input",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": {"errors": [backend_issue]}, "extra": "private-extra"})

    client, context, _ = make_context(handler)
    async with client:
        result = await operation(context, arguments)
    assert result.status == ResultStatus.FAILED and result.status_code == 422 and not result.outcome_unknown
    assert result.error is not None and result.error.code == ErrorCode.INVALID_ARGUMENTS
    assert result.data == {
        "error": "invalid_arguments",
        "detail": {"errors": [{"path": "information_gathering.items", "code": "required"}]},
    }
    assert "private-" not in json.dumps(result.as_dict())


async def test_malformed_domain_issues_do_not_echo_unstructured_values() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "detail": {"errors": ["private-input", {"path": ["private-path"], "code": {"value": "private-code"}}]}
            },
        )

    client, context, _ = make_context(handler)
    async with client:
        result = await skills.update_skill(context, {"skill_id": SKILL_ID})
    assert result.data == {
        "error": "invalid_arguments",
        "detail": {"errors": [{"code": "validation_error"}, {"code": "validation_error"}]},
    }
    assert "private-" not in json.dumps(result.as_dict())


@pytest.mark.parametrize("chunk_id", ["%252e%252e", "part%252fother", "value\nheader"])
async def test_faq_identifiers_cannot_escape_the_bound_route(chunk_id) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Unsafe chunk identifiers must not reach HTTP.")

    client, context, sessions = make_context(handler)
    async with client:
        result = await knowledge.remove_faq(context, {"knowledge_base_id": AGENT_ID, "chunk_id": chunk_id})
    assert result.status_code == 422 and sessions.calls == 0
    assert result.error is not None and result.error.code == ErrorCode.INVALID_ARGUMENTS


async def test_skill_array_patch_is_forwarded_once_without_client_merge_or_projection_reads() -> None:
    patch = {"integration_config": {"schema_version": 1, "information_gathering": {"items": []}}, "tags": []}
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "PATCH" and json.loads(request.content) == patch
        return httpx.Response(
            422, json={"detail": {"errors": [{"path": "information_gathering.items", "code": "min_items"}]}}
        )

    client, context, _ = make_context(handler)
    async with client:
        result = await skills.update_skill(context, {"skill_id": SKILL_ID, **patch})
    assert len(requests) == 1 and result.status_code == 422 and result.status == ResultStatus.FAILED
