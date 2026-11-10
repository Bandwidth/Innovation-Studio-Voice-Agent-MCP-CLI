"""Browser callbacks, OAuth exchanges, and user access-token/permission checks."""

import asyncio
import base64
import hashlib
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from joserfc.jwk import RSAKey

from harmony_client.auth.loopback import LoopbackReceiver
from harmony_client.auth.oauth_client import BrowserLogin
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


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "wrong_nonce",
        "wrong_issuer",
        "wrong_audience",
        "expired_id",
        "wrong_key",
        "missing_expiry",
        "invalid_expiry",
        "denied",
        "browser",
        "browser_fallback",
        "browser_exception",
        "token_error",
    ],
)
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
        if failure == "browser_exception":
            raise OSError("private-launch-error")
        return failure != "browser_fallback"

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
        id_changes = {
            "wrong_nonce": {"nonce": "incorrect"},
            "wrong_issuer": {"iss": "https://wrong.test"},
            "wrong_audience": {"aud": "wrong-client"},
            "expired_id": {"exp": 1},
        }.get(failure or "")
        id_token = auth_env.id_token(authorize["nonce"][0], changes=id_changes)
        if failure == "wrong_key":
            other = AuthEnvironment(RSAKey.generate_key(2048), profile)
            id_token = other.id_token(authorize["nonce"][0])
        return httpx.Response(
            200,
            json={
                "access_token": "opaque-access-token",
                "id_token": id_token,
                "refresh_token": "private-refresh",
                "token_type": "Bearer",
                "expires_in": None if failure == "missing_expiry" else -1 if failure == "invalid_expiry" else 3600,
                "scope": " ".join(profile.scopes),
            },
        )

    login = BrowserLogin(
        profile,
        transport=httpx.MockTransport(handler),
        browser_opener=opener,
        browser_ready=(lambda url, opened: authorize.update(parse_qs(urlsplit(url).query)))
        if failure in {"browser_fallback", "browser_exception"}
        else None,
    )
    if failure in {None, "browser_fallback", "browser_exception"}:
        result = await login.login(timeout=1)
        assert result.session.principal.subject == "user-1" and result.refresh_token == "private-refresh"
        assert result.nonce == authorize["nonce"][0]
        assert result.session.access_token == "opaque-access-token"
        assert 3500 < (result.session.expires_at - datetime.now(UTC)).total_seconds() <= 3600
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


def test_authentication_and_shared_interfaces_do_not_import_private_sdk() -> None:
    code = """
import asyncio
import sys
from importlib.abc import MetaPathFinder
class BlockSDK(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "labs_auth" or fullname.startswith("labs_auth."):
            raise ImportError("Private SDK imports are forbidden")
sys.meta_path.insert(0, BlockSDK())
from harmony_client.auth.session import Session
from harmony_client.cli.main import main
from harmony_client.mcp.tools import MCPTools
from tests.unit.auth_helpers import AuthEnvironment
from harmony_client.config import Profile
from joserfc.jwk import RSAKey
env = AuthEnvironment(RSAKey.generate_key(2048), Profile(name="unit"))
assert Session is not None
assert len(MCPTools()._tools) == 32
assert not any(name == "labs_auth" or name.startswith("labs_auth.") for name in sys.modules)
"""
    result = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
