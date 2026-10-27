"""Offline checks of the manual acceptance runners and their retained progress."""

import argparse
import asyncio
import importlib
import json
import runpy
from pathlib import Path
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from harmony_client.contracts import load_contracts

LIVE = Path(__file__).parents[1] / "live-tests"


@pytest.fixture
def helpers(monkeypatch):
    monkeypatch.syspath_prepend(str(LIVE))
    return importlib.import_module("_agent_creation")


def options(tmp_path: Path):
    return argparse.Namespace(name="Acceptance Sample", profile="unit", output_dir=tmp_path, timeout=1)


def test_fixture_preserves_the_original_scenario_and_valid_public_arguments(helpers) -> None:
    fixture = helpers.definition("Acceptance Sample")
    assert len(fixture["faqs"]) == 24 and len(fixture["skills"]) == 2
    assert all(faq["source"].startswith("https://yourairexperts.com/") for faq in fixture["faqs"])
    schemas = load_contracts()["tools"]
    for operation, arguments in [
        ("create_agent", fixture["agent"]),
        *[("add_agent_skill", {**skill, "agent_id": str(uuid4())}) for skill in fixture["skills"]],
        *[
            ("add_faq", {"knowledge_base_id": str(uuid4()), "question": faq["question"], "answer": faq["answer"]})
            for faq in fixture["faqs"]
        ],
    ]:
        Draft202012Validator(schemas[operation]["input_schema"], format_checker=FormatChecker()).validate(arguments)
    keys = [
        item["key"]
        for skill in fixture["skills"]
        for item in skill["integration_config"]["information_gathering"]["items"]
    ]
    assert len(keys) == len(set(keys)) == 12


@pytest.mark.parametrize("script", ["test_shared_interface.py", "test_cli_interface.py"])
def test_importing_manual_runners_does_not_log_in_or_mutate(script, helpers, monkeypatch) -> None:
    def unexpected(*args, **kwargs):
        pytest.fail("Importing an acceptance script must not start any work.")

    monkeypatch.setattr("harmony_client.config.load_profile", unexpected)
    monkeypatch.setattr("harmony_client.api.client.ProvisioningClient", unexpected)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", unexpected)
    namespace = runpy.run_path(str(LIVE / script), run_name="acceptance_import_check")
    assert callable(namespace["main"])


async def test_duplicate_name_stops_before_creating_resources(helpers, tmp_path: Path) -> None:
    run = helpers.CreationRun(options(tmp_path), "offline")
    operations = []

    async def invoke(operation, arguments):
        operations.append(operation)
        return {
            "ok": True,
            "status": "complete",
            "data": {"data": {"items": [{"name": "Acceptance Sample"}], "next_cursor": None}},
        }

    async def poll(*args):
        pytest.fail("Duplicate detection must not start projection polling.")

    with pytest.raises(RuntimeError, match="exists"):
        await run.create(invoke, poll)
    assert operations == ["find_agents"] and run.data["resources"] == {}


async def test_interrupted_write_is_journaled_without_retry(helpers, tmp_path: Path) -> None:
    run = helpers.CreationRun(options(tmp_path), "offline")
    run.data["resources"]["agent_id"] = "retained-agent"
    calls = []

    async def invoke(operation, arguments):
        calls.append(operation)
        raise TimeoutError()

    with pytest.raises(TimeoutError):
        await run.call(invoke, "go_live_agent", {"agent_id": "retained-agent"})
    data = json.loads(run.path.read_text())
    assert calls == ["go_live_agent"] and data["resources"]["agent_id"] == "retained-agent"
    assert data["steps"][-1]["outcome_unknown"] is True and data["steps"][-1]["state"] == "interrupted"


