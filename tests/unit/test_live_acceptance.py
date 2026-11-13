"""Offline checks of the manual acceptance runners and their retained progress."""

import argparse
import asyncio
import importlib
import json
import runpy
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from harmony_client.contracts import load_contracts
from harmony_client.contracts.agent_definition import validate_agent_definition

LIVE = Path(__file__).parents[1] / "live-tests"


@pytest.fixture
def helpers(monkeypatch):
    monkeypatch.syspath_prepend(str(LIVE))
    return importlib.import_module("_agent_creation")


def options(tmp_path: Path):
    return argparse.Namespace(name="Acceptance Sample", profile="unit", output_dir=tmp_path, timeout=1)


def test_manual_modes_share_fictional_faqs_and_valid_public_arguments(helpers) -> None:
    fixture = helpers.definition("Acceptance Sample")
    assert len(fixture["faqs"]) == 30 and len(fixture["skills"]) == 2
    document = json.loads((LIVE / "fixtures/complete-agent.json").read_text())
    assert fixture["faqs"] == document["knowledge_base"]["create"]["faqs"]
    assert fixture["website"] == "https://example.invalid"
    assert fixture["agent"]["variables"]["business_name"] == "Example Services"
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
    assert len(keys) == len(set(keys)) == 6


def test_complete_fixture_has_two_narrow_lead_paths_and_30_distinct_faqs():
    fixture = cast(
        dict[str, Any], validate_agent_definition(json.loads((LIVE / "fixtures/complete-agent.json").read_text()))
    )
    skills = fixture["skills"]
    assert len(skills) == 2 and all(entry["create"]["skill_type"] == "LEAD_QUALIFICATION" for entry in skills)
    faqs = fixture["knowledge_base"]["create"]["faqs"]
    assert len(faqs) == len({item["question"] for item in faqs}) == 30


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
@pytest.mark.parametrize("complete", [False, True])
async def test_cli_runner_uses_command_subprocesses_for_login_creation_and_reads(
    helpers, tmp_path: Path, monkeypatch, profile, complete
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
        created = await invoke(
            "create_agent", {"definition": {"name": "Acceptance Sample"}} if complete else {"name": "Acceptance Sample"}
        )
        observed = await poll("get_agent", {"agent_id": "new-agent"}, lambda data: data.get("status") == "ready")
        return {"created": created, "observed": observed}

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(journal, "create", scenario)
    args = options(tmp_path)
    args.profile = profile
    result = await cli.run(args, journal)
    assert result["observed"]["status"] == "ready" and len(calls) == 3
    assert calls[0][0][-3:] == ("auth", "status", "--verify")
    assert calls[1][0][-4:] == ("agents", "create" if complete else "create-basic", "--file", "-")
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
            assert len(chunk_ids) == 30 and len(skill_ids) == 2 and ("observe", "list_faqs") in events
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
        assert result["faq_count"] == 30 and result["ready_for_calls"] is True
        assert result["phone_numbers"] == ["+15555550100"]
        assert events.count(("call", "go_live_agent")) == 1 and "completed_at" in json.loads(journal.path.read_text())


@pytest.mark.parametrize("partial", [False, True])
async def test_complete_live_mode_journals_results_and_verifies_readbacks_without_activation(
    helpers, tmp_path, partial
):
    args = options(tmp_path)
    args.complete = True
    journal = helpers.CreationRun(args, "offline-complete")
    calls = []
    resources = {
        "agent_id": "accepted-agent",
        "knowledge_base_id": "accepted-knowledge",
        "skills": [{"skill_id": f"skill-{i}", "input_index": i} for i in range(2)],
        "faqs": [{"chunk_id": str(uuid4()), "input_index": i} for i in range(30)],
    }

    async def invoke(operation, supplied):
        calls.append(operation)
        if operation == "find_agents":
            return {"ok": True, "data": {"data": {"items": [], "next_cursor": None}}}
        assert operation == "create_agent" and supplied["definition"]["agent"]["name"] == args.name
        return {
            "ok": not partial,
            "status": "partial_failure" if partial else "pending",
            "resources": resources,
            "configuration_submitted": not partial,
        }

    async def poll(operation, supplied, expected):
        if operation == "get_skill":
            i = int(supplied["skill_id"].rsplit("-", 1)[1])
            data = {"status": "ready", **journal.complete_definition["skills"][i]["create"]}
        elif operation == "list_faqs":
            data = {
                "items": [
                    {
                        "chunk_id": UUID(resources["faqs"][i]["chunk_id"]).hex,
                        "chunk_text": faq["question"],
                        "answer": faq["answer"],
                    }
                    for i, faq in enumerate(journal.complete_definition["knowledge_base"]["create"]["faqs"])
                ]
            }
            wrong = {"items": [{**item, "answer": "wrong"} for item in data["items"]]}
            assert not expected(wrong)
        else:
            data = {
                "name": args.name,
                "status": "ready",
                "knowledge_base_id": "accepted-knowledge",
                "skill_ids": ["skill-0", "skill-1"],
            }
        assert expected(data)
        return data

    if partial:
        with pytest.raises(RuntimeError, match="retained"):
            await journal.create(invoke, poll)
    else:
        result = await journal.create(invoke, poll)
        assert result["faq_count"] == 30 and result["activation_requested"] is False
        assert "phone_numbers" not in result
    saved = json.loads(journal.path.read_text())
    assert saved["resources"] == resources and saved["configuration_submitted"] == (not partial)
    assert len(saved["faq_sources"]) == 30 and (journal.directory / "definition.json").exists()
    assert calls == ["find_agents", "create_agent"]
