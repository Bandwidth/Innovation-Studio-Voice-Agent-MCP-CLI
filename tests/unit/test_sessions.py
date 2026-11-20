"""Session persistence/rotation checks without real credentials or OS keyrings."""

import asyncio
import json
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from harmony_client.auth.manager import SessionManager
from harmony_client.auth.oauth_client import LoginResult
from harmony_client.auth.store import CredentialStore, profile_key
from harmony_client.cli.commands import AuthCommands
from harmony_client.config import Profile
from harmony_client.results import ClientError, ConfigurationError, ErrorCode

from .auth_helpers import MemoryKeyring
from .auth_helpers import auth_command_dependencies as dependencies
from .auth_helpers import session_manager_fixture as make_manager
from .auth_helpers import session_metadata as metadata
from .auth_helpers import session_record as record


@pytest.fixture
def profile() -> Profile:
    return Profile(name="unit", client_id="workstation-client", scopes=("openid", "offline_access"))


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
            200,
            json={"token_type": "Bearer", "expires_in": 3600, "access_token": "access-2", "refresh_token": "refresh-2"},
        )

    manager, store, backend, session_factory, oauth = make_manager(profile, tmp_path, handler)
    store.write(profile, record(expired=True))
    other = SessionManager(
        profile,
        store=CredentialStore(backend=backend, lock_directory=tmp_path),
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


@pytest.mark.parametrize("failure", ["lost_response", "invalid_grant"])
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
            200,
            json={"token_type": "Bearer", "expires_in": 3600, "access_token": "access-2", "refresh_token": "refresh-2"},
        )

    manager, store, _, session_factory, _ = make_manager(profile, tmp_path, handler)
    store.write(profile, record(expired=True))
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


@pytest.mark.parametrize("nonce", [None, "login-nonce", "incorrect-nonce", "different-user"])
async def test_refreshed_id_token_checks_signature_and_original_nonce(
    profile: Profile, tmp_path: Path, nonce: str | None
) -> None:
    key = RSAKey.generate_key(2048, parameters={"kid": "offline-key"})
    now = int(datetime.now(UTC).timestamp())
    claims = {"iss": profile.issuer, "sub": "user-1", "aud": profile.client_id, "exp": now + 300, "iat": now}
    if nonce is not None:
        claims["nonce"] = nonce
    if nonce == "different-user":
        claims.update(sub="other-user", nonce="login-nonce")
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
                "expires_in": 3600,
                "access_token": "access-2",
                "refresh_token": "refresh-2",
                "id_token": encoded,
            },
        )

    manager, store, _, _, _ = make_manager(profile, tmp_path, handler)
    store.write(profile, record(expired=True))
    if nonce in {"incorrect-nonce", "different-user"}:
        with pytest.raises(ClientError):
            await manager.get_session(profile)
        assert store.read(profile) is None
    else:
        assert (await manager.get_session(profile)).access_token == "access-2"


