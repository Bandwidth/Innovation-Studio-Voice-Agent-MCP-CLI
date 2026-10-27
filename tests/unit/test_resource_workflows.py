"""Resource-search routing and explicit agent PATCH intent through HTTP."""

import asyncio
import json
from dataclasses import replace

import httpx
import pytest

from harmony_client.api.client import Invocation
from harmony_client.contracts import load_contracts
from harmony_client.operations import agents, knowledge, skills
from harmony_client.operations.base import _Workflow
from harmony_client.operations.workflows import _RUNNERS
from harmony_client.registry import PUBLIC_TOOLS
from harmony_client.results import ClientError, ErrorCode, JsonValue, ResultStatus

from .helpers import AGENT_ID, SKILL_ID, make_context

FIND_CASES = [
    (agents.find_agents, "agents"),
    (skills.find_skills, "skills"),
    (knowledge.find_knowledge_bases, "knowledgeBases"),
]
TAGS: list[JsonValue] = [{"key": "team", "value": "sales"}, {"key": "region", "value": "east"}]
PAGE = {"items": [{"id": AGENT_ID}], "next_cursor": "opaque-next"}


@pytest.mark.parametrize("operation,resource", FIND_CASES)
@pytest.mark.parametrize("arguments", [{}, {"tags": []}, {"tags": None, "cursor": None, "limit": None}])
async def test_no_tags_lists_without_null_queries(operation, resource, arguments) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "GET" and request.url.path == "/custom/v1/" + resource
        assert not request.content and not request.url.query
        return httpx.Response(200, json=PAGE)

    client, context, _ = make_context(handler)
    async with client:
        result = await operation(context, arguments)
    assert result.status == ResultStatus.COMPLETE and result.ok and result.pending is False and len(requests) == 1
    assert isinstance(result.data, dict) and result.data["data"] == PAGE
    assert len(result.steps) == 1 and not result.event_ids


@pytest.mark.parametrize("operation,resource", FIND_CASES)
async def test_tags_select_one_read_only_search_with_pagination(operation, resource) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "POST" and request.url.path == f"/custom/v1/{resource}/search"
        assert dict(request.url.params) == {"cursor": "opaque+/cursor==", "limit": "100"}
        assert json.loads(request.content) == {"tags": TAGS}
        return httpx.Response(200, json=PAGE)

    client, context, sessions = make_context(handler)
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:read"}))
    invocation = Invocation()
    async with client:
        result = await operation(
            context, {"tags": TAGS, "cursor": " opaque+/cursor== ", "limit": 100}, invocation=invocation
        )
    assert result.ok and len(requests) == 1 and invocation._mutations == 0
    assert isinstance(result.data, dict) and result.data["data"] == PAGE


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": True},
        {"limit": 10.0},
        {"limit": "10"},
        {"cursor": " "},
        {"tags": [{"key": "team"}]},
        {"tags": [{"key": "team", "value": "sales", "operator": "or"}]},
        {"query": "unsupported"},
    ],
)
async def test_search_intent_is_rejected_before_session_access(arguments) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Invalid intent reached HTTP."))
    async with client:
        result = await agents.find_agents(context, arguments)
    assert result.status_code == 422 and sessions.calls == 0
    assert result.error is not None and result.error.code == ErrorCode.INVALID_ARGUMENTS


@pytest.mark.parametrize(
    "patch",
    [
        {"name": "Jenny"},
        {"goodbye": None, "knowledge_base_id": None, "variables": {"changed": "new"}, "skill_ids": [], "tags": []},
        {"skill_ids": [SKILL_ID, AGENT_ID], "recording_enabled": False},
        {"greeting": None, "greeting_after_disclosure": "Hello after the disclosure."},
        {"greeting": "  Welcome.  ", "notification_email": " person@example.test ", "timezone": "America/New_York"},
    ],
)
async def test_update_forwards_only_explicit_patch_without_read_or_client_merge(patch) -> None:
    requests: list[httpx.Request] = []
    response = {"resource_id": AGENT_ID, "event_id": "update-event", "status": "pending"}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "PATCH" and request.url.path == f"/custom/v1/agents/{AGENT_ID}"
        assert json.loads(request.content) == patch
        return httpx.Response(202, json=response)

    client, context, _ = make_context(handler)
    async with client:
        result = await agents.update_agent(context, {"agent_id": AGENT_ID, **patch})
    assert len(requests) == 1 and result.ok and result.status == ResultStatus.PENDING and result.pending is True
    assert result.resource_id == AGENT_ID and result.event_ids == ("update-event",)
    assert (
        isinstance(result.data, dict)
        and result.data["accepted_steps"] == ["update_agent"]
        and result.data["data"] == response
    )


@pytest.mark.parametrize(
    "patch",
    [
        {},
        {"name": ""},
        {"skill_ids": ["not-a-uuid"]},
        {"variables": {"number": 3}},
        {"endpoint_ids": ["private-route"]},
    ],
)
async def test_update_rejects_missing_changes_and_structural_errors_before_http(patch) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Invalid update reached HTTP."))
    async with client:
        result = await agents.update_agent(context, {"agent_id": AGENT_ID, **patch})
    assert result.status_code == 422 and sessions.calls == 0


