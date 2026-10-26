"""Session persistence/rotation checks without real credentials or OS keyrings."""

import asyncio
import json
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey
from labs_auth import Principal

from harmony_client.auth.manager import SessionManager
from harmony_client.auth.oauth_client import LoginResult, OAuthClient
from harmony_client.auth.session import AccessTokenVerifier, UserSession, VerifiedSession
from harmony_client.auth.store import CredentialStore, StoredCredentials, profile_key
from harmony_client.config import Profile
from harmony_client.results import ClientError, ConfigurationError, ErrorCode


class MemoryKeyring:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}
        self.fail = False

    def get_password(self, service: str, username: str) -> str | None:
        if self.fail:
            raise RuntimeError("sensitive-backend-detail")
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        if self.fail:
            raise RuntimeError("sensitive-backend-detail")
        self.values[service, username] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.fail:
            raise RuntimeError("sensitive-backend-detail")
        del self.values[service, username]


class ControlledVerifier(AccessTokenVerifier):
    def __init__(self, profile: Profile) -> None:
        self._profile = profile
        self.expirations: dict[str, datetime] = {}
        self.subject = "user-1"
        self.error: ClientError | None = None

    async def verify(self, access_token: str) -> UserSession:
        if self.error is not None:
            raise self.error
        expiry = self.expirations[access_token]
        if expiry <= datetime.now(UTC):
            raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Expired test credential.")
        principal = Principal(
            subject=self.subject,
            subject_type="user",
            client_id=self._profile.client_id,
            expires_at=expiry,
            permissions=frozenset({"harmony:read"}),
        )
        return VerifiedSession(self._profile, access_token, principal, expiry)


@pytest.fixture
def profile() -> Profile:
    return Profile(name="unit", client_id="workstation-client", scopes=("openid", "offline_access"))


def record(*, expired: bool = False, refresh: bool = True) -> StoredCredentials:
    return StoredCredentials(
        "access-1",
        "refresh-1" if refresh else None,
        "user-1",
        datetime.now(UTC) + timedelta(seconds=-10 if expired else 20),
        ("openid", "offline_access"),
        "login-nonce",
    )


def metadata(profile: Profile) -> dict[str, object]:
    return {
        "issuer": profile.issuer,
        "authorization_endpoint": profile.issuer + "/oauth2/authorize",
        "token_endpoint": profile.issuer + "/oauth2/token",
        "jwks_uri": profile.issuer + "/jwks",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "scopes_supported": list(profile.scopes),
        "revocation_endpoint": profile.issuer + "/oauth2/revoke",
        "revocation_endpoint_auth_methods_supported": ["none"],
    }


def make_manager(profile: Profile, tmp_path: Path, handler):
    backend = MemoryKeyring()
    store = CredentialStore(backend=backend, lock_directory=tmp_path)
    verifier = ControlledVerifier(profile)
    verifier.expirations = {
        "access-1": datetime.now(UTC) + timedelta(seconds=20),
        "access-2": datetime.now(UTC) + timedelta(hours=1),
    }
    oauth = OAuthClient(profile, transport=httpx.MockTransport(handler), verifier=verifier)
    manager = SessionManager(profile, store=store, verifier=verifier, oauth_client=oauth)
    return manager, store, backend, verifier, oauth


def test_secure_record_round_trip_and_profile_binding(profile: Profile, tmp_path: Path) -> None:
    backend = MemoryKeyring()
    store = CredentialStore(backend=backend, lock_directory=tmp_path)
    credentials = record()
    store.write(profile, credentials)
    assert store.read(profile) == credentials
    for other in (
        replace(profile, name="other"),
        replace(profile, issuer="https://other.test"),
        replace(profile, resource="https://other.test"),
        replace(profile, client_id="another-client"),
        replace(profile, api_url="https://another-api.test"),
        replace(profile, scopes=("openid",)),
    ):
        assert store.read(other) is None
    assert store.read(replace(profile, scopes=tuple(reversed(profile.scopes)))) == credentials
    assert "access-1" not in repr(credentials) and "refresh-1" not in repr(credentials)
    assert not list(tmp_path.iterdir())
    store.delete(profile)
    store.delete(profile)
    assert store.read(profile) is None


def test_store_outage_is_safe_and_has_no_plaintext_fallback(profile: Profile, tmp_path: Path) -> None:
    backend = MemoryKeyring()
    backend.fail = True
    store = CredentialStore(backend=backend, lock_directory=tmp_path)
    for operation in (
        lambda: store.read(profile),
        lambda: store.write(profile, record()),
        lambda: store.delete(profile),
    ):
        with pytest.raises(ClientError) as error:
            operation()
        assert error.value.code == ErrorCode.AUTHENTICATION_UNAVAILABLE
        assert "sensitive-backend-detail" not in str(error.value)
    assert not list(tmp_path.iterdir())


