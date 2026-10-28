# Local MCP server

The package includes a local stdio MCP lifecycle using the same low-level MCP
SDK version as the reference provisioning server: `mcp==2.2.0`.

Current boundary: the server can start, negotiate the protocol, initialize, and
shut down. The legacy initialize/ping exchange is covered by wire tests. Tool
registration and dispatch are not implemented yet, so the server does not
advertise a tools capability or return an account tool catalog.

## Launch

From the project root after synchronizing dependencies:

```bash
uv sync --frozen --all-groups
uv run --frozen --no-sync harmony --profile production mcp serve
```

With the project environment activated:

```bash
harmony --profile production mcp serve
```

The equivalent module entry point is:

```bash
python -m harmony_client --profile production mcp serve
```

A host starts this process with stdin/stdout connected to its MCP transport.
It waits for protocol messages rather than printing a terminal result. Closing
stdin ends the connection and closes the provisioning client. `--profile` uses
the existing selection rules and works before, within, or after the command.
`harmony mcp serve --help` works without configuration or credentials.

Stdout is reserved for MCP messages. Normal diagnostics and startup errors use
stderr; successful shutdown prints no CLI result. `--json` is rejected in MCP
mode because the transport already owns stdout. The SDK keeps protocol streams
on private descriptors and diverts incidental stdout to stderr while serving.

## Shared lifecycle

`mcp/server.py` creates a low-level `Server[MCPRuntime]` with an SDK lifespan.
That lifespan creates one `SessionManager`, enters one `ProvisioningClient`,
and exposes an `OperationContext` through `MCPRuntime`. Tests can inject the
existing session-provider and HTTP-transport interfaces.

```mermaid
flowchart LR
    HOST["Local MCP host"] -->|"stdin/stdout"| SDK["SDK stdio transport and Server"]
    SDK --> LIFE["Lifespan: MCPRuntime"]
    LIFE --> SESSION["Shared SessionManager"]
    LIFE --> OP["Shared OperationContext"]
    OP --> CLIENT["Shared ProvisioningClient"]
    SESSION -.-> CLIENT
```

Initialization does not load credentials, check account grants, open a login
browser, or call the provisioning API. The session manager remains lazy.
Account operations will use the normal saved session and existing permission
checks when tool dispatch is added. Explicit sign-in remains `harmony setup`.

An `AsyncExitStack` owns the client's existing async context manager. Cleanup
runs inside an AnyIO cancellation shield so the SDK's cancellation scope cannot
interrupt connection cleanup. The rest of the lifespan remains cancellable.
This protection belongs to the MCP lifespan and does not alter the shared
HTTP client, authentication implementation, or request semantics.

The HTTP reference owns its transport through a Streamable HTTP session
manager. This workstation entry point uses the SDK stdio context instead;
there is no HTTP MCP listener or transport authentication middleware in this
process. Future account requests still use the existing HTTPS REST client.

## Checks

Offline tests cover lazy startup, shared-client reuse, normal/error/cancelled
cleanup, startup failures, SDK-client initialization, actual subprocess stdio
initialization/ping/EOF, diagnostic separation, and CLI errors. They do not
read the user's keychain or make production requests.

The package check also starts the isolated wheel's MCP command with empty
stdin and an isolated default configuration, confirming clean EOF exit with
no stdout. Tool schemas, account permissions, result mapping, and host setup
instructions are separate work.

The lifecycle follows the SDK's [low-level server lifespan contract](https://py.sdk.modelcontextprotocol.io/advanced/low-level-server/).