@pytest.mark.parametrize("permissions", [{"harmony:read"}, {"harmony:write"}, {"harmony:*"}])
async def test_update_requires_both_reference_grants(permissions) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Incomplete grants reached HTTP."))
    sessions.principal = replace(sessions.principal, permissions=frozenset(permissions))
    async with client:
        result = await agents.update_agent(context, {"agent_id": AGENT_ID, "name": "Jenny"})
    assert (
        result.status_code == 403
        and result.error is not None
        and result.error.code == ErrorCode.INSUFFICIENT_PERMISSIONS
    )
    assert result.pending is False and not result.outcome_unknown


@pytest.mark.parametrize("status", [403, 404, 422, 503])
async def test_update_rejection_never_adds_reads_or_retries(status) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json={"detail": "Domain rejection"})

    client, context, _ = make_context(handler)
    async with client:
        result = await agents.update_agent(context, {"agent_id": AGENT_ID, "greeting": ""})
    assert len(requests) == 1 and result.status_code == status and not result.ok
    assert result.outcome_unknown is (status == 503) and result.pending is (None if status == 503 else False)


async def test_workflow_arguments_are_detached_before_session_wait() -> None:
    requests: list[httpx.Request] = []
    client, context, sessions = make_context(
        lambda request: requests.append(request) or httpx.Response(202, json={"status": "pending"})
    )
    sessions.entered, sessions.release = asyncio.Event(), asyncio.Event()
    arguments = {"agent_id": AGENT_ID, "variables": {"intent": "original"}}
    async with client:
        task = asyncio.create_task(agents.update_agent(context, arguments))
        await asyncio.wait_for(sessions.entered.wait(), 1)
        arguments["variables"]["intent"] = "changed"
        sessions.release.set()
        assert (await task).ok
    assert json.loads(requests[0].content) == {"variables": {"intent": "original"}}


@pytest.mark.parametrize("status", [403, 503])
async def test_search_failure_is_a_failed_read_not_an_uncertain_write(status) -> None:
    requests: list[httpx.Request] = []
    client, context, _ = make_context(
        lambda request: requests.append(request) or httpx.Response(status, json={"detail": "Failed search"})
    )
    async with client:
        result = await skills.find_skills(context, {"tags": TAGS})
    assert len(requests) == 1 and result.status == ResultStatus.FAILED and not result.outcome_unknown


@pytest.mark.parametrize("operation,resource", FIND_CASES)
async def test_search_wrappers_allow_omitted_arguments(operation, resource) -> None:
    client, context, _ = make_context(lambda request: httpx.Response(200, json=PAGE))
    async with client:
        assert (await operation(context)).ok


def test_workflow_inventory_is_bounded_by_the_existing_public_catalog() -> None:
    names = {spec.name for spec in PUBLIC_TOOLS if spec.workflow in _RUNNERS}
    assert names == {
        "find_agents",
        "find_skills",
        "find_knowledge_bases",
        "update_agent",
        "go_live_agent",
        "pause_agent",
        "retire_agent",
        "add_faq",
        "replace_faq",
        "connect_calendar",
        "inspect_call",
        "get_call_analytics",
        "set_call_feedback",
        "set_lead_reviewed",
    }
    assert len(_RUNNERS) == 14 and len(PUBLIC_TOOLS) == 32


@pytest.mark.parametrize(
    "name", ["allocate_endpoint", "release_endpoint", "get_agent", "create_faq", "raw_http", "unknown_tool"]
)
async def test_workflow_entry_point_rejects_private_direct_and_unknown_targets(name) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Unsupported workflow reached HTTP."))
    async with client:
        result = await context.execute_workflow(name, {})
    assert result.status_code == 404 and sessions.calls == 0


async def test_search_still_requires_exact_read_permission() -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Missing read grant reached HTTP."))
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:write"}))
    async with client:
        result = await agents.find_agents(context)
    assert result.status_code == 403 and result.pending is False


@pytest.mark.parametrize(
    "operation,arguments",
    [
        ("deactivate_agent", {"agent_id": AGENT_ID, "endpoint_id": "+15555550100"}),
        ("get_skill", {"skill_id": SKILL_ID}),
    ],
)
async def test_parallel_read_guard_validates_all_dependencies_before_starting_any_request(operation, arguments) -> None:
    client, _, sessions = make_context(lambda request: pytest.fail("Forbidden batch reached HTTP."))
    read_only = {name: binding["operation"]["read_only"] for name, binding in load_contracts()["operations"].items()}
    flow = _Workflow(client, "pause_agent", Invocation(), read_only)
    requests: list[tuple[str, str, dict[str, JsonValue]]] = [
        ("valid_read", "get_agent", {"agent_id": AGENT_ID}),
        ("invalid_dependency", operation, arguments),
    ]
    async with client:
        with pytest.raises(ClientError) as failure:
            await flow.read_steps(requests)
    assert failure.value.code == ErrorCode.UNKNOWN_TOOL and sessions.calls == 0 and flow.steps == []
