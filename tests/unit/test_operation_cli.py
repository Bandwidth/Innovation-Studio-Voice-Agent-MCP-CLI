"""Offline CLI dispatch, input, output, and process-result boundaries."""

import argparse
import io
import json
from importlib import import_module
from pathlib import Path

import httpx
import pytest

from harmony_client.cli.commands import _HANDLERS, OperationCommands
from harmony_client.cli.input import load_arguments
from harmony_client.cli.output import exit_status, render
from harmony_client.config import Profile
from harmony_client.operations import agents, calls, connections, knowledge, skills
from harmony_client.registry import PUBLIC_TOOLS_BY_NAME
from harmony_client.results import ClientError, ErrorCode, OperationResult, OperationStep, ResultStatus

from .helpers import AGENT_ID, SKILL_ID, UserSessions

cli_main = import_module("harmony_client.cli.main")
cli_commands = import_module("harmony_client.cli.commands")


def test_dispatch_inventory_is_exactly_the_public_named_implementations() -> None:
    assert set(_HANDLERS) == set(PUBLIC_TOOLS_BY_NAME) and len(_HANDLERS) == 32
    for name, handler in _HANDLERS.items():
        matches = [
            getattr(module, name) for module in (agents, skills, knowledge, connections, calls) if hasattr(module, name)
        ]
        assert matches == [handler]


@pytest.mark.parametrize("operation", ["list_agents", "allocate_phone_number", "delete_skill", "private\x1bcommand"])
async def test_private_and_unknown_dispatch_never_accesses_sessions_or_http(operation) -> None:
    profile = Profile(name="unit")
    sessions = UserSessions(profile)

    def unexpected(request):
        pytest.fail("Unknown commands must not reach HTTP.")

    result = await OperationCommands(profile, sessions=sessions, api_transport=httpx.MockTransport(unexpected)).run(
        operation, {}
    )
    assert not result.ok and result.error is not None and result.error.code == ErrorCode.UNKNOWN_TOOL
    assert sessions.calls == 0 and operation not in json.dumps(result.as_dict())


async def test_direct_dispatch_uses_saved_session_once_and_retains_async_metadata() -> None:
    profile = Profile(name="unit", api_url="https://provisioning.unit.test", api_prefix="/custom/v1")
    sessions = UserSessions(profile)
    requests = []
    messages = []

    def handler(request):
        requests.append(request)
        assert request.method == "POST" and request.url.path == "/custom/v1/knowledgeBases"
        assert request.headers["authorization"] == f"Bearer {sessions.token}"
        assert json.loads(request.content) == {"name": "Sales"}
        return httpx.Response(202, json={"resource_id": AGENT_ID, "event_id": SKILL_ID, "status": "pending"})

    result = await OperationCommands(
        profile, sessions=sessions, api_transport=httpx.MockTransport(handler), progress=messages.append
    ).run("create_knowledge_base", {"name": "Sales"})
    assert len(requests) == sessions.calls == 1
    assert result.ok and result.pending and result.resource_id == AGENT_ID and result.event_ids == (SKILL_ID,)
    assert messages == ["Running Harmony operation: create_knowledge_base"]


async def test_workflow_dispatch_retains_partial_results_without_retries() -> None:
    profile = Profile(name="unit", api_url="https://provisioning.unit.test")
    sessions = UserSessions(profile)
    requests = []

    def handler(request):
        requests.append(request)
        if request.method == "DELETE":
            return httpx.Response(202, json={"resource_id": "old-faq", "event_id": SKILL_ID, "status": "pending"})
        return httpx.Response(403, json={"detail": "private-backend-text"})

    result = await OperationCommands(profile, sessions=sessions, api_transport=httpx.MockTransport(handler)).run(
        "replace_faq", {"knowledge_base_id": AGENT_ID, "chunk_id": "old-faq", "question": "Q?", "answer": "A."}
    )
    assert [request.method for request in requests] == ["DELETE", "POST"]
    assert result.status == ResultStatus.PARTIAL_FAILURE and result.pending and exit_status(result) == 6
    assert result.event_ids == (SKILL_ID,) and len(result.steps) == 2
    assert "private-backend-text" not in json.dumps(result.as_dict())


