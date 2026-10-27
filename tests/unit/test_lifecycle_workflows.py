"""Explicit allocation, projected-route pause, and stop-on-failure retirement."""

import json
from dataclasses import replace
from uuid import UUID

import httpx
import pytest

from harmony_client.api.client import Invocation
from harmony_client.operations import agents
from harmony_client.results import ClientError, ErrorCode, ResultStatus

from .helpers import AGENT_ID, make_context

PHONE = "+15555550100"
SIP = "sip:sales@example.test"
OTHER_PHONE = "+15555550200"
RELEASE = {"phone_number": PHONE, "event_id": "release-event", "status": "pending"}
DELETE = {"resource_id": AGENT_ID, "event_id": "delete-event", "status": "pending"}


@pytest.mark.parametrize("options", [{}, {"area_code": None}, {"area_code": "919"}])
async def test_go_live_allocates_and_activates_with_one_request(options) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "POST" and request.url.path == "/custom/v1/endpoints/allocate"
        assert json.loads(request.content) == {
            "agent_id": AGENT_ID,
            **options,
            "endpoint_channel": "VOICE",
            "is_test_mode": False,
            "passthrough": False,
            "passthrough_destination": None,
        }
        return httpx.Response(202, json=RELEASE)

    client, context, sessions = make_context(handler)
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:write"}))
    async with client:
        result = await agents.go_live_agent(context, {"agent_id": AGENT_ID, **options})
    assert len(requests) == 1 and result.status == ResultStatus.PENDING and result.pending is True
    assert result.resource_id == PHONE and result.resources == {"phone_number": PHONE}
    assert (
        result.event_ids == ("release-event",)
        and isinstance(result.data, dict)
        and result.data["phone_number"] == PHONE
    )


@pytest.mark.parametrize("failure", ["conflict", "timeout", "server"])
async def test_allocation_failure_is_never_retried_or_rolled_back(failure) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("private-transport", request=request)
        if failure == "server":
            return httpx.Response(500, json={**RELEASE, "stack": "private-stack"})
        return httpx.Response(
            409, json={"detail": {"code": "phone_number_pool_unavailable", "message": "No numbers available"}}
        )

    client, context, _ = make_context(handler)
    async with client:
        result = await agents.go_live_agent(context, {"agent_id": AGENT_ID})
    assert len(requests) == 1 and not result.ok and result.outcome_unknown is (failure != "conflict")
    assert result.resource_id == (PHONE if failure == "server" else None)
    assert "private-" not in json.dumps(result.as_dict())


@pytest.mark.parametrize("phone_number", [None, PHONE])
async def test_retirement_keeps_optional_release_before_delete_order(phone_number) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/release"):
            assert json.loads(request.content) == {"agent_id": AGENT_ID, "phone_number": PHONE}
            return httpx.Response(202, json=RELEASE)
        assert (
            request.method == "DELETE" and request.url.path == f"/custom/v1/agents/{AGENT_ID}" and not request.content
        )
        return httpx.Response(202, json=DELETE)

    client, context, _ = make_context(handler)
    invocation = Invocation(request_id="retire-agent")
    async with client:
        result = await agents.retire_agent(
            context, {"agent_id": AGENT_ID, "phone_number": phone_number}, invocation=invocation
        )
    assert [step.name for step in result.steps] == (
        ["release_endpoint", "delete_agent"] if phone_number else ["delete_agent"]
    )
    assert result.status == ResultStatus.PENDING and result.pending is True and result.resource_id == AGENT_ID
    assert result.event_ids == (("release-event", "delete-event") if phone_number else ("delete-event",))
    assert requests[0].headers["X-Event-ID"] == str(invocation.event_id)
    if phone_number:
        assert requests[1].headers["X-Event-ID"] != str(invocation.event_id)
        assert UUID(requests[1].headers["X-Event-ID"]).version == 7
    assert all(request.headers["X-Request-ID"] == "retire-agent" for request in requests)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(409, json={"detail": "Not releasable"}),
        httpx.Response(503, json={"error": "failed"}),
        httpx.Response(200, json={"status": "failed"}),
    ],
)
async def test_release_failure_prevents_deletion(response) -> None:
    requests: list[httpx.Request] = []
    client, context, _ = make_context(lambda request: requests.append(request) or response)
    async with client:
        result = await agents.retire_agent(context, {"agent_id": AGENT_ID, "phone_number": PHONE})
    assert len(requests) == 1 and requests[0].url.path.endswith("/release") and not result.ok
    assert [step.name for step in result.steps] == ["release_endpoint"]
    assert result.pending is (None if response.status_code == 503 else False)


