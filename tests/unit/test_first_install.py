"""Bundled public registration works without a preexisting user configuration."""

import asyncio
import json
from dataclasses import replace
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from joserfc.jwk import RSAKey

from harmony_client.auth.oauth_client import OAuthClient
from harmony_client.auth.store import CredentialStore, profile_key
from harmony_client.cli.commands import AuthCommands
from harmony_client.config import DEFAULT_CLIENT_ID, DEFAULT_SCOPES, Profile, load_profile

from .auth_helpers import AuthEnvironment, MemoryKeyring, callback_request


async def test_missing_configuration_can_complete_browser_setup_with_bundled_public_registration(
    tmp_path, unused_tcp_port
):
    path = tmp_path / "absent-config.json"
    defaults = load_profile(path=path)
    assert defaults.client_id == DEFAULT_CLIENT_ID and defaults.scopes == DEFAULT_SCOPES
    assert defaults.callback_url == "http://127.0.0.1:8765/callback"
    profile = replace(defaults, callback_url=f"http://127.0.0.1:{unused_tcp_port}/callback")
    env = AuthEnvironment(RSAKey.generate_key(2048), profile)
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path / "locks")
    authorization = {}
    deliveries = []
    loop = asyncio.get_running_loop()

    def opener(url):
        authorization.update(parse_qs(urlsplit(url).query))
        assert authorization["client_id"] == [DEFAULT_CLIENT_ID]
        assert authorization["scope"] == [" ".join(DEFAULT_SCOPES)]

        def deliver():
            query = urlencode({"state": authorization["state"][0], "code": "test-code"})
            deliveries.append(asyncio.create_task(callback_request(profile.callback_url + "?" + query)))

        loop.call_soon_threadsafe(deliver)
        return True

    def handler(request):
        if request.url.path.endswith("/agents"):
            return httpx.Response(200, json={"items": []})
        if request.method == "GET":
            return httpx.Response(200, json=env.jwks() if request.url.path.endswith("/jwks") else env.metadata())
        assert "authorization" not in request.headers
        assert "client_secret" not in parse_qs(request.content.decode())
        return httpx.Response(
            200,
            json={
                "access_token": env.access_token(),
                **(
                    {"refresh_token": "test-refresh-token"}
                    if "offline_access" in authorization["scope"][0].split()
                    else {}
                ),
                "id_token": env.id_token(authorization["nonce"][0]),
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": authorization["scope"][0],
            },
        )

    transport = httpx.MockTransport(handler)
    oauth = OAuthClient(profile, browser_opener=opener, transport=transport)
    result = await AuthCommands(profile, store=store, oauth_client=oauth, api_transport=transport).run(
        "setup", timeout=2
    )
    await asyncio.gather(*deliveries)
    assert result.ok and isinstance(result.data, dict)
    assert result.data["session_saved"] is True and result.data["api_verified"] is True
    saved = store.read(profile)
    assert saved is not None and saved.refresh_token == "test-refresh-token" and not path.exists()


def test_existing_profile_overrides_and_credential_identity_are_preserved(tmp_path):
    settings = {
        "client_id": "existing-client",
        "scopes": ["openid", "profile"],
        "api_url": "https://existing.test",
    }
    path = tmp_path / "config.json"
    contents = json.dumps({"profiles": {"production": settings}})
    path.write_text(contents)
    loaded = load_profile(path=path)
    expected = Profile(client_id="existing-client", scopes=tuple(settings["scopes"]), api_url="https://existing.test")
    assert loaded == expected and profile_key(loaded) == profile_key(expected)
    assert path.read_text() == contents
