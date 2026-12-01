"""Vendor-neutral login defaults and client-bound sessions across CLI and MCP."""

import asyncio
import hashlib
import json
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey
from mcp import Client

from harmony_client.auth.manager import SessionManager
from harmony_client.auth.oauth_client import DEVICE_GRANT, OAuthClient
from harmony_client.auth.service import AuthService
from harmony_client.auth.store import CredentialStore, profile_key
from harmony_client.config import DEFAULT_CLIENT_ID, DEFAULT_DEVICE_CLIENT_ID, Profile, load_profile, login_profile
from harmony_client.mcp.server import create_server
from harmony_client.results import ConfigurationError, OperationResult, ResultStatus

from .auth_helpers import AuthEnvironment, MemoryKeyring, callback_request
from .helpers import AGENT_ID


@pytest.mark.parametrize("selection", ["argument", "environment", "saved"])
@pytest.mark.parametrize(
    "name,method,client_id",
    [
        ("production", "browser", "965d84f9-c124-4009-8c6e-02ea56173ff5"),
        ("production-device", "device", "16241ecd-041b-4dd2-8526-9896c555e7fb"),
    ],
)
def test_bundled_modes_need_no_client_registration_or_config(tmp_path, monkeypatch, selection, name, method, client_id):
    path = tmp_path / "config.json"
    monkeypatch.delenv("HARMONY_PROFILE", raising=False)
    if selection == "environment":
        monkeypatch.setenv("HARMONY_PROFILE", name)
    elif selection == "saved":
        path.write_text(json.dumps({"default_profile": name}))
    profile = load_profile(name if selection == "argument" else None, path=path)
    assert (profile.name, profile.login_method, profile.client_id) == (name, method, client_id)
    assert "client_secret" not in asdict(profile)


def test_named_mode_defaults_and_custom_client_overrides(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "profiles": {
                    "remote": {"login_method": "device"},
                    "custom": {"login_method": "device", "client_id": "registered-custom-client"},
                }
            }
        )
    )
    remote = load_profile("remote", path=path)
    assert remote.login_method == "device" and remote.client_id == DEFAULT_DEVICE_CLIENT_ID
    assert login_profile(remote, "browser").client_id == DEFAULT_CLIENT_ID
    assert login_profile(remote, "browser").name == "remote"
    custom = load_profile("custom", path=path)
    assert login_profile(custom, "browser") == custom
    other_issuer = replace(remote, issuer="https://auth.example.test")
    assert login_profile(other_issuer, "browser") == other_issuer


@pytest.mark.parametrize("method", ["auto", "grok", None, [], True])
def test_invalid_login_modes_are_rejected(tmp_path, method):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"profiles": {"production": {"login_method": method}}}))
    with pytest.raises(ConfigurationError):
        load_profile(path=path)