@pytest.mark.parametrize("mode", ["invalid", "permission", "login", "uncertain"])
async def test_dispatch_preserves_validation_permissions_login_and_uncertain_writes(mode) -> None:
    profile = Profile(name="unit", api_url="https://provisioning.unit.test")
    sessions = UserSessions(profile)
    requests = []
    if mode == "permission":
        from labs_auth import Principal

        sessions.principal = Principal(subject="user-1", subject_type="user", permissions=frozenset({"harmony:read"}))
    if mode == "login":
        sessions.error = ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Run harmony setup.")

    def handler(request):
        requests.append(request)
        raise httpx.ReadTimeout("private-transport-detail", request=request)

    result = await OperationCommands(profile, sessions=sessions, api_transport=httpx.MockTransport(handler)).run(
        "create_knowledge_base", {} if mode == "invalid" else {"name": "Sales"}
    )
    assert exit_status(result) == {"invalid": 2, "permission": 4, "login": 3, "uncertain": 7}[mode]
    assert len(requests) == (1 if mode == "uncertain" else 0)
    assert result.has_unknown_outcome == (mode == "uncertain")
    if mode == "invalid":
        assert sessions.calls == 0
    assert "private-transport-detail" not in json.dumps(result.as_dict())


def test_json_files_and_explicit_stdin_preserve_values(tmp_path: Path, monkeypatch) -> None:
    data = {"name": "Café", "nullable": None, "enabled": False, "items": [], "nested": {"key": 1.25}}
    file = tmp_path / "arguments.json"
    file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert load_arguments(str(file)) == data
    stream = io.StringIO(json.dumps(data))
    monkeypatch.setattr("sys.stdin", stream)
    assert load_arguments("-") == data and not stream.closed
    assert load_arguments(None) == {}


@pytest.mark.parametrize(
    "document",
    [
        "",
        "[]",
        '"secret"',
        "null",
        '{"secret":',
        '{"a":1,"a":2}',
        '{"nested":{"a":1,"a":2}}',
        '{"number":NaN}',
        '{"number":Infinity}',
        '{"number":-Infinity}',
        '{"number":1e400}',
        '{"a":1} trailing',
    ],
)
def test_bad_json_is_rejected_without_echoing_inputs(document, monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(document))
    with pytest.raises(ClientError) as caught:
        load_arguments("-")
    assert caught.value.code == ErrorCode.INVALID_ARGUMENTS and "secret" not in str(caught.value)


def test_file_errors_do_not_echo_paths_or_invalid_bytes(tmp_path: Path) -> None:
    file = tmp_path / "private-input.json"
    for bad_file in (file, tmp_path):
        with pytest.raises(ClientError) as caught:
            load_arguments(str(bad_file))
        assert "private-input" not in str(caught.value) and str(tmp_path) not in str(caught.value)
    file.write_bytes(b"\xff")
    with pytest.raises(ClientError):
        load_arguments(str(file))


@pytest.mark.parametrize(
    "status,code,unknown,expected",
    [
        (ResultStatus.COMPLETE, None, False, 0),
        (ResultStatus.ACCEPTED, None, False, 0),
        (ResultStatus.PENDING, None, False, 0),
        (ResultStatus.REQUIRES_BROWSER_AUTHORIZATION, None, False, 0),
        (ResultStatus.FAILED, ErrorCode.INVALID_ARGUMENTS, False, 2),
        (ResultStatus.FAILED, ErrorCode.AUTHENTICATION_REQUIRED, False, 3),
        (ResultStatus.FAILED, ErrorCode.INSUFFICIENT_PERMISSIONS, False, 4),
        (ResultStatus.FAILED, ErrorCode.PROVISIONING_ERROR, False, 5),
        (ResultStatus.PARTIAL_FAILURE, ErrorCode.INSUFFICIENT_PERMISSIONS, False, 6),
        (ResultStatus.PARTIAL_FAILURE, ErrorCode.INVALID_ARGUMENTS, False, 6),
        (ResultStatus.INCOMPLETE, None, False, 7),
        (ResultStatus.UNATTEMPTED, None, False, 7),
        (ResultStatus.OUTCOME_UNKNOWN, ErrorCode.OUTCOME_UNKNOWN, True, 7),
        (ResultStatus.PARTIAL_FAILURE, ErrorCode.PROVISIONING_ERROR, True, 7),
        (ResultStatus.FAILED, ErrorCode.PROVISIONING_TIMEOUT, False, 7),
    ],
)
def test_exit_precedence(status, code, unknown, expected) -> None:
    result = OperationResult(
        "replace_faq", status, error=ClientError(code, "Safe error.") if code else None, outcome_unknown=unknown
    )
    assert exit_status(result) == expected


def test_unknown_step_outcome_controls_exit_even_with_partial_status() -> None:
    result = OperationResult(
        "replace_faq", ResultStatus.PARTIAL_FAILURE, steps=(OperationStep("create", ResultStatus.OUTCOME_UNKNOWN),)
    )
    assert exit_status(result) == 7


