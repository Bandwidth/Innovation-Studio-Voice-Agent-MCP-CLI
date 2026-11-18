"""Signed-out MCP bootstrap, explicit login and bounded attempt cleanup."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from joserfc.jwk import RSAKey
from mcp import Client, types

from harmony_client.auth.manager import SessionManager
from harmony_client.auth.service import AuthService
from harmony_client.mcp.auth import MCPSignIn
from harmony_client.mcp.server import create_server
from harmony_client.results import ErrorCode

from .auth_helpers import auth_command_dependencies
from .helpers import AGENT_ID


@pytest.fixture(scope="module")
def key():
    return RSAKey.generate_key(2048)


@pytest.mark.parametrize("api_status", [200, 403])
async def test_signed_out_sdk_login_verifies_before_save_and_refreshes_discovery(key, tmp_path, api_status):
    env, _, store, oauth = auth_command_dependencies(key, tmp_path)
    entered, finish = asyncio.Event(), asyncio.Event()
    original_login = oauth.login
    requests = []

    async def login(*, timeout: float = 180):
        entered.set()
        await finish.wait()
        return await original_login(timeout=timeout)

    oauth.login = login

    def handler(request):
        requests.append(request)
        if request.url.path.endswith(f"/agents/{AGENT_ID}"):
            return httpx.Response(200, json={"id": AGENT_ID, "name": "Example"})
        assert store.read(env.profile) is None or len(requests) > 1
        return httpx.Response(api_status, json={"items": [], "next_cursor": None})

    transport = httpx.MockTransport(handler)
    service = AuthService(env.profile, store=store, oauth_client=oauth, api_transport=transport)
    sessions = SessionManager(env.profile, store=store, oauth_client=oauth)
    server = create_server(env.profile, sessions=sessions, api_transport=transport, auth_service=service)
    async with Client(server, mode="legacy", cache=None) as client:
        assert [tool.name for tool in (await client.list_tools()).tools] == ["sign_in"]
        denied = await client.call_tool("get_agent", {"agent_id": AGENT_ID})
        assert denied.is_error and not requests and not entered.is_set()
        invalid = await client.call_tool("sign_in", {"action": "start", "url": "private-canary"})
        assert invalid.is_error and "private-canary" not in invalid.model_dump_json()
        assert not entered.is_set()
        started = await asyncio.wait_for(client.call_tool("sign_in", {"action": "start"}), 1)
        assert started.structured_content["pending"] is True
        assert isinstance(started.content[0], types.TextContent)
        assert "action=status" in started.content[0].text and "Backend processing" not in started.content[0].text
        await asyncio.wait_for(entered.wait(), 1)
        for action in ("start", "status"):
            waiting = await client.call_tool("sign_in", {"action": action})
            assert waiting.structured_content["pending"] is True
        assert not requests and oauth.logins == 0
        finish.set()
        async with asyncio.timeout(3):
            while True:
                status = await client.call_tool("sign_in", {"action": "status"})
                if not status.structured_content["pending"]:
                    break
                await asyncio.sleep(0.01)
        assert oauth.logins == 1 and len(requests) >= 1
        assert "eyJ" not in status.model_dump_json()
        if api_status == 403:
            assert status.is_error and store.read(env.profile) is None
            assert status.structured_content["error"]["code"] == ErrorCode.INSUFFICIENT_PERMISSIONS
            assert [tool.name for tool in (await client.list_tools()).tools] == ["sign_in"]
            return
        assert (
            not status.is_error
            and status.structured_content["data"]["authenticated"] is True
            and store.read(env.profile) is not None
        )
        assert len((await client.list_tools()).tools) == 33
        assert not (await client.call_tool("get_agent", {"agent_id": AGENT_ID})).is_error
        assert not (await client.call_tool("sign_in", {"action": "start"})).is_error
        assert oauth.logins == 1
        record = store.read(env.profile)
        assert record is not None
        store.write(env.profile, replace(record, expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        assert [tool.name for tool in (await client.list_tools()).tools] == ["sign_in"]
        rejected = await client.call_tool("get_agent", {"agent_id": AGENT_ID})
        assert rejected.is_error and oauth.logins == 1


@pytest.mark.parametrize("end", ["cancel", "shutdown", "failure"])
async def test_browser_link_attempt_is_singleton_and_cleans_up_without_exposing_errors(key, tmp_path, end):
    env, _, store, oauth = auth_command_dependencies(key, tmp_path)
    entered, finish, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()
    attempts = 0
    service = AuthService(env.profile, store=store, oauth_client=oauth)
    bootstrap = MCPSignIn(env.profile, service=service)

    async def login(*, timeout: float = 180):
        nonlocal attempts
        attempts += 1
        bootstrap.browser_ready("https://auth.unit.test/authorize?state=public-state", False)
        entered.set()
        try:
            await finish.wait()
            raise RuntimeError("private-token-and-callback-code")
        finally:
            cleaned.set()

    oauth.login = login
    assert (await bootstrap.run({})).pending
    await asyncio.wait_for(entered.wait(), 1)
    try:
        await asyncio.gather(*(bootstrap.run({"action": "start"}) for _ in range(4)))
        pending = await bootstrap.run({"action": "status"})
        assert isinstance(pending.data, dict) and isinstance(pending.data["authorization_url"], str)
        assert pending.data["authorization_url"].startswith("https://auth.unit.test/")
        assert pending.data["browser_opened"] is False and attempts == 1
        if end == "cancel":
            cancelled = await bootstrap.run({"action": "cancel"})
            assert isinstance(cancelled.data, dict) and cancelled.data["cancelled"] is True
        elif end == "shutdown":
            await bootstrap.close()
        else:
            finish.set()
            async with asyncio.timeout(2):
                while (await bootstrap.run({"action": "status"})).pending:
                    await asyncio.sleep(0.01)
            failed = await bootstrap.run({"action": "status"})
            assert not failed.ok and "private-token" not in str(failed.as_dict())
        assert cleaned.is_set() and bootstrap._url is None and store.read(env.profile) is None
    finally:
        await bootstrap.close()
