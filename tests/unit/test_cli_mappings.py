"""Public terminal mappings and argument forwarding through the shared core."""

import io
import json
from importlib import import_module
from pathlib import Path

import httpx
import pytest

from harmony_client.cli.commands import CLI_COMMANDS, OperationCommands
from harmony_client.config import Profile
from harmony_client.registry import PUBLIC_TOOLS_BY_NAME
from harmony_client.results import OperationResult, ResultStatus

from .helpers import AGENT_ID, SKILL_ID, UserSessions

cli_main = import_module("harmony_client.cli.main")
cli_commands = import_module("harmony_client.cli.commands")

CASES = [
    ("agents types", [], "describe_agent_types", {}),
    ("agents get", [AGENT_ID], "get_agent", {"agent_id": AGENT_ID}),
    (
        "agents create-basic",
        ["--name", "Sample", "--voice", "bw/jane.wav", "--greeting", "Hello"],
        "create_agent",
        {"name": "Sample", "voice": "bw/jane.wav", "greeting": "Hello"},
    ),
    (
        "agents route",
        [AGENT_ID, "--endpoint-id", "+15555550100"],
        "route_calls_to_agent",
        {"agent_id": AGENT_ID, "endpoint_id": "+15555550100"},
    ),
    (
        "agents skills add",
        [
            "--agent-id",
            AGENT_ID,
            "--skill-name",
            "Intake",
            "--description",
            "Collect requests",
            "--skill-type",
            "LEAD_QUALIFICATION",
            "--integration-config",
            '{"schema_version":1}',
        ],
        "add_agent_skill",
        {
            "agent_id": AGENT_ID,
            "skill_name": "Intake",
            "description": "Collect requests",
            "skill_type": "LEAD_QUALIFICATION",
            "integration_config": {"schema_version": 1},
        },
    ),
    ("agents find", ["--limit", "7", "--cursor", "page-2"], "find_agents", {"limit": 7, "cursor": "page-2"}),
    (
        "agents update",
        [AGENT_ID, "--name", "Renamed", "--no-recording-enabled"],
        "update_agent",
        {"agent_id": AGENT_ID, "name": "Renamed", "recording_enabled": False},
    ),
    ("agents go-live", [AGENT_ID, "--area-code", "919"], "go_live_agent", {"agent_id": AGENT_ID, "area_code": "919"}),
    ("agents pause", [AGENT_ID], "pause_agent", {"agent_id": AGENT_ID}),
    (
        "agents retire",
        [AGENT_ID, "--phone-number", "+15555550100"],
        "retire_agent",
        {"agent_id": AGENT_ID, "phone_number": "+15555550100"},
    ),
    ("skills get", [SKILL_ID], "get_skill", {"skill_id": SKILL_ID}),
    ("skills schema", ["LEAD_QUALIFICATION"], "describe_skill_configuration", {"skill_type": "LEAD_QUALIFICATION"}),
    ("skills update", [SKILL_ID, "--tags", "[]"], "update_skill", {"skill_id": SKILL_ID, "tags": []}),
    (
        "skills find",
        ["--tags", '[{"key":"team","value":"sales"}]'],
        "find_skills",
        {"tags": [{"key": "team", "value": "sales"}]},
    ),
    ("knowledge create", ["--name", "Company FAQ"], "create_knowledge_base", {"name": "Company FAQ"}),
    ("knowledge get", [AGENT_ID], "get_knowledge_base", {"knowledge_base_id": AGENT_ID}),
    ("knowledge find", [], "find_knowledge_bases", {}),
    ("faqs list", [AGENT_ID, "--limit", "20"], "list_faqs", {"knowledge_base_id": AGENT_ID, "limit": 20}),
    (
        "faqs remove",
        ["chunk-1", "--knowledge-base-id", AGENT_ID],
        "remove_faq",
        {"knowledge_base_id": AGENT_ID, "chunk_id": "chunk-1"},
    ),
    (
        "faqs add",
        [AGENT_ID, "--question", "Q?", "--answer", "A."],
        "add_faq",
        {"knowledge_base_id": AGENT_ID, "question": "Q?", "answer": "A."},
    ),
    (
        "faqs replace",
        ["chunk-1", "--knowledge-base-id", AGENT_ID, "--question", "Q?", "--answer", "A."],
        "replace_faq",
        {"knowledge_base_id": AGENT_ID, "chunk_id": "chunk-1", "question": "Q?", "answer": "A."},
    ),
    ("connections list", ["--limit", "3"], "list_connections", {"limit": 3}),
    ("calendars list", [SKILL_ID], "list_calendars", {"credential_id": SKILL_ID}),
    ("calendars connect", ["google"], "connect_calendar", {"provider": "google"}),
    ("routes list", ["--cursor", "next"], "list_call_routes", {"cursor": "next"}),
    (
        "calls find",
        ["--from-number", "+15555550100", "--direction", "inbound"],
        "find_calls",
        {"from_number": "+15555550100", "direction": "inbound"},
    ),
    (
        "calls recordings",
        ["--call-sids", '["call-a","call-b"]', "--verify", "--expires-in", "60"],
        "get_call_recordings",
        {"call_sids": ["call-a", "call-b"], "verify": True, "expires_in": 60},
    ),
    (
        "calls inspect",
        ["call-a", "--no-include-events", "--no-include-lead"],
        "inspect_call",
        {"call_sid": "call-a", "include_events": False, "include_lead": False},
    ),
    (
        "calls analytics",
        ["--granularity", "week", "--no-include-top-callers", "--top-callers-limit", "5"],
        "get_call_analytics",
        {"granularity": "week", "include_top_callers": False, "top_callers_limit": 5},
    ),
    (
        "calls feedback set",
        ["call-a", "--rating", "null", "--categories", "[]"],
        "set_call_feedback",
        {"call_sid": "call-a", "rating": None, "categories": []},
    ),
    (
        "leads find",
        ["--agent-id", AGENT_ID, "--start-date", "2026-10-01", "--end-date", "2026-10-27"],
        "find_leads",
        {"agent_id": AGENT_ID, "start_date": "2026-10-01", "end_date": "2026-10-27"},
    ),
    ("leads reviewed set", ["call-a", "--no-reviewed"], "set_lead_reviewed", {"call_sid": "call-a", "reviewed": False}),
]


