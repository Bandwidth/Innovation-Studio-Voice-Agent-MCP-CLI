"""Browser callbacks, OAuth exchanges, and user access-token/permission checks."""

import asyncio
import base64
import hashlib
import time
from collections.abc import Mapping
from dataclasses import FrozenInstanceError, replace
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from joserfc.jwk import RSAKey

from harmony_client.auth.loopback import LoopbackReceiver
from harmony_client.auth.oauth_client import BrowserLogin
from harmony_client.auth.policy import has_tool_permission, permitted_tools, require_tool_permissions
from harmony_client.auth.session import AccessTokenVerifier, FetchResponse, Principal
from harmony_client.config import Profile
from harmony_client.results import ClientError, ConfigurationError, ErrorCode

from .auth_helpers import AuthEnvironment, callback_request


@pytest.fixture(scope="module")
def key() -> RSAKey:
    return RSAKey.generate_key(2048)


@pytest.fixture
def auth_env(key: RSAKey, unused_tcp_port: int) -> AuthEnvironment:
    profile = Profile(
        name="unit",
        api_url="https://api.unit.test",
        client_id="public-test-client",
        scopes=("openid", "profile", "offline_access"),
        callback_url=f"http://127.0.0.1:{unused_tcp_port}/callback",
    )
    return AuthEnvironment(key, profile)


@pytest.mark.parametrize(
    "query,host,path",
    [
        ("state=wrong&code=private-code", None, "/callback"),
        ("state=expected&state=expected&code=private-code", None, "/callback"),
        ("state=expected&code=private-code&error=access_denied", None, "/callback"),
        ("state=expected&code=private-code&iss=https%3A%2F%2Fwrong.test", None, "/callback"),
        ("state=expected&code=private-code", "wrong.test", "/callback"),
        ("state=expected&code=private-code", None, "/other"),
    ],
)
async def test_invalid_callback_does_not_consume_login(
    auth_env: AuthEnvironment, query: str, host: str | None, path: str
) -> None:
    profile = auth_env.profile
    origin = profile.callback_url.removesuffix("/callback")
    async with LoopbackReceiver(profile.callback_url, "expected", profile.issuer) as receiver:
        response = await callback_request(origin + path + "?" + query, host=host)
        assert response.startswith(b"HTTP/1.1 400") and b"private-code" not in response
        valid = await callback_request(profile.callback_url + "?state=expected&code=valid-code")
        assert valid.startswith(b"HTTP/1.1 200") and b"valid-code" not in valid
        assert (await receiver.wait(timeout=1)).code == "valid-code"


async def test_required_callback_issuer_and_denial(auth_env: AuthEnvironment) -> None:
    profile = auth_env.profile
    async with LoopbackReceiver(profile.callback_url, "expected", profile.issuer, require_issuer=True) as receiver:
        response = await callback_request(profile.callback_url + "?state=expected&error=access_denied")
        assert response.startswith(b"HTTP/1.1 400")
        query = urlencode({"state": "expected", "error": "access_denied", "iss": profile.issuer})
        response = await callback_request(profile.callback_url + "?" + query)
        assert response.startswith(b"HTTP/1.1 200")
        assert (await receiver.wait(timeout=1)).denied


@pytest.mark.parametrize("cancel", [False, True])
async def test_callback_timeout_or_cancel_releases_port(auth_env: AuthEnvironment, cancel: bool) -> None:
    profile = auth_env.profile
    bound = asyncio.Event()

    async def wait() -> None:
        async with LoopbackReceiver(profile.callback_url, "expected", profile.issuer) as receiver:
            bound.set()
            await receiver.wait(timeout=0.03 if not cancel else 10)

    task = asyncio.create_task(wait())
    await asyncio.wait_for(bound.wait(), 1)
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else ClientError):
        await task
    server = await asyncio.start_server(
        lambda reader, writer: writer.close(), "127.0.0.1", urlsplit(profile.callback_url).port
    )
    server.close()
    await server.wait_closed()


