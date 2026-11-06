"""SDK-owned stdio transport with a shared provisioning-client lifespan."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from importlib.metadata import version

import anyio
import httpx
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from harmony_client.api.client import ProvisioningClient
from harmony_client.auth.manager import SessionManager
from harmony_client.auth.session import UserSessionProvider
from harmony_client.config import Profile
from harmony_client.mcp.instructions import server_instructions
from harmony_client.mcp.tools import MCPTools
from harmony_client.operations import OperationContext


@dataclass(frozen=True, slots=True)
class MCPRuntime:
    profile: Profile
    sessions: UserSessionProvider
    operations: OperationContext


def create_server(
    profile: Profile,
    *,
    sessions: UserSessionProvider | None = None,
    api_transport: httpx.AsyncBaseTransport | None = None,
) -> Server[MCPRuntime]:
    @asynccontextmanager
    async def lifespan(server: Server[MCPRuntime]) -> AsyncIterator[MCPRuntime]:
        provider = sessions if sessions is not None else SessionManager(profile)
        resources = AsyncExitStack()
        try:
            client = await resources.enter_async_context(ProvisioningClient(profile, provider, transport=api_transport))
            yield MCPRuntime(profile, provider, OperationContext(client))
        finally:
            # SDK cancel scopes must not interrupt pooled HTTP connection cleanup.
            with anyio.CancelScope(shield=True):
                await resources.aclose()

    tools = MCPTools()
    return Server(
        "Harmony",
        version=version("innovation-studio-voice-agent-mcp-cli"),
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
        await server.run(read_stream, write_stream, server.create_initialization_options())
