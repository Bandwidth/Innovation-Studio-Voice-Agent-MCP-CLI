"""Knowledge, connection, and route parity against controlled provisioning responses."""

import json
from dataclasses import replace
from uuid import UUID

import httpx
import pytest

from harmony_client.api.client import Invocation
from harmony_client.api.polling import PollStatus, wait_for_projection
from harmony_client.operations import connections, knowledge
from harmony_client.registry import PUBLIC_TOOLS
from harmony_client.results import ErrorCode, ResultStatus

from .helpers import make_context

KB_ID = "00000000-0000-4000-8000-000000000011"
CREDENTIAL_ID = "00000000-0000-4000-8000-000000000012"
EVENT_ID = "00000000-0000-4000-8000-000000000013"
CHUNK_ID = "faq-content-hash"
STAMP = "2026-10-27T12:00:00Z"
TAGS = [{"key": "purpose", "value": "onboarding"}]
PENDING = {"resource_id": KB_ID, "event_id": EVENT_ID, "status": "pending"}
KNOWLEDGE_BASE = {
    "id": KB_ID,
    "name": "Support",
    "tags": TAGS,
    "status": "ready",
    "created_at": STAMP,
    "updated_at": STAMP,
    "last_event_id": EVENT_ID,
}
FAQ_PAGE = {
    "items": [
        {
            "chunk_id": CHUNK_ID,
            "chunk_text": "When are you open?",
            "answer": "Weekdays, 9–5.",
            "chunk_tags": ["hours"],
            "knowledge_base_id": KB_ID,
            "created_at": STAMP,
            "updated_at": STAMP,
        }
    ],
    "next_cursor": "opaque/next+page=",
}
CONNECTION_PAGE = {
    "items": [{"id": CREDENTIAL_ID, "name": "Work calendar", "tags": TAGS, "created_at": STAMP, "updated_at": STAMP}],
    "next_cursor": "opaque-connection-cursor",
}
CALENDARS = {
    "credential_id": CREDENTIAL_ID,
    "platform": "google",
    "items": [
        {
            "id": "work@example.test",
            "summary": "Work",
            "primary": True,
            "access_role": "owner",
            "background_color": "#123456",
            "time_zone": "America/New_York",
        }
    ],
}
ROUTE_PAGE = {
    "items": [
        {
            "id": route,
            "endpoint_type": kind,
            "endpoint_channel": "VOICE",
            "is_test_mode": False,
            "provisioning_status": "ready",
            "passthrough": False,
            "passthrough_destination": None,
            "tags": [],
            "created_at": STAMP,
            "updated_at": STAMP,
            "last_event_id": EVENT_ID,
        }
        for route, kind in (("+15555550100", "PSTN"), ("sip:reception@example.test", "SIP"))
    ],
    "next_cursor": None,
}

DIRECT_CASES = [
    (knowledge.create_knowledge_base, {"name": "Support", "tags": TAGS}, "POST", "/knowledgeBases", PENDING),
    (knowledge.get_knowledge_base, {"knowledge_base_id": KB_ID}, "GET", f"/knowledgeBases/{KB_ID}", KNOWLEDGE_BASE),
    (knowledge.list_faqs, {"knowledge_base_id": KB_ID}, "GET", f"/knowledgeBases/{KB_ID}/faqs", FAQ_PAGE),
    (
        knowledge.remove_faq,
        {"knowledge_base_id": KB_ID, "chunk_id": CHUNK_ID},
        "DELETE",
        f"/knowledgeBases/{KB_ID}/chunks/{CHUNK_ID}",
        {"resource_id": CHUNK_ID, "event_id": EVENT_ID, "status": "pending", "message": "Chunk deletion initiated"},
    ),
    (connections.list_connections, {}, "GET", "/credentials", CONNECTION_PAGE),
    (
        connections.list_calendars,
        {"credential_id": CREDENTIAL_ID},
        "GET",
        f"/integrations/calendars/{CREDENTIAL_ID}/list",
        CALENDARS,
    ),
    (connections.list_call_routes, {}, "GET", "/endpoints", ROUTE_PAGE),
]