@pytest.mark.parametrize("failure", [None, "wrong_nonce", "wrong_subject", "denied", "browser", "token_error"])
async def test_browser_login_pkce_and_validation(auth_env: AuthEnvironment, failure: str | None) -> None:
    profile = auth_env.profile
    loop = asyncio.get_running_loop()
    authorize: dict[str, list[str]] = {}
    deliveries: list[asyncio.Task[bytes]] = []
    exchanges = 0

    def opener(url: str) -> bool:
        authorize.update(parse_qs(urlsplit(url).query))
        if failure == "browser":
            return False
        query = (
            {"state": authorize["state"][0], "error": "access_denied"}
            if failure == "denied"
            else {"state": authorize["state"][0], "code": "private-code"}
        )

        def deliver() -> None:
            deliveries.append(asyncio.create_task(callback_request(profile.callback_url + "?" + urlencode(query))))

        loop.call_soon_threadsafe(deliver)
        return True

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal exchanges
        if request.method == "GET":
            return httpx.Response(
                200, json=auth_env.jwks() if request.url.path.endswith("/jwks") else auth_env.metadata()
            )
        exchanges += 1
        body = parse_qs(request.content.decode())
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"][0].encode()).digest()).rstrip(b"=").decode()
        )
        assert challenge == authorize["code_challenge"][0]
        assert authorize["code_challenge_method"] == ["S256"]
        assert body["redirect_uri"] == [profile.callback_url] and body["resource"] == [profile.resource]
        assert body["client_id"] == [profile.client_id] and body["grant_type"] == ["authorization_code"]
        assert "authorization" not in request.headers and "client_secret" not in body
        if failure == "token_error":
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": "private-response"})
        id_changes = (
            {"nonce": "incorrect"}
            if failure == "wrong_nonce"
            else {"sub": "other-user"}
            if failure == "wrong_subject"
            else None
        )
        return httpx.Response(
            200,
            json={
                "access_token": auth_env.access_token(),
                "id_token": auth_env.id_token(authorize["nonce"][0], changes=id_changes),
                "refresh_token": "private-refresh",
                "token_type": "Bearer",
                "scope": " ".join(profile.scopes),
            },
        )

    login = BrowserLogin(
        profile,
        transport=httpx.MockTransport(handler),
        verifier=AccessTokenVerifier(profile, fetcher=auth_env.fetch),
        browser_opener=opener,
    )
    if failure is None:
        result = await login.login(timeout=1)
        assert result.session.principal.subject == "user-1" and result.refresh_token == "private-refresh"
        assert result.nonce == authorize["nonce"][0]
        assert "private-refresh" not in repr(result) and "eyJ" not in repr(result)
    else:
        with pytest.raises(ClientError) as error:
            await login.login(timeout=1)
        assert error.value.code == ErrorCode.AUTHENTICATION_REQUIRED
        assert "private-response" not in str(error.value)
    await asyncio.gather(*deliveries)
    assert exchanges == (0 if failure in {"denied", "browser"} else 1)
    assert authorize["resource"] == [profile.resource]


async def test_missing_registration_and_busy_callback_do_not_open_browser(auth_env: AuthEnvironment) -> None:
    calls: list[str] = []

    def opener(url: str) -> bool:
        calls.append(url)
        return True

    incomplete = replace(auth_env.profile, client_id=None)
    with pytest.raises(ConfigurationError):
        await BrowserLogin(incomplete, browser_opener=opener).login()
    async with LoopbackReceiver(auth_env.profile.callback_url, "other-state", auth_env.profile.issuer):
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=auth_env.metadata()))
        with pytest.raises(ConfigurationError):
            await BrowserLogin(auth_env.profile, browser_opener=opener, transport=transport).login()
    assert not calls


