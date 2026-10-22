"""Nonsecret environment profiles and deterministic profile selection.

Selection order: explicit name, HARMONY_PROFILE, saved default, production.
Reading configuration creates no directories or sessions. Interactive setup
and configuration writes are introduced in their owning implementation phases.
"""

import json
import os
import re
import sys
from dataclasses import dataclass, fields
from pathlib import Path
from urllib.parse import urlsplit

from harmony_client.results import ConfigurationError, ValidationIssue

DEFAULT_PROFILE = "production"
DEFAULT_ISSUER = "https://auth.labs.bandwidth.com/services/9cbe4266-2685-4367-82bd-902e04ee41f6"
_PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _invalid(path: tuple[str | int, ...], rule: str) -> ConfigurationError:
    return ConfigurationError(
        "Invalid Harmony configuration. Check the indicated field and rule.",
        issues=(ValidationIssue(path, rule),),
    )


def _validate_profile_name(value: object, path: tuple[str | int, ...]) -> str:
    if not isinstance(value, str) or not _PROFILE_NAME.fullmatch(value):
        raise _invalid(path, "profile_name")
    return value


def _validate_url(name: str, value: object, *, origin: bool = False, callback: bool = False) -> None:
    if not isinstance(value, str) or not value or any(char.isspace() or ord(char) < 32 for char in value):
        raise _invalid((name,), "url")
    try:
        parsed = urlsplit(value)
        port = parsed.port
        valid = (
            bool(parsed.hostname)
            and parsed.scheme in {"http", "https"}
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
            and (parsed.scheme == "https" or parsed.hostname in _LOOPBACK_HOSTS)
            and (not origin or parsed.path in {"", "/"})
            and (not callback or (parsed.hostname in _LOOPBACK_HOSTS and bool(port) and bool(parsed.path)))
        )
    except ValueError:
        valid = False
    if not valid:
        raise _invalid((name,), "loopback_callback" if callback else "https_or_loopback_url")


@dataclass(frozen=True, slots=True)
class Profile:
    """Public endpoint and OAuth application metadata, never user credentials.

    The public workstation client ID and approved scopes must be supplied by
    the existing service registration before login is enabled in Phase 3.
    Permissions such as harmony:write are not synthesized as OAuth scopes.
    """

    name: str = DEFAULT_PROFILE
    api_url: str = "https://api.labs.bandwidth.com"
    api_prefix: str = "/v1"
    web_url: str = "https://harmony.labs.bandwidth.com"
    issuer: str = DEFAULT_ISSUER
    resource: str = DEFAULT_ISSUER
    client_id: str | None = None
    scopes: tuple[str, ...] = ()
    callback_url: str = "http://127.0.0.1:8765/callback"

    def __post_init__(self) -> None:
        _validate_profile_name(self.name, ("name",))
        _validate_url("api_url", self.api_url, origin=True)
        _validate_url("web_url", self.web_url, origin=True)
        _validate_url("issuer", self.issuer)
        _validate_url("resource", self.resource)
        _validate_url("callback_url", self.callback_url, callback=True)
        if (
            not isinstance(self.api_prefix, str)
            or not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+", self.api_prefix)
        ):
            raise _invalid(("api_prefix",), "api_prefix")
        if self.client_id is not None and (
            not isinstance(self.client_id, str)
            or not self.client_id
            or any(char.isspace() or ord(char) < 32 for char in self.client_id)
        ):
            raise _invalid(("client_id",), "public_client_id")
        if (
            not isinstance(self.scopes, tuple)
            or any(
                not isinstance(scope, str)
                or not scope
                or any(not (char == "!" or "#" <= char <= "[" or "]" <= char <= "~") for char in scope)
                for scope in self.scopes
            )
            or len(set(self.scopes)) != len(self.scopes)
        ):
            raise _invalid(("scopes",), "unique_oauth_scopes")


def config_directory() -> Path:
    """Return the OS-specific nonsecret config directory without creating it."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "Harmony"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Harmony"
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if not base.is_absolute():
        base = Path.home() / ".config"
    return base / "harmony"


def config_path() -> Path:
    return config_directory() / "config.json"


def load_profile(name: str | None = None, *, path: Path | None = None) -> Profile:
    """Load an explicit/env/saved profile, failing rather than switching accounts.

    File shape: {"default_profile": "production", "profiles": {"local": {...}}}.
    Missing files use production defaults. An unknown selected profile is an
    error. Token and secret fields are not part of the accepted configuration.
    """
    selected_path = path if path is not None else config_path()
    try:
        text = selected_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        document = {}
    except (OSError, UnicodeError):
        raise ConfigurationError("Could not read Harmony configuration.") from None
    else:
        try:
            document = json.loads(text)
        except json.JSONDecodeError:
            raise ConfigurationError("Harmony configuration must be valid JSON.") from None

    if not isinstance(document, dict) or set(document) - {"default_profile", "profiles"}:
        raise _invalid((), "configuration_fields")
    saved_default = _validate_profile_name(document.get("default_profile", DEFAULT_PROFILE), ("default_profile",))
    profiles = document.get("profiles", {})
    if not isinstance(profiles, dict):
        raise _invalid(("profiles",), "object")
    profile_fields = {item.name for item in fields(Profile)} - {"name"}
    for profile_name, settings in profiles.items():
        _validate_profile_name(profile_name, ("profiles",))
        if not isinstance(settings, dict) or set(settings) - profile_fields:
            raise _invalid(("profiles", profile_name), "profile_fields")

    selected = _validate_profile_name(
        name if name is not None else os.environ.get("HARMONY_PROFILE", saved_default),
        ("profile",),
    )
    if selected not in profiles and selected != DEFAULT_PROFILE:
        raise _invalid(("profile",), "unknown_profile")
    settings = dict(profiles.get(selected, {}))
    if "scopes" in settings:
        if not isinstance(settings["scopes"], list):
            raise _invalid(("profiles", selected, "scopes"), "array")
        settings["scopes"] = tuple(settings["scopes"])
    return Profile(name=selected, **settings)
