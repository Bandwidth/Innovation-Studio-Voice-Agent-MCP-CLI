"""MCP startup, transport isolation, and cleanup without account access."""

import asyncio
import json
import sys
from importlib import import_module
from importlib.metadata import version

import anyio
import httpx
import pytest
from mcp import Client, types

from harmony_client.config import Profile
from harmony_client.mcp.server import create_server
from harmony_client.operations import agents
from harmony_client.results import ConfigurationError

from .helpers import AGENT_ID, UserSessions

cli_main = import_module("harmony_client.cli.main")
mcp_server = import_module("harmony_client.mcp.server")


class TrackedTransport(httpx.MockTransport):
    def __init__(self, handler):
        super().__init__(handler)
        self.closes = 0

    async def aclose(self) -> None:
        await asyncio.sleep(0)
        self.closes += 1
        await super().aclose()


def unexpected_request(request):
    pytest.fail("Initialization and ping must not contact the provisioning API.")


def test_server_construction_is_lazy_and_advertises_tools_without_authentication(monkeypatch) -> None:
    def unexpected(*args, **kwargs):
        pytest.fail("Constructing the server must not initialize sessions or HTTP resources.")

    monkeypatch.setattr(mcp_server, "SessionManager", unexpected)
    monkeypatch.setattr(mcp_server, "ProvisioningClient", unexpected)
    server = create_server(Profile(name="unit"))
    assert server.name == "Harmony" and server.version == version("innovation-studio-voice-agent-mcp-cli")
    assert server.get_capabilities().tools is not None


async def test_lifespan_reuses_one_client_and_session_provider_then_closes() -> None:
    profile = Profile(name="unit", api_url="https://provisioning.unit.test", api_prefix="/custom/v1")
    sessions = UserSessions(profile)
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.path == f"/custom/v1/agents/{AGENT_ID}"
        assert request.headers["authorization"] == f"Bearer {sessions.token}"
        return httpx.Response(200, json={"id": AGENT_ID, "status": "ready"})

    transport = TrackedTransport(handler)
    server = create_server(profile, sessions=sessions, api_transport=transport)
    async with server.lifespan(server) as runtime:
        assert runtime.profile is profile and runtime.sessions is sessions and sessions.calls == 0
        assert (await agents.get_agent(runtime.operations, {"agent_id": AGENT_ID})).ok
        assert (await agents.get_agent(runtime.operations, {"agent_id": AGENT_ID})).ok
        assert transport.closes == 0
    assert len(requests) == sessions.calls == 2 and transport.closes == 1


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_lifespan_closes_after_exception_or_asyncio_cancellation(error) -> None:
    profile = Profile(name="unit")
    transport = TrackedTransport(unexpected_request)
    sessions = UserSessions(profile)
    server = create_server(profile, sessions=sessions, api_transport=transport)
    with pytest.raises(error):
        async with server.lifespan(server):
            raise error()
    assert transport.closes == 1 and sessions.calls == 0


async def test_lifespan_closes_under_sdk_cancel_scope() -> None:
    profile = Profile(name="unit")
    transport = TrackedTransport(unexpected_request)
    server = create_server(profile, sessions=UserSessions(profile), api_transport=transport)
    entered = asyncio.Event()

    async def worker():
        async with server.lifespan(server):
            entered.set()
            await anyio.sleep_forever()

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(worker)
        await entered.wait()
        tasks.cancel_scope.cancel()
    assert transport.closes == 1


async def test_startup_failure_closes_an_already_opened_client(monkeypatch) -> None:
    profile = Profile(name="unit")
    transport = TrackedTransport(unexpected_request)

    def fail(client):
        raise RuntimeError("controlled context failure")

    monkeypatch.setattr(mcp_server, "OperationContext", fail)
    server = create_server(profile, sessions=UserSessions(profile), api_transport=transport)
    with pytest.raises(RuntimeError):
        async with server.lifespan(server):
            pytest.fail("Failed startup must not expose a partially initialized runtime.")
    assert transport.closes == 1


async def test_sdk_client_initializes_and_pings_without_loading_a_session(monkeypatch) -> None:
    profile = Profile(name="unit")
    sessions = UserSessions(profile)
    transport = TrackedTransport(unexpected_request)
    monkeypatch.setattr(mcp_server, "SessionManager", lambda selected: sessions)
    server = create_server(profile, api_transport=transport)
    async with Client(server, mode="legacy") as client:
        assert client.server_info is not None and client.server_info.name == "Harmony"
        assert client.server_capabilities is not None and client.server_capabilities.tools is not None
        await client.session.send_request(types.PingRequest(), types.EmptyResult)
        assert sessions.calls == 0 and transport.closes == 0
    assert transport.closes == 1 and sessions.calls == 0


