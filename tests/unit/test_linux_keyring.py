"""Linux bus selection without touching the developer's credential store."""

import importlib
import os
import stat
import struct
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from harmony_client.auth import linux
from harmony_client.auth.store import CredentialStore
from harmony_client.config import Profile
from harmony_client.results import ClientError, ErrorCode

store_module = importlib.import_module("harmony_client.auth.store")


@pytest.fixture
def buses(monkeypatch):
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setattr(linux, "_owned_socket", lambda path: True)
    monkeypatch.setattr(
        linux, "_candidates", lambda: [Path("/tmp/xdg-runtime-one/bus"), Path("/tmp/xdg-runtime-two/bus")]
    )
    calls = []
    running = set()

    def available(address, timeout, **kwargs):
        calls.append((address, timeout, kwargs))
        return address in running

    monkeypatch.setattr(linux, "_available", available)
    return running, calls


def test_inherited_bus_wins_without_enumeration(monkeypatch, buses):
    running, calls = buses
    inherited = "unix:abstract=/already-working"
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", inherited)
    running.add(inherited)
    monkeypatch.setattr(linux, "_candidates", lambda: pytest.fail("A healthy inherited bus must win."))
    assert linux.select_bus() == inherited
    assert calls == [(inherited, linux._PROBE_TIMEOUT, {})]


def test_wrong_inherited_bus_discovers_unique_running_service(monkeypatch, buses):
    running, calls = buses
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/xdg-runtime-wrong/bus")
    expected = "unix:path=/tmp/xdg-runtime-two/bus"
    running.add(expected)
    original = dict(os.environ)
    assert linux.select_bus() == expected
    assert dict(os.environ) == original
    assert calls[0][0].endswith("wrong/bus")


def test_unset_inherited_bus_discovers_service(buses):
    running, _ = buses
    running.add("unix:path=/tmp/xdg-runtime-one/bus")
    assert linux.select_bus() == "unix:path=/tmp/xdg-runtime-one/bus"


def test_multiple_fallback_services_require_explicit_selection(buses):
    running, _ = buses
    running.update({"unix:path=/tmp/xdg-runtime-one/bus", "unix:path=/tmp/xdg-runtime-two/bus"})
    with pytest.raises(linux.BusDiscoveryError, match="Multiple buses") as caught:
        linux.select_bus()
    assert "/tmp/xdg-runtime-one/bus" in str(caught.value)
    assert "DBUS_SESSION_BUS_ADDRESS" in str(caught.value)


def test_missing_service_reports_paths_without_echoing_environment(monkeypatch, buses):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "invalid-secret-marker")
    with pytest.raises(linux.BusDiscoveryError, match="No running Secret Service") as caught:
        linux.select_bus()
    assert "invalid-secret-marker" not in str(caught.value)
    assert "/tmp/xdg-runtime-two/bus" in str(caught.value)


@pytest.mark.parametrize("limit", ["time", "count"])
def test_incomplete_scan_never_selects_a_possibly_ambiguous_bus(monkeypatch, buses, limit):
    running, _ = buses
    running.add("unix:path=/tmp/xdg-runtime-one/bus")
    if limit == "count":
        monkeypatch.setattr(linux, "_MAX_CANDIDATES", 1)
    else:
        ticks = iter([0.0, 0.0, 5.0])
        monkeypatch.setattr(linux, "monotonic", lambda: next(ticks))
    with pytest.raises(linux.BusDiscoveryError, match="discovery reached its limit"):
        linux.select_bus()


def test_fallback_paths_must_be_eligible(monkeypatch, buses):
    running, calls = buses
    running.add("unix:path=/tmp/xdg-runtime-one/bus")
    monkeypatch.setattr(linux, "_owned_socket", lambda path: False)
    with pytest.raises(linux.BusDiscoveryError):
        linux.select_bus()
    assert calls == []


def test_candidates_use_standard_runtime_and_narrow_tmp_pattern(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/runtime/session")
    monkeypatch.setattr(linux.os, "getuid", lambda: 123)
    seen = []

    def glob(path, pattern):
        seen.append((path, pattern))
        yield Path("/tmp/xdg-runtime-box/bus")

    monkeypatch.setattr(Path, "glob", glob)
    assert linux._candidates() == [
        Path("/runtime/session/bus"),
        Path("/run/user/123/bus"),
        Path("/tmp/xdg-runtime-box/bus"),
    ]
    assert seen == [(Path("/tmp"), "xdg-runtime-*/bus")]


@pytest.mark.parametrize(
    "case", ["valid", "file", "symlink", "foreign-parent", "foreign-socket", "shared-parent", "missing"]
)
def test_socket_ownership_and_private_directory(monkeypatch, case):
    uid = os.getuid()
    parent = SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=uid)
    item = SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600, st_uid=uid)
    if case == "file":
        item.st_mode = stat.S_IFREG | 0o600
    elif case == "symlink":
        parent.st_mode = stat.S_IFLNK | 0o700
    elif case == "foreign-parent":
        parent.st_uid += 1
    elif case == "foreign-socket":
        item.st_uid += 1
    elif case == "shared-parent":
        parent.st_mode = stat.S_IFDIR | 0o755

    def lstat(path):
        if case == "missing":
            raise FileNotFoundError
        return item if path.name == "bus" else parent

    monkeypatch.setattr(Path, "lstat", lstat)
    assert linux._owned_socket(Path("/tmp/xdg-runtime-box/bus")) == (case == "valid")


