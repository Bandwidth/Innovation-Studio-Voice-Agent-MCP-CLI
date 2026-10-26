import asyncio
import json

import httpx
import pytest

from harmony_client.api import polling
from harmony_client.api.client import Invocation
from harmony_client.api.polling import PollPolicy, PollStatus, has_skill_ids, wait_for_projection

from .helpers import AGENT_ID, SKILL_ID, make_client


def policy(**overrides) -> PollPolicy:
    return PollPolicy(**{"timeout_seconds": 1.0, "initial_interval": 0.001, "max_interval": 0.002, **overrides})


async def test_projection_then_attachment_and_first_mutation_id() -> None:
    requests = []
    responses = [
        httpx.Response(404, json={"detail": "Not projected"}),
        httpx.Response(200, json={"status": "ready", "skill_ids": []}),
        httpx.Response(
            200, json={"status": "ready", "skill_ids": [SKILL_ID], "last_event_id": "later-unrelated-event"}
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return responses.pop(0) if request.method == "GET" else httpx.Response(202, json={"resource_id": AGENT_ID})

    api, _ = make_client(handler)
    invocation = Invocation()
    async with api:
        observation = await wait_for_projection(
            api,
            "get_agent",
            {"agent_id": AGENT_ID},
            has_skill_ids([SKILL_ID]),
            invocation=invocation,
            policy=policy(),
        )
        accepted = await api.execute("update_agent", {"agent_id": AGENT_ID, "name": "new"}, invocation)
    assert observation.ready and observation.attempts == 3
    assert accepted.request_event_id == str(invocation.event_id)
    assert all(request.headers["X-Event-ID"] == str(invocation.event_id) for request in requests)


async def test_resource_ready_does_not_require_phone_or_call_readiness() -> None:
    api, _ = make_client(lambda request: httpx.Response(200, json={"status": "ready", "ready_for_calls": False}))
    async with api:
        result = await wait_for_projection(api, "get_agent", {"agent_id": AGENT_ID}, policy=policy())
    assert result.status == PollStatus.READY


@pytest.mark.parametrize("operation", ["create_agent", "update_agent", "search_agents", "not_in_catalog"])
async def test_only_read_only_gets_can_poll(operation) -> None:
    requests = []
    api, sessions = make_client(lambda request: requests.append(request) or httpx.Response(200, json={}))
    async with api:
        result = await wait_for_projection(api, operation, {}, policy=policy())
    assert result.status == PollStatus.FAILED and result.attempts == 0
    assert result.reason == "operation_not_read_only_get"
    assert not requests and sessions.calls == 0


async def test_attempt_limit_keeps_accepted_write_and_reports_pending(monkeypatch) -> None:
    requests = []

    async def no_sleep(delay):
        pass

    monkeypatch.setattr(polling, "_sleep", no_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return (
            httpx.Response(202, json={"resource_id": AGENT_ID, "status": "pending"})
            if request.method == "POST"
            else httpx.Response(404, json={})
        )

    api, _ = make_client(handler)
    async with api:
        accepted = await api.execute("create_agent", {"name": "unit", "voice": "bw/jane.wav", "greeting": "Hello"})
        observation = await wait_for_projection(api, "get_agent", {"agent_id": AGENT_ID}, policy=policy(max_attempts=2))
    assert observation.status == PollStatus.PENDING and observation.reason == "attempt_limit"
    assert accepted.status_code == 202 and not accepted.outcome_unknown
    assert isinstance(accepted.data, dict)
    assert accepted.data["resource_id"] == AGENT_ID
    assert [request.method for request in requests] == ["POST", "GET", "GET"]


async def test_overall_deadline_includes_the_in_flight_read() -> None:
    async def slow_read(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json={"status": "ready"})

    api, _ = make_client(slow_read)
    async with api:
        result = await wait_for_projection(
            api, "get_agent", {"agent_id": AGENT_ID}, policy=policy(timeout_seconds=0.01)
        )
    assert result.status == PollStatus.PENDING and result.reason == "projection_deadline"
    assert result.attempts == 1 and result.last_result is None


@pytest.mark.parametrize("status", [400, 401, 403, 409, 422])
async def test_permanent_read_failures_stop_without_retry(status) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"detail": "rejected"})

    api, _ = make_client(handler)
    async with api:
        result = await wait_for_projection(api, "get_agent", {"agent_id": AGENT_ID}, policy=policy())
    assert result.status == PollStatus.FAILED and calls == 1


async def test_transient_read_retries_and_respects_retry_after(monkeypatch) -> None:
    responses = [
        httpx.Response(503, json={}, headers={"Retry-After": "2"}),
        httpx.Response(200, json={"status": "ready"}),
    ]
    delays = []

    async def record_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(polling, "_sleep", record_sleep)
    api, _ = make_client(lambda request: responses.pop(0))
    async with api:
        result = await wait_for_projection(api, "get_agent", {"agent_id": AGENT_ID}, policy=policy(timeout_seconds=3))
    assert result.ready and result.attempts == 2
    assert delays == [2.0]


async def test_retry_after_beyond_budget_returns_pending_without_early_retry(monkeypatch) -> None:
    calls = 0
    delays = []

    async def record_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(polling, "_sleep", record_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, json={}, headers={"Retry-After": "999999999999999999999999"})

    api, _ = make_client(handler)
    async with api:
        result = await wait_for_projection(api, "get_agent", {"agent_id": AGENT_ID}, policy=policy())
    assert result.status == PollStatus.PENDING and result.reason == "retry_after_exceeds_deadline"
    assert calls == 1 and not delays


async def test_failed_projection_stops_even_if_predicate_would_match() -> None:
    api, _ = make_client(lambda request: httpx.Response(200, json={"status": "failed", "skill_ids": [SKILL_ID]}))
    async with api:
        result = await wait_for_projection(
            api, "get_agent", {"agent_id": AGENT_ID}, has_skill_ids([SKILL_ID]), policy=policy()
        )
    assert result.status == PollStatus.FAILED and result.reason == "projection_failed"


async def test_predicate_exception_is_sanitized() -> None:
    def broken(resource):
        raise RuntimeError("secret-exception")

    api, _ = make_client(lambda request: httpx.Response(200, json={"status": "ready"}))
    async with api:
        result = await wait_for_projection(api, "get_agent", {"agent_id": AGENT_ID}, broken, policy=policy())
    assert result.reason == "predicate_failed"
    assert "secret-exception" not in json.dumps(result.as_dict())


async def test_caller_cancellation_propagates() -> None:
    started = asyncio.Event()

    async def handler(request):
        started.set()
        await asyncio.sleep(10)
        return httpx.Response(200, json={"status": "ready"})

    api, _ = make_client(handler)
    async with api:
        task = asyncio.create_task(wait_for_projection(api, "get_agent", {"agent_id": AGENT_ID}, policy=policy()))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.parametrize(
    "options",
    [
        {"timeout_seconds": 0},
        {"timeout_seconds": float("nan")},
        {"max_attempts": True},
        {"max_attempts": 0},
        {"initial_interval": 2, "max_interval": 1},
        {"backoff_multiplier": 0.5},
    ],
)
def test_poll_policy_rejects_unbounded_or_invalid_values(options) -> None:
    with pytest.raises(ValueError):
        PollPolicy(**options)
