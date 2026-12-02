"""Device authorization protocol, private polling, and shared MCP/CLI sessions."""

import asyncio
import json
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from harmony_client.auth.manager import SessionManager
from harmony_client.auth.oauth_client import DEVICE_GRANT, DeviceAuthorization, OAuthClient
from harmony_client.auth.service import AuthService
from harmony_client.auth.store import CredentialStore
from harmony_client.config import Profile
from harmony_client.mcp.auth import MCPSignIn
from harmony_client.results import ClientError, ErrorCode

from .auth_helpers import AuthEnvironment, MemoryKeyring


@pytest.fixture(scope="module")
def key():
    return RSAKey.generate_key(2048)


@pytest.fixture
def env(key):
    return AuthEnvironment(
        key, Profile(name="device-test", client_id="public-client", scopes=("openid", "profile", "offline_access"))
    )


def metadata(env):
    document = env.metadata()
    for field in ("authorization_endpoint", "response_types_supported", "code_challenge_methods_supported"):
        document.pop(field)
    return document | {
        "grant_types_supported": [DEVICE_GRANT, "refresh_token"],
        "device_authorization_endpoint": env.profile.issuer + "/oauth2/device_authorization",
    }


def authorization(env):
    uri = env.profile.issuer.split("/services/")[0] + "/auth/device"
    return {
        "device_code": "private-device-code",
        "user_code": "ABCD-EFGH",
        "verification_uri": uri,
        "verification_uri_complete": uri + "?user_code=ABCD-EFGH",
        "expires_in": 900,
    }


def token(env, *, changes=None):
    now = int(time.time())
    claims = {"iss": env.profile.issuer, "aud": env.profile.client_id, "sub": "user-1", "exp": now + 3600, "iat": now}
    claims.update(changes or {})
    return {
        "access_token": "private-opaque-access",
        "refresh_token": "private-refresh-token",
        "id_token": jwt.encode({"alg": "RS256", "kid": "offline-key"}, claims, env.key),
        "token_type": "Bearer",
        "scope": " ".join(env.profile.scopes),
        "expires_in": 3600,
    }


def transport(env, *, device_body=None, token_handler=None, document=None):
    def handle(request):
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json=metadata(env) if document is None else document)
        if request.url.path.endswith("device_authorization"):
            assert parse_qs(request.content.decode()) == {
                "client_id": [env.profile.client_id],
                "scope": [" ".join(env.profile.scopes)],
            }
            return httpx.Response(200, json=authorization(env) if device_body is None else device_body)
        if request.url.path.endswith("/jwks"):
            return httpx.Response(200, json=env.jwks())
        assert request.url.path.endswith("/oauth2/token")
        assert parse_qs(request.content.decode()) == {
            "grant_type": [DEVICE_GRANT],
            "device_code": ["private-device-code"],
            "client_id": [env.profile.client_id],
        }
        return httpx.Response(200, json=token(env)) if token_handler is None else token_handler(request)

    return httpx.MockTransport(handle)


@pytest.fixture
def fast_sleep(monkeypatch):
    sleeps = []
    original = asyncio.sleep

    async def sleep(delay):
        sleeps.append(delay)
        await original(0)

    monkeypatch.setattr("harmony_client.auth.oauth_client.asyncio.sleep", sleep)
    return sleeps


async def test_device_polling_honors_pending_slow_down_and_network_timeout(env, fast_sleep, monkeypatch):
    replies = iter(["authorization_pending", "slow_down", "timeout", "success"])
    instructions = []

    def poll(request):
        reply = next(replies)
        if reply == "timeout":
            raise httpx.ReadTimeout("private-device-code", request=request)
        if reply == "success":
            return httpx.Response(200, json=token(env))
        return httpx.Response(400, json={"error": reply})

    def forbidden(*args, **kwargs):
        pytest.fail("Device sign-in must not open a browser or localhost listener.")

    monkeypatch.setattr("harmony_client.auth.oauth_client.LoopbackReceiver", forbidden)
    oauth = OAuthClient(
        env.profile,
        transport=transport(env, token_handler=poll),
        browser_opener=forbidden,
        device_ready=instructions.append,
    )
    result = await oauth.device_login()
    assert fast_sleep == [5, 5, 10, 20]
    assert result.session.access_token == "private-opaque-access"
    assert result.refresh_token == "private-refresh-token" and result.nonce is None
    assert result.session.principal.subject == "user-1"
    assert instructions == [
        DeviceAuthorization(**{k: v for k, v in authorization(env).items() if k != "device_code"}, interval=5)
    ]
    assert "private-" not in repr(result) + repr(instructions)


