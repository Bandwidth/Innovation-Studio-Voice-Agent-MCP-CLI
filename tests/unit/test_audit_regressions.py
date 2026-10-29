"""Regression checks for opaque IDs, uncertain writes, and credential failure paths."""

import asyncio
import json
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from joserfc.jwk import RSAKey

from harmony_client.auth.store import CredentialStore, StoredCredentials
from harmony_client.cli.commands import AuthCommands
from harmony_client.operations import knowledge
from harmony_client.operations.onboarding import create_definition
from harmony_client.results import ClientError, ErrorCode

from .auth_helpers import MemoryKeyring
from .helpers import make_context
from .test_agent_preflight import definition
from .test_auth_cli import dependencies
from .test_complete_creation import POLICY, Stack
from .test_sessions import make_manager, metadata, record

store_module = import_module("harmony_client.auth.store")
HASH = "f0f270ecd08a2550ad012b9e651289ec"


@pytest.mark.parametrize("operation", ["remove_faq", "replace_faq"])
async def test_created_opaque_faq_id_can_be_used_directly_for_follow_up(operation):
    stack = Stack()
    supplied = definition()
    supplied["skills"] = []
    supplied["knowledge_base"]["create"]["faqs"] = supplied["knowledge_base"]["create"]["faqs"][:1]
    deletions = []

    def handler(request):
        if request.method == "POST" and request.url.path.endswith("/chunks"):
            return httpx.Response(202, json={"resource_id": HASH})
        if request.method == "DELETE":
            deletions.append(request.url.path.rsplit("/", 1)[1])
            return httpx.Response(202 if deletions[-1] == HASH else 404, json={"resource_id": HASH})
        return stack(request)

    client, context, _ = make_context(handler)
    async with client:
        created = await create_definition(client, supplied, policy=POLICY)
        identifier = cast(list[dict[str, Any]], created.resources["faqs"])[0]["chunk_id"]
        assert identifier == HASH
        args = {"knowledge_base_id": created.resources["knowledge_base_id"], "chunk_id": identifier}
        if operation == "replace_faq":
            args.update(question="Updated question?", answer="Updated answer.")
        result = await getattr(knowledge, operation)(context, args)
    assert result.ok and deletions == [HASH]


async def test_opaque_faq_id_is_retained_in_uncertain_response():
    stack = Stack()
    stack.before = lambda r: httpx.Response(500, json={"resource_id": HASH}) if r.url.path.endswith("/chunks") else None
    client, _, _ = make_context(stack)
    async with client:
        result = await create_definition(client, definition(), policy=POLICY)
    assert result.has_unknown_outcome and cast(list[dict[str, Any]], result.resources["faqs"])[0]["chunk_id"] == HASH


@pytest.mark.parametrize("failure", ["http_timeout", "workflow_deadline"])
async def test_later_uncertain_write_preserves_actual_outbound_correlation(failure):
    stack = Stack()
    headers = []

    async def handler(request):
        if request.url.path.endswith("/chunks"):
            headers.append(request.headers["x-event-id"])
            if failure == "http_timeout":
                raise httpx.ReadTimeout("private-transport-detail", request=request)
            await asyncio.sleep(60)
        return stack(request)

    client, _, _ = make_context(handler)
    async with client:
        result = await create_definition(client, definition(), policy=POLICY, timeout_seconds=0.2)
    step = next(step for step in result.steps if step.name == "faq_0")
    assert result.has_unknown_outcome and step.request_event_id == headers[0]
    assert result.request_event_id != headers[0]
    assert headers[0] in json.dumps(result.as_dict())


@pytest.mark.parametrize("failure", ["403", "500", "malformed", "missing_read", "save"])
@pytest.mark.parametrize("revocation_fails", [False, True])
async def test_new_login_is_cleaned_up_on_probe_or_storage_failure(tmp_path, failure, revocation_fails, monkeypatch):
    env, verifier, store, oauth = dependencies(RSAKey.generate_key(2048), tmp_path)
    old = StoredCredentials(
        env.access_token(), "old-refresh", "user-1", datetime.now(UTC) + timedelta(hours=1), env.profile.scopes
    )
    store.write(env.profile, old)
    if failure == "missing_read":
        oauth.permissions = ["harmony:write"]
    login = replace(await oauth.login(), refresh_token="new-refresh")
    revoked = []

    async def sign_in(*, timeout=180):
        return login

    async def revoke(token):
        revoked.append(token)
        if revocation_fails:
            raise RuntimeError("private-revocation-detail")
        return True

    def fail_write(*args):
        raise ClientError(ErrorCode.AUTHENTICATION_UNAVAILABLE, "Storage unavailable.")

    monkeypatch.setattr(oauth, "login", sign_in)
    monkeypatch.setattr(oauth, "revoke", revoke)
    if failure == "save":
        monkeypatch.setattr(store, "write", fail_write)
    body = {"unexpected": True} if failure == "malformed" else {"items": []}
    status = int(failure) if failure in {"403", "500"} else 200
    commands = AuthCommands(
        env.profile,
        store=store,
        verifier=verifier,
        oauth_client=oauth,
        api_transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)),
    )
    result = await commands.run("setup")
    assert not result.ok and revoked == ["new-refresh"]
    assert store.read(env.profile) == old
    assert "private-revocation-detail" not in json.dumps(result.as_dict())


@pytest.mark.parametrize("revocation_fails", [False, True])
async def test_rotated_credential_is_revoked_if_replacement_cannot_be_saved(tmp_path, revocation_fails, monkeypatch):
    from harmony_client.config import Profile

    profile = Profile(name="unit", client_id="workstation-client", scopes=("openid", "offline_access"))
    revoked = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=metadata(profile))
        return httpx.Response(
            200, json={"token_type": "Bearer", "access_token": "access-2", "refresh_token": "refresh-2"}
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
    env, verifier, store, oauth = dependencies(RSAKey.generate_key(2048), tmp_path)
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
        verifier=verifier,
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
