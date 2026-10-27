"""FAQ replacement ordering and browser-only calendar consent preparation."""

import asyncio
import json
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
import pytest

from harmony_client.api.client import Invocation
from harmony_client.config import Profile
from harmony_client.operations import connections, knowledge
from harmony_client.results import ClientError, ErrorCode, ResultStatus

from .helpers import AGENT_ID, make_context

FAQ = {"knowledge_base_id": AGENT_ID, "question": "  When are you open?  ", "answer": "Weekdays, 9–5."}
OLD_CHUNK = "old-chunk"
NEW_CHUNK = "new-chunk"
DELETED = {"resource_id": OLD_CHUNK, "event_id": "deleted-event", "status": "pending"}
CREATED = {"resource_id": NEW_CHUNK, "event_id": "created-event", "status": "pending"}


def assert_faq_body(request: httpx.Request) -> None:
    assert request.method == "POST" and request.url.path == f"/custom/v1/knowledgeBases/{AGENT_ID}/chunks"
    assert json.loads(request.content) == {
        "question": FAQ["question"],
        "answer": FAQ["answer"],
        "chunk_tags": [],
        "chunking_strategy": "human_entered",
    }


async def test_add_faq_retains_authored_content_and_returned_ids() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert_faq_body(request)
        return httpx.Response(202, json=CREATED)

    client, context, sessions = make_context(handler)
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:write"}))
    async with client:
        result = await knowledge.add_faq(context, FAQ)
    assert len(requests) == 1 and result.ok and result.status == ResultStatus.PENDING and result.pending is True
    assert result.resource_id == NEW_CHUNK and result.event_ids == ("created-event",)
    assert (
        isinstance(result.data, dict)
        and result.data["chunk_id"] == NEW_CHUNK
        and result.data["event_id"] == "created-event"
    )


async def test_replace_faq_deletes_then_creates_with_distinct_event_ids() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            assert (
                request.method == "DELETE"
                and request.url.path == f"/custom/v1/knowledgeBases/{AGENT_ID}/chunks/{OLD_CHUNK}"
            )
            assert not request.content
            return httpx.Response(202, json=DELETED)
        assert_faq_body(request)
        return httpx.Response(202, json=CREATED)

    client, context, _ = make_context(handler)
    invocation = Invocation(request_id="faq-replacement")
    async with client:
        result = await knowledge.replace_faq(context, {**FAQ, "chunk_id": OLD_CHUNK}, invocation=invocation)
    assert len(requests) == 2 and result.ok and result.pending is True
    assert result.event_ids == ("deleted-event", "created-event") and result.resource_id == NEW_CHUNK
    assert requests[0].headers["X-Event-ID"] == str(invocation.event_id)
    assert (
        requests[1].headers["X-Event-ID"] != str(invocation.event_id)
        and UUID(requests[1].headers["X-Event-ID"]).version == 7
    )
    assert (
        isinstance(result.data, dict)
        and result.data["previous_chunk_id"] == OLD_CHUNK
        and result.data["chunk_id"] == NEW_CHUNK
    )


@pytest.mark.parametrize("fail_at", [1, 2])
@pytest.mark.parametrize("kind", ["rejected", "lost", "body_failure"])
async def test_faq_failure_stops_and_retains_prior_acceptance_without_rollback(fail_at, kind) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) != fail_at:
            return httpx.Response(202, json=DELETED)
        if kind == "lost":
            raise httpx.ReadTimeout("private-transport", request=request)
        return httpx.Response(409 if kind == "rejected" else 200, json={"status": "failed"})

    client, context, _ = make_context(handler)
    async with client:
        result = await knowledge.replace_faq(context, {**FAQ, "chunk_id": OLD_CHUNK})
    assert len(requests) == fail_at and not result.ok and result.outcome_unknown is (kind == "lost")
    assert result.pending is (True if fail_at == 2 else (None if kind == "lost" else False))
    assert result.status == (
        ResultStatus.PARTIAL_FAILURE
        if fail_at == 2
        else (ResultStatus.OUTCOME_UNKNOWN if kind == "lost" else ResultStatus.FAILED)
    )
    assert result.event_ids == (("deleted-event",) if fail_at == 2 else ())
    assert isinstance(result.data, dict) and "chunk_id" not in result.data
    assert "private-transport" not in json.dumps(result.as_dict())


@pytest.mark.parametrize(
    "change",
    [
        {"question": ""},
        {"question": "x" * 2001},
        {"answer": ""},
        {"answer": "x" * 8001},
        {"chunk_id": "../escape"},
        {"knowledge_base_id": "not-a-uuid"},
    ],
)
async def test_invalid_complete_replacement_prevents_deletion(change) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Invalid replacement reached HTTP."))
    async with client:
        result = await knowledge.replace_faq(context, {**FAQ, "chunk_id": OLD_CHUNK, **change})
    assert result.status_code == 422 and sessions.calls == 0


@pytest.mark.parametrize("operation", [knowledge.add_faq, knowledge.replace_faq])
async def test_faq_mutations_require_write_permission(operation) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Missing write grant reached HTTP."))
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:read"}))
    arguments = {**FAQ, **({"chunk_id": OLD_CHUNK} if operation is knowledge.replace_faq else {})}
    async with client:
        result = await operation(context, arguments)
    assert result.status_code == 403 and not result.outcome_unknown


