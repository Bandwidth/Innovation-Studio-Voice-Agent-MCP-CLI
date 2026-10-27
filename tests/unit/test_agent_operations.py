"""Agent/skill request parity, public validation, permissions, and async results."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from labs_auth import Principal

from harmony_client.api.client import Invocation, ProvisioningClient
from harmony_client.auth.session import UserSession, VerifiedSession
from harmony_client.config import Profile
from harmony_client.operations import OperationContext, agents, skills
from harmony_client.registry import PUBLIC_TOOLS
from harmony_client.results import ClientError, ErrorCode, ResultStatus

from .helpers import AGENT_ID, SKILL_ID

OTHER_SKILL_ID = "00000000-0000-4000-8000-000000000003"
SKILL_EVENT_ID = "00000000-0000-4000-8000-000000000004"
AGENT_EVENT_ID = "00000000-0000-4000-8000-000000000005"
CREATE = {"name": "Jenny", "voice": "bw/jane.wav", "greeting": "Hello."}
ADD_SKILL = {
    "agent_id": AGENT_ID,
    "skill_name": "Qualification",
    "description": "Collect qualification answers.",
    "skill_type": "LEAD_QUALIFICATION",
    "integration_config": {
        "schema_version": 1,
        "information_gathering": {
            "items": [
                {
                    "key": OTHER_SKILL_ID,
                    "type": "free_text",
                    "label": "Project",
                    "question": "What do you need help with?",
                    "required": True,
                },
            ]
        },
    },
}


class UserSessions:
    def __init__(self, profile: Profile) -> None:
        self.profile = profile
        self.calls = 0
        self.principal = Principal(
            subject="user-1", subject_type="user", permissions=frozenset({"harmony:read", "harmony:write"})
        )
        self.token = "controlled-user-token"
        self.error: ClientError | None = None
        self.entered: asyncio.Event | None = None
        self.release: asyncio.Event | None = None

    async def get_session(self, profile: Profile) -> UserSession:
        self.calls += 1
        assert profile == self.profile
        if self.entered is not None:
            self.entered.set()
        if self.release is not None:
            await self.release.wait()
        if self.error is not None:
            raise self.error
        return VerifiedSession(profile, self.token, self.principal, datetime.now(UTC) + timedelta(hours=1))


def make_context(handler):
    profile = Profile(name="unit", api_url="https://provisioning.unit.test", api_prefix="/custom/v1")
    sessions = UserSessions(profile)
    client = ProvisioningClient(profile, sessions, transport=httpx.MockTransport(handler))
    return client, OperationContext(client), sessions


@pytest.mark.parametrize(
    "operation,arguments,method,path,body,response",
    [
        (agents.describe_agent_types, {}, "GET", "/agents/types", None, {"agent_types": [{"agent_type": "FAQ"}]}),
        (
            agents.get_agent,
            {"agent_id": AGENT_ID},
            "GET",
            f"/agents/{AGENT_ID}",
            None,
            {
                "id": AGENT_ID,
                "status": "ready",
                "ready_for_calls": False,
                "readiness_blockers": ["no_phone_number"],
                "skill_ids": [SKILL_ID, OTHER_SKILL_ID],
            },
        ),
        (
            agents.create_agent,
            CREATE,
            "POST",
            "/agents",
            CREATE,
            {"resource_id": AGENT_ID, "event_id": AGENT_EVENT_ID, "status": "pending"},
        ),
        (
            agents.route_calls_to_agent,
            {"agent_id": AGENT_ID, "endpoint_id": "+15555550100"},
            "POST",
            f"/agents/{AGENT_ID}/activate",
            {"endpoint_id": "+15555550100"},
            {"resource_id": AGENT_ID, "event_id": AGENT_EVENT_ID, "status": "pending"},
        ),
        (
            skills.get_skill,
            {"skill_id": SKILL_ID},
            "GET",
            f"/skills/{SKILL_ID}",
            None,
            {
                "id": SKILL_ID,
                "skill_type": "LEAD_QUALIFICATION",
                "status": "ready",
                "integration_config": ADD_SKILL["integration_config"],
            },
        ),
        (
            skills.describe_skill_configuration,
            {"skill_type": "LEAD_QUALIFICATION"},
            "GET",
            "/skills/types/LEAD_QUALIFICATION/integration-config-schema",
            None,
            {"skill_type": "LEAD_QUALIFICATION", "version": 1, "information_gathering": {"supported_types": []}},
        ),
        (
            skills.add_agent_skill,
            ADD_SKILL,
            "POST",
            f"/agents/{AGENT_ID}/skills",
            {key: value for key, value in ADD_SKILL.items() if key != "agent_id"},
            {
                "agent_id": AGENT_ID,
                "skill_id": SKILL_ID,
                "skill_event_id": SKILL_EVENT_ID,
                "agent_event_id": AGENT_EVENT_ID,
                "status": "pending",
            },
        ),
        (
            skills.update_skill,
            {"skill_id": SKILL_ID, "skill_name": "Updated", "integration_config": {"schema_version": 1}},
            "PATCH",
            f"/skills/{SKILL_ID}",
            {"skill_name": "Updated", "integration_config": {"schema_version": 1}},
            {"resource_id": SKILL_ID, "event_id": SKILL_EVENT_ID, "status": "pending"},
        ),
    ],
)
async def test_direct_operation_request_and_response_parity(operation, arguments, method, path, body, response) -> None:
    requests: list[httpx.Request] = []
    status = 200 if method == "GET" else 202

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json=response)

    client, context, sessions = make_context(handler)
    invocation = Invocation(request_id="operation-trace")
    async with client:
        result = await operation(context, arguments, invocation=invocation)
    assert len(requests) == sessions.calls == 1
    request = requests[0]
    assert request.method == method and request.url.path == "/custom/v1" + path
    assert request.url.host == "provisioning.unit.test" and not request.url.query
    assert (json.loads(request.content) if request.content else None) == body
    assert request.headers["Authorization"] == "Bearer controlled-user-token"
    assert request.headers["X-Event-ID"] == str(invocation.event_id)
    assert request.headers["X-Request-ID"] == "operation-trace"
    assert result.ok and result.status_code == status and result.data == response
    assert result.status == (ResultStatus.COMPLETE if method == "GET" else ResultStatus.ACCEPTED)
    assert result.pending is (method != "GET")
    assert result.request_event_id == str(invocation.event_id) and result.request_id == "operation-trace"
    assert "controlled-user-token" not in json.dumps(result.as_dict())
    assert len(PUBLIC_TOOLS) == 32


@pytest.mark.parametrize(
    "operation,arguments",
    [
        (agents.create_agent, {**CREATE, "voice": "unsupported-voice"}),
        (agents.create_agent, {**CREATE, "definition": {}}),
        (agents.create_agent, {**CREATE, "tenant_id": "another-user"}),
        (agents.create_agent, {**CREATE, "url": "https://unreviewed.test"}),
        (agents.create_agent, {"name": "private-input"}),
        (agents.get_agent, {"agent_id": "not-a-uuid"}),
        (
            agents.route_calls_to_agent,
            {"agent_id": AGENT_ID, "endpoint_id": "+15555550100", "processing_config_id": "private-internal-config"},
        ),
        (skills.update_skill, {"skill_id": SKILL_ID, "skill_type": "SCHEDULING"}),
        (skills.add_agent_skill, {**ADD_SKILL, "skill_type": "UNKNOWN"}),
        (agents.describe_agent_types, {"unrecognized": True}),
    ],
)
async def test_public_validation_rejects_before_session_or_request(operation, arguments) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Invalid public arguments must never reach the API.")

    client, context, sessions = make_context(handler)
    invocation = Invocation()
    async with client:
        result = await operation(context, arguments, invocation=invocation)
    assert result.status_code == 422 and not result.ok
    assert result.error is not None and result.error.code == ErrorCode.INVALID_ARGUMENTS
    assert sessions.calls == 0 and invocation._mutations == 0
    rendered = json.dumps(result.as_dict())
    assert "private-input" not in rendered and "private-internal-config" not in rendered


@pytest.mark.parametrize("permissions", [frozenset(), frozenset({"harmony:read"}), frozenset({"harmony:*"})])
async def test_create_requires_exact_write_permission(permissions) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Missing write permission must prevent the request.")

    client, context, sessions = make_context(handler)
    sessions.principal = replace(sessions.principal, permissions=permissions)
    invocation = Invocation()
    async with client:
        result = await agents.create_agent(context, CREATE, invocation=invocation)
    assert (
        result.status_code == 403
        and result.error is not None
        and result.error.code == ErrorCode.INSUFFICIENT_PERMISSIONS
    )
    assert invocation._mutations == 0 and sessions.calls == 1


async def test_permission_check_uses_current_outbound_session() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            202 if request.method == "POST" else 200, json={"resource_id": AGENT_ID, "event_id": AGENT_EVENT_ID}
        )

    client, context, sessions = make_context(handler)
    async with client:
        assert (await agents.create_agent(context, CREATE)).ok
        sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:read"}))
        sessions.token = "refreshed-read-token"
        assert (await agents.create_agent(context, CREATE)).status_code == 403
        assert (await agents.get_agent(context, {"agent_id": AGENT_ID})).ok
    assert len(requests) == 2 and sessions.calls == 3
    assert requests[-1].headers["Authorization"] == "Bearer refreshed-read-token"


@pytest.mark.parametrize(
    "patch",
    [
        {"integration_config": None},
        {"integration_config": {}},
        {"tags": []},
        {"tags": None},
        {"tags": [{"key": "purpose", "value": "qualification"}]},
    ],
)
async def test_skill_patch_preserves_null_empty_values_and_omissions(patch) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(202, json={"resource_id": SKILL_ID, "event_id": SKILL_EVENT_ID, "status": "pending"})

    client, context, _ = make_context(handler)
    async with client:
        result = await skills.update_skill(context, {"skill_id": SKILL_ID, **patch})
    assert result.ok and len(requests) == 1 and requests[0].method == "PATCH"
    assert json.loads(requests[0].content) == patch


async def test_create_preserves_optional_fields_and_multiple_skill_ids() -> None:
    arguments = {
        **CREATE,
        "greeting_after_disclosure": "How can I help?",
        "notification_email": None,
        "timezone": None,
        "tags": [],
        "skill_ids": [SKILL_ID, OTHER_SKILL_ID],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content) == arguments
        return httpx.Response(202, json={"resource_id": AGENT_ID, "event_id": AGENT_EVENT_ID, "status": "pending"})

    client, context, _ = make_context(handler)
    async with client:
        result = await agents.create_agent(context, arguments)
    assert result.resource_id == AGENT_ID and result.event_ids == (AGENT_EVENT_ID,)
    assert result.request_event_id != AGENT_EVENT_ID and result.configuration_submitted is None


async def test_two_lead_skills_use_backend_create_and_attach_and_keep_both_events() -> None:
    requests: list[httpx.Request] = []
    responses = [
        {
            "agent_id": AGENT_ID,
            "skill_id": SKILL_ID,
            "skill_event_id": SKILL_EVENT_ID,
            "agent_event_id": AGENT_EVENT_ID,
            "status": "pending",
        },
        {
            "agent_id": AGENT_ID,
            "skill_id": OTHER_SKILL_ID,
            "skill_event_id": "event-skill-2",
            "agent_event_id": "event-agent-2",
            "status": "pending",
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "POST" and request.url.path == f"/custom/v1/agents/{AGENT_ID}/skills"
        assert json.loads(request.content)["skill_type"] == "LEAD_QUALIFICATION"
        return httpx.Response(202, json=responses[len(requests) - 1])

    client, context, sessions = make_context(handler)
    sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:write"}))
    async with client:
        first = await skills.add_agent_skill(context, ADD_SKILL)
        second = await skills.add_agent_skill(context, {**ADD_SKILL, "skill_name": "Follow-up"})
    assert first.ok and second.ok and first.pending and second.pending and len(requests) == 2
    assert first.event_ids == (SKILL_EVENT_ID, AGENT_EVENT_ID)
    assert second.event_ids == ("event-skill-2", "event-agent-2")
    assert first.resources == {"agent_id": AGENT_ID, "skill_id": SKILL_ID}
    assert second.resource_id == OTHER_SKILL_ID


@pytest.mark.parametrize("failure", ["timeout", "server_error"])
async def test_ambiguous_mutation_returns_unknown_without_retry(failure: str) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("private-transport-detail", request=request)
        return httpx.Response(500, json={"resource_id": AGENT_ID, "event_id": AGENT_EVENT_ID, "stack": "private-stack"})

    client, context, _ = make_context(handler)
    async with client:
        result = await agents.create_agent(context, CREATE)
    assert len(requests) == 1 and not result.ok and result.status == ResultStatus.OUTCOME_UNKNOWN
    assert result.has_unknown_outcome and result.pending is None and result.error is not None
    assert result.error.code == ErrorCode.OUTCOME_UNKNOWN and result.request_event_id
    assert "private-transport-detail" not in json.dumps(result.as_dict()) and "private-stack" not in json.dumps(
        result.as_dict()
    )
    assert result.resource_id == (None if failure == "timeout" else AGENT_ID)


@pytest.mark.parametrize("status", [401, 403, 404, 422])
async def test_backend_rejections_preserve_status_and_safe_validation(status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            json={
                "detail": [
                    {
                        "loc": ["body", "integration_config"],
                        "type": "domain_rule",
                        "input": "private-input",
                        "msg": "private-message",
                    }
                ]
            },
        )

    client, context, _ = make_context(handler)
    async with client:
        result = await skills.update_skill(context, {"skill_id": SKILL_ID, "integration_config": {}})
    assert result.status == ResultStatus.FAILED and result.status_code == status and not result.has_unknown_outcome
    if status == 422:
        assert result.data == {
            "error": "invalid_arguments",
            "detail": [{"loc": ["body", "integration_config"], "type": "domain_rule"}],
        }
    assert result.error is not None and "private-input" not in result.error.message


@pytest.mark.parametrize("resource_status", ["pending", "failed"])
async def test_get_preserves_projection_and_call_readiness(resource_status: str) -> None:
    response = {
        "id": AGENT_ID,
        "status": resource_status,
        "ready_for_calls": False,
        "readiness_blockers": ["no_phone_number"],
    }
    client, context, _ = make_context(lambda request: httpx.Response(200, json=response))
    async with client:
        result = await agents.get_agent(context, {"agent_id": AGENT_ID})
    assert result.ok and result.status == ResultStatus.COMPLETE and result.data == response
    assert result.pending is (resource_status == "pending")


@pytest.mark.parametrize("name", ["activate_agent", "create_and_attach_skill", "update_agent"])
async def test_private_targets_and_unimplemented_workflows_are_not_direct_tools(name: str) -> None:
    client, context, sessions = make_context(lambda request: pytest.fail("Unknown direct tool reached HTTP."))
    async with client:
        result = await context.execute_direct(name, {})
    assert result.status_code == 404 and result.error is not None and result.error.code == ErrorCode.UNKNOWN_TOOL
    assert sessions.calls == 0


async def test_prerequisite_read_does_not_consume_first_mutation_id() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200 if request.method == "GET" else 202, json={"resource_id": AGENT_ID, "event_id": AGENT_EVENT_ID}
        )

    client, context, _ = make_context(handler)
    invocation = Invocation()
    async with client:
        await agents.get_agent(context, {"agent_id": AGENT_ID}, invocation=invocation)
        await agents.route_calls_to_agent(
            context, {"agent_id": AGENT_ID, "endpoint_id": "+15555550100"}, invocation=invocation
        )
        await skills.update_skill(context, {"skill_id": SKILL_ID, "description": "Updated"}, invocation=invocation)
    assert requests[0].headers["X-Event-ID"] == requests[1].headers["X-Event-ID"] == str(invocation.event_id)
    assert requests[2].headers["X-Event-ID"] != str(invocation.event_id)
    assert UUID(requests[2].headers["X-Event-ID"]).version == 7


async def test_arguments_are_snapshotted_before_session_lookup() -> None:
    requests: list[httpx.Request] = []
    client, context, sessions = make_context(
        lambda request: requests.append(request) or httpx.Response(202, json={"status": "pending"})
    )
    sessions.entered, sessions.release = asyncio.Event(), asyncio.Event()
    arguments = {"agent_id": AGENT_ID, "endpoint_id": "+15555550100"}
    async with client:
        task = asyncio.create_task(agents.route_calls_to_agent(context, arguments))
        await asyncio.wait_for(sessions.entered.wait(), 1)
        arguments["processing_config_id"] = "unreviewed-config"
        sessions.release.set()
        assert (await task).ok
    assert json.loads(requests[0].content) == {"endpoint_id": "+15555550100"}