@pytest.mark.parametrize("failure", ["rejected", "lost", "permission_changed"])
async def test_retirement_preserves_accepted_release_when_delete_fails(failure) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/release"):
            if failure == "permission_changed":
                sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:read"}))
            return httpx.Response(202, json=RELEASE)
        if failure == "lost":
            raise httpx.ReadTimeout("Response lost", request=request)
        return httpx.Response(409, json={"detail": "Delete failed"})

    client, context, sessions = make_context(handler)
    async with client:
        result = await agents.retire_agent(context, {"agent_id": AGENT_ID, "phone_number": PHONE})
    assert result.status == ResultStatus.PARTIAL_FAILURE and result.pending is True and not result.ok
    assert result.event_ids == ("release-event",) and result.resources["phone_number"] == PHONE
    assert result.outcome_unknown is (failure == "lost")
    assert isinstance(result.data, dict) and result.data["accepted_steps"] == ["release_endpoint"]
    assert result.data["failed_steps"] == ["delete_agent"] and len(requests) == (
        1 if failure == "permission_changed" else 2
    )


async def test_pause_uses_one_snapshot_and_deactivates_unique_routes_in_order() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"id": AGENT_ID, "endpoint_ids": [PHONE, SIP, PHONE], "status": "ready"})
        assert request.url.path == f"/custom/v1/agents/{AGENT_ID}/deactivate"
        assert json.loads(request.content) == {"endpoint_id": PHONE if len(requests) == 2 else SIP}
        return httpx.Response(202, json={**DELETE, "event_id": f"deactivate-{len(requests)}"})

    client, context, _ = make_context(handler)
    invocation = Invocation()
    async with client:
        result = await agents.pause_agent(context, {"agent_id": AGENT_ID}, invocation=invocation)
    assert len(requests) == 3 and result.status == ResultStatus.PENDING and result.pending is True
    assert requests[0].headers["X-Event-ID"] == requests[1].headers["X-Event-ID"] == str(invocation.event_id)
    assert requests[2].headers["X-Event-ID"] != str(invocation.event_id)
    assert result.event_ids == ("deactivate-2", "deactivate-3")
    assert isinstance(result.data, dict) and result.data["deactivation_requested_for"] == [PHONE, SIP]
    assert result.data["not_attempted_endpoint_ids"] == [] and result.data["verification_required"] is True
    assert "get_agent" in str(result.data["follow_up"])


@pytest.mark.parametrize(
    "snapshot", [None, PHONE, [PHONE, ""], [PHONE, None], [PHONE, "bad endpoint"], [PHONE, "x" * 513]]
)
async def test_invalid_entire_snapshot_prevents_all_deactivations(snapshot) -> None:
    requests: list[httpx.Request] = []
    client, context, _ = make_context(
        lambda request: requests.append(request) or httpx.Response(200, json={"endpoint_ids": snapshot})
    )
    async with client:
        result = await agents.pause_agent(context, {"agent_id": AGENT_ID})
    assert len(requests) == 1 and result.status == ResultStatus.FAILED and result.pending is False
    assert result.status_code == 409 and isinstance(result.data, dict) and result.data["verification_required"] is True
    assert result.data["error"] == {
        "code": "agent_endpoints_unavailable",
        "message": "The agent does not yet have a usable projected endpoint list. Read it again after projection completes.",
    }


async def test_empty_pause_snapshot_is_only_a_verified_later_noop() -> None:
    requests: list[httpx.Request] = []
    client, context, _ = make_context(
        lambda request: requests.append(request) or httpx.Response(200, json={"endpoint_ids": [], "status": "pending"})
    )
    async with client:
        result = await agents.pause_agent(context, {"agent_id": AGENT_ID})
    assert len(requests) == 1 and result.ok and result.status == ResultStatus.COMPLETE and result.pending is False
    assert (
        isinstance(result.data, dict) and result.data["no_op"] is True and result.data["verification_required"] is True
    )
    assert result.data["accepted_steps"] == [] and result.data["deactivation_requested_for"] == []


@pytest.mark.parametrize("status", [403, 404, 503])
async def test_agent_read_failure_prevents_pause_mutations(status) -> None:
    requests: list[httpx.Request] = []
    client, context, _ = make_context(
        lambda request: requests.append(request) or httpx.Response(status, json={"detail": "Read failed"})
    )
    async with client:
        result = await agents.pause_agent(context, {"agent_id": AGENT_ID})
    assert len(requests) == 1 and requests[0].method == "GET" and result.pending is False and not result.outcome_unknown