def capture_dispatch(monkeypatch):
    captured = []
    profiles = []

    def load(name):
        profiles.append(name)
        return Profile(name="unit")

    class CaptureCommands:
        def __init__(self, profile, *, progress):
            self.progress = progress

        async def run(self, operation, arguments):
            captured.append((operation, arguments))
            self.progress("Dispatching operation")
            return OperationResult(operation, ResultStatus.COMPLETE, data=arguments)

    monkeypatch.setattr(cli_main, "load_profile", load)
    monkeypatch.setattr(cli_commands, "OperationCommands", CaptureCommands)
    return captured, profiles


def test_command_inventory_matches_all_public_operations_once() -> None:
    assert len(CLI_COMMANDS) == 32
    assert {spec.operation for spec in CLI_COMMANDS} == set(PUBLIC_TOOLS_BY_NAME)
    assert len({spec.path for spec in CLI_COMMANDS}) == 32
    assert {tuple(path.split()) for path, _, _, _ in CASES} == {spec.path for spec in CLI_COMMANDS}


@pytest.mark.parametrize("path,options,operation,arguments", CASES, ids=[case[0] for case in CASES])
def test_every_command_forwards_only_explicit_arguments(
    path, options, operation, arguments, monkeypatch, capsys
) -> None:
    captured, _ = capture_dispatch(monkeypatch)
    assert cli_main.main([*path.split(), *options, "--json"]) == 0
    assert captured == [(operation, arguments)]
    output = capsys.readouterr()
    assert json.loads(output.out)["operation"] == operation and "Dispatching operation" in output.err


@pytest.mark.parametrize(
    "argv",
    [
        ["--profile", "unit", "--json", "agents", "skills", "add"],
        ["agents", "--profile", "unit", "--json", "skills", "add"],
        ["agents", "skills", "--profile", "unit", "--json", "add"],
        ["agents", "skills", "add", "--profile", "unit", "--json"],
    ],
)
def test_common_options_work_at_every_command_depth(argv, monkeypatch, capsys) -> None:
    captured, profiles = capture_dispatch(monkeypatch)
    assert cli_main.main(argv) == 0
    assert profiles == ["unit"] and captured == [("add_agent_skill", {})]
    assert json.loads(capsys.readouterr().out)["operation"] == "add_agent_skill"


@pytest.mark.parametrize(
    "path",
    [
        ("agents", "create-basic"),
        ("agents", "create"),
        ("agents", "update"),
        ("agents", "skills", "add"),
        ("calls", "feedback", "set"),
    ],
)
def test_representative_business_help_is_offline(path, monkeypatch, capsys) -> None:
    def unexpected(name):
        pytest.fail("Help must not load profiles or credentials.")

    monkeypatch.setattr(cli_main, "load_profile", unexpected)
    with pytest.raises(SystemExit) as caught:
        cli_main.main([*path, "--help"])
    output = capsys.readouterr().out
    assert caught.value.code == 0 and "--file" in output
    if path in {("agents", "create-basic"), ("agents", "create"), ("agents", "update")}:
        assert all(f"variables.{key}" in output for key in ("agent_role", "business_name", "business_description"))


@pytest.mark.parametrize("path", [["agents"], ["agents", "skills"], ["calls", "feedback"]])
def test_bare_groups_print_help_without_configuration(path, monkeypatch, capsys) -> None:
    def unexpected(name):
        pytest.fail("Incomplete groups must show help without configuration access.")

    monkeypatch.setattr(cli_main, "load_profile", unexpected)
    assert cli_main.main(path) == 0 and "usage:" in capsys.readouterr().out