@pytest.mark.parametrize(
    "changes,typ,bad_key",
    [
        ({"aud": "https://wrong.test"}, "at+jwt", False),
        ({"iss": "https://wrong.test"}, "at+jwt", False),
        ({"exp": int(time.time()) - 120}, "at+jwt", False),
        ({"sid": None}, "at+jwt", False),
        ({"grant_type": "client_credentials", "sid": None}, "at+jwt", False),
        ({"token_use": "id_token"}, "at+jwt", False),
        ({}, "JWT", False),
        ({}, "at+jwt", True),
    ],
)
async def test_access_verifier_rejects_invalid_or_non_user_tokens(
    auth_env: AuthEnvironment, changes, typ: str, bad_key: bool
) -> None:
    token = auth_env.access_token(changes=changes, typ=typ, key=RSAKey.generate_key(2048) if bad_key else None)
    with pytest.raises(ClientError) as error:
        await AccessTokenVerifier(auth_env.profile, fetcher=auth_env.fetch).verify(token)
    assert error.value.code == ErrorCode.AUTHENTICATION_REQUIRED
    assert token not in str(error.value)


async def test_metadata_outage_is_not_an_invalid_user(auth_env: AuthEnvironment) -> None:
    async def unavailable(url: str, *, headers: Mapping[str, str], timeout: float) -> FetchResponse:
        return FetchResponse(503, None, {})

    with pytest.raises(ClientError) as error:
        await AccessTokenVerifier(auth_env.profile, fetcher=unavailable).verify(auth_env.access_token())
    assert error.value.code == ErrorCode.AUTHENTICATION_UNAVAILABLE


async def test_access_verifier_accepts_signed_user_session(auth_env: AuthEnvironment) -> None:
    verifier = AccessTokenVerifier(auth_env.profile, fetcher=auth_env.fetch)
    token = auth_env.access_token(changes={"bwl_meta": {"debug": "private-claim-canary"}})
    session = await verifier.verify(token)
    assert type(session.principal) is Principal
    assert session.principal.subject == "user-1"
    assert session.principal.client_id == auth_env.profile.client_id
    assert session.principal.scopes == frozenset(auth_env.profile.scopes)
    assert session.principal.permissions == frozenset({"harmony:read", "harmony:write"})
    assert session.principal.expires_at == session.expires_at
    assert session.access_token == token and token not in repr(session)
    assert "private-claim-canary" not in repr(session.principal)
    with pytest.raises(FrozenInstanceError):
        session.principal.__setattr__("permissions", frozenset({"harmony:admin"}))
    unprivileged = await verifier.verify(
        auth_env.access_token(changes={"scope": "harmony:write", "roles": ["admin"], "permissions": ["harmony:*"]})
    )
    assert not permitted_tools(unprivileged.principal)


@pytest.mark.parametrize(
    "change",
    [
        {"issuer": "https://wrong.test"},
        {"token_endpoint": "https://wrong.test/token"},
        {"code_challenge_methods_supported": ["plain"]},
    ],
)
async def test_incompatible_discovery_fails_before_browser(auth_env: AuthEnvironment, change) -> None:
    calls: list[str] = []

    def opener(url: str) -> bool:
        calls.append(url)
        return True

    metadata = auth_env.metadata() | change
    login = BrowserLogin(
        auth_env.profile,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=metadata)),
        browser_opener=opener,
    )
    with pytest.raises(ConfigurationError):
        await login.login()
    assert not calls


def test_permissions_are_exact_and_visibility_does_not_bypass_dispatch() -> None:
    read = Principal(subject="user", subject_type="user", permissions=frozenset({"harmony:read"}))
    promoted = Principal(
        subject="user",
        subject_type="user",
        scopes=frozenset({"harmony:write"}),
        permissions=frozenset({"harmony:*"}),
    )
    assert has_tool_permission(read, "harmony:read") and not has_tool_permission(read, "harmony:write")
    assert not has_tool_permission(promoted, "harmony:write") and not permitted_tools(promoted)
    assert not has_tool_permission(None, "harmony:read")
    assert not has_tool_permission(read, "harmony:admin")
    assert "get_agent" in {tool.name for tool in permitted_tools(read)}
    assert "create_agent" not in {tool.name for tool in permitted_tools(read)}
    with pytest.raises(ClientError) as error:
        require_tool_permissions(read, "create_agent")
    assert error.value.code == ErrorCode.INSUFFICIENT_PERMISSIONS
    both = replace(read, permissions=frozenset({"harmony:read", "harmony:write"}))
    assert len(permitted_tools(both)) == 32