@pytest.mark.parametrize("argv", [["mcp"], ["mcp", "--help"], ["mcp", "serve", "--help"]])
def test_mcp_help_is_offline(argv, monkeypatch, capsys) -> None:
    def unexpected(name):
        pytest.fail("Help must not load profiles or credentials.")

    monkeypatch.setattr(cli_main, "load_profile", unexpected)
    if "--help" in argv:
        with pytest.raises(SystemExit) as caught:
            cli_main.main(argv)
        assert caught.value.code == 0
    else:
        assert cli_main.main(argv) == 0
    output = capsys.readouterr().out
    assert "usage:" in output and "--profile" in output and "--json" not in output


@pytest.mark.parametrize(
    "argv",
    [
        ["--json", "mcp", "serve"],
        ["mcp", "--json", "serve"],
        ["mcp", "serve", "--json"],
    ],
)
def test_mcp_mode_rejects_cli_json_output(argv, capsys) -> None:
    with pytest.raises(SystemExit) as caught:
        cli_main.main(argv)
    assert caught.value.code == 2
    output = capsys.readouterr()
    assert not output.out and output.err


@pytest.mark.parametrize(
    "argv",
    [
        ["--profile", "unit", "mcp", "serve"],
        ["mcp", "--profile", "unit", "serve"],
        ["mcp", "serve", "--profile", "unit"],
    ],
)
def test_cli_serve_uses_the_selected_profile_without_rendering_a_result(argv, monkeypatch, capsys) -> None:
    profile = Profile(name="unit")
    calls = []

    def load(name):
        assert name == "unit"
        return profile

    async def serve(selected):
        calls.append(selected)

    monkeypatch.setattr(cli_main, "load_profile", load)
    monkeypatch.setattr(mcp_server, "serve", serve)
    assert cli_main.main(argv) == 0 and calls == [profile]
    output = capsys.readouterr()
    assert not output.out and not output.err


@pytest.mark.parametrize("failure,exit_code", [("configuration", 2), ("runtime", 5), ("interruption", 130)])
def test_serve_failures_are_stderr_only_and_do_not_expose_exception_text(
    failure, exit_code, monkeypatch, capsys
) -> None:
    def load(name):
        if failure == "configuration":
            raise ConfigurationError("Select a configured Harmony profile.")
        return Profile(name="unit")

    async def serve(profile):
        if failure == "interruption":
            raise KeyboardInterrupt()
        raise RuntimeError("private-token-in-library-exception")

    monkeypatch.setattr(cli_main, "load_profile", load)
    monkeypatch.setattr(mcp_server, "serve", serve)
    assert cli_main.main(["mcp", "serve"]) == exit_code
    output = capsys.readouterr()
    assert not output.out and output.err and "private-token" not in output.err and "Traceback" not in output.err


_BOOTSTRAP = """
import sys
from harmony_client.cli import main as cli
from harmony_client.config import Profile
from harmony_client.mcp import server
cli.load_profile = lambda name: Profile(name="unit", api_url="https://provisioning.unit.test")
if "noisy" in sys.argv:
    original = server.OperationContext
    class Context(original):
        def __init__(self, client):
            print("startup diagnostic", flush=True)
            super().__init__(client)
    server.OperationContext = Context
sys.exit(cli.main(["--profile", "unit", "mcp", "serve"]))
"""


@pytest.mark.parametrize("noise", [False, True])
async def test_actual_stdio_wire_initialization_ping_and_eof(noise) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        "-c",
        _BOOTSTRAP,
        *(["noisy"] if noise else []),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    try:
        initialize = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "offline-test", "version": "1"},
            },
        }
        process.stdin.write(json.dumps(initialize).encode() + b"\n")
        await process.stdin.drain()
        first = json.loads(await asyncio.wait_for(process.stdout.readline(), 5))
        assert first["id"] == 1 and first["result"]["serverInfo"]["name"] == "Harmony"
        assert "tools" in first["result"]["capabilities"]
        assert "harmony --profile unit setup" in first["result"]["instructions"]
        process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        process.stdin.write(b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
        await process.stdin.drain()
        second = json.loads(await asyncio.wait_for(process.stdout.readline(), 5))
        assert second == {"jsonrpc": "2.0", "id": 2, "result": {}}
        process.stdin.close()
        await asyncio.wait_for(process.wait(), 5)
        remaining = await process.stdout.read()
        diagnostic = await process.stderr.read()
        assert process.returncode == 0 and not remaining
        assert (b"startup diagnostic" in diagnostic) == noise
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def test_empty_stdin_exits_without_cli_output() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        "-c",
        _BOOTSTRAP,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(b""), 5)
        assert process.returncode == 0 and not stdout and not stderr
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
