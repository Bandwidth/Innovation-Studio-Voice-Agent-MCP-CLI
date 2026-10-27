"""Owned-call reads, partial analytics, and explicit feedback/review intent."""

import asyncio
import inspect
import json
from dataclasses import replace

import httpx
import pytest

from harmony_client.operations import agents, calls, connections, knowledge, skills
from harmony_client.registry import PUBLIC_TOOLS_BY_NAME
from harmony_client.results import ResultStatus

from .helpers import make_context

CALL_SID = "CA0123456789abcdef0123456789abcdef"
CALL = {"call_sid": CALL_SID, "duration": 35}
ACK = {"resource_id": CALL_SID, "event_id": "review-event", "status": "pending"}
ANALYTICS_PATHS = [
    "/cdrs/stats",
    "/cdrs/stats/call-volume",
    "/cdrs/stats/peak-times",
    "/cdrs/stats/sip-status",
    "/cdrs/stats/termination-reasons",
    "/cdrs/feedback/stats",
    "/cdrs/stats/top-callers",
]


def test_named_operations_cover_exactly_the_32_public_tools() -> None:
    names = [
        name
        for module in (agents, skills, knowledge, connections, calls)
        for name, function in inspect.getmembers(module, inspect.iscoroutinefunction)
        if function.__module__ == module.__name__
    ]
    assert len(names) == len(set(names)) == 32 and set(names) == set(PUBLIC_TOOLS_BY_NAME)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403, json={"detail": "Forbidden"}),
        httpx.Response(404, json={"detail": "Missing"}),
        httpx.Response(503, json={"error": "unavailable"}),
        httpx.Response(200, content=b"null", headers={"content-type": "application/json"}),
        httpx.Response(200, json={"status": "failed"}),
    ],
)
async def test_inspection_stops_before_related_reads_when_owned_call_is_unavailable(response) -> None:
    requests: list[httpx.Request] = []
    client, context, _ = make_context(lambda request: requests.append(request) or response)
    async with client:
        result = await calls.inspect_call(context, {"call_sid": CALL_SID})
    assert len(requests) == 1 and requests[0].url.path == f"/custom/v1/cdrs/{CALL_SID}"
    assert not result.ok and result.status == ResultStatus.FAILED and not result.outcome_unknown


@pytest.mark.parametrize(
    "flags",
    [
        {},
        {"include_events": True, "include_lead": True},
        {"include_events": False, "include_lead": True},
        {"include_events": True, "include_lead": False},
        {"include_events": False, "include_lead": False},
    ],
)
async def test_inspection_honors_flags_after_ownership_read(flags) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == f"/custom/v1/cdrs/{CALL_SID}":
            assert len(requests) == 1
            return httpx.Response(200, json=CALL)
        assert requests[0].url.path == f"/custom/v1/cdrs/{CALL_SID}"
        return httpx.Response(200, json={"items": []})

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.inspect_call(context, {"call_sid": CALL_SID, **flags})
    paths = [f"/custom/v1/cdrs/{CALL_SID}"]
    if flags.get("include_events", True):
        paths.append(f"/custom/v1/api/calls/{CALL_SID}/events")
    if flags.get("include_lead", True):
        paths.append(f"/custom/v1/api/calls/{CALL_SID}/lead")
    assert [request.url.path for request in requests] == paths and result.ok and result.pending is False
    assert isinstance(result.data, dict)
    sections = result.data["data"]
    assert isinstance(sections, dict) and sections["cdr"] == CALL
    assert ("events" in sections) is flags.get("include_events", True)
    assert ("lead" in sections) is flags.get("include_lead", True)


async def test_related_reads_run_concurrently_and_report_requested_order() -> None:
    lead_started = asyncio.Event()
    completed: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(f"/cdrs/{CALL_SID}"):
            return httpx.Response(200, json=CALL)
        if request.url.path.endswith("/events"):
            await asyncio.wait_for(lead_started.wait(), 1)
            completed.append("events")
        else:
            completed.append("lead")
            lead_started.set()
        return httpx.Response(200, json={"items": []})

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.inspect_call(context, {"call_sid": CALL_SID})
    assert completed == ["lead", "events"] and result.ok
    assert [step.name for step in result.steps] == ["get_cdr", "get_call_events", "get_lead"]


