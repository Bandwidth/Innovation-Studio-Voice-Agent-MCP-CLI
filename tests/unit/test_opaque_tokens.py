"""Opaque credentials are forwarded; backend responses determine resource access."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from harmony_client.auth.manager import SessionManager
from harmony_client.auth.oauth_client import OAuthClient
from harmony_client.auth.store import CredentialStore, StoredCredentials
from harmony_client.operations import OPERATION_HANDLERS
from harmony_client.results import ErrorCode

from .auth_helpers import MemoryKeyring
from .helpers import AGENT_ID, make_context


@pytest.mark.parametrize("token", ["opaque-token", "not.a.jwt", "arbitrary+bearer/credential=="])
@pytest.mark.parametrize("status", [200, 401, 403])
async def test_backend_decides_access_for_opaque_tokens(token, status):
    requests = []

    def handler(request):
        requests.append(request)
        assert request.headers["authorization"] == f"Bearer {token}"
        return httpx.Response(status, json={"id": AGENT_ID} if status == 200 else {"detail": "private-denial"})

    client, context, sessions = make_context(handler)
    sessions.token = token
    async with client:
        result = await OPERATION_HANDLERS["get_agent"](context, {"agent_id": AGENT_ID})
    assert len(requests) == 1 and result.status_code == status
    assert result.ok is (status == 200)
    if status != 200:
        assert result.error is not None
        assert result.error.code == (
            ErrorCode.AUTHENTICATION_REQUIRED if status == 401 else ErrorCode.INSUFFICIENT_PERMISSIONS
        )
        assert not result.has_unknown_outcome


async def test_cached_opaque_session_needs_no_metadata(tmp_path):
    client, _, sessions = make_context(lambda request: pytest.fail("No API call expected."))
    profile = client.profile
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path)
    expiry = datetime.now(UTC) + timedelta(hours=1)
    store.write(profile, StoredCredentials("opaque-token", None, "oidc-user", expiry, ("openid",)))
    oauth = OAuthClient(
        profile, transport=httpx.MockTransport(lambda request: pytest.fail("No metadata fetch expected."))
    )
    manager = SessionManager(profile, store=store, oauth_client=oauth)
    session = await manager.get_session(profile)
    assert session.access_token == "opaque-token" and session.principal.subject == "oidc-user"
    assert session.expires_at == expiry
    assert "permissions" not in (await manager.status()).as_dict()