@pytest.mark.parametrize("operation,arguments,method,path,response", DIRECT_CASES)
async def test_reference_request_mapping_and_result_fields(operation, arguments, method, path, response) -> None:
    requests: list[httpx.Request] = []
    status = 202 if method in ("POST", "DELETE") else 200

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json=response)

    client, context, sessions = make_context(handler)
    invocation = Invocation(request_id="knowledge-and-connections")
    async with client:
        result = await operation(context, arguments, invocation=invocation)
    assert len(requests) == sessions.calls == 1
    request = requests[0]
    assert request.method == method and request.url.path == "/custom/v1" + path
    assert request.url.host == "provisioning.unit.test" and not request.url.query
    assert (json.loads(request.content) if request.content else None) == (arguments if method == "POST" else None)
    assert request.headers["Authorization"] == "Bearer controlled-user-token"
    assert request.headers["X-Event-ID"] == str(invocation.event_id)
    assert request.headers["X-Request-ID"] == "knowledge-and-connections"
    assert result.ok and result.operation == operation.__name__ and result.data == response
    assert result.status_code == status and result.pending is (status == 202)
    assert result.status == (ResultStatus.ACCEPTED if status == 202 else ResultStatus.COMPLETE)
    assert result.request_event_id == str(invocation.event_id)
    assert result.request_id == "knowledge-and-connections"
    if status == 202:
        assert result.resource_id == response["resource_id"]
        assert result.event_ids == (EVENT_ID,)
        assert result.event_ids != (result.request_event_id,)
    assert "controlled-user-token" not in json.dumps(result.as_dict())
    assert len(PUBLIC_TOOLS) == 32


@pytest.mark.parametrize(
    "operation,arguments,cursor",
    [
        (knowledge.list_faqs, {"knowledge_base_id": KB_ID}, "opaque/a+b=c &?"),
        (connections.list_connections, {}, "opaque/a+b=c &?"),
        (connections.list_call_routes, {}, "opaque/a+b=c &?"),
        (knowledge.list_faqs, {"knowledge_base_id": KB_ID}, ""),
        (knowledge.list_faqs, {"knowledge_base_id": KB_ID}, None),
    ],
)
async def test_pagination_is_forwarded_without_following_or_decoding_cursor(operation, arguments, cursor) -> None:
    requests: list[httpx.Request] = []
    page = {"items": [], "next_cursor": "next-page-is-not-automatically-read"}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=page)

    client, context, _ = make_context(handler)
    async with client:
        result = await operation(context, {**arguments, "cursor": cursor, "limit": 2})
    assert result.data == page and len(requests) == 1
    expected = {"limit": "2"}
    if cursor is not None:
        expected["cursor"] = cursor
    assert dict(requests[0].url.params) == expected
    assert not requests[0].content


@pytest.mark.parametrize("operation", [connections.list_connections, connections.list_call_routes])
async def test_lists_allow_omitted_arguments_and_leave_backend_defaults(operation) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert not request.url.query and not request.content
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    client, context, _ = make_context(handler)
    async with client:
        assert (await operation(context)).ok


@pytest.mark.parametrize("operation,arguments,method,path,response", DIRECT_CASES)
async def test_read_and_write_permissions_match_reference(operation, arguments, method, path, response) -> None:
    required = "harmony:write" if method in ("POST", "DELETE") else "harmony:read"
    opposite = "harmony:read" if required == "harmony:write" else "harmony:write"
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(202 if method in ("POST", "DELETE") else 200, json=response)

    client, context, sessions = make_context(handler)
    invocation = Invocation()
    async with client:
        sessions.principal = replace(sessions.principal, permissions=frozenset({opposite}))
        denied = await operation(context, arguments, invocation=invocation)
        assert denied.status_code == 403 and denied.error is not None
        assert denied.error.code == ErrorCode.INSUFFICIENT_PERMISSIONS
        assert not requests and invocation._mutations == 0
        sessions.principal = replace(sessions.principal, permissions=frozenset({required}))
        assert (await operation(context, arguments, invocation=invocation)).ok
    assert len(requests) == 1


