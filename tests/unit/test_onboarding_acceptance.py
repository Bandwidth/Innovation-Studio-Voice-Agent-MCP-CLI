"""Complete onboarding and ordinary-tool recovery through CLI and MCP."""

import asyncio
import io
import json
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from importlib import import_module
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from mcp import Client

from harmony_client.cli.commands import CLI_COMMANDS, OperationCommands
from harmony_client.mcp.server import create_server

from .helpers import AGENT_ID, SKILL_ID, make_context
from .test_complete_creation import KB_ID, Stack

FIXTURE = Path(__file__).parents[1] / "live-tests/fixtures/complete-agent.json"
SURFACES = ["cli", "mcp-legacy", "mcp-auto"]
cli = import_module("harmony_client.cli.main")
commands = import_module("harmony_client.cli.commands")


def document():
    return json.loads(FIXTURE.read_text())


class Account(Stack):
    def __init__(self):
        super().__init__()
        self.index_delay = 0
        self.lose_faq_response = False

    def __call__(self, request):
        path = request.url.path
        if request.method == "GET" and path.endswith("/faqs"):
            self.requests.append(request)
            visible = [] if self.index_delay else self.faqs
            self.index_delay = max(0, self.index_delay - 1)
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "chunk_id": UUID(faq["id"]).hex if faq["id"] != "shared-faq" else faq["id"],
                            "chunk_text": faq["question"],
                            "answer": faq["answer"],
                        }
                        for faq in visible
                    ],
                    "next_cursor": None,
                },
            )
        if request.method == "GET" and "/skills/" in path and not path.endswith("/validate"):
            self.requests.append(request)
            skill_id = path.rsplit("/", 1)[1]
            skill = next((item for item in self.skills if item["id"] == skill_id), None)
            if skill is None and skill_id == SKILL_ID:
                skill = {"id": SKILL_ID, **document()["skills"][0]["create"]}
            return httpx.Response(200, json={**skill, "status": "ready"}) if skill else httpx.Response(404, json={})
        lose = request.method == "POST" and path.endswith("/chunks") and self.lose_faq_response and len(self.faqs) == 10
        response = super().__call__(request)
        if lose:
            self.lose_faq_response = False
            raise httpx.ReadTimeout("controlled lost response", request=request)
        return response


@asynccontextmanager
async def surface(name, account, monkeypatch, capsys, *, write_only=False):
    client, _, sessions = make_context(account)
    if write_only:
        sessions.principal = replace(sessions.principal, permissions=frozenset({"harmony:write"}))
    if name == "cli":
        monkeypatch.setattr(cli, "load_profile", lambda name: client.profile)
        monkeypatch.setattr(
            commands,
            "OperationCommands",
            lambda profile, **options: OperationCommands(
                profile, sessions=sessions, api_transport=httpx.MockTransport(account), **options
            ),
        )
        paths = {spec.operation: spec.path for spec in CLI_COMMANDS}

        async def invoke(operation, supplied):
            complete = operation == "create_agent" and "definition" in supplied
            path = ("agents", "create") if complete else paths[operation]
            monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(supplied["definition"] if complete else supplied)))
            code = await asyncio.to_thread(cli.main, [*path, "--file", "-", "--json"])
            output = capsys.readouterr()
            result = json.loads(output.out)
            assert (code == 0) == result["ok"]
            assert "controlled-user-token" not in output.out + output.err
            return result

        yield invoke
    else:
        server = create_server(client.profile, sessions=sessions, api_transport=httpx.MockTransport(account))
        async with Client(server, mode=name.removeprefix("mcp-"), cache=None) as connection:
            catalog = await connection.list_tools()
            if not write_only:
                assert len(catalog.tools) == 32

            async def invoke(operation, supplied):
                result = await connection.call_tool(operation, supplied)
                body = result.structured_content
                assert result.is_error == (not body["ok"])
                assert "controlled-user-token" not in json.dumps(body)
                return body

            yield invoke


