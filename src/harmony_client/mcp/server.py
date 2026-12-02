"""SDK-owned stdio transport with a shared provisioning-client lifespan."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

import anyio
import httpx
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.stdio import stdio_server

from harmony_client.api.client import ProvisioningClient
from harmony_client.auth.manager import SessionManager
from harmony_client.auth.service import AuthService
from harmony_client.auth.session import UserSessionProvider
from harmony_client.build_info import runtime_version
from harmony_client.config import Profile
from harmony_client.mcp.auth import MCPSignIn
from harmony_client.mcp.instructions import server_instructions
from harmony_client.mcp.tools import MCPTools
from harmony_client.operations import OperationContext


@dataclass(slots=True)
class MCPRuntime:
    profile: Profile
    sessions: UserSessionProvider
    operations: OperationContext
    sign_in: MCPSignIn | None = None


def create_server(
    profile: Profile,
    *,
    sessions: UserSessionProvider | None = None,
    api_transport: httpx.AsyncBaseTransport | None = None,
    auth_service: AuthService | None = None,
) -> Server[MCPRuntime]:
    @asynccontextmanager
    async def lifespan(server: Server[MCPRuntime]) -> AsyncIterator[MCPRuntime]:
        provider = sessions if sessions is not None else SessionManager(profile)
        resources = AsyncExitStack()

        async def select_profile(selected: Profile, selected_sessions: UserSessionProvider) -> None:
            if selected not in contexts:
                selected_client = await resources.enter_async_context(
                    ProvisioningClient(selected, selected_sessions, transport=api_transport)
                )
                contexts[selected] = (selected_sessions, OperationContext(selected_client))
            # Existing requests retain their original client and profile until completion.
            runtime.profile = selected
            runtime.sessions, runtime.operations = contexts[selected]

        sign_in = MCPSignIn(profile, service=auth_service, api_transport=api_transport, select_profile=select_profile)
        try:
            client = await resources.enter_async_context(ProvisioningClient(profile, provider, transport=api_transport))
            runtime = MCPRuntime(profile, provider, OperationContext(client), sign_in)
            contexts = {profile: (provider, runtime.operations)}
            yield runtime
        finally:
            # SDK cancel scopes must not interrupt pooled HTTP connection cleanup.
            with anyio.CancelScope(shield=True):
                await sign_in.close()
                await resources.aclose()

    tools = MCPTools()
    return Server(
        "Harmony",
        version=runtime_version(),
        instructions=server_instructions(profile),
        lifespan=lifespan,
        on_list_tools=tools.list_tools,
        on_call_tool=tools.call_tool,
    )


async def serve(
    profile: Profile,
    *,
    sessions: UserSessionProvider | None = None,
    api_transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    server = create_server(profile, sessions=sessions, api_transport=api_transport)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream, write_stream, server.create_initialization_options(NotificationOptions(tools_changed=True))
        )