def test_corrupt_saved_credentials_fail_closed(profile: Profile, tmp_path: Path) -> None:
    backend = MemoryKeyring()
    store = CredentialStore(backend=backend, lock_directory=tmp_path)
    store.write(profile, record())
    for invalid in ('{"access_token":"private-value"}', "invalid-json"):
        backend.values[next(iter(backend.values))] = invalid
        with pytest.raises(ClientError) as error:
            store.read(profile)
        assert error.value.code == ErrorCode.AUTHENTICATION_REQUIRED
        assert "private-value" not in str(error.value)


def test_missing_native_backend_cannot_fall_back_to_files(profile: Profile, tmp_path: Path, monkeypatch) -> None:
    def unavailable(name: str):
        raise ImportError("sensitive-import-detail")

    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyrings.alt.file.PlaintextKeyring")
    monkeypatch.setattr("harmony_client.auth.store.importlib.import_module", unavailable)
    store = CredentialStore(lock_directory=tmp_path)
    with pytest.raises(ClientError) as error:
        store.write(profile, record())
    assert error.value.code == ErrorCode.AUTHENTICATION_UNAVAILABLE
    assert "sensitive-import-detail" not in str(error.value)
    assert not list(tmp_path.iterdir())


async def test_two_managers_share_one_rotation(profile: Profile, tmp_path: Path) -> None:
    exchanges: list[dict[str, list[str]]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=metadata(profile))
        exchanges.append(parse_qs(request.content.decode()))
        await asyncio.sleep(0.02)
        return httpx.Response(
            200, json={"token_type": "Bearer", "access_token": "access-2", "refresh_token": "refresh-2"}
        )

    manager, store, backend, verifier, oauth = make_manager(profile, tmp_path, handler)
    store.write(profile, record(expired=True))
    other = SessionManager(
        profile,
        store=CredentialStore(backend=backend, lock_directory=tmp_path),
        verifier=verifier,
        oauth_client=oauth,
    )
    first, second = await asyncio.gather(manager.get_session(profile), other.get_session(profile))
    assert first.access_token == second.access_token == "access-2"
    assert exchanges == [
        {
            "grant_type": ["refresh_token"],
            "refresh_token": ["refresh-1"],
            "client_id": [profile.client_id],
            "resource": [profile.resource],
        }
    ]
    saved = store.read(profile)
    assert saved is not None and saved.refresh_token == "refresh-2"


@pytest.mark.parametrize("failure", ["lost_response", "invalid_grant", "wrong_subject"])
async def test_failed_refresh_is_never_replayed(profile: Profile, tmp_path: Path, failure: str) -> None:
    exchanges = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal exchanges
        if request.method == "GET":
            return httpx.Response(200, json=metadata(profile))
        exchanges += 1
        if failure == "lost_response":
            raise httpx.ReadTimeout("sensitive-refresh-detail", request=request)
        if failure == "invalid_grant":
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": "private-detail"})
        return httpx.Response(
            200, json={"token_type": "Bearer", "access_token": "access-2", "refresh_token": "refresh-2"}
        )

    manager, store, _, verifier, _ = make_manager(profile, tmp_path, handler)
    store.write(profile, record(expired=True))
    if failure == "wrong_subject":
        verifier.subject = "another-user"
    for _ in range(2):
        with pytest.raises(ClientError) as error:
            await manager.get_session(profile)
        assert error.value.code == ErrorCode.AUTHENTICATION_REQUIRED
        assert "private-detail" not in str(error.value) and "sensitive-refresh-detail" not in str(error.value)
    assert exchanges == 1
    assert store.read(profile) is None


