"""Controlled sessions and HTTP transport used only by offline tests."""

from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta

import httpx

from harmony_client.api.client import ProvisioningClient
from harmony_client.auth.session import VerifiedSession
from harmony_client.config import Profile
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
