import json
from uuid import UUID

import httpx
import pytest

from harmony_client.api.client import Invocation
from harmony_client.api.errors import retry_after_seconds
from harmony_client.config import Profile
from harmony_client.results import ClientError, ErrorCode

from .helpers import AGENT_ID, SKILL_ID, make_client


async def test_headers_first_mutation_and_successive_ids() -> None:
    requests = []
    payload = {"resource_id": AGENT_ID, "event_id": SKILL_ID, "status": "pending"}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(202 if request.method == "PATCH" else 200, json=payload)

    api, sessions = make_client(handler)
    invocation = Invocation(request_id="unit-correlation")
    async with api:
        await api.execute("get_agent", {"agent_id": AGENT_ID}, invocation)
        first = await api.execute("update_agent", {"agent_id": AGENT_ID, "name": "first"}, invocation)
        sessions.token = "refreshed-offline-token"
        await api.execute("get_agent", {"agent_id": AGENT_ID}, invocation)
        second = await api.execute("update_agent", {"agent_id": AGENT_ID, "name": "second"}, invocation)
    assert requests[0].headers["X-Event-ID"] == requests[1].headers["X-Event-ID"] == str(invocation.event_id)
    assert first.request_event_id != second.request_event_id
    assert UUID(second.request_event_id).version == 7
    assert all(r.headers["X-Request-ID"] == "unit-correlation" for r in requests)
    assert requests[2].headers["Authorization"] == "Bearer refreshed-offline-token"
    assert first.data == payload
    assert first.envelope()["outcome_unknown"] is False
    assert sessions.calls == 4
    assert api._client is not None and api._client.is_closed


async def test_patch_preserves_null_lists_and_omission() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(202, json={"event_id": SKILL_ID})

    api, _ = make_client(handler)
    async with api:
        result = await api.execute("update_agent", {"agent_id": AGENT_ID, "knowledge_base_id": None, "skill_ids": []})
    assert result.status_code == 202
    assert requests[0].method == "PATCH"
    assert requests[0].url.path == f"/v1/agents/{AGENT_ID}"
    assert json.loads(requests[0].content) == {"knowledge_base_id": None, "skill_ids": []}


async def test_query_values_and_private_hidden_parameter() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    api, _ = make_client(handler)
    async with api:
        await api.execute("list_cdrs", {"limit": 2, "from_number": "+15551234567", "cursor": None})
        result = await api.execute(
            "activate_agent",
            {"agent_id": AGENT_ID, "endpoint_id": "+15551234567", "processing_config_id": SKILL_ID},
        )
    assert dict(requests[0].url.params) == {"limit": "2", "from_number": "+15551234567"}
    assert result.status_code == 200
    assert json.loads(requests[1].content)["processing_config_id"] == SKILL_ID


@pytest.mark.parametrize("arguments", [{"agent_id": AGENT_ID, "tenant_id": "other"}, {"agent_id": "../secret"}, {}])
async def test_invalid_inputs_do_not_obtain_session_or_send(arguments) -> None:
    requests = []
    api, sessions = make_client(lambda request: requests.append(request) or httpx.Response(200, json={}))
    async with api:
        result = await api.execute("get_agent", arguments)
    assert result.status_code == 422
    assert result.outcome_unknown is False
    assert sessions.calls == 0
    assert not requests


async def test_local_auth_failure_does_not_consume_first_write_id() -> None:
    requests = []
    api, sessions = make_client(lambda request: requests.append(request) or httpx.Response(202, json={}))
    sessions.error = ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Login required.")
    invocation = Invocation()
    async with api:
        denied = await api.execute("update_agent", {"agent_id": AGENT_ID, "name": "new"}, invocation)
        sessions.error = None
        accepted = await api.execute("update_agent", {"agent_id": AGENT_ID, "name": "new"}, invocation)
    assert denied.status_code == 401 and not denied.outcome_unknown
    assert accepted.request_event_id == str(invocation.event_id)
    assert len(requests) == 1


async def test_profile_mismatch_does_not_send() -> None:
    requests = []
    api, sessions = make_client(lambda request: requests.append(request) or httpx.Response(200, json={}))
    sessions.profile = Profile(name="other")
    async with api:
        result = await api.execute("get_agent", {"agent_id": AGENT_ID})
    assert result.status_code == 401 and not requests


@pytest.mark.parametrize("read_only", [False, True])
@pytest.mark.parametrize("kind", ["timeout", "transport", "server", "invalid_json", "redirect"])
async def test_failures_are_not_retried_and_uncertainty_is_for_writes(read_only, kind) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if kind == "timeout":
            raise httpx.ReadTimeout("secret-token", request=request)
        if kind == "transport":
            raise httpx.ConnectError("secret-token", request=request)
        if kind == "server":
            return httpx.Response(
                500, json={"event_id": SKILL_ID, "resource_id": AGENT_ID, "traceback": "secret-token"}
            )
        if kind == "redirect":
            return httpx.Response(302, headers={"Location": "https://other.test/?code=secret-token"})
        return httpx.Response(200, content=b"secret-token", headers={"Content-Type": "application/json"})

    api, _ = make_client(handler)
    async with api:
        result = await api.execute(
            "get_agent" if read_only else "update_agent",
            {"agent_id": AGENT_ID, **({} if read_only else {"name": "new"})},
        )
    assert calls == 1
    assert result.status_code >= 400
    assert result.outcome_unknown is (not read_only)
    assert "secret-token" not in json.dumps(result.envelope())
    if kind == "server":
        assert isinstance(result.data, dict)
        assert result.data["event_id"] == SKILL_ID
        assert result.data["resource_id"] == AGENT_ID


@pytest.mark.parametrize("status", [401, 403, 422])
async def test_auth_and_validation_errors_are_sanitized(status) -> None:
    payload = {
        "detail": [
            {"loc": ["body", "name"], "type": "invalid", "msg": "secret", "input": "secret", "ctx": {"secret": True}}
        ]
    }
    api, _ = make_client(lambda request: httpx.Response(status, json=payload))
    async with api:
        result = await api.execute("get_agent", {"agent_id": AGENT_ID})
    assert result.status_code == status
    assert "secret" not in json.dumps(result.envelope())
    assert not result.outcome_unknown


@pytest.mark.parametrize(
    "value,expected",
    [("3", 3.0), ("0", 0.0), ("bad", None), (None, None), ("1.5", None), ("Wed, 21 Oct 2015 07:28:00 GMT", 0.0)],
)
def test_retry_after_parsing(value, expected) -> None:
    assert retry_after_seconds(value) == expected