async def verify(invoke, supplied, agent_id, knowledge_id, skill_ids, *, known_faq_ids=()):
    agent = (await invoke("get_agent", {"agent_id": agent_id}))["data"]
    assert agent["name"] == supplied["agent"]["name"] and agent["knowledge_base_id"] == knowledge_id
    assert set(agent["skill_ids"]) == set(skill_ids) and not agent.get("endpoint_ids")
    for skill_id, entry in zip(skill_ids, supplied["skills"], strict=True):
        skill = (await invoke("get_skill", {"skill_id": skill_id}))["data"]
        assert skill["status"] == "ready" and skill["skill_type"] == "LEAD_QUALIFICATION"
        assert all(skill[key] == value for key, value in entry["create"].items())
    faqs = (await invoke("list_faqs", {"knowledge_base_id": knowledge_id, "limit": 100}))["data"]["items"]
    expected = supplied["knowledge_base"]["create"]["faqs"]
    assert len(faqs) == 30
    assert {UUID(value).hex for value in known_faq_ids} <= {item["chunk_id"] for item in faqs}
    assert {(item["chunk_text"], item["answer"]) for item in faqs} == {
        (item["question"], item["answer"]) for item in expected
    }


@pytest.mark.parametrize("interface", SURFACES)
async def test_two_lead_skills_and_30_faqs_are_readable_without_activation(interface, monkeypatch, capsys):
    account = Account()
    account.index_delay = 1
    supplied = document()
    async with surface(interface, account, monkeypatch, capsys) as invoke:
        result = await invoke("create_agent", {"definition": supplied})
        assert result["ok"] and result["configuration_submitted"] is True and result["pending"] is True
        assert len(result["resources"]["faqs"]) == 30 and len(result["resources"]["skills"]) == 2
        delayed = await invoke("list_faqs", {"knowledge_base_id": KB_ID})
        assert delayed["data"]["items"] == []
        ids = [item["skill_id"] for item in result["resources"]["skills"]]
        await verify(
            invoke,
            supplied,
            AGENT_ID,
            KB_ID,
            ids,
            known_faq_ids=[entry["chunk_id"] for entry in result["resources"]["faqs"]],
        )
    assert all("endpoint" not in request.url.path and request.method != "DELETE" for request in account.requests)


@pytest.mark.parametrize("interface", SURFACES)
@pytest.mark.parametrize("failure", ["faq", "skill", "lost_faq_response"])
async def test_partial_configuration_is_completed_with_ordinary_tools(interface, failure, monkeypatch, capsys):
    account = Account()
    account.lose_faq_response = failure == "lost_faq_response"

    def reject(request):
        if request.method == "POST" and (
            (failure == "faq" and request.url.path.endswith("/chunks") and len(account.faqs) == 10)
            or (failure == "skill" and request.url.path.endswith("/skills") and len(account.skills) == 1)
        ):
            return httpx.Response(422, json={"detail": []})

    account.before = reject
    supplied = document()
    async with surface(interface, account, monkeypatch, capsys) as invoke:
        partial = await invoke("create_agent", {"definition": supplied})
        assert partial["status"] == "partial_failure" and partial["configuration_submitted"] is False
        assert partial["outcome_unknown"] == (failure == "lost_faq_response")
        assert partial["resources"]["agent_id"] == AGENT_ID and partial["resources"]["knowledge_base_id"] == KB_ID
        if failure != "skill":
            assert partial["unattempted"] == {"faqs": list(range(11, 30)), "skills": [0, 1]}
            assert len(partial["resources"]["faqs"]) == 10
            assert len(account.faqs) == (11 if failure == "lost_faq_response" else 10)
        else:
            assert len(partial["resources"]["faqs"]) == 30 and len(partial["resources"]["skills"]) == 1
        account.before = lambda request: None

        existing = (await invoke("list_faqs", {"knowledge_base_id": KB_ID, "limit": 100}))["data"]["items"]
        pairs = {(item["chunk_text"], item["answer"]) for item in existing}
        for faq in supplied["knowledge_base"]["create"]["faqs"]:
            if (faq["question"], faq["answer"]) not in pairs:
                assert (await invoke("add_faq", {"knowledge_base_id": KB_ID, **faq}))["ok"]
        agent = (await invoke("get_agent", {"agent_id": AGENT_ID}))["data"]
        skill_ids = list(agent["skill_ids"])
        for entry in supplied["skills"][len(skill_ids) :]:
            created = await invoke("add_agent_skill", {"agent_id": AGENT_ID, **entry["create"]})
            assert created["ok"]
            skill_ids.append(created["resource_id"])
            assert (await invoke("get_skill", {"skill_id": skill_ids[-1]}))["data"]["status"] == "ready"
            for _ in range(2):
                agent = (await invoke("get_agent", {"agent_id": AGENT_ID}))["data"]
                if set(skill_ids) <= set(agent["skill_ids"]):
                    break
            assert set(skill_ids) <= set(agent["skill_ids"])
        await verify(
            invoke,
            supplied,
            AGENT_ID,
            KB_ID,
            skill_ids,
            known_faq_ids=[entry["chunk_id"] for entry in partial["resources"]["faqs"]],
        )
    assert len([r for r in account.writes if r.url.path.endswith("/agents")]) == 1
    assert len([r for r in account.writes if r.url.path.endswith("/knowledgeBases")]) == 1
    assert len(account.faqs) == 30 and len(account.skills) == 2
    assert not any(r.method == "DELETE" or "endpoint" in r.url.path for r in account.requests)