@pytest.mark.parametrize("profile", [None, "unit"])
async def test_cli_runner_uses_command_subprocesses_for_login_creation_and_reads(
    helpers, tmp_path: Path, monkeypatch, profile
) -> None:
    cli = importlib.import_module("test_cli_interface")
    journal = helpers.CreationRun(options(tmp_path), "cli")
    calls = []

    class Process:
        returncode = 0

        def __init__(self, argv):
            self.argv = argv

        async def communicate(self, stdin):
            calls.append((self.argv, json.loads(stdin) if stdin else None))
            if "auth" in self.argv:
                data = {"profile": "unit", "api_verified": True}
            elif "create-basic" in self.argv:
                data = {"agent_id": "new-agent"}
            else:
                data = {"status": "ready"}
            return json.dumps({"ok": True, "status": "complete", "data": data}).encode(), b""

    async def spawn(*argv, **kwargs):
        return Process(argv)

    async def scenario(invoke, poll):
        created = await invoke("create_agent", {"name": "Acceptance Sample"})
        observed = await poll("get_agent", {"agent_id": "new-agent"}, lambda data: data.get("status") == "ready")
        return {"created": created, "observed": observed}

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(journal, "create", scenario)
    args = options(tmp_path)
    args.profile = profile
    result = await cli.run(args, journal)
    assert result["observed"]["status"] == "ready" and len(calls) == 3
    assert calls[0][0][-3:] == ("auth", "status", "--verify")
    assert calls[1][0][-4:] == ("agents", "create-basic", "--file", "-")
    assert calls[2][0][-4:] == ("agents", "get", "--file", "-")
    assert calls[1][1] == {"name": "Acceptance Sample"} and calls[2][1] == {"agent_id": "new-agent"}
    assert all("--profile" in argv and "--json" in argv and "harmony_client" in argv for argv, _ in calls[1:])
    assert ("--profile" in calls[0][0]) == (profile is not None)


@pytest.mark.parametrize("fail_faq", [False, True])
async def test_creation_observes_dependencies_and_retains_partial_progress(helpers, tmp_path: Path, fail_faq) -> None:
    journal = helpers.CreationRun(options(tmp_path), "offline")
    skill_ids = []
    chunk_ids = []
    events = []
    allocated = False

    async def invoke(operation, supplied):
        nonlocal allocated
        events.append(("call", operation))
        result = {"ok": True, "status": "accepted", "data": {}}
        if operation == "find_agents":
            result["data"] = {"data": {"items": [], "next_cursor": None}}
        elif operation in {"create_knowledge_base", "create_agent"}:
            result["resource_id"] = str(uuid4())
        elif operation == "add_agent_skill":
            if skill_ids:
                previous = max(index for index, event in enumerate(events[:-1]) if event == ("call", operation))
                assert ("observe", "get_skill") in events[previous + 1 :]
                assert ("observe", "get_agent") in events[previous + 1 :]
            skill_ids.append(str(uuid4()))
            result["resource_id"] = skill_ids[-1]
        elif operation == "add_faq":
            if fail_faq and len(chunk_ids) == 3:
                return {
                    "ok": False,
                    "status": "outcome_unknown",
                    "outcome_unknown": True,
                    "resource_id": "uncertain-faq",
                }
            chunk_ids.append(uuid4().hex)
            result["resource_id"] = chunk_ids[-1]
        elif operation == "go_live_agent":
            assert len(chunk_ids) == 24 and len(skill_ids) == 2 and ("observe", "list_faqs") in events
            allocated = True
        return result

    async def poll(operation, supplied, expected):
        events.append(("observe", operation))
        data = {
            "status": "ready",
            "skill_ids": skill_ids[:],
            "fully_configured": True,
            "knowledge_base_id": journal.data["resources"].get("knowledge_base_id"),
            "ready_for_calls": allocated,
            "endpoint_ids": ["+15555550100"] if allocated else [],
            "items": [{"chunk_id": chunk_id} for chunk_id in chunk_ids],
        }
        assert expected(data)
        return data

    if fail_faq:
        with pytest.raises(RuntimeError):
            await journal.create(invoke, poll)
        persisted = json.loads(journal.path.read_text())
        assert not allocated and persisted["resources"]["agent_id"] and len(persisted["resources"]["skill_ids"]) == 2
        assert len(persisted["resources"]["chunk_ids"]) == 3
        assert persisted["steps"][-1]["result"]["resource_id"] == "uncertain-faq"
        assert events[-1] == ("call", "add_faq")
    else:
        result = await journal.create(invoke, poll)
        assert result["faq_count"] == 24 and result["ready_for_calls"] is True
        assert result["phone_numbers"] == ["+15555550100"]
        assert events.count(("call", "go_live_agent")) == 1 and "completed_at" in json.loads(journal.path.read_text())