@pytest.mark.parametrize("event_status", [200, 503])
async def test_missing_lead_is_expected_after_call_read_and_other_failures_are_retained(event_status) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(f"/cdrs/{CALL_SID}"):
            return httpx.Response(200, json=CALL)
        if request.url.path.endswith("/lead"):
            return httpx.Response(404, json={"detail": "Lead result not found"})
        return httpx.Response(event_status, json={"items": []})

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.inspect_call(context, {"call_sid": CALL_SID})
    assert result.ok is (event_status == 200) and not result.outcome_unknown and result.pending is False
    assert result.status == (ResultStatus.COMPLETE if event_status == 200 else ResultStatus.PARTIAL_FAILURE)
    assert isinstance(result.data, dict)
    sections, steps = result.data["data"], result.data["steps"]
    assert isinstance(sections, dict) and sections["cdr"] == CALL and sections["lead"] is None
    assert isinstance(steps, list) and isinstance(steps[2], dict)
    assert steps[2]["expected_absence"] is True and steps[2]["status_code"] == 404 and steps[2]["ok"] is False
    assert result.steps[2].expected_absence and result.steps[2].as_dict()["expected_absence"] is True
    assert result.data.get("failed_steps", []) == ([] if event_status == 200 else ["get_call_events"])


@pytest.mark.parametrize("status", [403, 503])
async def test_other_lead_failures_are_not_treated_as_expected_absence(status) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/lead"):
            return httpx.Response(status, json={"detail": "Lead read failed"})
        return httpx.Response(200, json=CALL)

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.inspect_call(context, {"call_sid": CALL_SID, "include_events": False})
    assert result.status == ResultStatus.PARTIAL_FAILURE and not result.ok
    assert isinstance(result.data, dict) and result.data["failed_steps"] == ["get_lead"]


def analytics_response(request: httpx.Request) -> httpx.Response:
    path = request.url.path.removeprefix("/custom/v1")
    assert path in ANALYTICS_PATHS
    if path.endswith("/peak-times"):
        return httpx.Response(200, json={"peak_hours": [{"hour": 9}], "peak_days": [{"day": "Monday"}]})
    if path.endswith("/feedback/stats"):
        return httpx.Response(200, json={"rated_calls": 3})
    return httpx.Response(200, json={"items": [path]})


async def test_default_analytics_fanout_shape_and_parallel_report_order() -> None:
    volume_started = asyncio.Event()
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/cdrs/stats"):
            await asyncio.wait_for(volume_started.wait(), 1)
        if request.url.path.endswith("/call-volume"):
            volume_started.set()
        assert request.method == "GET" and not request.content
        expected = (
            {"granularity": "day"}
            if request.url.path.endswith("/call-volume")
            else ({"limit": "10"} if request.url.path.endswith("/top-callers") else {})
        )
        assert dict(request.url.params) == expected
        return analytics_response(request)

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.get_call_analytics(context)
    assert result.ok and len(requests) == 7 and result.pending is False
    assert [step.name for step in result.steps] == [
        "stats",
        "volume",
        "peak_times",
        "sip_status",
        "terminations",
        "feedback_stats",
        "top_callers",
    ]
    assert isinstance(result.data, dict) and result.data["data"] == {
        "stats": ["/cdrs/stats"],
        "volume": ["/cdrs/stats/call-volume"],
        "peakHours": [{"hour": 9}],
        "peakDays": [{"day": "Monday"}],
        "sipStatus": ["/cdrs/stats/sip-status"],
        "terminations": ["/cdrs/stats/termination-reasons"],
        "topCallers": ["/cdrs/stats/top-callers"],
        "feedbackStats": {"rated_calls": 3},
    }


