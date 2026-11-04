"""Controlled sessions and HTTP transport used only by offline tests."""

import asyncio
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta

import httpx
from labs_auth import Principal

from harmony_client.api.client import ProvisioningClient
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
