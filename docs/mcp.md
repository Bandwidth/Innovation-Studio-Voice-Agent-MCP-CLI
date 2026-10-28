# Local MCP server

The local stdio server exposes the existing **32 public tools** through
`harmony mcp serve`. It uses the same operation functions, saved user session,
HTTPS client, and permission policy as the CLI. It uses the reference server's
low-level MCP SDK version: `mcp==2.2.0`.

## Launch

Sign in explicitly before using account tools:

```bash
harmony --profile production setup
harmony --profile production mcp serve
```

For development after synchronizing dependencies:

```bash
uv sync --frozen --all-groups
uv run --frozen --no-sync harmony --profile production mcp serve
```

`python -m harmony_client --profile production mcp serve` is equivalent. A host
launches this command as a subprocess and connects its stdin/stdout to MCP;
running it in a terminal waits for protocol messages. Closing stdin ends the
connection and closes the provisioning client. `--profile` uses the existing
selection rules and works before, within, or after the command.

Stdout carries only MCP messages. Diagnostics and startup errors use stderr;
shutdown prints no CLI result. `--json` is rejected because the transport owns
stdout. The SDK keeps protocol streams on private descriptors and diverts
incidental stdout to stderr while serving. Help requires no credentials.

## Catalog and dispatch

`mcp/tools.py` builds the catalog from the reviewed public registry and bundled
input schemas. Each tool declares its description, annotations, required Harmony
permissions, category, and shared result schema. No OpenAPI fetch or provisioning
application import is needed. Private REST bindings are not public tools.

`tools/list` obtains the current verified session and returns the tools allowed
by its exact grants. The complete authorized catalog has 32 names. Grants such
as `harmony:admin` do not implicitly replace `harmony:read` or `harmony:write`.
Every list request reevaluates visibility; returned schemas cannot mutate the
cached catalog. The small catalog is returned in one page.

`tools/call` resolves only registered names through `operations.OPERATION_HANDLERS`,
the same fixed function table used by the CLI. Each call has a fresh Invocation.
The shared OperationContext validates the public input and the HTTP client
rechecks permissions against the session used for each outgoing request.
Calling a previously listed or currently hidden name cannot bypass authorization.

```mermaid
flowchart LR
    HOST["Local MCP host"] -->|"stdio"| SDK["SDK Server"]
    SDK --> LIST["tools/list"]
    LIST --> SESSION["Shared SessionManager"]
    LIST --> CATALOG["Registry and bundled schemas"]
    SDK --> CALL["tools/call"]
    CALL --> HANDLERS["Shared operation handlers"]
    HANDLERS --> CONTEXT["OperationContext and Invocation"]
    CONTEXT --> CLIENT["ProvisioningClient"]
    CLIENT --> SESSION
    CLIENT -->|"HTTPS and user token"| API["Provisioning API"]
```

## Results and failures

Each call returns the full shared OperationResult in `structuredContent`, a
short status summary, and a serialized JSON text fallback. The fallback follows
the [MCP tools specification](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)
for clients consuming text instead of structured results. The richer shared
envelope preserves resource/event IDs, step results, retained resources,
unattempted work, pending state, and unknown outcomes rather than reducing them
to the hosted reference's status-code/data envelope.

Failed, partial, incomplete, and uncertain operations set `isError`. Accepted
and pending writes remain successful submissions; they do not promise backend
readiness. Calendar consent links retain the browser-authorization status.
Inspect retained state before following up after a partial or unknown mutation.
The adapter adds no automatic mutation retry, polling, or resume mechanism.

Unknown/private names return a safe `unknown_tool` result without contacting
the session provider or API. Input, permission, and API errors use the shared
sanitized result model. Unexpected failures omit exception details; a mutation
whose outcome cannot be established is conservatively marked unknown.

Catalog errors are JSON-RPC errors because no catalog can be verified:

| Condition | Error | Recovery |
| --- | --- | --- |
| Missing login or mismatched profile | `-32001` | Run `harmony --profile NAME setup`, then request tools again or reconnect |
| Session verification unavailable | `-32002` | Retry once verification is available |
| Unsupported cursor | `-32602` | Omit the cursor |

Authentication failures during a tool call return `isError` with the shared
authentication error. Startup never opens a browser. There is no additional
harness token or HTTP MCP listener. The CLI and MCP process read the same
profile-scoped credential store. Hosts may cache tools: this server handles
fresh `tools/list` requests but does not advertise list-change notifications.

## Shared lifecycle and checks

`mcp/server.py` creates a `Server[MCPRuntime]` with one SDK lifespan. That
lifespan owns a lazy session provider, one pooled ProvisioningClient, and one
OperationContext. Constructing/initializing the server does not read credentials,
check grants, open a browser, or contact the API. Only client cleanup is shielded
from SDK cancellation so pooled connections close reliably.

The local transport uses the SDK stdio context rather than the hosted
reference's Streamable HTTP session manager. Outbound API calls retain the
existing HTTPS and authentication behavior. This follows the SDK's
[low-level server lifespan contract](https://py.sdk.modelcontextprotocol.io/advanced/low-level-server/).

Offline tests cover lifecycle/cancellation, all 32 schemas and annotations,
current-session visibility, call-time permission changes, validation/private-name
rejection, direct/composed dispatch, pending/partial/unknown results, SDK client
protocol modes, and actual subprocess stdio listing/calls/EOF. They use test
sessions and mock HTTP transports, without the user's keychain or production.
Package checks verify bundled MCP schemas/dispatch and isolated-wheel EOF exit.
Actual workstation-host acceptance remains separate.
