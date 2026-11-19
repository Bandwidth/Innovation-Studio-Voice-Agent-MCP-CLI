"""Authentication commands, account-scoped API checks, and safe CLI output."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path

import httpx
import pytest
from joserfc.jwk import RSAKey

from harmony_client.auth.store import CredentialStore, StoredCredentials
from harmony_client.cli.commands import AuthCommands
from harmony_client.cli.output import render
from harmony_client.config import Profile
from harmony_client.results import ClientError, ConfigurationError, ErrorCode, OperationResult, ResultStatus

from .auth_helpers import AuthEnvironment, ControlledLogin, MemoryKeyring, SessionFactory
from .auth_helpers import auth_command_dependencies as dependencies

cli_main = import_module("harmony_client.cli.main")
cli_commands = import_module("harmony_client.cli.commands")


@pytest.fixture(scope="module")
def key() -> RSAKey:
    return RSAKey.generate_key(2048)


async def test_setup_verifies_before_save_and_reuses_session(key: RSAKey, tmp_path: Path) -> None:
    env, session_factory, store, oauth = dependencies(key, tmp_path)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not requests:
            assert store.read(env.profile) is None
        requests.append(request)
        assert request.method == "GET" and request.url.path == "/custom/v1/agents"
        assert dict(request.url.params) == {"limit": "1"} and request.headers["authorization"].startswith("Bearer ")
        return httpx.Response(200, json={"items": [{"name": "private-agent-record"}], "next_cursor": None})

    transport = httpx.MockTransport(handler)
    first = AuthCommands(env.profile, store=store, oauth_client=oauth, api_transport=transport)
    result = await first.run("setup")
    assert (
        result.ok
        and isinstance(result.data, dict)
        and result.data["api_verified"] is True
        and result.data["session_saved"] is True
    )
    assert "private-agent-record" not in json.dumps(result.as_dict())
    assert store.read(env.profile) is not None
    second = AuthCommands(env.profile, store=store, oauth_client=oauth, api_transport=transport)
    status = await second.run("status")
    assert status.ok and len(requests) == 1 and oauth.logins == 1
    assert (await second.run("status", verify=True)).ok
    assert len(requests) == 2 and oauth.logins == 1


@pytest.mark.parametrize(
    "command,cleanup",
    [
        ("setup", "succeeded"),
        ("setup", "unsupported"),
        ("setup", "failed"),
        ("setup", "no_refresh_token"),
        ("login", "failed"),
    ],
)
async def test_failed_credential_save_revokes_only_new_login_and_preserves_original_error(
    key: RSAKey, tmp_path: Path, command: str, cleanup: str, monkeypatch
) -> None:
    env, session_factory, store, oauth = dependencies(key, tmp_path)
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


async def test_setup_uses_backend_permission_denial(key: RSAKey, tmp_path: Path) -> None:
    env, session_factory, store, oauth = dependencies(key, tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"detail": "Denied"})

    commands = AuthCommands(env.profile, store=store, oauth_client=oauth, api_transport=httpx.MockTransport(handler))
    result = await commands.run("setup")
    assert result.error is not None and result.error.code == ErrorCode.INSUFFICIENT_PERMISSIONS
    assert store.read(env.profile) is None


async def test_setup_accepts_opaque_token_without_permission_claims(key: RSAKey, tmp_path: Path) -> None:
    env = AuthEnvironment(key, Profile(name="unit", client_id="public-test-client", scopes=("openid",)))
    session_factory = SessionFactory(env.profile)
    oauth = ControlledLogin(env, session_factory)
    store = CredentialStore(backend=MemoryKeyring(), lock_directory=tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    commands = AuthCommands(env.profile, store=store, oauth_client=oauth, api_transport=httpx.MockTransport(handler))
    result = await commands.run("setup")
    assert result.ok and store.read(env.profile) is not None
    assert isinstance(result.data, dict) and "permissions" not in result.data


async def test_api_rejection_preserves_local_session_status(key: RSAKey, tmp_path: Path) -> None:
    env, session_factory, store, oauth = dependencies(key, tmp_path)
    previous = StoredCredentials(
        env.access_token(), None, "user-1", datetime.now(UTC) + timedelta(hours=1), env.profile.scopes
    )
    store.write(env.profile, previous)
    commands = AuthCommands(
        env.profile,
        store=store,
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
    env, session_factory, store, oauth = dependencies(key, tmp_path)
    backend = MemoryKeyring()
    backend.fail = True
    failing = CredentialStore(backend=backend, lock_directory=tmp_path)
    commands = AuthCommands(
        env.profile,
        store=failing,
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
    env, session_factory, store, oauth = dependencies(key, tmp_path)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    def factory(profile, *, progress):
        return AuthCommands(
            profile,
            store=store,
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
    [
        ["auth", "login", "--token", "private-token"],
        ["setup", "--timeout", "nan"],
        ["auth", "unknown-private-command"],
        ["auth", "complete", "http://127.0.0.1:8765/callback?code=private-token"],
    ],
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


@pytest.mark.parametrize(
    "failure,revocation_fails",
    [("401", False), ("403", False), ("500", False), ("malformed", False), ("403", True)],
)
async def test_new_login_is_cleaned_up_on_probe_failure(
    key: RSAKey, tmp_path: Path, failure, revocation_fails, monkeypatch
):
    env, session_factory, store, oauth = dependencies(key, tmp_path)
    old = StoredCredentials(
        env.access_token(), "old-refresh", "user-1", datetime.now(UTC) + timedelta(hours=1), env.profile.scopes
    )
    store.write(env.profile, old)
    login = replace(await oauth.login(), refresh_token="new-refresh")
    revoked = []

    async def sign_in(*, timeout=180):
        return login

    async def revoke(token):
        revoked.append(token)
        if revocation_fails:
            raise RuntimeError("private-revocation-detail")
        return True

    monkeypatch.setattr(oauth, "login", sign_in)
    monkeypatch.setattr(oauth, "revoke", revoke)
    body = {"unexpected": "private-response"} if failure == "malformed" else {"detail": "private-response"}
    status = int(failure) if failure in {"401", "403", "500"} else 200
    commands = AuthCommands(
        env.profile,
        store=store,
        oauth_client=oauth,
        api_transport=httpx.MockTransport(lambda r: httpx.Response(status, json=body)),
    )
    result = await commands.run("setup")
    assert not result.ok and revoked == ["new-refresh"]
    assert result.error is not None
    expected = {
        "401": ErrorCode.AUTHENTICATION_REQUIRED,
        "403": ErrorCode.INSUFFICIENT_PERMISSIONS,
        "500": ErrorCode.PROVISIONING_ERROR,
        "malformed": ErrorCode.INVALID_RESPONSE,
    }
    assert result.error.code == expected[failure]
    assert store.read(env.profile) == old
    assert isinstance(result.data, dict)
    assert result.data["api_verified"] is False and result.data["session_saved"] is False
    assert all(
        marker not in json.dumps(result.as_dict()) for marker in ("private-response", "private-revocation-detail")
    )


def test_manual_completion_reads_hidden_input_and_never_echoes_it(monkeypatch, capsys):
    callback = "http://127.0.0.1:8765/callback?state=private-state&code=private-code"
    received = []

    class Auth:
        def __init__(self, profile, **kwargs):
            pass

        async def complete_login(self, redirect_url):
            received.append(redirect_url)
            return OperationResult("auth complete", ResultStatus.COMPLETE, data={"callback_received": True})

    monkeypatch.setattr(cli_main, "load_profile", lambda name: Profile())
    monkeypatch.setattr(cli_commands, "AuthCommands", Auth)
    monkeypatch.setattr(cli_main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli_main.getpass, "getpass", lambda prompt: callback)
    assert cli_main.main(["auth", "complete", "--json"]) == 0
    assert received == [callback]
    output = capsys.readouterr()
    assert "private-" not in output.out + output.err
    assert json.loads(output.out)["data"]["callback_received"] is True


def test_manual_completion_refuses_echoing_input(monkeypatch):
    import getpass
    import warnings

    def unavailable(prompt):
        warnings.warn("Echo would be enabled", getpass.GetPassWarning, stacklevel=2)
        pytest.fail("Must not read a callback with echo enabled.")

    monkeypatch.setattr(cli_main.getpass, "getpass", unavailable)
    with pytest.raises(ClientError) as error:
        cli_main._callback_input()
    assert error.value.code == ErrorCode.INVALID_ARGUMENTS


async def test_cli_sign_in_prints_link_even_when_auto_open_was_not_visible(key, tmp_path):
    env, _, store, oauth = dependencies(key, tmp_path)
    messages = []
    service = AuthCommands(env.profile, store=store, oauth_client=oauth, progress=messages.append)
    url = env.profile.issuer + "/oauth2/authorize?state=public-state"
    service._report_browser(url, False)
    service._report_browser(url, True)
    assert url in messages
    assert any(env.profile.issuer in message for message in messages)


@pytest.mark.parametrize("command", [["setup"], ["auth", "login"]])
@pytest.mark.parametrize("timeout", [None, "1200"])
def test_cli_selects_device_login_without_changing_default_browser_mode(monkeypatch, command, timeout, capsys):
    calls = []

    class Auth:
        def __init__(self, profile, **kwargs):
            pass

        async def run(self, operation, **kwargs):
            calls.append((operation, kwargs))
            return OperationResult(operation, ResultStatus.COMPLETE, data={"session_saved": True})

    monkeypatch.setattr(cli_main, "load_profile", lambda name: Profile())
    monkeypatch.setattr(cli_commands, "AuthCommands", Auth)
    args = [*command, "--device-code", "--json"]
    if timeout is not None:
        args += ["--timeout", timeout]
    assert cli_main.main(args) == 0
    assert calls[-1][1]["method"] == "device"
    assert calls[-1][1]["timeout"] == (None if timeout is None else 1200)
    assert cli_main.main([*command, "--json"]) == 0
    assert calls[-1][1]["method"] == "browser"
    assert "private-" not in capsys.readouterr().out