@pytest.mark.parametrize(
    "change",
    [
        {"iss": "https://wrong.test"},
        {"aud": "other-client"},
        {"exp": 1},
        {"nonce": "unsolicited"},
        {"sub": ""},
        {"at_hash": "wrong"},
    ],
)
async def test_device_login_validates_oidc_identity(env, fast_sleep, change):
    oauth = OAuthClient(
        env.profile,
        transport=transport(env, token_handler=lambda r: httpx.Response(200, json=token(env, changes=change))),
    )
    with pytest.raises(ClientError) as error:
        await oauth.device_login()
    assert error.value.code == ErrorCode.AUTHENTICATION_REQUIRED
    assert "private-" not in str(error.value)


@pytest.mark.parametrize(
    "error_name,status,expected",
    [
        ("access_denied", 400, ErrorCode.AUTHENTICATION_REQUIRED),
        ("expired_token", 400, ErrorCode.AUTHENTICATION_REQUIRED),
        ("invalid_grant", 400, ErrorCode.AUTHENTICATION_REQUIRED),
        ("unauthorized_client", 401, ErrorCode.AUTHENTICATION_REQUIRED),
        ("authorization_pending", 503, ErrorCode.AUTHENTICATION_UNAVAILABLE),
        ("slow_down", 429, ErrorCode.AUTHENTICATION_UNAVAILABLE),
    ],
)
async def test_terminal_errors_stop_polling_and_are_sanitized(env, fast_sleep, error_name, status, expected):
    oauth = OAuthClient(
        env.profile,
        transport=transport(
            env,
            token_handler=lambda r: httpx.Response(
                status, json={"error": error_name, "error_description": "private-device-code"}
            ),
        ),
    )
    with pytest.raises(ClientError) as error:
        await oauth.device_login()
    assert error.value.code == expected and len(fast_sleep) == 1
    assert "private-" not in str(error.value)


@pytest.mark.parametrize(
    "change",
    [
        {"grant_types_supported": ["authorization_code"]},
        {"device_authorization_endpoint": None},
        {"device_authorization_endpoint": "https://evil.test/device"},
        {"issuer": "https://evil.test"},
    ],
)
async def test_device_discovery_fails_before_presenting_a_code(env, change):
    presented = []
    oauth = OAuthClient(
        env.profile, transport=transport(env, document=metadata(env) | change), device_ready=presented.append
    )
    with pytest.raises(ClientError):
        await oauth.device_login()
    assert not presented


@pytest.mark.parametrize(
    "change",
    [
        {"expires_in": 0},
        {"expires_in": True},
        {"expires_in": "900"},
        {"interval": 0},
        {"interval": False},
        {"device_code": None},
        {"user_code": "bad\ncode"},
        {"verification_uri": "https://evil.test/device"},
        {"verification_uri_complete": "https://evil.test/device?user_code=ABCD-EFGH"},
    ],
)
async def test_malformed_device_authorization_never_reaches_user_or_polling(env, change):
    presented = []
    oauth = OAuthClient(
        env.profile, transport=transport(env, device_body=authorization(env) | change), device_ready=presented.append
    )
    with pytest.raises(ClientError) as error:
        await oauth.device_login()
    assert not presented and "private-" not in str(error.value)


