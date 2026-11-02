"""Controlled sessions and HTTP transport used only by offline tests."""

import asyncio
import json
from collections.abc import Callable, Coroutine
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from labs_auth import Principal

from harmony_client.api.client import ProvisioningClient
from harmony_client.api.polling import PollPolicy
from harmony_client.auth.session import UserSession, VerifiedSession
from harmony_client.config import Profile
from harmony_client.operations import OperationContext
from harmony_client.results import ClientError

AGENT_ID = "00000000-0000-4000-8000-000000000001"
SKILL_ID = "00000000-0000-4000-8000-000000000002"


class StubSessions:
    def __init__(self, profile: Profile) -> None:
        self.profile = profile
        self.calls = 0
        self.token = "offline-test-token"
        self.error: ClientError | None = None

    async def get_session(self, profile: Profile) -> VerifiedSession[object]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return VerifiedSession(self.profile, self.token, object(), datetime.now(UTC) + timedelta(hours=1))


def make_client(
    handler: Callable[[httpx.Request], httpx.Response]
    | Callable[[httpx.Request], Coroutine[None, None, httpx.Response]],
) -> tuple[ProvisioningClient[object], StubSessions]:
    profile = Profile(name="unit", api_url="https://provisioning.test")
    sessions = StubSessions(profile)
    return ProvisioningClient(profile, sessions, transport=httpx.MockTransport(handler)), sessions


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


def make_context(
    handler: Callable[[httpx.Request], httpx.Response]
    | Callable[[httpx.Request], Coroutine[None, None, httpx.Response]],
    *,
    profile: Profile | None = None,
) -> tuple[ProvisioningClient[Principal], OperationContext, UserSessions]:
    profile = (
        profile
        if profile is not None
        else Profile(name="unit", api_url="https://provisioning.unit.test", api_prefix="/custom/v1")
    )
    sessions = UserSessions(profile)
    client = ProvisioningClient(profile, sessions, transport=httpx.MockTransport(handler))
    return client, OperationContext(client), sessions


EXAMPLES = Path(__file__).parents[2] / "examples"


def onboarding_definition(reuse=False):
    return json.loads((EXAMPLES / ("reuse-existing-resources.json" if reuse else "jenny.json")).read_text())


def preflight_reply(request):
    if request.url.path.endswith("/agents/types"):
        return httpx.Response(
            200,
            json={
                "agent_types": [
                    {"agent_type": "FAQ", "required_variables": ["agent_role", "business_name", "business_description"]}
                ]
            },
        )
    if request.url.path.endswith("/integration-config/validate"):
        return httpx.Response(
            200, json={"valid": True, "errors": [], "integration_config": {"token": "private-configuration"}}
        )
    if "/skills/" in request.url.path:
        return httpx.Response(
            200,
            json={
                "id": request.url.path.rsplit("/", 1)[1],
                "skill_type": "LEAD_QUALIFICATION",
                "status": "ready",
                "integration_config": {"token": "private-configuration"},
            },
        )
    return httpx.Response(200, json={"id": request.url.path.rsplit("/", 1)[1], "status": "ready"})


KNOWLEDGE_BASE_ID = "00000000-0000-4000-8000-000000000003"
CREATION_POLICY = PollPolicy(timeout_seconds=1, max_attempts=2, initial_interval=0.001, max_interval=0.001)


class CreationStack:
    def __init__(self):
        self.requests = []
        self.agent = {"id": AGENT_ID, "status": "ready", "skill_ids": [], "knowledge_base_id": None}
        self.skills = []
        self.faqs = []
        self.events = []
        self.stale = None
        self.before: Callable[[httpx.Request], httpx.Response | None] = lambda request: None

    @property
    def writes(self):
        return [r for r in self.requests if r.method != "GET" and not r.url.path.endswith("/validate")]

    def accepted(self, **body):
        event = f"10000000-0000-4000-8000-{len(self.events) + 1:012d}"
        self.events.append(event)
        return httpx.Response(202, json={"status": "pending", "event_id": event, **body})

    def __call__(self, request):
        self.requests.append(request)
        intercepted = self.before(request)
        if intercepted is not None:
            return intercepted
        path = request.url.path
        if path.endswith("/agents/types") or path.endswith("/integration-config/validate"):
            return preflight_reply(request)
        if request.method == "GET":
            if path.endswith(f"/agents/{AGENT_ID}"):
                if self.stale is not None:
                    old, self.stale = self.stale, None
                    return httpx.Response(200, json=old)
                return httpx.Response(200, json=self.agent)
            return preflight_reply(request)
        body = json.loads(request.content)
        if request.method == "POST" and path.endswith("/agents"):
            self.agent.update(body)
            return self.accepted(resource_id=AGENT_ID)
        if request.method == "POST" and path.endswith("/knowledgeBases"):
            return self.accepted(resource_id=KNOWLEDGE_BASE_ID)
        if request.method == "PATCH":
            self.stale = deepcopy(self.agent)
            self.agent.update(body)
            return self.accepted(resource_id=AGENT_ID)
        if path.endswith("/chunks"):
            chunk = f"20000000-0000-4000-8000-{len(self.faqs) + 1:012d}"
            self.faqs.append({"id": chunk, **body})
            return self.accepted(resource_id=chunk)
        if path.endswith("/skills"):
            skill = f"30000000-0000-4000-8000-{len(self.skills) + 1:012d}"
            self.stale = deepcopy(self.agent)
            self.skills.append({"id": skill, **body})
            self.agent["skill_ids"] = [*self.agent["skill_ids"], skill]
            return self.accepted(skill_id=skill, agent_id=AGENT_ID)
        raise AssertionError(f"Unexpected request: {request.method} {path}")


def mcp_context(handler=lambda request: httpx.Response(200, json={})):
    from typing import Any, cast

    from mcp.server.context import ServerRequestContext

    from harmony_client.mcp.server import MCPRuntime

    client, operations, sessions = make_context(handler)
    context = ServerRequestContext(
        session=cast(Any, None),
        lifespan_context=MCPRuntime(client.profile, sessions, operations),
        protocol_version="2025-11-25",
        method="tools/list",
        request_id=1,
    )
    return client, context, sessions


SAMPLE_SKILL_CREATE = {
    "agent_id": AGENT_ID,
    "skill_name": "Qualification",
    "description": "Collect qualification answers.",
    "skill_type": "LEAD_QUALIFICATION",
    "integration_config": {
        "schema_version": 1,
        "information_gathering": {
            "items": [
                {
                    "key": "00000000-0000-4000-8000-000000000003",
                    "type": "free_text",
                    "label": "Project",
                    "question": "What do you need help with?",
                    "required": True,
                },
            ]
        },
    },
}
