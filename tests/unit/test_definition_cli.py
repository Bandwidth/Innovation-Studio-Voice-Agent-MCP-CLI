"""Offline definition validation and explicit online-preflight CLI routing."""

import io
import json
from importlib import import_module
from pathlib import Path

import pytest

from harmony_client.config import Profile
from harmony_client.results import OperationResult, ResultStatus

cli = import_module("harmony_client.cli.main")
commands = import_module("harmony_client.cli.commands")
EXAMPLE = Path(__file__).parents[2] / "examples" / "jenny.json"


@pytest.fixture
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Offline validation must not access configuration, sessions, or APIs.")

    monkeypatch.setattr(cli, "load_profile", unexpected)
    monkeypatch.setattr(commands, "SessionManager", unexpected)
    monkeypatch.setattr(commands, "ProvisioningClient", unexpected)


@pytest.mark.parametrize("stdin", [False, True])
def test_offline_validation_accepts_a_file_or_stdin_without_auth(stdin, offline, monkeypatch, capsys):
    if stdin:
        monkeypatch.setattr("sys.stdin", io.StringIO(EXAMPLE.read_text()))
    assert (
        cli.main(["agents", "validate", "--file", "-" if stdin else str(EXAMPLE), "--profile", "unknown", "--json"])
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and result["configuration_submitted"] is False
    assert result["data"] == {
        "valid": True,
        "online": False,
        "summary": {"new_skills": 2, "existing_skills": 0, "knowledge_base": "create", "new_faqs": 3},
    }
    assert "integration_config" not in json.dumps(result)


def test_definition_schema_is_available_offline_without_expanding_tool_catalog(offline, capsys):
    assert cli.main(["schema", "agent-definition", "--json"]) == 0
    schema = json.loads(capsys.readouterr().out)["data"]["input_schema"]
    assert schema["properties"]["schema_version"]["const"] == 1
    assert cli.main(["tools", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["count"] == 32


@pytest.mark.parametrize("online", [False, True])
def test_invalid_document_stops_before_profile_or_auth_even_online(online, offline, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO('{"schema_version":1,"agent":{"name":"private-input"}}'))
    argv = ["agents", "validate", "--file", "-", "--json", *(["--online"] if online else [])]
    assert cli.main(argv) == 2
    output = capsys.readouterr()
    body = json.loads(output.out)
    assert body["operation"] == "agents validate" and body["error"]["code"] == "invalid_arguments"
    assert "private-input" not in output.out + output.err


def test_online_flag_explicitly_selects_profile_and_preflight(monkeypatch, capsys):
    profile = Profile(name="unit")
    selected = []

    def load(name):
        assert name == "unit"
        return profile

    async def preflight(self, document):
        selected.append((self._profile, document))
        return OperationResult(
            "agents validate",
            ResultStatus.COMPLETE,
            data={"valid": True, "online": True},
            configuration_submitted=False,
        )

    monkeypatch.setattr(cli, "load_profile", load)
    monkeypatch.setattr(commands.DefinitionCommands, "preflight", preflight)
    assert cli.main(["agents", "validate", "--file", str(EXAMPLE), "--online", "--profile", "unit", "--json"]) == 0
    assert selected == [(profile, json.loads(EXAMPLE.read_text()))]
    assert json.loads(capsys.readouterr().out)["data"]["online"] is True


def test_validate_help_remains_offline(offline, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["agents", "validate", "--help"])
    assert caught.value.code == 0 and "--online" in capsys.readouterr().out
