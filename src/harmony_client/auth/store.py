"""Native OS credential storage and profile-bound cross-process locks."""

import hashlib
import importlib
import json
import sys
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from ctypes import c_long, c_void_p
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any, Protocol

from filelock import AsyncFileLock, Timeout

from harmony_client.config import Profile, config_directory
from harmony_client.results import ClientError, ErrorCode

from .linux import BusDiscoveryError
from .linux import native_backend as linux_backend

_SERVICE = "com.bandwidth.harmony.session.v1"


class PasswordBackend(Protocol):
    """Minimal keyring boundary, also usable by controlled offline fixtures."""

    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def delete_password(self, service: str, username: str) -> None: ...


class _MacOSKeyring:
    """Keep the native keyring reader/deleter, replacing destructive writes."""

    def __init__(self, backend: PasswordBackend, api: Any) -> None:
        self._backend = backend
        self._api = api
        self._update = api._sec.SecItemUpdate
        self._update.argtypes = (c_void_p, c_void_p)
        self._update.restype = api.OS_status
        self._release = api._found.CFRelease
        self._release.argtypes = (c_void_p,)
        self._release.restype = None
        self._data_create = api._found.CFDataCreate
        self._data_create.argtypes = (c_void_p, c_void_p, c_long)
        self._data_create.restype = c_void_p

    def get_password(self, service: str, username: str) -> str | None:
        return self._backend.get_password(service, username)

    def delete_password(self, service: str, username: str) -> None:
        self._backend.delete_password(service, username)

    def set_password(self, service: str, username: str, password: str) -> None:
        api = self._api
        attributes = {
            "kSecClass": api.k_("kSecClassGenericPassword"),
            "kSecAttrService": service,
            "kSecAttrAccount": username,
        }
        encoded = password.encode("utf-8")
        payload = c_void_p(self._data_create(None, encoded, len(encoded)))
        if not payload:
            raise RuntimeError("Could not prepare the keychain value.")
        queries = []
        try:
            query = api.create_query(**attributes)
            queries.append(query)
            changes = api.create_query(kSecValueData=payload)
            queries.append(changes)
            status = self._update(query, changes)
            if status == api.error.item_not_found:
                insertion = api.create_query(**attributes, kSecValueData=payload)
                queries.append(insertion)
                status = api.SecItemAdd(insertion, None)
            api.Error.raise_for_status(status)
        finally:
            for query in reversed(queries):
                self._release(query)
            self._release(payload)


@dataclass(frozen=True, slots=True)
class StoredCredentials:
    """Private credential-store record; expiry is scheduling data, not proof."""

    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    subject: str = field(repr=False)
    expires_at: datetime
    scopes: tuple[str, ...]
    nonce: str | None = field(default=None, repr=False)