@pytest.mark.parametrize(
    "arguments,include_top",
    [
        ({"from_number": " +15555550100 "}, False),
        ({"from_number": None, "start_date": None}, True),
        ({"include_top_callers": False}, False),
        (
            {
                "from_number": "+15555550100",
                "include_top_callers": True,
                "top_callers_limit": 25,
                "granularity": "week",
                "start_date": "2026-10-01",
                "end_date": "2026-10-27",
            },
            True,
        ),
    ],
)
async def test_analytics_filters_and_top_caller_intent(arguments, include_top) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        expected = {
            key: str(value).strip()
            for key, value in arguments.items()
            if key in {"start_date", "end_date", "from_number"} and value is not None
        }
        if request.url.path.endswith("/call-volume"):
            expected["granularity"] = arguments.get("granularity", "day")
        if request.url.path.endswith("/top-callers"):
            expected["limit"] = str(arguments.get("top_callers_limit", 10))
        assert dict(request.url.params) == expected
        return analytics_response(request)

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.get_call_analytics(context, arguments)
    assert result.ok and len(requests) == (7 if include_top else 6)
    assert isinstance(result.data, dict) and ("skipped_sections" in result.data) is (not include_top)


@pytest.mark.parametrize("all_fail", [False, True])
async def test_analytics_keeps_available_sections_when_reads_fail(all_fail) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if all_fail or request.url.path.endswith("/peak-times"):
            return httpx.Response(503, json={"stack": "private-stack"})
        return analytics_response(request)

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.get_call_analytics(context)
    assert not result.ok and len(result.steps) == 7 and result.pending is False and not result.outcome_unknown
    assert result.status == (ResultStatus.FAILED if all_fail else ResultStatus.PARTIAL_FAILURE)
    assert isinstance(result.data, dict) and isinstance(result.data["data"], dict)
    assert result.data["data"]["peakHours"] is None
    assert result.data["data"]["stats"] == (None if all_fail else ["/cdrs/stats"])
    assert "private-stack" not in json.dumps(result.as_dict())


@pytest.mark.parametrize(
    "arguments",
    [
        {"start_date": "2026-02-30"},
        {"start_date": 123},
        {"start_date": "2026-10-27", "end_date": "2026-10-01"},
        {"from_number": " "},
        {"granularity": "hour"},
        {"top_callers_limit": 0},
        {"top_callers_limit": 101},
        {"top_callers_limit": 10.0},
        {"include_top_callers": "true"},
    ],
)
async def test_invalid_analytics_filters_prevent_all_reads(arguments) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Invalid analytics intent reached HTTP."))
    async with client:
        result = await calls.get_call_analytics(context, arguments)
    assert result.status_code == 422 and sessions.calls == 0


@pytest.mark.parametrize("reviewed", [True, False])
async def test_explicit_lead_review_intent_selects_put_or_delete(reviewed) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == ("PUT" if reviewed else "DELETE")
        assert request.url.path == f"/custom/v1/api/calls/{CALL_SID}/lead/review" and not request.content
        return httpx.Response(202, json=ACK)

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.set_lead_reviewed(context, {"call_sid": CALL_SID, "reviewed": reviewed})
    assert len(requests) == 1 and result.pending is True and result.event_ids == ("review-event",)
    assert isinstance(result.data, dict) and result.data["reviewed"] is reviewed


@pytest.mark.parametrize(
    "intent,body",
    [
        ({"rating": "up"}, {"rating": "up"}),
        (
            {"rating": "down", "categories": ["voice", "handling", "voice"], "comment": "  Improve this.  "},
            {"rating": "down", "categories": ["voice", "handling"], "comment": "Improve this."},
        ),
        ({"rating": None}, None),
        ({"rating": None, "categories": [], "comment": "  "}, None),
    ],
)
async def test_feedback_preserves_rating_intent_and_normalizes_supplied_fields(intent, body) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == f"/custom/v1/cdrs/{CALL_SID}/feedback"
        assert request.method == ("DELETE" if body is None else "PUT")
        assert (json.loads(request.content) if request.content else None) == body
        return httpx.Response(202, json=ACK)

    client, context, _ = make_context(handler)
    async with client:
        result = await calls.set_call_feedback(context, {"call_sid": CALL_SID, **intent})
    assert len(requests) == 1 and result.status == ResultStatus.PENDING and result.event_ids == ("review-event",)