@pytest.mark.parametrize("json_output", [False, True])
def test_output_preserves_result_and_escapes_terminal_controls(json_output, capsys) -> None:
    result = OperationResult(
        "create_agent",
        ResultStatus.ACCEPTED,
        resource_id=AGENT_ID,
        event_ids=(SKILL_ID,),
        data={"name": "Unsafe\x1b[31m\nName", "ready_for_calls": False},
        pending=True,
    )
    assert render(result, json_output=json_output) == 0
    captured = capsys.readouterr()
    assert "\x1b" not in captured.out + captured.err and "pending" in captured.err.lower()
    if json_output:
        assert json.loads(captured.out) == result.as_dict()
    else:
        assert AGENT_ID in captured.out and SKILL_ID in captured.out and "Status: accepted" in captured.out


def test_error_and_unknown_outcome_diagnostics_are_only_stderr(capsys) -> None:
    result = OperationResult(
        "go_live_agent",
        ResultStatus.OUTCOME_UNKNOWN,
        resource_id=AGENT_ID,
        error=ClientError(ErrorCode.OUTCOME_UNKNOWN, "Safe\x1b[31m message."),
    )
    assert render(result, json_output=True) == 7
    captured = capsys.readouterr()
    assert json.loads(captured.out) == result.as_dict() and "\x1b" not in captured.err
    assert "before another write" in captured.err


def install_test_command(monkeypatch, operation="get_agent") -> None:
    def parser():
        root = cli_main._Parser(prog="harmony")
        root.add_argument("--profile")
        root.add_argument("--json", action="store_true")
        command = root.add_subparsers(dest="command").add_parser("test-operation")
        cli_main.add_operation_arguments(command, operation)
        return root

    monkeypatch.setattr(cli_main, "_build_parser", parser)


def test_main_file_dispatch_renders_shared_result(monkeypatch, tmp_path: Path, capsys) -> None:
    install_test_command(monkeypatch)
    profile = Profile(name="unit", api_url="https://provisioning.unit.test")
    sessions = UserSessions(profile)
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path == f"/v1/agents/{AGENT_ID}"
        return httpx.Response(200, json={"agent_id": AGENT_ID, "name": "Example", "status": "ready"})

    def factory(selected, *, progress):
        assert selected == profile
        return OperationCommands(
            selected, sessions=sessions, api_transport=httpx.MockTransport(handler), progress=progress
        )

    monkeypatch.setattr(cli_commands, "OperationCommands", factory)
    monkeypatch.setattr(cli_main, "load_profile", lambda name: profile)
    file = tmp_path / "get.json"
    file.write_text(json.dumps({"agent_id": AGENT_ID}))
    assert cli_main.main(["--profile", "unit", "--json", "test-operation", "--file", str(file)]) == 0
    captured = capsys.readouterr()
    output = json.loads(captured.out)
    assert output["operation"] == "get_agent" and output["data"]["name"] == "Example"
    assert "Running Harmony operation" in captured.err and len(requests) == sessions.calls == 1


def test_main_bad_stdin_fails_before_session_access(monkeypatch, capsys) -> None:
    install_test_command(monkeypatch)
    monkeypatch.setattr(cli_main, "load_profile", lambda name: Profile())
    monkeypatch.setattr("sys.stdin", io.StringIO('{"private-input":'))

    def unexpected(*args, **kwargs):
        pytest.fail("Invalid JSON must not construct a session manager.")

    monkeypatch.setattr(cli_commands, "OperationCommands", unexpected)
    assert cli_main.main(["--json", "test-operation", "--file", "-"]) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out)["error"]["code"] == "invalid_arguments"
    assert "private-input" not in captured.out + captured.err


def test_command_registration_does_not_allow_private_operations() -> None:
    with pytest.raises(ValueError):
        cli_main.add_operation_arguments(argparse.ArgumentParser(), "allocate_phone_number")


@pytest.mark.parametrize("interrupted", [False, True])
def test_unexpected_write_interruption_is_conservative(monkeypatch, capsys, interrupted) -> None:
    install_test_command(monkeypatch, "go_live_agent")
    monkeypatch.setattr(cli_main, "load_profile", lambda name: Profile())

    async def fail(args, profile):
        if interrupted:
            raise KeyboardInterrupt()
        raise RuntimeError("private-library-detail")

    monkeypatch.setattr(cli_main, "_run", fail)
    assert cli_main.main(["--json", "test-operation"]) == (130 if interrupted else 7)
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["outcome_unknown"] is True and result["status"] == "outcome_unknown"
    assert "private-library-detail" not in captured.out + captured.err