def profile_key(profile: Profile) -> str:
    """Bind credentials to all endpoint/application settings, not just a name."""
    settings = asdict(profile)
    # Login preference does not change which OAuth client issued the credentials.
    settings.pop("login_method")
    settings["scopes"] = sorted(profile.scopes)
    encoded = json.dumps(settings, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class CredentialStore:
    """Read and write native credentials under the profile transaction lock."""

    def __init__(self, *, backend: PasswordBackend | None = None, lock_directory: Path | None = None) -> None:
        self._backend = backend
        self._backend_lock = Lock()
        self._lock_directory = lock_directory

    def _native_backend(self) -> PasswordBackend:
        with self._backend_lock:
            return self._initialize_backend()

    def _initialize_backend(self) -> PasswordBackend:
        if self._backend is None:
            module, name = (
                ("keyring.backends.macOS", "Keyring")
                if sys.platform == "darwin"
                else ("keyring.backends.Windows", "WinVaultKeyring")
                if sys.platform == "win32"
                else ("keyring.backends.SecretService", "Keyring")
            )
            native = importlib.import_module(module)
            backend = linux_backend(native) if sys.platform == "linux" else getattr(native, name)()
            if backend.priority <= 0:
                raise RuntimeError("Native credential storage is unavailable.")
            if sys.platform == "darwin":
                backend = _MacOSKeyring(backend, importlib.import_module("keyring.backends.macOS.api"))
            self._backend = backend
        return self._backend

    def read(self, profile: Profile) -> StoredCredentials | None:
        try:
            value = self._native_backend().get_password(_SERVICE, profile_key(profile))
        except BusDiscoveryError as exc:
            raise _unavailable(str(exc)) from None
        except Exception:
            raise _unavailable() from None
        if value is None:
            return None
        try:
            document = json.loads(value)
            if not isinstance(document, dict) or document.get("version") != 1:
                raise ValueError("Unrecognized stored session.")
            if document.get("profile") != profile_key(profile):
                raise ValueError("Stored session belongs to another profile.")
            access_token = _token(document.get("access_token"))
            refresh_token = document.get("refresh_token")
            if refresh_token is not None:
                refresh_token = _token(refresh_token)
            subject = document.get("subject")
            scopes = document.get("scopes")
            nonce = document.get("nonce")
            if not isinstance(subject, str) or not subject:
                raise ValueError("Missing stored subject.")
            if not isinstance(scopes, list) or any(not isinstance(scope, str) or not scope for scope in scopes):
                raise ValueError("Invalid stored scopes.")
            if nonce is not None:
                nonce = _token(nonce)
            expiry = datetime.fromisoformat(document["expires_at"])
            if expiry.tzinfo is None or expiry.utcoffset() is None:
                raise ValueError("Invalid stored expiry.")
            return StoredCredentials(access_token, refresh_token, subject, expiry, tuple(scopes), nonce)
        except Exception:
            raise ClientError(
                ErrorCode.AUTHENTICATION_REQUIRED, "The saved Harmony session is invalid. Sign in again."
            ) from None

    def write(self, profile: Profile, credentials: StoredCredentials) -> None:
        document = {
            "version": 1,
            "profile": profile_key(profile),
            "access_token": credentials.access_token,
            "refresh_token": credentials.refresh_token,
            "subject": credentials.subject,
            "expires_at": credentials.expires_at.isoformat(),
            "scopes": list(credentials.scopes),
            "nonce": credentials.nonce,
        }
        try:
            self._native_backend().set_password(_SERVICE, profile_key(profile), json.dumps(document))
        except BusDiscoveryError as exc:
            raise _unavailable(str(exc)) from None
        except Exception:
            raise _unavailable() from None

    def delete(self, profile: Profile) -> None:
        try:
            backend = self._native_backend()
            key = profile_key(profile)
            if backend.get_password(_SERVICE, key) is not None:
                backend.delete_password(_SERVICE, key)
        except BusDiscoveryError as exc:
            raise _unavailable(str(exc)) from None
        except Exception:
            raise _unavailable() from None

    @asynccontextmanager
    async def locked(self, profile: Profile) -> AsyncIterator[None]:
        directory = self._lock_directory if self._lock_directory is not None else config_directory() / "locks"
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Use a fresh lock per task; retain its inode for waiting processes.
            async with AsyncExitStack() as locks:
                # WinVault migrates a shared service slot even for different usernames.
                names = ([_SERVICE + ".lock"] if sys.platform == "win32" else []) + [f"{profile_key(profile)}.lock"]
                for name in names:
                    await locks.enter_async_context(
                        AsyncFileLock(
                            str(directory / name),
                            timeout=40,
                            mode=0o600,
                            fallback_to_soft=False,
                            preserve_lock_file=True,
                        )
                    )
                yield
        except Timeout:
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE, "Another Harmony process is updating the session. Try again."
            ) from None
        except OSError:
            raise ClientError(
                ErrorCode.AUTHENTICATION_UNAVAILABLE, "Could not coordinate access to the local Harmony session."
            ) from None


def _token(value: object) -> str:
    if not isinstance(value, str) or not value or any(ord(char) < 33 or ord(char) > 126 for char in value):
        raise ValueError("Invalid stored credential.")
    return value


def _unavailable(detail: str | None = None) -> ClientError:
    return ClientError(
        ErrorCode.AUTHENTICATION_UNAVAILABLE,
        detail
        or "The OS credential store is unavailable or access was denied. Unlock it and try again; credentials were not saved to a file.",
    )