@pytest.mark.parametrize("failure", [None, TimeoutError, PermissionError])
def test_probe_only_checks_service_and_closes_connection(monkeypatch, failure):
    calls = []

    def owner(name):
        calls.append(name)
        if failure:
            raise failure("sensitive-backend-message")
        return (True,)

    connection = SimpleNamespace(bus_proxy=SimpleNamespace(NameHasOwner=owner), close=lambda: calls.append("close"))
    monkeypatch.setattr(linux, "_connect", lambda address, timeout: connection)
    assert linux._available("unix:path=/session/bus", 0.5) == (failure is None)
    assert calls == ["org.freedesktop.secrets", "close"]


def test_activatable_service_is_not_mistaken_for_running_keyring(monkeypatch):
    connection = SimpleNamespace(
        bus_proxy=SimpleNamespace(
            NameHasOwner=lambda name: (False,), ListActivatableNames=lambda: (["org.freedesktop.secrets"],)
        ),
        close=lambda: None,
    )
    monkeypatch.setattr(linux, "_connect", lambda address, timeout: connection)
    assert not linux._available("unix:path=/session/bus", 0.5)
    assert not linux._available("tcp:host=remote", 0.5)
    assert not linux._available("unix:path=/one;unix:path=/two", 0.5)


def test_selected_backend_pins_crud_and_preserves_native_failures(monkeypatch):
    selections = []
    connections = []
    collection = SimpleNamespace(is_locked=lambda: False)

    class Parent:
        def get_preferred_collection(self) -> Any:
            raise NotImplementedError

        def get_password(self, *args):
            return self.get_preferred_collection().value

        def set_password(self, service, user, value):
            self.get_preferred_collection().value = value

        def delete_password(self, *args):
            self.get_preferred_collection().value = None

    def select():
        selections.append(True)
        return "unix:path=/chosen/bus"

    def connect(address, timeout):
        connections.append(address)
        return SimpleNamespace(sock=SimpleNamespace(settimeout=lambda value: None), close=lambda: None)

    modules = {
        "secretstorage": SimpleNamespace(get_default_collection=lambda connection: collection),
        "secretstorage.util": SimpleNamespace(add_match_rules=lambda connection: None),
    }
    monkeypatch.setattr(linux, "select_bus", select)
    monkeypatch.setattr(linux, "_connect", connect)
    monkeypatch.setattr(linux, "importlib", SimpleNamespace(import_module=modules.__getitem__))
    backend = linux.native_backend(SimpleNamespace(Keyring=Parent, KeyringLocked=RuntimeError))
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/changed/bus")
    backend.set_password("service", "user", "dummy")
    assert backend.get_password("service", "user") == "dummy"
    backend.delete_password("service", "user")
    assert backend.get_password("service", "user") is None
    collection.is_locked = lambda: True
    collection.unlock = lambda: None
    with pytest.raises(RuntimeError, match="unlock"):
        backend.get_password("service", "user")
    assert selections == [True]
    assert connections == ["unix:path=/chosen/bus"] * 5


def test_backend_initialization_is_shared_between_threads(monkeypatch):
    selections = []
    backend = SimpleNamespace(priority=5)
    monkeypatch.setattr(store_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(store_module, "linux_backend", lambda module: selections.append(True) or backend)
    store = CredentialStore()
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(lambda _: store._native_backend(), range(20))) == [backend] * 20
    assert selections == [True]


@pytest.mark.parametrize("operation", ["read", "write", "delete"])
def test_bus_diagnostics_survive_storage_boundary(monkeypatch, operation):
    from datetime import UTC, datetime

    from harmony_client.auth.store import StoredCredentials

    def unavailable():
        raise linux.BusDiscoveryError("No running Secret Service was found. Tried: '/safe/bus'.")

    store = CredentialStore()
    monkeypatch.setattr(store, "_native_backend", unavailable)
    args = (
        (Profile(), StoredCredentials("dummy", None, "subject", datetime.now(UTC), ()))
        if operation == "write"
        else (Profile(),)
    )
    with pytest.raises(ClientError) as caught:
        getattr(store, operation)(*args)
    assert caught.value.code == ErrorCode.AUTHENTICATION_UNAVAILABLE
    assert "'/safe/bus'" in caught.value.message


def test_connection_bounds_authentication_hello_and_checks_peer_uid(monkeypatch):
    monkeypatch.setattr(linux.socket, "SO_PEERCRED", 17, raising=False)
    calls = []

    class Sock:
        def getsockopt(self, *args):
            return struct.pack("3i", 123, os.getuid(), 123)

        def settimeout(self, value):
            calls.append(("socket-timeout", value))

        def close(self):
            calls.append("close")

    class Parent:
        def __init__(self, sock):
            self.sock = sock
            self.send_and_get_reply("Hello")

        def send_and_get_reply(self, message, *, timeout=None):
            calls.append((message, timeout))

    def prepare(address, *, timeout):
        calls.append(("auth", address, timeout))
        return Sock()

    modules = {
        "jeepney.io.blocking": SimpleNamespace(DBusConnection=Parent, prep_socket=prepare),
        "jeepney.bus": SimpleNamespace(get_bus=lambda address: "/session/bus"),
    }
    monkeypatch.setattr(linux, "importlib", SimpleNamespace(import_module=modules.__getitem__))
    connection = linux._connect("unix:path=/session/bus", 0.5)
    assert 0 < calls[0][2] <= 0.5
    assert calls[2][0] == "Hello" and 0 < calls[2][1] <= 0.5
    connection.startup_deadline = None
    connection.send_and_get_reply("Unlock")
    assert calls[-1] == ("Unlock", None)
    monkeypatch.setattr(Sock, "getsockopt", lambda *args: struct.pack("3i", 123, os.getuid() + 1, 123))
    with pytest.raises(PermissionError):
        linux._connect("unix:path=/session/bus", 0.5)
    assert calls[-1] == "close"