async def test_access_only_session_and_safe_status(profile: Profile, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Access-only session must not start browser login or token exchange.")

    manager, store, _, session_factory, _ = make_manager(profile, tmp_path, handler)
    assert not (await manager.status()).authenticated
    store.write(profile, record(refresh=False))
    status = await manager.status()
    assert status.authenticated and status.subject == "user-1"
    assert "access-1" not in json.dumps(status.as_dict())
    store.write(profile, replace(record(refresh=False), expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    assert not (await manager.status()).authenticated
    assert store.read(profile) is None
    with pytest.raises(ConfigurationError):
        await manager.get_session(replace(profile, client_id="other"))


async def test_save_login_is_shared_and_outage_is_not_logged_out(profile: Profile, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Saving and reusing a fresh verified session needs no exchange.")

    manager, store, backend, session_factory, oauth = make_manager(profile, tmp_path, handler)
    session = await session_factory.create("access-2")
    await manager.save_login(LoginResult(session, "refresh-2", profile.scopes, "nonce"))
    other = SessionManager(profile, store=CredentialStore(backend=backend, lock_directory=tmp_path), oauth_client=oauth)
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
            200,
            json={"token_type": "Bearer", "expires_in": 3600, "access_token": "access-2", "refresh_token": "refresh-2"},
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
    with FileLock(sys.argv[1], timeout=0.05, fallback_to_soft=False, preserve_lock_file=True):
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


async def test_session_lock_keeps_its_file_identity_between_transactions(profile: Profile, tmp_path: Path) -> None:
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path)
    path = tmp_path / f"{profile_key(profile)}.lock"
    async with store.locked(profile):
        identity = path.stat().st_ino
    assert path.is_file() and path.stat().st_ino == identity
    async with store.locked(profile):
        assert path.stat().st_ino == identity
    assert path.is_file() and path.stat().st_ino == identity


@pytest.mark.parametrize("revocation_fails", [False, True])
async def test_rotated_credential_is_revoked_if_replacement_cannot_be_saved(tmp_path, revocation_fails, monkeypatch):
    from harmony_client.config import Profile

    profile = Profile(name="unit", client_id="workstation-client", scopes=("openid", "offline_access"))
    revoked = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=metadata(profile))
        return httpx.Response(
            200,
            json={"token_type": "Bearer", "expires_in": 3600, "access_token": "access-2", "refresh_token": "refresh-2"},
        )

    manager, store, _, _, oauth = make_manager(profile, tmp_path, handler)
    store.write(profile, record(expired=True))
    original = store.write

    def fail_replacement(selected, credentials):
        if credentials.access_token == "access-2":
            raise ClientError(ErrorCode.AUTHENTICATION_UNAVAILABLE, "Storage unavailable.")
        original(selected, credentials)

    async def revoke(token):
        revoked.append(token)
        if revocation_fails:
            raise RuntimeError("private-revocation-detail")
        return True

    monkeypatch.setattr(store, "write", fail_replacement)
    monkeypatch.setattr(oauth, "revoke", revoke)
    with pytest.raises(ClientError) as caught:
        await manager.get_session(profile)
    assert caught.value.code == ErrorCode.AUTHENTICATION_REQUIRED
    assert revoked == ["refresh-2"] and store.read(profile) is None


async def test_cancelled_login_does_not_revoke_a_successfully_saved_session(tmp_path, monkeypatch):
    env, session_factory, store, oauth = dependencies(RSAKey.generate_key(2048), tmp_path)
    login = replace(await oauth.login(), refresh_token="new-refresh")
    entered, release = threading.Event(), threading.Event()
    revoked = []
    original = store.write

    async def sign_in(*, timeout=180):
        return login

    async def revoke(token):
        revoked.append(token)
        return True

    def write(profile, credentials):
        entered.set()
        assert release.wait(3)
        original(profile, credentials)

    monkeypatch.setattr(oauth, "login", sign_in)
    monkeypatch.setattr(oauth, "revoke", revoke)
    monkeypatch.setattr(store, "write", write)
    commands = AuthCommands(
        env.profile,
        store=store,
        oauth_client=oauth,
        api_transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"items": []})),
    )
    task = asyncio.create_task(commands.run("setup"))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    saved = store.read(env.profile)
    assert not revoked and saved is not None and saved.refresh_token == "new-refresh"


class Symbol:
    def __init__(self, function):
        self.function = function

    def __call__(self, *args):
        return self.function(*args)


