"""Call and lead filters, recording-link results, and read permission parity."""

import json
from dataclasses import replace

import httpx
import pytest

from harmony_client.api.client import Invocation
from harmony_client.api.polling import PollStatus, wait_for_projection
from harmony_client.operations import calls, knowledge
from harmony_client.results import ErrorCode, ResultStatus

from .helpers import AGENT_ID, SKILL_ID, make_context

CALL_SID = "call-owned-1"
OTHER_CALL_SID = "call-owned-2"
STAMP = "2026-10-27T12:00:00Z"
PRESIGNED_URL = "https://recordings.example.test/call.wav?X-Amz-Signature=controlled-test-signature&X-Amz-Expires=120"
CALL_PAGE = {
    "items": [
        {
            "call_sid": CALL_SID,
            "from_number": "+15555550100",
            "to_number": "+15555550200",
            "duration": 35,
            "direction": "inbound",
            "call_termination_by": "caller",
            "created_at": STAMP,
            "feedback_rating": "up",
        }
    ],
    "next_cursor": "opaque-call-cursor/a+b=",
}
RECORDINGS = {
    "items": [
        {
            "call_sid": CALL_SID,
            "presigned_url": PRESIGNED_URL,
            "expires_in": 120,
            "filename": "call.wav",
            "content_type": "audio/wav",
        }
    ],
    "not_found": [{"call_sid": OTHER_CALL_SID, "reason": "CDR exists but recording_url is null"}],
}
LEAD_PAGE = {
    "items": [
        {
            "event_id": "lead-completed-event",
            "call_sid": CALL_SID,
            "completed_at": STAMP,
            "caller_number": "+15555550100",
            "agent_id": AGENT_ID,
            "agent_name": "Jenny",
            "skill_id": SKILL_ID,
            "skill_name": "Qualification",
            "reviewed": False,
            "response_preview": [
                {"key": "has-project", "label": "Has project", "value": False},
                {"key": "project", "label": "Project", "value": "New home"},
            ],
        }
    ],
    "next_cursor": "opaque-lead-cursor",
}
READ_CASES = [
    (calls.find_calls, {"direction": "inbound", "from_number": "+15555550100"}, "GET", "/cdrs", CALL_PAGE),
    (
        calls.get_call_recordings,
        {"call_sids": [CALL_SID, OTHER_CALL_SID], "expires_in": 120, "verify": True},
        "POST",
        "/cdrs/recordings",
        RECORDINGS,
    ),
    (
        calls.find_leads,
        {"start_date": "2026-10-01", "end_date": "2026-10-27", "agent_id": AGENT_ID},
        "GET",
        "/api/calls/leads",
        LEAD_PAGE,
    ),
]


@pytest.mark.parametrize("operation,arguments,method,path,response", READ_CASES)
async def test_reference_request_and_response_parity(operation, arguments, method, path, response) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=response)

    client, context, sessions = make_context(handler)
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:read"}))
    invocation = Invocation(request_id="call-read")
    async with client:
        result = await operation(context, arguments, invocation=invocation)
    assert len(requests) == sessions.calls == 1
    request = requests[0]
    assert request.method == method and request.url.path == "/custom/v1" + path
    assert request.url.host == "provisioning.unit.test"
    if method == "GET":
        assert dict(request.url.params) == arguments and not request.content
    else:
        assert not request.url.query and json.loads(request.content) == arguments
    assert request.headers["Authorization"] == "Bearer controlled-user-token"
    assert request.headers["X-Event-ID"] == str(invocation.event_id)
    assert request.headers["X-Request-ID"] == "call-read"
    assert result.ok and result.status == ResultStatus.COMPLETE and result.pending is False
    assert result.operation == operation.__name__ and result.status_code == 200 and result.data == response
    assert result.resource_id is None and result.event_ids == () and not result.resources
    assert result.request_event_id == str(invocation.event_id) and result.request_id == "call-read"
    assert invocation._mutations == 0 and not result.outcome_unknown
    assert "controlled-user-token" not in json.dumps(result.as_dict())


@pytest.mark.parametrize(
    "operation,cursor",
    [
        (calls.find_calls, "opaque/a+b=c &?"),
        (calls.find_leads, "opaque/a+b=c &?"),
        (calls.find_calls, ""),
        (calls.find_calls, None),
    ],
)
async def test_pagination_is_explicit_and_opaque(operation, cursor) -> None:
    requests: list[httpx.Request] = []
    page = {"items": [], "next_cursor": "do-not-follow"}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=page)

    client, context, _ = make_context(handler)
    async with client:
        result = await operation(context, {"cursor": cursor, "limit": 2})
    assert result.data == page and len(requests) == 1
    expected = {"limit": "2"}
    if cursor is not None:
        expected["cursor"] = cursor
    assert dict(requests[0].url.params) == expected


@pytest.mark.parametrize("operation", [calls.find_calls, calls.find_leads])
async def test_unfiltered_reads_leave_defaults_to_backend(operation) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert not request.url.query and not request.content
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    client, context, _ = make_context(handler)
    async with client:
        assert (await operation(context)).ok