def test_login_preference_does_not_change_an_existing_custom_client_credential_key():
    profile = Profile(client_id="existing-client")
    legacy = asdict(profile)
    legacy.pop("login_method")
    legacy["scopes"] = sorted(profile.scopes)
    expected = hashlib.sha256(json.dumps(legacy, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert profile_key(profile) == expected
    assert profile_key(replace(profile, login_method="device")) == expected


@pytest.mark.parametrize("command", [["setup"], ["auth", "login"]])
@pytest.mark.parametrize(
    "name,flag,expected",
    [
        ("production", [], "production"),
        ("production", ["--device-code"], "production-device"),
        ("production-device", [], "production-device"),
    ],
)
def test_cli_login_uses_matching_profile_and_grant(tmp_path, monkeypatch, capsys, command, name, flag, expected):
    cli = import_module("harmony_client.cli.main")
    commands = import_module("harmony_client.cli.commands")
    calls = []
    expected_profile = load_profile(expected, path=tmp_path / "absent")

    class Auth:
        def __init__(self, profile, **kwargs):
            assert profile == expected_profile

        async def run(self, operation, **kwargs):
            calls.append(kwargs["method"])
            return OperationResult(operation, ResultStatus.COMPLETE)

    monkeypatch.setattr(cli, "load_profile", lambda name: load_profile(name, path=tmp_path / "absent"))
    monkeypatch.setattr(commands, "AuthCommands", Auth)
    assert cli.main(["--profile", name, *command, *flag, "--json"]) == 0
    assert calls == [expected_profile.login_method]
    capsys.readouterr()


@pytest.mark.parametrize("initial_method", ["browser", "device"])
async def test_live_mcp_mode_switches_use_correct_clients_sessions_refresh_and_logout(
    tmp_path, unused_tcp_port, initial_method, monkeypatch
):
    browser = replace(
        load_profile("production", path=tmp_path / "absent"),
        callback_url=f"http://127.0.0.1:{unused_tcp_port}/callback",
    )
    profiles = {"browser": browser, "device": login_profile(browser, "device")}
    key = RSAKey.generate_key(2048)
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path / "locks")
    authorization = {}
    requested_scopes = {}
    grants = []
    reads = []
    deliveries = []
    loop = asyncio.get_running_loop()

    def opener(url):
        authorization.update(parse_qs(urlsplit(url).query))
        assert authorization["client_id"] == [DEFAULT_CLIENT_ID]
        requested_scopes[DEFAULT_CLIENT_ID] = authorization["scope"][0].split()

        def deliver():
            query = urlencode({"state": authorization["state"][0], "code": "test-code"})
            deliveries.append(asyncio.create_task(callback_request(browser.callback_url + "?" + query)))

        loop.call_soon_threadsafe(deliver)
        return True

    def handle(request):
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(
                200,
                json={
                    **AuthEnvironment(key, browser).metadata(),
                    "grant_types_supported": ["authorization_code", "refresh_token", DEVICE_GRANT],
                    "device_authorization_endpoint": browser.issuer + "/oauth2/device_authorization",
                },
            )
        if request.url.path.endswith("/jwks"):
            return httpx.Response(200, json=AuthEnvironment(key, browser).jwks())
        if request.url.path.startswith("/v1/agents"):
            reads.append(request.headers["authorization"])
            return httpx.Response(200, json={"items": []} if request.url.path == "/v1/agents" else {"id": AGENT_ID})
        body = parse_qs(request.content.decode())
        assert "client_secret" not in body and "authorization" not in request.headers
        if request.url.path.endswith("/device_authorization"):
            assert body["client_id"] == [DEFAULT_DEVICE_CLIENT_ID]
            requested_scopes[DEFAULT_DEVICE_CLIENT_ID] = body["scope"][0].split()
            return httpx.Response(
                200,
                json={
                    "device_code": "private-device-code",
                    "user_code": "TEST-CODE",
                    "verification_uri": "https://auth.labs.bandwidth.com/auth/device",
                    "expires_in": 900,
                    "interval": 1,
                },
            )
        grant, client_id = body["grant_type"][0], body["client_id"][0]
        method = "browser" if client_id == DEFAULT_CLIENT_ID else "device"
        assert client_id == profiles[method].client_id
        if grant == "refresh_token":
            assert body["refresh_token"] == [f"refresh-{method}"]
        else:
            assert grant == ("authorization_code" if method == "browser" else DEVICE_GRANT)
        grants.append((grant, client_id))
        now = int(time.time())
        claims = {"iss": browser.issuer, "aud": client_id, "sub": "user-1", "iat": now, "exp": now + 3600}
        if method == "browser":
            claims["nonce"] = authorization["nonce"][0]
        return httpx.Response(
            200,
            json={
                "access_token": f"access-{method}",
                **({"refresh_token": f"refresh-{method}"} if "offline_access" in requested_scopes[client_id] else {}),
                "id_token": jwt.encode({"alg": "RS256", "kid": "offline-key"}, claims, key),
                "expires_in": 3600,
                "token_type": "Bearer",
                "scope": " ".join(requested_scopes[client_id]),
            },
        )

    transport = httpx.MockTransport(handle)
    initial = profiles[initial_method]
    oauth = OAuthClient(initial, transport=transport, browser_opener=opener)
    sessions = SessionManager(initial, store=store, oauth_client=oauth)

    def auth_service(profile, **options):
        client = OAuthClient(
            profile,
            transport=transport,
            browser_opener=opener,
            browser_ready=options.get("browser_ready"),
            device_ready=options.get("device_ready"),
        )
        return AuthService(profile, store=store, oauth_client=client, **options)

    monkeypatch.setattr("harmony_client.mcp.auth.AuthService", auth_service)
    server = create_server(initial, sessions=sessions, api_transport=transport)
    other_method = "device" if initial_method == "browser" else "browser"

    async def sign_in(client, method=None):
        arguments = {"action": "start"}
        if method is not None:
            arguments["method"] = method
        started = await client.call_tool("sign_in", arguments)
        assert not started.is_error
        instructions_seen = False
        async with asyncio.timeout(5):
            while True:
                status = await client.call_tool("sign_in", {"action": "status"})
                if not status.structured_content["pending"]:
                    assert not status.is_error, status.structured_content
                    if (method or initial_method) == "device":
                        assert instructions_seen
                    return status.structured_content["data"]
                data = status.structured_content["data"]
                if data["phase"] == "awaiting_device_approval" and not instructions_seen:
                    assert data["verification_uri"] == "https://auth.labs.bandwidth.com/auth/device"
                    assert data["user_code"] == "TEST-CODE" and "callback_url" not in data
                    assert data["client_id"] == DEFAULT_DEVICE_CLIENT_ID
                    repeated = await client.call_tool("sign_in", {"action": "start", "method": "browser"})
                    assert repeated.structured_content["data"]["method"] == "device"
                    assert repeated.structured_content["data"]["user_code"] == "TEST-CODE"
                    instructions_seen = True
                await asyncio.sleep(0.01)

    async with Client(server, mode="legacy", cache=None) as client:
        assert client.instructions is not None and f"defaults to {initial_method} login" in client.instructions
        offered = (await client.list_tools()).tools
        assert [tool.name for tool in offered] == ["sign_in"]
        assert offered[0].input_schema["properties"]["method"]["default"] == initial_method
        for method, explicit in ((initial_method, None), (other_method, other_method)):
            data = await sign_in(client, explicit)
            assert data["profile"] == profiles[method].name and data["client_id"] == profiles[method].client_id
            offered = (await client.list_tools()).tools
            assert len(offered) == 33
            assert offered[0].input_schema["properties"]["method"]["default"] == method
            assert not (await client.call_tool("get_agent", {"agent_id": AGENT_ID})).is_error
            assert reads[-1] == f"Bearer access-{method}"
        original = store.read(initial)
        assert original is not None
        store.write(initial, replace(original, expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        refreshed = await client.call_tool("sign_in", {"action": "start", "method": initial_method})
        assert not refreshed.is_error and not refreshed.structured_content["pending"]
        assert grants[-1] == ("refresh_token", initial.client_id)
        assert len(grants) == 3
        assert not (await client.call_tool("get_agent", {"agent_id": AGENT_ID})).is_error
        assert reads[-1] == f"Bearer access-{initial_method}"
    await asyncio.gather(*deliveries)
    for method in (initial_method, other_method):
        selected = profiles[method]
        commands = AuthService(
            selected, store=store, oauth_client=OAuthClient(selected, transport=transport), api_transport=transport
        )
        assert (await commands.run("status", verify=True)).ok
        assert reads[-1] == f"Bearer access-{method}"
        assert (await commands.run("logout")).ok
        assert store.read(selected) is None
    assert len(grants) == 3
