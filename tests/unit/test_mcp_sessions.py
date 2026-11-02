"""Host guidance and live-session changes using an offline shared credential store."""

import json
from contextlib import AsyncExitStack

import httpx
import pytest
from joserfc.jwk import RSAKey
from mcp import Client, MCPError, types

from harmony_client.auth.manager import SessionManager
from harmony_client.auth.oauth_client import LoginResult, OAuthClient
from harmony_client.auth.session import AccessTokenVerifier
from harmony_client.auth.store import CredentialStore
from harmony_client.cli.commands import AuthCommands
from harmony_client.config import Profile
from harmony_client.mcp.instructions import login_required_message
from harmony_client.mcp.server import create_server
from harmony_client.mcp.tools import tool_result
from harmony_client.results import ClientError, ErrorCode, OperationResult, ResultStatus

from .auth_helpers import AuthEnvironment, MemoryKeyring
from .helpers import AGENT_ID, UserSessions


@pytest.mark.parametrize("name", ["production", "review-env"])
async def test_initialize_advertises_selected_profile_guidance_without_loading_a_session(name) -> None:
    profile = Profile(name=name)
    sessions = UserSessions(profile)

    def unexpected(request):
        pytest.fail("Initialization must not contact the API.")

    server = create_server(profile, sessions=sessions, api_transport=httpx.MockTransport(unexpected))
    async with Client(server, mode="legacy", cache=None) as client:
        assert client.instructions is not None
        assert login_required_message(profile) in client.instructions
        assert "32 tools" in client.instructions and "partial failure" in client.instructions
        assert "refresh tools or reconnect" in client.instructions
        assert "variables.agent_role" in client.instructions
        assert "variables.business_name" in client.instructions
        assert "variables.business_description" in client.instructions
        assert "definition.agent.variables" in client.instructions
        assert sessions.token not in client.instructions and sessions.calls == 0
        assert client.server_capabilities is not None and client.server_capabilities.tools is not None
        assert not client.server_capabilities.tools.list_changed


def test_call_login_guidance_retains_the_shared_structured_error_and_progress() -> None:
    result = OperationResult(
        "get_agent",
        ResultStatus.FAILED,
        status_code=401,
        resources={"agent_id": AGENT_ID},
        error=ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Sign in again."),
    )
    profile = Profile(name="review-env")
    mapped = tool_result(result, profile=profile)
    assert mapped.is_error and mapped.structured_content == result.as_dict()
    assert isinstance(mapped.content[0], types.TextContent)
    assert login_required_message(profile) in mapped.content[0].text
    assert isinstance(mapped.content[1], types.TextContent)
    assert json.loads(mapped.content[1].text) == result.as_dict()


@pytest.mark.parametrize("code", [ErrorCode.INSUFFICIENT_PERMISSIONS, ErrorCode.AUTHENTICATION_UNAVAILABLE])
def test_permission_and_verification_failures_do_not_suggest_another_login(code) -> None:
    result = OperationResult("get_agent", ResultStatus.FAILED, error=ClientError(code, "Try the stated recovery."))
    mapped = tool_result(result, profile=Profile(name="review-env"))
    assert isinstance(mapped.content[0], types.TextContent)
    assert result.error is not None
    assert "setup" not in mapped.content[0].text and result.error.message in mapped.content[0].text
    assert mapped.structured_content == result.as_dict()


class OfflineLogin(OAuthClient):
    def __init__(self, env, verifier):
        super().__init__(env.profile, verifier=verifier)
        self.env = env
        self.verifier = verifier
        self.permissions = ["harmony:read", "harmony:write"]
        self.logins = 0

    async def login(self, *, timeout=180):
        self.logins += 1
        session = await self.verifier.verify(self.env.access_token(changes={"permissions": self.permissions}))
        return LoginResult(session, None, self.env.profile.scopes, "offline-nonce")


@pytest.fixture(scope="module")
def signing_key() -> RSAKey:
    return RSAKey.generate_key(2048)


@pytest.mark.parametrize("reconnect", [False, True])
async def test_cli_setup_permission_changes_and_logout_reach_mcp_without_a_token_handoff(
    signing_key, tmp_path, reconnect
) -> None:
    profile = Profile(
        name="review-env",
        api_url="https://api.unit.test",
        api_prefix="/custom/v1",
        client_id="public-test-client",
        scopes=("openid", "profile"),
    )
    env = AuthEnvironment(signing_key, profile)
    backend = MemoryKeyring()
    verifier = AccessTokenVerifier(profile, fetcher=env.fetch)
    oauth = OfflineLogin(env, verifier)
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET" and request.headers["authorization"].startswith("Bearer ")
        if request.url.path == "/custom/v1/agents":
            return httpx.Response(200, json={"items": [], "next_cursor": None})
        assert request.url.path == f"/custom/v1/agents/{AGENT_ID}"
        return httpx.Response(200, json={"id": AGENT_ID, "name": "Shared Example"})

    commands = AuthCommands(
        profile,
        store=CredentialStore(backend=backend, lock_directory=tmp_path),
        verifier=verifier,
        oauth_client=oauth,
        api_transport=httpx.MockTransport(handler),
    )

    def make_server():
        sessions = SessionManager(
            profile,
            store=CredentialStore(backend=backend, lock_directory=tmp_path),
            verifier=AccessTokenVerifier(profile, fetcher=env.fetch),
        )
        return create_server(profile, sessions=sessions, api_transport=httpx.MockTransport(handler))

    async with AsyncExitStack() as resources:
        client = await resources.enter_async_context(Client(make_server(), mode="legacy", cache=None))
        assert not backend.values and not requests and oauth.logins == 0
        with pytest.raises(MCPError) as missing:
            await client.list_tools()
        assert missing.value.code == -32001 and login_required_message(profile) == missing.value.message
        called = await client.call_tool("get_agent", {"agent_id": AGENT_ID})
        assert called.is_error and isinstance(called.content[0], types.TextContent)
        assert login_required_message(profile) in called.content[0].text
        assert not requests and oauth.logins == 0

        assert (await commands.run("setup")).ok and oauth.logins == 1
        if reconnect:
            await resources.aclose()
            client = await resources.enter_async_context(Client(make_server(), mode="legacy", cache=None))
        assert len((await client.list_tools()).tools) == 32
        read = await client.call_tool("get_agent", {"agent_id": AGENT_ID})
        assert read.structured_content is not None
        assert not read.is_error and read.structured_content["data"]["name"] == "Shared Example"

        oauth.permissions = ["harmony:read"]
        assert (await commands.run("setup")).ok and oauth.logins == 2
        assert "create_knowledge_base" not in {tool.name for tool in (await client.list_tools()).tools}
        before = len(requests)
        denied = await client.call_tool("create_knowledge_base", {"name": "Must not be created"})
        assert denied.structured_content is not None
        assert denied.is_error and denied.structured_content["error"]["code"] == "insufficient_permissions"
        assert len(requests) == before

        assert (await commands.run("logout")).ok and not backend.values
        with pytest.raises(MCPError) as signed_out:
            await client.list_tools()
        assert signed_out.value.code == -32001
        rejected = await client.call_tool("get_agent", {"agent_id": AGENT_ID})
        assert rejected.structured_content is not None
        assert rejected.is_error and rejected.structured_content["error"]["code"] == "authentication_required"
        assert len(requests) == before and oauth.logins == 2