@pytest.mark.parametrize(
    "options",
    [
        ["--agent-id", SKILL_ID],
        [AGENT_ID],
    ],
)
def test_file_conflicts_are_rejected_before_dispatch(options, monkeypatch, capsys) -> None:
    captured, _ = capture_dispatch(monkeypatch)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"agent_id": AGENT_ID})))
    assert cli_main.main(["agents", "get", *options, "--file", "-", "--json"]) == 2
    output = capsys.readouterr()
    assert captured == [] and "duplicate_input" in output.out
    assert AGENT_ID not in output.out + output.err and SKILL_ID not in output.out + output.err


def test_positional_and_flag_duplicate_is_rejected(monkeypatch, capsys) -> None:
    captured, _ = capture_dispatch(monkeypatch)
    assert cli_main.main(["agents", "get", AGENT_ID, "--agent-id", SKILL_ID, "--json"]) == 2
    assert not captured and "duplicate_input" in capsys.readouterr().out


def test_json_document_and_flags_preserve_null_false_and_empty_lists(monkeypatch, capsys, tmp_path: Path) -> None:
    captured, _ = capture_dispatch(monkeypatch)
    patch = {
        "knowledge_base_id": None,
        "recording_enabled": False,
        "skill_ids": [],
        "variables": {},
        "greeting_after_disclosure": "",
    }
    file = tmp_path / "patch.json"
    file.write_text(json.dumps(patch))
    assert cli_main.main(["agents", "update", AGENT_ID, "--file", str(file), "--name", "Renamed", "--json"]) == 0
    assert captured == [("update_agent", {"agent_id": AGENT_ID, "name": "Renamed", **patch})]
    capsys.readouterr()


@pytest.mark.parametrize(
    "argv",
    [
        ["agents", "create"],
        ["skills", "delete", SKILL_ID],
        ["tools", "run", "list_agents"],
        ["agents", "route", AGENT_ID, "--processing-config-id", SKILL_ID],
        ["agents", "get", "--token", "private-token"],
        ["routes", "list", "--limit", "private-number"],
        ["skills", "update", SKILL_ID, "--tags", '{"private-key":NaN}'],
    ],
)
def test_unimplemented_private_and_bad_options_are_rejected_without_echo(argv, monkeypatch, capsys) -> None:
    def unexpected(name):
        pytest.fail("Usage errors must not load configuration.")

    monkeypatch.setattr(cli_main, "load_profile", unexpected)
    with pytest.raises(SystemExit) as caught:
        cli_main.main(argv)
    assert caught.value.code == 2
    output = capsys.readouterr()
    assert not output.out and "private-" not in output.err


@pytest.mark.parametrize("rating", ["up", "down", "null"])
def test_feedback_rating_values_and_explicit_reviewed(monkeypatch, capsys, rating) -> None:
    captured, _ = capture_dispatch(monkeypatch)
    assert cli_main.main(["calls", "feedback", "set", "call-a", "--rating", rating, "--json"]) == 0
    assert captured == [("set_call_feedback", {"call_sid": "call-a", "rating": None if rating == "null" else rating})]
    capsys.readouterr()
    assert cli_main.main(["leads", "reviewed", "set", "call-a", "--reviewed", "--json"]) == 0
    assert captured[-1] == ("set_lead_reviewed", {"call_sid": "call-a", "reviewed": True})
    capsys.readouterr()


def install_transport(monkeypatch, handler):
    profile = Profile(name="unit", api_url="https://provisioning.unit.test", api_prefix="/custom/v1")
    sessions = UserSessions(profile)

    def factory(selected, *, progress):
        return OperationCommands(
            selected, sessions=sessions, api_transport=httpx.MockTransport(handler), progress=progress
        )

    monkeypatch.setattr(cli_commands, "OperationCommands", factory)
    monkeypatch.setattr(cli_main, "load_profile", lambda name: profile)
    return sessions


def test_real_update_command_uses_one_patch_with_omitted_fields_preserved(monkeypatch, capsys) -> None:
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "PATCH" and request.url.path == f"/custom/v1/agents/{AGENT_ID}"
        assert json.loads(request.content) == {"recording_enabled": False, "skill_ids": []}
        return httpx.Response(202, json={"resource_id": AGENT_ID, "event_id": "patch-event", "status": "pending"})

    install_transport(monkeypatch, handler)
    assert cli_main.main(["agents", "update", AGENT_ID, "--no-recording-enabled", "--skill-ids", "[]", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(requests) == 1 and result["pending"] and result["event_ids"] == ["patch-event"]


def test_real_go_live_command_does_not_retry_uncertain_allocation(monkeypatch, capsys) -> None:
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "POST" and request.url.path == "/custom/v1/endpoints/allocate"
        raise httpx.ReadTimeout("private-detail", request=request)

    install_transport(monkeypatch, handler)
    assert cli_main.main(["agents", "go-live", AGENT_ID, "--json"]) == 7
    result = json.loads(capsys.readouterr().out)
    assert result["outcome_unknown"] and len(requests) == 1


def test_missing_required_fields_use_shared_validation_before_auth(monkeypatch, capsys) -> None:
    def unexpected(request):
        pytest.fail("Missing required fields must not reach HTTP.")

    sessions = install_transport(monkeypatch, unexpected)
    assert cli_main.main(["agents", "get", "--json"]) == 2
    assert sessions.calls == 0
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_arguments"