@pytest.mark.parametrize("provider", ["google", "outlook"])
@pytest.mark.parametrize("origin", ["https://harmony.unit.test", "http://127.0.0.1:3002/"])
async def test_calendar_returns_configured_browser_link_after_session_check_without_api_calls(provider, origin) -> None:
    profile = Profile(name="unit", api_url="https://provisioning.unit.test", web_url=origin)
    client, context, sessions = make_context(
        lambda request: pytest.fail("Calendar preparation must not call an API."), profile=profile
    )
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:write"}))
    invocation = Invocation()
    async with client:
        result = await connections.connect_calendar(context, {"provider": provider}, invocation=invocation)
    assert sessions.calls == 1 and invocation._mutations == 0
    assert result.ok and result.status == ResultStatus.REQUIRES_BROWSER_AUTHORIZATION and result.pending is False
    assert not result.steps and not result.event_ids and result.resource_id is None
    assert isinstance(result.data, dict)
    parsed = urlsplit(str(result.data["authorization_url"]))
    assert f"{parsed.scheme}://{parsed.netloc}" == origin.rstrip("/")
    assert parsed.path == f"/integrations/calendars/{provider}/oauth/start" and parse_qs(parsed.query) == {
        "return_to": ["/skills/create"]
    }
    assert result.data["status"] == "requires_browser_authorization"
    assert "same Harmony account" in str(result.data["instructions"]) and "list_calendars" in str(
        result.data["instructions"]
    )
    assert {"credential_id", "access_token", "code", "state"}.isdisjoint(result.data)
    assert "controlled-user-token" not in json.dumps(result.as_dict())


@pytest.mark.parametrize(
    "arguments",
    [
        {"provider": "unsupported"},
        {"provider": "google", "return_to": "https://other.test"},
        {"provider": "google", "web_app_url": "https://other.test"},
        {"provider": "google", "state": "private-state"},
        {"provider": "google", "access_token": "private-token"},
    ],
)
async def test_calendar_inputs_cannot_override_consent_or_redirect(arguments) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Invalid calendar intent reached HTTP."))
    async with client:
        result = await connections.connect_calendar(context, arguments)
    assert result.status_code == 422 and sessions.calls == 0
    assert "private-" not in json.dumps(result.as_dict())


@pytest.mark.parametrize("permissions", [set(), {"harmony:read"}])
async def test_calendar_link_cannot_bypass_write_authorization(permissions) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Calendar preparation reached HTTP."))
    sessions.principal = replace(sessions.principal, permissions=frozenset(permissions))
    async with client:
        result = await connections.connect_calendar(context, {"provider": "google"})
    assert result.status_code == 403 and not result.ok and not result.event_ids
    assert isinstance(result.data, dict) and "authorization_url" not in result.data


@pytest.mark.parametrize(
    "code,status", [(ErrorCode.AUTHENTICATION_REQUIRED, 401), (ErrorCode.AUTHENTICATION_UNAVAILABLE, 503)]
)
async def test_calendar_session_failure_returns_no_link(code, status) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Calendar preparation reached HTTP."))
    sessions.error = ClientError(code, "Controlled session failure.")
    async with client:
        result = await connections.connect_calendar(context, {"provider": "google"})
    assert result.status_code == status and not result.ok and not result.outcome_unknown
    assert isinstance(result.data, dict) and "authorization_url" not in result.data


async def test_calendar_rejects_backslash_origin_without_echoing_configuration() -> None:
    profile = Profile(name="unit", web_url="https://harmony.unit.test\\private-host")
    client, context, sessions = make_context(
        lambda request: pytest.fail("Invalid origin reached HTTP."), profile=profile
    )
    async with client:
        result = await connections.connect_calendar(context, {"provider": "google"})
    assert not result.ok and result.status_code == 409 and sessions.calls == 0
    assert "private-host" not in json.dumps(result.as_dict())


async def test_calendar_check_reuses_profile_binding(monkeypatch) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Calendar preparation reached HTTP."))
    original = sessions.get_session

    async def mismatched(profile):
        session = await original(profile)
        return replace(session, profile=replace(profile, name="different-profile"))

    monkeypatch.setattr(sessions, "get_session", mismatched)
    async with client:
        result = await connections.connect_calendar(context, {"provider": "google"})
    assert result.status_code == 401 and not result.ok
    assert isinstance(result.data, dict) and "authorization_url" not in result.data


async def test_calendar_unexpected_session_error_is_sanitized(monkeypatch) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Calendar preparation reached HTTP."))

    async def unavailable(profile):
        raise RuntimeError("Authorization: Bearer private-token")

    monkeypatch.setattr(sessions, "get_session", unavailable)
    async with client:
        result = await connections.connect_calendar(context, {"provider": "google"})
    assert result.status_code == 503 and not result.outcome_unknown
    assert "private-token" not in json.dumps(result.as_dict())


async def test_cancelling_replacement_after_delete_acceptance_does_not_retry_or_restore_content() -> None:
    create_started = asyncio.Event()
    never_complete = asyncio.Event()
    create_closed = asyncio.Event()
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "DELETE":
            return httpx.Response(202, json=DELETED)
        create_started.set()
        try:
            await never_complete.wait()
            pytest.fail("Cancelled request completed.")
        finally:
            create_closed.set()

    client, context, _ = make_context(handler)
    async with client:
        task = asyncio.create_task(knowledge.replace_faq(context, {**FAQ, "chunk_id": OLD_CHUNK}))
        await asyncio.wait_for(create_started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert create_closed.is_set() and [request.method for request in requests] == ["DELETE", "POST"]
    assert requests[0].headers["X-Event-ID"] != requests[1].headers["X-Event-ID"]