async def test_discovery_outage_preserves_unspent_refresh(profile: Profile, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("sensitive-detail", request=request)

    manager, store, _, _, _ = make_manager(profile, tmp_path, handler)
    original = record(expired=True)
    store.write(profile, original)
    with pytest.raises(ClientError) as error:
        await manager.get_session(profile)
    assert error.value.code == ErrorCode.AUTHENTICATION_UNAVAILABLE
    assert store.read(profile) == original


@pytest.mark.parametrize("nonce", [None, "login-nonce", "incorrect-nonce"])
async def test_refreshed_id_token_checks_signature_and_original_nonce(
    profile: Profile, tmp_path: Path, nonce: str | None
) -> None:
    key = RSAKey.generate_key(2048, parameters={"kid": "offline-key"})
    now = int(datetime.now(UTC).timestamp())
    claims = {"iss": profile.issuer, "sub": "user-1", "aud": profile.client_id, "exp": now + 300, "iat": now}
    if nonce is not None:
        claims["nonce"] = nonce
    encoded = jwt.encode({"alg": "RS256", "kid": "offline-key"}, claims, key)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/jwks"):
            return httpx.Response(200, json={"keys": [key.as_dict(private=False)]})
        if request.method == "GET":
            return httpx.Response(200, json=metadata(profile))
        return httpx.Response(
            200,
            json={
                "token_type": "Bearer",
                "access_token": "access-2",
                "refresh_token": "refresh-2",
                "id_token": encoded,
            },
        )

    manager, store, _, _, _ = make_manager(profile, tmp_path, handler)
    store.write(profile, record(expired=True))
    if nonce == "incorrect-nonce":
        with pytest.raises(ClientError):
            await manager.get_session(profile)
        assert store.read(profile) is None
    else:
        assert (await manager.get_session(profile)).access_token == "access-2"


async def test_access_only_session_and_safe_status(profile: Profile, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Access-only session must not start browser login or token exchange.")

    manager, store, _, verifier, _ = make_manager(profile, tmp_path, handler)
    assert not (await manager.status()).authenticated
    store.write(profile, record(refresh=False))
    status = await manager.status()
    assert status.authenticated and status.subject == "user-1" and status.permissions == ("harmony:read",)
    assert "access-1" not in json.dumps(status.as_dict())
    verifier.expirations["access-1"] = datetime.now(UTC) - timedelta(seconds=1)
    assert not (await manager.status()).authenticated
    assert store.read(profile) is None
    with pytest.raises(ConfigurationError):
        await manager.get_session(replace(profile, client_id="other"))


async def test_save_login_is_shared_and_outage_is_not_logged_out(profile: Profile, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Saving and reusing a fresh verified session needs no exchange.")

    manager, store, backend, verifier, oauth = make_manager(profile, tmp_path, handler)
    session = await verifier.verify("access-2")
    await manager.save_login(LoginResult(session, "refresh-2", profile.scopes, "nonce"))
    other = SessionManager(
        profile, store=CredentialStore(backend=backend, lock_directory=tmp_path), verifier=verifier, oauth_client=oauth
    )
    assert (await other.get_session(profile)).access_token == "access-2"
    backend.fail = True
    with pytest.raises(ClientError) as error:
        await other.status()
    assert error.value.code == ErrorCode.AUTHENTICATION_UNAVAILABLE
    backend.fail = False
    assert store.read(profile) is not None


async def test_cancellation_settles_rotation_before_logout(profile: Profile, tmp_path: Path) -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    revoked: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=metadata(profile))
        if request.url.path.endswith("/revoke"):
            revoked.append(parse_qs(request.content.decode())["token"][0])
            return httpx.Response(200)
        entered.set()
        await release.wait()
        return httpx.Response(
            200, json={"token_type": "Bearer", "access_token": "access-2", "refresh_token": "refresh-2"}
        )

    manager, store, _, _, _ = make_manager(profile, tmp_path, handler)
    store.write(profile, record(expired=True))
    refreshing = asyncio.create_task(manager.get_session(profile))
    await asyncio.wait_for(entered.wait(), 2)
    # Even a process crash here leaves no old refresh credential to replay.
    pending = store.read(profile)
    assert pending is not None and pending.refresh_token is None
    refreshing.cancel()
    logout = asyncio.create_task(manager.logout())
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await refreshing
    result = await asyncio.wait_for(logout, 3)
    assert result.removed and result.revocation == "succeeded"
    assert revoked == ["refresh-2"]
    assert store.read(profile) is None


@pytest.mark.parametrize("remote_status", [200, 500])
async def test_logout_deletes_locally_even_when_revocation_fails(
    profile: Profile, tmp_path: Path, remote_status: int
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=metadata(profile)) if request.method == "GET" else httpx.Response(remote_status)

    manager, store, _, _, _ = make_manager(profile, tmp_path, handler)
    store.write(profile, record())
    result = await manager.logout()
    assert result.removed and result.revocation == ("succeeded" if remote_status == 200 else "failed")
    assert store.read(profile) is None


async def test_lock_excludes_another_process(profile: Profile, tmp_path: Path) -> None:
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path)
    lock_path = tmp_path / f"{profile_key(profile)}.lock"
    code = """
import sys
from filelock import FileLock, Timeout
try:
    with FileLock(sys.argv[1], timeout=0.05, fallback_to_soft=False):
        pass
except Timeout:
    raise SystemExit(23)
"""

    def child() -> int:
        return subprocess.run(
            [sys.executable, "-c", code, str(lock_path)], capture_output=True, timeout=5, check=False
        ).returncode

    async with store.locked(profile):
        assert await asyncio.to_thread(child) == 23
    assert await asyncio.to_thread(child) == 0
    assert lock_path.read_bytes() == b""
