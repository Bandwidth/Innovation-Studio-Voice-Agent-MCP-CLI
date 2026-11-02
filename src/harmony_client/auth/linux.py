"""Select a local Secret Service bus without changing the process environment."""

import importlib
import os
import socket
import stat
import struct
from contextlib import closing
from itertools import islice
from pathlib import Path
from time import monotonic
from typing import Any

_SERVICE = "org.freedesktop.secrets"
_PROBE_TIMEOUT = 0.5
_DISCOVERY_TIMEOUT = 4.0
_MAX_CANDIDATES = 16


class BusDiscoveryError(RuntimeError):
    """Safe, credential-free diagnostics for native store selection."""


def _connect(address: str, timeout: float) -> Any:
    blocking = importlib.import_module("jeepney.io.blocking")
    bus = importlib.import_module("jeepney.bus")
    deadline = monotonic() + timeout

    class Connection(blocking.DBusConnection):
        startup_deadline: float | None = deadline

        def __init__(self, sock):
            try:
                super().__init__(sock)
            except BaseException:
                if hasattr(self, "selector"):
                    self.close()
                raise

        def send_and_get_reply(self, message, *, timeout=None):
            if self.startup_deadline is not None:
                remaining = max(0.0, self.startup_deadline - monotonic())
                timeout = remaining if timeout is None else min(timeout, remaining)
            return super().send_and_get_reply(message, timeout=timeout)

    # Jeepney's public opener bounds authentication but not its initial Hello.
    sock = blocking.prep_socket(bus.get_bus(address), timeout=max(0.0, deadline - monotonic()))
    try:
        peer_option = getattr(socket, "SO_PEERCRED", None)
        if peer_option is None:
            raise RuntimeError("Linux peer credentials are unavailable.")
        peer_uid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, peer_option, 12))[1]
        if peer_uid != os.getuid():
            raise PermissionError("Session bus belongs to another user.")
        sock.settimeout(max(0.001, deadline - monotonic()))
        return Connection(sock)
    except BaseException:
        sock.close()
        raise


def _available(address: str, timeout: float) -> bool:
    if not address.startswith("unix:") or ";" in address:
        return False
    try:
        with closing(_connect(address, timeout)) as connection:
            # NameHasOwner does not activate a daemon or touch a collection.
            return bool(connection.bus_proxy.NameHasOwner(_SERVICE)[0])
    except Exception:
        return False


def _owned_socket(path: Path) -> bool:
    try:
        parent = path.parent.lstat()
        item = path.lstat()
        return (
            stat.S_ISDIR(parent.st_mode)
            and parent.st_uid == os.getuid()
            and parent.st_mode & 0o077 == 0
            and stat.S_ISSOCK(item.st_mode)
            and item.st_uid == os.getuid()
        )
    except OSError:
        return False


def _candidates() -> list[Path]:
    paths = [Path(f"/run/user/{os.getuid()}/bus")]
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and Path(runtime).is_absolute():
        paths.insert(0, Path(runtime) / "bus")
    paths.extend(islice(Path("/tmp").glob("xdg-runtime-*/bus"), _MAX_CANDIDATES + 1))
    return list(dict.fromkeys(paths))


def select_bus() -> str:
    deadline = monotonic() + _DISCOVERY_TIMEOUT
    tried: list[str] = []
    inherited = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if inherited:
        tried.append("DBUS_SESSION_BUS_ADDRESS")
        if _available(inherited, _PROBE_TIMEOUT):
            return inherited
    candidates = _candidates()
    matches: list[str] = []
    complete = len(candidates) <= _MAX_CANDIDATES
    for path in candidates[:_MAX_CANDIDATES]:
        if not _owned_socket(path):
            continue
        remaining = deadline - monotonic()
        if remaining <= 0:
            complete = False
            break
        tried.append(ascii(str(path)))
        # Percent-encode address delimiters in user-owned filesystem paths.
        encoded = str(path).replace("%", "%25").replace(",", "%2c").replace(";", "%3b").replace("=", "%3d")
        address = "unix:path=" + encoded
        if _available(address, min(_PROBE_TIMEOUT, remaining)):
            matches.append(address)
    if len(matches) == 1 and complete:
        return matches[0]
    reason = (
        "Multiple buses serve Secret Service."
        if len(matches) > 1
        else "Bus discovery reached its limit."
        if not complete
        else "No running Secret Service was found."
    )
    raise BusDiscoveryError(
        f"{reason} Tried: {', '.join(tried) or 'no eligible user-owned sockets'}. "
        "Set DBUS_SESSION_BUS_ADDRESS to your session's Secret Service bus and try again. "
        "Credentials were not saved to a file."
    )


def native_backend(module: Any) -> Any:
    address = select_bus()
    secretstorage = importlib.import_module("secretstorage")
    util = importlib.import_module("secretstorage.util")

    class Keyring(module.Keyring):
        # Selection already verified the service; the parent checks the inherited bus.
        priority = 5

        def get_preferred_collection(self):
            connection = _connect(address, _PROBE_TIMEOUT)
            try:
                util.add_match_rules(connection)
                # Retain native prompt/unlock timing after bounded bus initialization.
                connection.sock.settimeout(None)
                connection.startup_deadline = None
                if hasattr(self, "preferred_collection"):
                    collection = secretstorage.Collection(connection, self.preferred_collection)
                else:
                    collection = secretstorage.get_default_collection(connection)
                if collection.is_locked():
                    collection.unlock()
                    if collection.is_locked():
                        raise module.KeyringLocked("Failed to unlock the collection.")
                return collection
            except BaseException:
                connection.close()
                raise

    return Keyring()