@pytest.mark.parametrize("interface", SURFACES)
async def test_existing_resources_are_attached_without_rewriting_shared_faqs(interface, monkeypatch, capsys):
    account = Account()
    account.faqs = [{"id": "shared-faq", "question": "Existing Q?", "answer": "Existing A."}]
    unchanged = deepcopy(account.faqs)
    supplied = document()
    supplied["skills"][0] = {"existing_id": SKILL_ID}
    supplied["knowledge_base"] = {"existing_id": KB_ID}
    async with surface(interface, account, monkeypatch, capsys) as invoke:
        result = await invoke("create_agent", {"definition": supplied})
        assert result["configuration_submitted"] and result["resources"]["skills"][0]["created"] is False
        agent = (await invoke("get_agent", {"agent_id": AGENT_ID}))["data"]
        assert agent["knowledge_base_id"] == KB_ID and SKILL_ID in agent["skill_ids"] and len(agent["skill_ids"]) == 2
        assert (await invoke("list_faqs", {"knowledge_base_id": KB_ID}))["data"]["items"][0]["answer"] == "Existing A."
    assert account.faqs == unchanged
    assert not any(r.url.path.endswith(("/knowledgeBases", "/chunks")) for r in account.writes)


@pytest.mark.parametrize("interface", SURFACES)
@pytest.mark.parametrize("invalid", ["document", "skill_config"])
async def test_invalid_complete_input_stops_before_resource_writes(interface, invalid, monkeypatch, capsys):
    account = Account()
    supplied = document()
    if invalid == "document":
        supplied["knowledge_base"]["create"]["faqs"][-1]["answer"] = "x" * 8001
    else:
        account.before = lambda r: (
            httpx.Response(200, json={"valid": False}) if r.url.path.endswith("/validate") else None
        )
    async with surface(interface, account, monkeypatch, capsys) as invoke:
        result = await invoke("create_agent", {"definition": supplied})
        assert not result["ok"] and result["error"]["code"] == "invalid_arguments"
    assert not account.writes


@pytest.mark.parametrize("interface", SURFACES)
async def test_primitive_creation_still_works_with_only_write_permission(interface, monkeypatch, capsys):
    account = Account()
    supplied = document()["agent"]
    async with surface(interface, account, monkeypatch, capsys, write_only=True) as invoke:
        result = await invoke("create_agent", supplied)
        assert result["ok"] and result["resource_id"] == AGENT_ID
    assert len(account.writes) == 1 and not account.skills and not account.faqs