class SecurityAPI:
    OS_status = int
    error = SimpleNamespace(item_not_found=-25300)

    def __init__(self, backend):
        self.backend = backend
        self.fail_update = False
        self.fail_add = False
        self.adds = 0
        self.payloads = {}
        self._sec = SimpleNamespace(SecItemUpdate=Symbol(self.update))
        self._found = SimpleNamespace(CFRelease=Symbol(lambda value: None), CFDataCreate=Symbol(self.data_create))
        self.Error = SimpleNamespace(raise_for_status=self.check)

    @staticmethod
    def k_(name):
        return name

    @staticmethod
    def create_query(**attributes):
        return attributes

    @staticmethod
    def check(status):
        if status:
            raise OSError("private-native-detail")

    def update(self, query, changes):
        key = (query["kSecAttrService"], query["kSecAttrAccount"])
        if self.fail_update:
            return -25293
        if key not in self.backend.values:
            return self.error.item_not_found
        self.backend.values[key] = self.payloads[changes["kSecValueData"].value]
        return 0

    def data_create(self, allocator, encoded, length):
        address = len(self.payloads) + 1
        self.payloads[address] = encoded[:length].decode("utf-8")
        return address

    def SecItemAdd(self, query, unused):
        self.adds += 1
        if self.fail_add:
            return -25293
        self.backend.values[query["kSecAttrService"], query["kSecAttrAccount"]] = self.payloads[
            query["kSecValueData"].value
        ]
        return 0


@pytest.mark.parametrize("failure", ["update", "add", "none"])
def test_native_mac_replacement_never_deletes_old_value_before_saving(tmp_path, monkeypatch, failure):
    from harmony_client.config import Profile

    class UnsafeBackend(MemoryKeyring):
        priority = 1

        def set_password(self, service, username, value):
            self.values.pop((service, username), None)
            pytest.fail("The delete-before-add backend must not be used for writes.")

    backend = UnsafeBackend()
    api = SecurityAPI(backend)
    monkeypatch.setattr(store_module, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(
        store_module,
        "importlib",
        SimpleNamespace(
            import_module=lambda n: api if n.endswith(".api") else SimpleNamespace(Keyring=lambda: backend)
        ),
    )
    store = CredentialStore(lock_directory=tmp_path)
    profile = Profile(name="unit")
    old = record()
    if failure != "add":
        store.write(profile, old)
    api.fail_update = failure == "update"
    api.fail_add = failure == "add"
    new = replace(old, access_token="new-access")
    if failure == "none":
        store.write(profile, new)
        assert store.read(profile) == new and api.adds == 1
    else:
        with pytest.raises(ClientError) as caught:
            store.write(profile, new)
        assert caught.value.code == ErrorCode.AUTHENTICATION_UNAVAILABLE
        assert store.read(profile) == (old if failure == "update" else None)


async def test_windows_transactions_for_distinct_profiles_share_service_lock(tmp_path, monkeypatch):
    from keyring.backends.Windows import WinVaultKeyring

    from harmony_client.config import Profile

    class Credential(dict):
        @property
        def value(self):
            return self["CredentialBlob"]

    class WindowsBackend:
        records = {}
        set_password = WinVaultKeyring.set_password
        get_password = WinVaultKeyring.get_password
        _resolve_credential = WinVaultKeyring._resolve_credential
        _compound_name = staticmethod(WinVaultKeyring._compound_name)
        _validate_username = WinVaultKeyring._validate_username

        def _read_credential(self, target):
            value = self.records.get(target)
            snapshot = Credential(value) if value else None
            time.sleep(0.02)
            return snapshot

        def _set_password(self, target, username, password):
            self.records[target] = Credential(UserName=username, CredentialBlob=password)

        def delete_password(self, service, username):
            raise AssertionError("No deletion is expected.")

    monkeypatch.setattr(store_module, "sys", SimpleNamespace(platform="win32"))
    backend = WindowsBackend()
    stores = [CredentialStore(backend=cast(Any, backend), lock_directory=tmp_path) for _ in range(2)]
    profiles = [Profile(name="one"), Profile(name="two")]
    active = 0
    peak = 0

    async def save(store, profile):
        nonlocal active, peak
        async with store.locked(profile):
            active += 1
            peak = max(active, peak)
            await asyncio.to_thread(store.write, profile, record())
            active -= 1

    await asyncio.gather(*(save(store, profile) for store, profile in zip(stores, profiles, strict=True)))
    assert peak == 1
    assert all(store.read(profile) is not None for store, profile in zip(stores, profiles, strict=True))


store_module = import_module("harmony_client.auth.store")