@pytest.mark.parametrize(
    "intent",
    [
        {},
        {"rating": True},
        {"rating": "neutral"},
        {"rating": "up", "categories": ["voice"]},
        {"rating": None, "comment": "Do not discard"},
        {"rating": None, "categories": ["voice"]},
        {"rating": "down", "categories": None},
        {"rating": "down", "categories": ["unknown"]},
        {"rating": "down", "comment": "x" * 281},
    ],
)
async def test_invalid_feedback_intent_prevents_mutation(intent) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Invalid feedback reached HTTP."))
    async with client:
        result = await calls.set_call_feedback(context, {"call_sid": CALL_SID, **intent})
    assert result.status_code == 422 and sessions.calls == 0


@pytest.mark.parametrize("reviewed", [None, "true", 1, 0])
async def test_lead_review_requires_strict_boolean(reviewed) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Invalid review reached HTTP."))
    async with client:
        result = await calls.set_lead_reviewed(context, {"call_sid": CALL_SID, "reviewed": reviewed})
    assert result.status_code == 422 and sessions.calls == 0


@pytest.mark.parametrize(
    "operation,arguments",
    [
        (calls.set_call_feedback, {"call_sid": CALL_SID, "rating": None}),
        (calls.set_lead_reviewed, {"call_sid": CALL_SID, "reviewed": False}),
    ],
)
async def test_review_mutation_timeout_is_unknown_and_never_retried(operation, arguments) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise httpx.ReadTimeout("private-transport", request=request)

    client, context, _ = make_context(handler)
    async with client:
        result = await operation(context, arguments)
    assert len(requests) == 1 and result.outcome_unknown and result.pending is None
    assert result.status == ResultStatus.OUTCOME_UNKNOWN and "private-transport" not in json.dumps(result.as_dict())


@pytest.mark.parametrize(
    "operation,arguments,grants",
    [
        (calls.inspect_call, {"call_sid": CALL_SID}, {"harmony:write"}),
        (calls.get_call_analytics, {}, {"harmony:write"}),
        (calls.set_call_feedback, {"call_sid": CALL_SID, "rating": None}, {"harmony:read"}),
        (calls.set_lead_reviewed, {"call_sid": CALL_SID, "reviewed": True}, {"harmony:read"}),
    ],
)
async def test_call_workflows_require_their_exact_public_permissions(operation, arguments, grants) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Missing grant reached HTTP."))
    sessions.principal = replace(sessions.principal, permissions=frozenset(grants))
    async with client:
        result = await operation(context, arguments)
    assert result.status_code == 403 and not result.ok and not result.outcome_unknown


async def test_cancelling_analytics_cancels_all_started_reads_without_retry() -> None:
    all_started = asyncio.Event()
    never_complete = asyncio.Event()
    active: set[str] = set()
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        active.add(request.url.path)
        if len(requests) == 7:
            all_started.set()
        try:
            await never_complete.wait()
            pytest.fail("Cancelled read completed.")
        finally:
            active.remove(request.url.path)

    client, context, _ = make_context(handler)
    async with client:
        task = asyncio.create_task(calls.get_call_analytics(context))
        await asyncio.wait_for(all_started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(requests) == 7 and not active


async def test_permissions_revoked_after_owned_call_read_block_all_related_requests() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        sessions.principal = replace(sessions.principal, permissions=frozenset())
        return httpx.Response(200, json=CALL)

    client, context, sessions = make_context(handler)
    async with client:
        result = await calls.inspect_call(context, {"call_sid": CALL_SID})
    assert len(requests) == 1 and requests[0].url.path == f"/custom/v1/cdrs/{CALL_SID}"
    assert result.status == ResultStatus.PARTIAL_FAILURE and result.status_code == 403 and not result.ok
    assert result.pending is False and not result.outcome_unknown
    assert isinstance(result.data, dict) and result.data["failed_steps"] == ["get_call_events", "get_lead"]
    assert isinstance(result.data["data"], dict) and result.data["data"]["cdr"] == CALL
    assert all(not step.expected_absence for step in result.steps)
