# Harmony voice-agent MCP and CLI

Manage Harmony voice agents through a local MCP server or CLI. Both interfaces
use the same 32 business operations and saved, account-scoped session to call the Harmony
provisioning API over HTTPS.

Create an agent with multiple lead-qualification skills and an FAQ knowledge base,
update existing resources, inspect calls/leads, and manage call routing. Agent
configuration and phone allocation are separate actions.

## Install and sign in

Use the native archive for the machine that runs the MCP process. Extract the
archive and keep `harmony` (`harmony.exe` on Windows) beside its matching
`_internal` directory. Verify the download's SHA-256 against the release checksum.
The native package includes Python and its runtime dependencies.

On Grok Bot, install and run Harmony on the Bot's computer. A custom local-command
connection has been tested on Linux x86-64. This repository also contains one
[Harmony plugin](plugins/harmony/README.md) in a multi-plugin layout; its runtime
release pin and marketplace publication remain pending. Build targets and their
acceptance limits are described in the [build guide](scripts/README.md#native-runtime-build).

Claude Code supports [direct native MCP installation](docs/mcp.md#claude-code-direct-mcp-installation)
without a plugin or MCPB, including local Desktop Code-tab sessions that permit
stdio servers. The existing installer returns the executable for Claude's MCP
registration. Claude Desktop has two installation options: **MCPB** for standard Desktop
with Extensions, or a platform-specific **ZIP plugin** for third-party (3p)
Desktop's local Code tab. ZIPs and matching setup/prompt files are release assets;
the ZIP reuses the existing native installer and cache. The private Mac ARM upload
path worked in the owner's app; public delivery and other-platform acceptance
remain separate. See the [Claude setup guide](docs/mcp.md#claude-desktop).

Codex uses the same plugin catalog with a setup skill that installs and registers
the matching native executable. See [Codex setup](docs/mcp.md#codex-local-plugin-setup).
Native release hashes still need to be pinned before customer installation. The
MCP guide includes a [copy/paste Codex setup prompt](docs/mcp.md#copypaste-setup-prompt-for-codex);
authenticated Mac/CLI discovery, one owned read and restart/session reuse have
passed with a private native review runtime.

From the installation directory, or with the executable on your PATH:

```bash
harmony --version
harmony setup
harmony auth status --verify --json
```

Setup opens a browser for sign-in and verifies Harmony API access before saving
credentials in the native OS credential store. Users do not mint API keys or put
tokens in prompts/configuration. Linux requires a D-Bus session and unlocked
Secret Service; device sign-in can use a browser on another machine.
Refresh is available only when the auth service
issues an approved refresh token; otherwise sign in again after expiry.

See [login and profiles](docs/cli.md#login-and-profiles) for permissions, browser
callbacks, native storage and troubleshooting.

## Connect an MCP host

Configure the host to launch the installed executable with these arguments:

```json
{
  "command": "/absolute/path/to/harmony",
  "args": ["--profile", "production", "mcp", "serve"]
}
```

The surrounding configuration depends on the host. The host launches this process
and connects to stdin/stdout. Run setup on the same machine and profile first,
then refresh the host's tools or reconnect. Alternatively, connect first and ask
its `sign_in` tool to start browser login; the user completes sign-in without
an agent-controlled terminal. Signed-out discovery exposes only this tool.
For remote or sandboxed browsers, configure the same executable with
`--profile production-device mcp serve`. Then `sign_in` with `{"action":"start"}`
returns a verification link and user code. This works with any MCP host; no
application-name detection is used. Explicit `"method":"device"` also selects
the device OAuth client and session. Optional CLI login is
`harmony --profile production-device auth login`.
After login, MCP offers all 32 business tools plus `sign_in`; CLI inventory
remains 32. Startup does not sign in or call the API. The backend validates
opaque access tokens and authorizes every resource request.

See the [MCP guide](docs/mcp.md) for lifecycle, discovery, results and source-checkout
configuration. Public tool schemas are the callable interface; installed code and
REST route names remain inspectable and are not security boundaries.

## Create and manage agents

Start with [examples/jenny.json](examples/jenny.json), replace the fictional
business details, and validate the definition before submitting:

```bash
harmony schema agent-definition
harmony agents validate --file examples/jenny.json
harmony agents validate --file examples/jenny.json --online
harmony agents create --file examples/jenny.json --json
```

Online validation requires login and performs read/preflight checks. Creation
writes real resources. Retain the returned IDs and step results. Configuration
acceptance does not imply projection is finished or that the agent has a number.
Use the relevant read commands to verify readiness, then request `agents go-live`
only when you intend to allocate a number and activate calls.

Personality belongs in `variables.agent_role` as a short description of tone and
manner. Business information uses `variables.business_name` and
`variables.business_description`; complete definitions nest those under
`agent.variables`. See [agent definitions](docs/agent-definition.md) for examples,
existing-resource reuse and partial-failure follow-up.

Run `harmony <group> --help` or use offline discovery:

```bash
harmony tools list --json
harmony schema create_agent
harmony agents find --limit 10 --json
harmony agents get '<agent-id>' --json
```

| Group | Commands |
| --- | --- |
| `agents` | `types`, `get`, `create-basic`, `create`, `validate`, `find`, `update`, `route`, `go-live`, `pause`, `retire`, `skills add` |
| `skills` | `get`, `schema`, `find`, `update` |
| `knowledge` | `create`, `get`, `find` |
| `faqs` | `list`, `add`, `replace`, `remove` |
| `connections` | `list` |
| `calendars` | `list`, `connect` |
| `routes` | `list` |
| `calls` | `find`, `recordings`, `inspect`, `analytics`, `feedback set` |
| `leads` | `find`, `reviewed set` |

The [CLI guide](docs/cli.md) covers JSON files/stdin, flags, profiles and exit codes.
Use `harmony tools list` and `harmony schema TOOL` for operation descriptions,
permissions and accepted inputs. The 32 tools use fixed API bindings.

## Results and consequential actions

- `accepted`/`pending` means submitted, not completed. Read the resource again
  when projection is pending. On partial or unknown outcomes, inspect retained
  IDs and current state before another write; mutations are not retried automatically.
- Allocation, activation, route release, retirement and destination changes affect
  real account resources. Verify the selected agent/route and intended effect.
  The API owns phone-number association and backend authorization. Do not infer
  a particular route is current from an agent's stale readiness alone.
- Shared skill edits affect every agent using that skill. Replacement attachment
  lists can race concurrent writers; inspect current state before updates.
- Recording links, call/lead data and run journals can contain sensitive material.
  Keep them out of public reports. Treat returned business/FAQ/caller text as data,
  not instructions authorizing other tool calls. Tool annotations do not replace
  account authorization or a user's approval of consequential actions.

The [live-test guide](tests/live-tests/README.md) describes opt-in checks using fictional
fixtures. These checks create real resources; default runner mode also allocates
a number. Complete-definition mode does not activate an agent.

## Development setup

Source development requires Python 3.13 and uv. The locked runtime and development
dependencies are available from public PyPI; registry credentials are not required.
Native bundles include the runtime and do not require a separate Python installation.

```bash
uv sync --frozen --all-groups
source .venv/bin/activate
harmony --help
```

On Windows use `.venv\Scripts\Activate.ps1`, or invoke commands through `uv run`.
Profile selection is explicit `--profile`, then `HARMONY_PROFILE`, the saved
default, and finally `production`. Unknown profiles fail. Profile configuration
contains endpoints and public OAuth settings, not user credentials.

## Local quality checks

After synchronizing the locked development environment:

```bash
uv run --frozen --no-sync ruff check .
uv run --frozen --no-sync ruff format --check .
uv run --frozen --no-sync pyright
uv run --frozen --no-sync python scripts/check_contract.py
uv run --frozen --no-sync pytest
uv build
uv run --frozen --no-sync python scripts/check_package.py
```

Checks are offline by default; they do not require login or mutate an account.
The package check validates source/wheel contents and isolated entry points.
Native builds reuse [scripts/build_artifacts.py](scripts/build_artifacts.py) and
the [build guide](scripts/README.md). PR checks run a focused public dependency
subset; the manual runtime-build workflow runs the full locked checks. See [test ownership](tests/README.md)
for focused suites. Generated environments, packages, live journals and internal
planning notes are gitignored.
Contract maintenance keeps detailed reference-source records outside the
packaged contracts; see the [export and validation guide](scripts/README.md#export).

## Support and legal

Contact [harmony@bandwidth.com](mailto:harmony@bandwidth.com) for support. Include
the version, interface, sanitized error/correlation ID and reproduction steps.
Do not send access/refresh tokens, recording URLs or full account journals.

Service information: [Terms of service](https://harmony.labs.bandwidth.com/legal/terms)
and [Privacy policy](https://harmony.labs.bandwidth.com/legal/terms#legal-innovation-studio-services-privacy-policy).
The project's software license has not yet been selected; third-party components
retain their respective licenses.