@pytest.mark.parametrize(
    "operation,arguments",
    [
        (knowledge.create_knowledge_base, {"name": ""}),
        (knowledge.get_knowledge_base, {"knowledge_base_id": "bad-uuid"}),
        (knowledge.list_faqs, {"knowledge_base_id": KB_ID, "limit": "two"}),
        (knowledge.remove_faq, {"knowledge_base_id": KB_ID}),
        (connections.list_connections, {"secret_value": {"password": "must-not-appear"}}),
        (connections.list_calendars, {"credential_id": "bad-uuid"}),
        (connections.list_call_routes, {"tenant_id": "another-account"}),
    ],
)
async def test_public_arguments_rejected_before_authentication(operation, arguments) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid arguments must not reach provisioning.")

    client, context, sessions = make_context(handler)
    async with client:
        result = await operation(context, arguments)
    assert result.status_code == 422 and sessions.calls == 0
    assert result.error is not None and result.error.code == ErrorCode.INVALID_ARGUMENTS
    assert "must-not-appear" not in json.dumps(result.as_dict())


async def test_calendar_refresh_read_is_not_polled_or_treated_as_retryable() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=CALENDARS)

    client, context, sessions = make_context(handler)
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:read"}))
    invocation = Invocation()
    async with client:
        poll = await wait_for_projection(client, "list_connected_calendars", {"credential_id": CREDENTIAL_ID})
        assert poll.status == PollStatus.FAILED and poll.attempts == 0 and not requests
        assert not client.can_poll("list_connected_calendars")
        assert (await connections.list_calendars(context, {"credential_id": CREDENTIAL_ID}, invocation=invocation)).ok
        assert invocation._mutations == 1
        await knowledge.get_knowledge_base(context, {"knowledge_base_id": KB_ID}, invocation=invocation)
    assert requests[0].headers["X-Event-ID"] == str(invocation.event_id)
    assert requests[1].headers["X-Event-ID"] != str(invocation.event_id)
    assert UUID(requests[1].headers["X-Event-ID"]).version == 7


@pytest.mark.parametrize(
    "operation,arguments",
    [
        (knowledge.remove_faq, {"knowledge_base_id": KB_ID, "chunk_id": CHUNK_ID}),
        (connections.list_calendars, {"credential_id": CREDENTIAL_ID}),
    ],
)
async def test_lost_consequential_responses_are_uncertain_and_never_retried(operation, arguments) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise httpx.ReadTimeout("Response lost", request=request)

    client, context, _ = make_context(handler)
    async with client:
        result = await operation(context, arguments)
    assert len(requests) == 1 and result.status == ResultStatus.OUTCOME_UNKNOWN and result.outcome_unknown
    assert result.resource_id is None and result.event_ids == () and result.pending is None


@pytest.mark.parametrize("status", [400, 404, 422])
async def test_faq_removal_preserves_rejections_without_followup_requests(status) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json={"detail": "Chunk not found in this knowledge base"})

    client, context, _ = make_context(handler)
    async with client:
        result = await knowledge.remove_faq(context, {"knowledge_base_id": KB_ID, "chunk_id": CHUNK_ID})
    assert len(requests) == 1 and result.status_code == status and result.status == ResultStatus.FAILED
    assert not result.outcome_unknown and result.resource_id is None and not result.event_ids


async def test_pending_knowledge_base_read_retains_projection_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={**KNOWLEDGE_BASE, "status": "pending"})

    client, context, _ = make_context(handler)
    async with client:
        result = await knowledge.get_knowledge_base(context, {"knowledge_base_id": KB_ID})
    assert result.status == ResultStatus.COMPLETE and result.pending is True
    assert result.resource_id == KB_ID and result.event_ids == ()