@pytest.mark.parametrize(
    "operation,arguments",
    [
        (calls.find_calls, {"from_number": None, "direction": None}),
        (calls.find_leads, {"start_date": None, "end_date": None, "agent_id": None}),
    ],
)
async def test_null_filters_are_omitted(operation, arguments) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert not request.url.query
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    client, context, _ = make_context(handler)
    async with client:
        assert (await operation(context, arguments)).ok


@pytest.mark.parametrize("extra", [{}, {"expires_in": 60, "verify": False}, {"expires_in": 3600, "verify": True}])
async def test_recording_options_and_call_sid_order_are_preserved(extra) -> None:
    arguments = {"call_sids": [OTHER_CALL_SID, CALL_SID, OTHER_CALL_SID], **extra}

    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == arguments
        return httpx.Response(200, json=RECORDINGS)

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.get_call_recordings(context, arguments)
    assert result.data == RECORDINGS and result.status == ResultStatus.COMPLETE


@pytest.mark.parametrize("operation,arguments,method,path,response", READ_CASES)
async def test_exact_read_grant_is_required(operation, arguments, method, path, response) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Missing read permission must prevent the API request.")

    client, context, sessions = make_context(handler)
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:write", "harmony:*"}))
    invocation = Invocation()
    async with client:
        result = await operation(context, arguments, invocation=invocation)
    assert sessions.calls == 1 and result.status_code == 403
    assert result.error is not None and result.error.code == ErrorCode.INSUFFICIENT_PERMISSIONS
    assert invocation._mutations == 0


@pytest.mark.parametrize(
    "operation,arguments",
    [
        (calls.find_calls, {"from_number": 15555550100}),
        (calls.find_calls, {"tenant_id": "another-account"}),
        (calls.find_leads, {"agent_id": "not-a-uuid"}),
        (calls.find_leads, {"start_date": "2026-02-30"}),
        (calls.find_leads, {"end_date": "yesterday"}),
        (calls.get_call_recordings, {"call_sids": []}),
        (calls.get_call_recordings, {"call_sids": [CALL_SID], "expires_in": 59}),
        (calls.get_call_recordings, {"call_sids": [CALL_SID], "expires_in": 3601}),
        (calls.get_call_recordings, {"call_sids": [CALL_SID], "verify": "true"}),
        (calls.get_call_recordings, {"call_sids": [CALL_SID], "url": "https://unreviewed.test"}),
    ],
)
async def test_public_validation_precedes_credential_access(operation, arguments) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid inputs must not reach the API.")

    client, context, sessions = make_context(handler)
    async with client:
        result = await operation(context, arguments)
    assert result.status_code == 422 and sessions.calls == 0
    assert result.error is not None and result.error.code == ErrorCode.INVALID_ARGUMENTS


async def test_backend_retains_authority_for_date_order_and_limits() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(400, json={"detail": "end_date must not precede start_date"})

    client, context, _ = make_context(handler)
    arguments = {"start_date": "2026-10-27", "end_date": "2026-10-01", "limit": 0}
    async with client:
        result = await calls.find_leads(context, arguments)
    assert len(requests) == 1 and dict(requests[0].url.params) == {**arguments, "limit": "0"}
    assert result.status_code == 400 and result.status == ResultStatus.FAILED and not result.outcome_unknown


async def test_recording_post_keeps_first_mutation_id_and_is_excluded_from_projection_polling() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/recordings"):
            return httpx.Response(200, json=RECORDINGS)
        return httpx.Response(202, json={"resource_id": AGENT_ID, "status": "pending"})

    client, context, _ = make_context(handler)
    invocation = Invocation()
    async with client:
        poll = await wait_for_projection(client, "get_call_recording_urls", {"call_sids": [CALL_SID]})
        assert poll.status == PollStatus.FAILED and poll.attempts == 0 and not requests
        assert (await calls.get_call_recordings(context, {"call_sids": [CALL_SID]}, invocation=invocation)).ok
        assert invocation._mutations == 0
        assert (await knowledge.create_knowledge_base(context, {"name": "Support"}, invocation=invocation)).ok
    assert len(requests) == 2 and invocation._mutations == 1
    assert all(request.headers["X-Event-ID"] == str(invocation.event_id) for request in requests)


@pytest.mark.parametrize("operation,arguments,method,path,response", READ_CASES)
async def test_read_timeouts_do_not_report_uncertain_mutations_or_retry(
    operation, arguments, method, path, response
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise httpx.ReadTimeout("Read failed", request=request)

    client, context, _ = make_context(handler)
    async with client:
        result = await operation(context, arguments)
    assert len(requests) == 1 and result.status == ResultStatus.FAILED and result.status_code == 504
    assert not result.outcome_unknown and result.error is not None
    assert result.error.code == ErrorCode.PROVISIONING_TIMEOUT


async def test_backend_recording_batch_limit_rejection_is_preserved() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(422, json={"detail": "Maximum configured batch size exceeded"})

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.get_call_recordings(context, {"call_sids": [CALL_SID, OTHER_CALL_SID]})
    assert len(requests) == 1 and result.status_code == 422 and not result.outcome_unknown
    assert result.error is not None and result.error.code == ErrorCode.INVALID_ARGUMENTS
