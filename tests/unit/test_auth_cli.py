"""Authentication commands, account-scoped API checks, and safe CLI output."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path

import httpx
import pytest
from joserfc.jwk import RSAKey

from harmony_client.auth.oauth_client import LoginResult, OAuthClient
from harmony_client.auth.session import AccessTokenVerifier
from harmony_client.auth.store import CredentialStore, StoredCredentials
from harmony_client.cli.commands import AuthCommands
from harmony_client.cli.output import render
from harmony_client.config import Profile
from harmony_client.results import ClientError, ConfigurationError, ErrorCode, OperationResult, ResultStatus

from .auth_helpers import AuthEnvironment, MemoryKeyring

cli_main = import_module("harmony_client.cli.main")
cli_commands = import_module("harmony_client.cli.commands")


class ControlledLogin(OAuthClient):
    def __init__(
        self, env: AuthEnvironment, verifier: AccessTokenVerifier, permissions: list[str] | None = None
    ) -> None:
        super().__init__(env.profile, verifier=verifier)
        self.env = env
        self.verifier = verifier
        self.permissions = permissions
        self.logins = 0

    async def login(self, *, timeout: float = 180) -> LoginResult:
        self.logins += 1
        changes = {"permissions": self.permissions} if self.permissions is not None else None
        session = await self.verifier.verify(self.env.access_token(changes=changes))
        return LoginResult(session, None, self.env.profile.scopes, "nonce")


@pytest.fixture(scope="module")
def key() -> RSAKey:
    return RSAKey.generate_key(2048)


def dependencies(key: RSAKey, tmp_path: Path):
    profile = Profile(
        name="unit",
        api_url="https://api.unit.test",
        api_prefix="/custom/v1",
        client_id="public-test-client",
        scopes=("openid", "profile"),
    )
    env = AuthEnvironment(key, profile)
    verifier = AccessTokenVerifier(profile, fetcher=env.fetch)
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path)
    oauth = ControlledLogin(env, verifier)
    return env, verifier, store, oauth


async def test_setup_verifies_before_save_and_reuses_session(key: RSAKey, tmp_path: Path) -> None:
    env, verifier, store, oauth = dependencies(key, tmp_path)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not requests:
            assert store.read(env.profile) is None
        requests.append(request)
        assert request.method == "GET" and request.url.path == "/custom/v1/agents"
        assert dict(request.url.params) == {"limit": "1"} and request.headers["authorization"].startswith("Bearer ")
        return httpx.Response(200, json={"items": [{"name": "private-agent-record"}], "next_cursor": None})

    transport = httpx.MockTransport(handler)
    first = AuthCommands(env.profile, store=store, verifier=verifier, oauth_client=oauth, api_transport=transport)
    result = await first.run("setup")
    assert (
        result.ok
        and isinstance(result.data, dict)
        and result.data["api_verified"] is True
        and result.data["session_saved"] is True
    )
    assert "private-agent-record" not in json.dumps(result.as_dict())
    assert store.read(env.profile) is not None
    second = AuthCommands(env.profile, store=store, verifier=verifier, oauth_client=oauth, api_transport=transport)
    status = await second.run("status")
    assert status.ok and len(requests) == 1 and oauth.logins == 1
    assert (await second.run("status", verify=True)).ok
    assert len(requests) == 2 and oauth.logins == 1


@pytest.mark.parametrize("command", ["setup", "login"])
@pytest.mark.parametrize("cleanup", ["succeeded", "unsupported", "failed", "no_refresh_token"])
async def test_failed_credential_save_revokes_only_new_login_and_preserves_original_error(
    key: RSAKey, tmp_path: Path, command: str, cleanup: str, monkeypatch
) -> None:
    env, verifier, store, oauth = dependencies(key, tmp_path)
    previous = StoredCredentials(
        env.access_token(), "old-refresh-token", "user-1", datetime.now(UTC) + timedelta(hours=1), env.profile.scopes
    )
    store.write(env.profile, previous)
    login = replace(await oauth.login(), refresh_token=None if cleanup == "no_refresh_token" else "new-refresh-token")
    failure = ClientError(ErrorCode.AUTHENTICATION_UNAVAILABLE, "Could not store Harmony credentials.")
    revoked = []

    async def sign_in(*, timeout=180):
        return login

    def fail_write(*args):
        raise failure

    async def revoke(token):
        revoked.append(token)
        if cleanup == "failed":
            raise RuntimeError("private-revocation-detail")
        return cleanup == "succeeded"

    monkeypatch.setattr(oauth, "login", sign_in)
    monkeypatch.setattr(oauth, "revoke", revoke)
    monkeypatch.setattr(store, "write", fail_write)
    commands = AuthCommands(
        env.profile,
        store=store,
        verifier=verifier,
        oauth_client=oauth,
        api_transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"items": [], "next_cursor": None})),
    )
    result = await commands.run(command)
    assert not result.ok and result.error is failure
    assert (
        isinstance(result.data, dict) and result.data["session_saved"] is False and result.data["api_verified"] is True
    )
    assert revoked == ([] if cleanup == "no_refresh_token" else ["new-refresh-token"])
    assert store.read(env.profile) == previous
    assert "new-refresh-token" not in json.dumps(result.as_dict()) and "private-revocation-detail" not in json.dumps(
        result.as_dict()
    )


@pytest.mark.parametrize(
    "http_status,body,expected",
    [
        (401, {"detail": "private-response"}, ErrorCode.AUTHENTICATION_REQUIRED),
        (403, {"detail": "private-response"}, ErrorCode.INSUFFICIENT_PERMISSIONS),
        (500, {"detail": "private-response"}, ErrorCode.PROVISIONING_ERROR),
        (200, {"unexpected": "private-response"}, ErrorCode.INVALID_RESPONSE),
    ],
)
async def test_failed_login_probe_preserves_previous_session(
    key: RSAKey, tmp_path: Path, http_status: int, body, expected: ErrorCode
) -> None:
    env, verifier, store, oauth = dependencies(key, tmp_path)
    previous = StoredCredentials(
        env.access_token(), None, "user-1", datetime.now(UTC) + timedelta(hours=1), env.profile.scopes
    )
    store.write(env.profile, previous)
    commands = AuthCommands(
        env.profile,
        store=store,
        verifier=verifier,
        oauth_client=oauth,
        api_transport=httpx.MockTransport(lambda request: httpx.Response(http_status, json=body)),
    )
    result = await commands.run("login")
    assert not result.ok and result.error is not None and result.error.code == expected
    assert store.read(env.profile) == previous
    assert "private-response" not in json.dumps(result.as_dict())
    assert (
        isinstance(result.data, dict) and result.data["api_verified"] is False and result.data["session_saved"] is False
    )


async def test_write_only_principal_cannot_pass_read_verification(key: RSAKey, tmp_path: Path) -> None:
    env, verifier, store, oauth = dependencies(key, tmp_path)
    oauth.permissions = ["harmony:write"]

    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("A missing read grant must be rejected before the API request.")

    commands = AuthCommands(
        env.profile, store=store, verifier=verifier, oauth_client=oauth, api_transport=httpx.MockTransport(handler)
    )
    result = await commands.run("setup")
    assert result.error is not None and result.error.code == ErrorCode.INSUFFICIENT_PERMISSIONS
    assert store.read(env.profile) is None


async def test_openid_alone_omits_permission_claims(key: RSAKey, tmp_path: Path) -> None:
    env = AuthEnvironment(key, Profile(name="unit", client_id="public-test-client", scopes=("openid",)))
    verifier = AccessTokenVerifier(env.profile, fetcher=env.fetch)
    oauth = ControlledLogin(env, verifier)
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Missing permission claims must be handled before API access.")

    commands = AuthCommands(
        env.profile, store=store, verifier=verifier, oauth_client=oauth, api_transport=httpx.MockTransport(handler)
    )
    result = await commands.run("setup")
    assert result.error is not None and result.error.code == ErrorCode.INSUFFICIENT_PERMISSIONS
    assert "profile" in result.error.message
    assert isinstance(result.data, dict) and result.data["permissions"] == []
    assert store.read(env.profile) is None


async def test_api_rejection_does_not_claim_jwt_is_unverified(key: RSAKey, tmp_path: Path) -> None:
    env, verifier, store, oauth = dependencies(key, tmp_path)
    previous = StoredCredentials(
        env.access_token(), None, "user-1", datetime.now(UTC) + timedelta(hours=1), env.profile.scopes
    )
    store.write(env.profile, previous)
    commands = AuthCommands(
        env.profile,
        store=store,
        verifier=verifier,
        oauth_client=oauth,
        api_transport=httpx.MockTransport(lambda request: httpx.Response(401)),
    )
    result = await commands.run("status", verify=True)
    assert result.error is not None and result.error.code == ErrorCode.AUTHENTICATION_REQUIRED
    assert (
        isinstance(result.data, dict) and result.data["authenticated"] is True and result.data["api_verified"] is False
    )
    assert store.read(env.profile) == previous and oauth.logins == 0


async def test_cli_storage_failure_never_reports_session_saved(key: RSAKey, tmp_path: Path) -> None:
    env, verifier, store, oauth = dependencies(key, tmp_path)
    backend = MemoryKeyring()
    backend.fail = True
    failing = CredentialStore(backend=backend, lock_directory=tmp_path)
    commands = AuthCommands(
        env.profile,
        store=failing,
        verifier=verifier,
        oauth_client=oauth,
        api_transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"items": []})),
    )
    result = await commands.run("setup")
    assert result.error is not None and result.error.code == ErrorCode.AUTHENTICATION_UNAVAILABLE
    assert (
        isinstance(result.data, dict) and result.data["api_verified"] is True and result.data["session_saved"] is False
    )
    assert not backend.values


def test_cli_setup_status_and_logout_use_shared_session(key: RSAKey, tmp_path: Path, monkeypatch, capsys) -> None:
    env, verifier, store, oauth = dependencies(key, tmp_path)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    def factory(profile, *, progress):
        return AuthCommands(
            profile,
            store=store,
            verifier=verifier,
            oauth_client=oauth,
            api_transport=httpx.MockTransport(handler),
            progress=progress,
        )

    def load(name):
        assert name == "unit"
        return env.profile

    monkeypatch.setattr(cli_main, "load_profile", load)
    monkeypatch.setattr(cli_commands, "AuthCommands", factory)
    assert cli_main.main(["--profile", "unit", "setup", "--json"]) == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["ok"] and result["data"]["api_verified"] and result["data"]["session_saved"]
    assert "Starting Harmony" in output.err and "Checking Harmony API" in output.err
    assert cli_main.main(["auth", "status", "--profile", "unit", "--verify", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["api_verified"] is True
    assert len(requests) == 2 and oauth.logins == 1
    assert cli_main.main(["--json", "auth", "--profile", "unit", "logout"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["authenticated"] is False
    assert store.read(env.profile) is None
    assert cli_main.main(["auth", "status", "--profile", "unit", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["data"]["authenticated"] is False and not result["ok"]


@pytest.mark.parametrize(
    "error_code,exit_code",
    [
        (ErrorCode.CONFIGURATION_ERROR, 2),
        (ErrorCode.INVALID_ARGUMENTS, 2),
        (ErrorCode.AUTHENTICATION_REQUIRED, 3),
        (ErrorCode.INSUFFICIENT_PERMISSIONS, 4),
        (ErrorCode.AUTHENTICATION_UNAVAILABLE, 5),
        (ErrorCode.PROVISIONING_ERROR, 5),
    ],
)
def test_json_error_exit_statuses(error_code: ErrorCode, exit_code: int, capsys) -> None:
    result = OperationResult("auth status", ResultStatus.FAILED, error=ClientError(error_code, "Safe explanation."))
    assert render(result, json_output=True) == exit_code
    captured = capsys.readouterr()
    assert json.loads(captured.out)["error"]["code"] == error_code.value
    assert captured.err.strip() == "Safe explanation."


@pytest.mark.parametrize(
    "argv", [["--help"], ["--version"], ["setup", "--help"], ["auth", "--help"], ["auth", "login", "--help"]]
)
def test_help_and_version_do_not_load_credentials(argv, monkeypatch, capsys) -> None:
    def unexpected(name):
        pytest.fail("Help/version must not load configuration or credentials.")

    monkeypatch.setattr(cli_main, "load_profile", unexpected)
    with pytest.raises(SystemExit) as result:
        cli_main.main(argv)
    assert result.value.code == 0
    assert capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [["auth", "login", "--token", "private-token"], ["setup", "--timeout", "nan"], ["auth", "unknown-private-command"]],
)
def test_usage_errors_do_not_echo_inputs(argv, capsys) -> None:
    with pytest.raises(SystemExit) as result:
        cli_main.main(argv)
    assert result.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out and "private-token" not in captured.err and "unknown-private-command" not in captured.err


def test_unexpected_cli_errors_are_sanitized(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli_main, "load_profile", lambda name: Profile())

    async def fail(args, profile):
        raise RuntimeError("private-token-from-library")

    monkeypatch.setattr(cli_main, "_run", fail)
    assert cli_main.main(["auth", "status", "--json"]) == 5
    captured = capsys.readouterr()
    assert "private-token" not in captured.out + captured.err and "Traceback" not in captured.err


def test_configuration_errors_are_actionable(monkeypatch, capsys) -> None:
    def fail(name):
        raise ConfigurationError("Configure the registered public client first.")

    monkeypatch.setattr(cli_main, "load_profile", fail)
    assert cli_main.main(["setup", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "configuration_error"


def test_readable_output_escapes_terminal_controls(capsys) -> None:
    result = OperationResult(
        "auth status",
        ResultStatus.COMPLETE,
        data={"profile": "unit", "authenticated": True, "subject": "user\x1b[31m", "api_verified": None},
    )
    assert render(result) == 0
    captured = capsys.readouterr()
    assert "Signed in: yes" in captured.out and "API access verified: not checked" in captured.out
    assert "\x1b" not in captured.out
