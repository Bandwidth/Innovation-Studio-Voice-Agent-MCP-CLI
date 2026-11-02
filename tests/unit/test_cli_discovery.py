"""Offline public inventory/schema discovery without configuration or credentials."""

import json
from importlib import import_module

import pytest

from harmony_client.cli.commands import CLI_COMMANDS, DiscoveryCommands
from harmony_client.contracts.agent_definition import public_input_schema
from harmony_client.registry import PUBLIC_TOOLS_BY_NAME

cli_main = import_module("harmony_client.cli.main")
cli_commands = import_module("harmony_client.cli.commands")


@pytest.fixture
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Discovery must not load a profile, session, or HTTP client.")

    monkeypatch.setattr(cli_main, "load_profile", unexpected)
    monkeypatch.setattr(cli_commands, "SessionManager", unexpected)
    monkeypatch.setattr(cli_commands, "ProvisioningClient", unexpected)


def test_inventory_exposes_only_the_32_tools_with_their_cli_paths(offline, capsys) -> None:
    assert cli_main.main(["tools", "list", "--json"]) == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["ok"] and result["data"]["count"] == 32 and not output.err
    tools = {tool["name"]: tool for tool in result["data"]["tools"]}
    assert set(tools) == set(PUBLIC_TOOLS_BY_NAME)
    for command in CLI_COMMANDS:
        item = tools[command.operation]
        spec = PUBLIC_TOOLS_BY_NAME[command.operation]
        assert item["cli_command"] == ["harmony", *command.path]
        assert item["required_permissions"] == list(spec.required_permissions)
        assert item["annotations"] == spec.annotations.as_dict()
        assert "operation" not in item and "workflow" not in item and "input_schema" not in item


def test_readable_inventory_lists_commands_and_permissions(offline, capsys) -> None:
    assert cli_main.main(["tools", "list"]) == 0
    output = capsys.readouterr()
    assert "harmony agents create-basic" in output.out and "harmony:write" in output.out
    assert len(output.out.splitlines()) == 33 and not output.err


def test_offline_inventory_explains_agent_variables(offline, capsys):
    assert cli_main.main(["tools", "list", "--json"]) == 0
    tools = {tool["name"]: tool for tool in json.loads(capsys.readouterr().out)["data"]["tools"]}
    for name in ("create_agent", "update_agent", "describe_agent_types"):
        description = tools[name]["description"]
        assert all(f"variables.{key}" in description for key in ("agent_role", "business_name", "business_description"))
    assert "definition.agent.variables" in tools["create_agent"]["description"]


@pytest.mark.parametrize("command", ["create", "create-basic", "update"])
def test_agent_command_help_explains_variable_conventions(offline, capsys, command):
    with pytest.raises(SystemExit) as caught:
        cli_main.main(["agents", command, "--help"])
    assert caught.value.code == 0
    output = capsys.readouterr().out
    assert all(f"variables.{key}" in output for key in ("agent_role", "business_name", "business_description"))


@pytest.mark.parametrize(
    "argv",
    [
        ["--profile", "unknown", "--json", "tools", "list"],
        ["tools", "--json", "list", "--profile", "unknown"],
        ["tools", "list", "--profile", "unknown", "--json"],
    ],
)
def test_discovery_ignores_profile_selection_and_never_authenticates(argv, offline, capsys) -> None:
    assert cli_main.main(argv) == 0 and json.loads(capsys.readouterr().out)["ok"]


@pytest.mark.parametrize("name", list(PUBLIC_TOOLS_BY_NAME))
def test_each_public_schema_matches_the_bundle_and_is_self_contained(name, offline, capsys) -> None:
    assert cli_main.main(["schema", name, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["data"] == {"tool": name, "input_schema": public_input_schema(name)}
    assert result["ok"]


def test_default_schema_output_is_exportable_json(offline, capsys) -> None:
    assert cli_main.main(["schema", "create_agent"]) == 0
    output = capsys.readouterr()
    schema = json.loads(output.out)
    assert schema == public_input_schema("create_agent")
    assert "processing_config_id" not in schema["properties"] and not output.err


@pytest.mark.parametrize("name", ["list_agents", "delete_skill", "private\x1btool"])
def test_private_unknown_schema_names_return_safe_errors(name, offline, capsys) -> None:
    assert cli_main.main(["schema", name, "--json"]) == 2
    output = capsys.readouterr()
    assert json.loads(output.out)["error"]["code"] == "unknown_tool"
    assert name not in output.out + output.err and "\x1b" not in output.err


@pytest.mark.parametrize("argv", [["tools"], ["tools", "--help"], ["tools", "list", "--help"], ["schema", "--help"]])
def test_discovery_help_is_offline(argv, offline, capsys) -> None:
    if argv == ["tools"]:
        assert cli_main.main(argv) == 0
    else:
        with pytest.raises(SystemExit) as caught:
            cli_main.main(argv)
        assert caught.value.code == 0
    assert "usage:" in capsys.readouterr().out


def test_unknown_discovery_command_is_not_dispatched() -> None:
    result = DiscoveryCommands().run("raw request")
    assert not result.ok and result.error is not None