async def test_device_expiration_bounds_wait_and_cancel_stops_polling(env):
    presented = asyncio.Event()
    oauth = OAuthClient(env.profile, transport=transport(env), device_ready=lambda info: presented.set())
    with pytest.raises(ClientError, match="timed out"):
        await oauth.device_login(timeout=0.01)
    presented.clear()
    task = asyncio.create_task(oauth.device_login())
    await asyncio.wait_for(presented.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize("api_status", [200, 403])
async def test_device_mcp_status_preserves_instructions_and_verifies_before_save(
    env, tmp_path, monkeypatch, api_status
):
    ready = asyncio.Event()
    clock = [100.0]
    monkeypatch.setattr("harmony_client.mcp.auth.monotonic", lambda: clock[0])
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path)
    oauth = OAuthClient(env.profile, transport=transport(env, device_body=authorization(env) | {"interval": 1}))
    probes = []

    def probe(request):
        assert store.read(env.profile) is None
        assert request.headers["authorization"] == "Bearer private-opaque-access"
        probes.append(request)
        return httpx.Response(api_status, json={"items": [], "next_cursor": None})

    service = AuthService(env.profile, store=store, oauth_client=oauth, api_transport=httpx.MockTransport(probe))
    bootstrap = MCPSignIn(env.profile, service=service)

    def report(instructions):
        bootstrap.device_ready(instructions)
        ready.set()

    oauth._device_ready = report
    try:
        started = await bootstrap.run({"action": "start", "method": "device"})
        assert started.pending and isinstance(started.data, dict) and started.data["method"] == "device"
        await asyncio.wait_for(ready.wait(), 1)
        first = await bootstrap.run({"action": "status"})
        assert isinstance(first.data, dict)
        assert first.data["phase"] == "awaiting_device_approval"
        assert first.data["user_code"] == "ABCD-EFGH"
        assert first.data["verification_uri"] == authorization(env)["verification_uri"]
        assert first.data["expires_in_seconds"] == 900
        assert "authorization_url" not in first.data and "callback_url" not in first.data
        clock[0] += 7
        repeated = await bootstrap.run({"action": "start", "method": "browser"})
        assert isinstance(repeated.data, dict)
        assert repeated.data["user_code"] == first.data["user_code"]
        assert repeated.data["expires_at"] == first.data["expires_at"]
        assert repeated.data["expires_in_seconds"] == 893 and repeated.data["method"] == "device"
        assert "private-" not in json.dumps(repeated.as_dict())
        assert bootstrap._task is not None
        await asyncio.wait_for(bootstrap._task, 2)
        result = bootstrap._result
        assert result is not None and result.ok is (api_status == 200) and len(probes) == 1
        record = store.read(env.profile)
        assert (record is not None) is (api_status == 200)
        if record is not None:
            assert record.access_token == "private-opaque-access" and record.nonce is None
        assert "private-" not in json.dumps(result.as_dict())
        assert bootstrap._device is None
    finally:
        await bootstrap.close()


async def test_device_cancel_restart_replaces_user_code_and_never_accepts_secrets(env, tmp_path):
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path)
    oauth = OAuthClient(env.profile, transport=transport(env))
    bootstrap = MCPSignIn(env.profile, service=AuthService(env.profile, store=store, oauth_client=oauth))
    ready = asyncio.Event()
    count = 0

    def report(instructions):
        nonlocal count
        count += 1
        bootstrap.device_ready(replace(instructions, user_code=f"CODE-{count}"))
        ready.set()

    oauth._device_ready = report
    try:
        for expected in (1, 2):
            ready.clear()
            await bootstrap.run({"method": "device"})
            await asyncio.wait_for(ready.wait(), 1)
            pending = await bootstrap.run({"action": "status"})
            assert isinstance(pending.data, dict) and pending.data["user_code"] == f"CODE-{expected}"
            rejected = await bootstrap.run({"action": "start", "method": "device", "user_code": "private-code"})
            assert not rejected.ok and "private-code" not in json.dumps(rejected.as_dict())
            await bootstrap.run({"action": "cancel"})
            assert bootstrap._device is None and bootstrap._task is None
        assert store.read(env.profile) is None
    finally:
        await bootstrap.close()


async def test_cli_device_instructions_use_only_public_values(env):
    messages = []
    service = AuthService(env.profile, progress=messages.append)
    body = authorization(env)
    service._report_device(DeviceAuthorization(body["verification_uri"], body["user_code"], 900, 5))
    assert body["verification_uri"] in messages
    assert any("ABCD-EFGH" in message for message in messages)
    assert any("900" in message for message in messages)
    assert "private-" not in "\n".join(messages)


async def test_device_session_refresh_uses_existing_storage_without_browser_metadata(env, tmp_path, fast_sleep):
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json=metadata(env))
        if request.url.path.endswith("/jwks"):
            return httpx.Response(200, json=env.jwks())
        assert parse_qs(request.content.decode()) == {
            "grant_type": ["refresh_token"],
            "refresh_token": ["private-refresh-token"],
            "client_id": [env.profile.client_id],
            "resource": [env.profile.resource],
        }
        return httpx.Response(
            200, json=token(env) | {"access_token": "refreshed-opaque-access", "refresh_token": "rotated-refresh"}
        )

    oauth = OAuthClient(env.profile, transport=transport(env))
    login = await oauth.device_login()
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path)
    manager = SessionManager(env.profile, store=store, oauth_client=oauth)
    await manager.save_login(login)
    record = store.read(env.profile)
    assert record is not None
    store.write(env.profile, replace(record, expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    oauth._transport = httpx.MockTransport(handle)
    session = await manager.get_session(env.profile)
    assert session.access_token == "refreshed-opaque-access" and len(requests) == 3
    saved = store.read(env.profile)
    assert saved is not None and saved.refresh_token == "rotated-refresh" and saved.nonce is None