@pytest.mark.parametrize("fail_at", [1, 2])
@pytest.mark.parametrize("kind", ["rejected", "unknown", "body_failure"])
async def test_pause_stops_and_retains_only_accepted_deactivations(fail_at, kind) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"endpoint_ids": [PHONE, SIP, OTHER_PHONE]})
        if len(requests) - 1 == fail_at:
            if kind == "unknown":
                raise httpx.ReadTimeout("Response lost", request=request)
            return httpx.Response(409 if kind == "rejected" else 200, json={"status": "failed"})
        return httpx.Response(202, json=DELETE)

    client, context, _ = make_context(handler)
    async with client:
        result = await agents.pause_agent(context, {"agent_id": AGENT_ID})
    assert len(requests) == fail_at + 1 and not result.ok and result.outcome_unknown is (kind == "unknown")
    assert result.pending is (True if fail_at == 2 else (None if kind == "unknown" else False))
    assert result.status == (
        ResultStatus.PARTIAL_FAILURE
        if fail_at == 2
        else (ResultStatus.OUTCOME_UNKNOWN if kind == "unknown" else ResultStatus.FAILED)
    )
    assert isinstance(result.data, dict) and result.data["deactivation_requested_for"] == (
        [PHONE] if fail_at == 2 else []
    )
    assert result.data["not_attempted_endpoint_ids"] == ([OTHER_PHONE] if fail_at == 2 else [SIP, OTHER_PHONE])


@pytest.mark.parametrize("operation", [agents.go_live_agent, agents.pause_agent, agents.retire_agent])
async def test_missing_permissions_block_the_first_request(operation) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Missing permissions reached HTTP."))
    sessions.principal = replace(sessions.principal, permissions=frozenset())
    invocation = Invocation()
    async with client:
        result = await operation(context, {"agent_id": AGENT_ID}, invocation=invocation)
    assert result.status_code == 403 and invocation._mutations == 0


async def test_session_outage_before_send_is_not_uncertain_allocation() -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Missing session reached HTTP."))
    sessions.error = ClientError(ErrorCode.AUTHENTICATION_UNAVAILABLE, "Session unavailable.")
    async with client:
        result = await agents.go_live_agent(context, {"agent_id": AGENT_ID})
    assert result.status == ResultStatus.FAILED and result.pending is False and not result.outcome_unknown


@pytest.mark.parametrize(
    "operation,arguments",
    [
        (agents.go_live_agent, {"agent_id": AGENT_ID, "area_code": "9"}),
        (agents.go_live_agent, {"agent_id": AGENT_ID, "is_test_mode": True}),
        (agents.go_live_agent, {"agent_id": AGENT_ID, "passthrough": True}),
        (agents.pause_agent, {"agent_id": AGENT_ID, "endpoint_ids": [PHONE]}),
        (agents.retire_agent, {"agent_id": AGENT_ID, "phone_number": "../../private"}),
        (agents.retire_agent, {"agent_id": "not-a-uuid"}),
    ],
)
async def test_invalid_lifecycle_intent_never_obtains_credentials(operation, arguments) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Invalid intent reached HTTP."))
    async with client:
        result = await operation(context, arguments)
    assert result.status_code == 422 and sessions.calls == 0


@pytest.mark.parametrize("permissions", [{"harmony:read"}, {"harmony:write"}])
async def test_pause_requires_both_grants_before_reading_the_snapshot(permissions) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Incomplete grants reached HTTP."))
    sessions.principal = replace(sessions.principal, permissions=frozenset(permissions))
    async with client:
        result = await agents.pause_agent(context, {"agent_id": AGENT_ID})
    assert result.status_code == 403 and result.pending is False


@pytest.mark.parametrize(
    "body",
    [
        {"ok": False},
        {"success": False},
        {"error": "Rejected"},
        {"error_code": "rejected"},
        {"status": "partial_failure"},
        {"provisioning_status": "denied"},
    ],
)
async def test_successful_http_status_with_reported_release_failure_stops_retirement(body) -> None:
    requests: list[httpx.Request] = []
    client, context, _ = make_context(lambda request: requests.append(request) or httpx.Response(200, json=body))
    async with client:
        result = await agents.retire_agent(context, {"agent_id": AGENT_ID, "phone_number": PHONE})
    assert len(requests) == 1 and requests[0].url.path == "/custom/v1/endpoints/release"
    assert result.status == ResultStatus.FAILED and result.pending is False and not result.outcome_unknown
    assert isinstance(result.data, dict) and result.data["accepted_steps"] == []
