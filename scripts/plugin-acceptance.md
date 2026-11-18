# Private plugin acceptance

This pass checks the local plugin before anonymous GitHub downloads or marketplace
installation are available. It uses a copied plugin, a locally supplied archive
and an isolated download fixture. It does not change the production catalog,
publish a release or add a runtime URL override.

## Offline maintainer check

On Linux x86_64 with the project's Python 3.13 development environment, select a
reviewed Linux archive and its known SHA-256:

```sh
uv run --frozen --no-sync python scripts/check_plugin.py \
  --archive /path/to/harmony-VERSION-linux-x86_64.tar.gz \
  --sha256 REVIEWED_ARCHIVE_SHA256 \
  --output-dir /path/to/new-private-fixture
```

The output directory must not already exist. The checker copies the actual
marketplace/plugin files, changes only the copy's runtime pin, and verifies the
archive before execution. It runs the configured command through cold MCP
initialize/validation/ping/EOF, then checks cached CLI discovery without another
download. The session/config/cache used for these offline checks are isolated;
no browser, account request or keyring access is required.

The native Linux build job runs this check after creating its archive. Unit tests
cover launcher failures, concurrent starts, cancellation and process behavior.
Other platforms skip the Linux-only launcher cases; manifest/fixture checks still
run. None of these results proves actual Grok import or public download availability.

The output contains a private handoff copy, archive, test-only curl fixture,
`prepare.sh`, this guide as `ACCEPTANCE.md`, and `offline-report.json`. If a check
fails, inspect the error and retained directory; a partial directory without a
passing report is not an accepted handoff. Use a new output directory for retry.

## Grok Bot handoff

Transfer the complete private fixture directory to the Bot's computer through
the same approved file-transfer method used for native review archives. Keep the
directory together and run the following from its root on Linux x86_64:

```sh
./prepare.sh
./plugins/harmony/bin/harmony --profile production setup
./plugins/harmony/bin/harmony --profile production auth status --verify --json
```

`prepare.sh` uses the local archive through a test-only transport for that one
command. The real launcher verifies and caches it under the normal user cache.
It neither signs in nor changes the caller's shell environment. Later launches
use that cache; no GitHub credentials or source compilation are required.
This fixture is not an approved public release, even if the offline checks pass.

The user completes browser sign-in. Do not give the agent passwords, tokens or
copied keyring contents. Use the ordinary browser, D-Bus and Secret Service
environment; do not add a fixed bus address or new auth scopes for this pass.

If the host supports loading a local plugin, use the copied repository root and
its marketplace manifest. Otherwise configure a custom local stdio server with
the absolute path to `plugins/harmony/bin/harmony` and these arguments:

```json
{
  "command": "/absolute/path/to/private-fixture/plugins/harmony/bin/harmony",
  "args": ["--profile", "production", "mcp", "serve"]
}
```

Disable an older manual Harmony entry during the test to avoid duplicate tools.
Record whether this was a local plugin import or a custom MCP command; the latter
does not establish marketplace parser/install behavior.

## Bounded account and lifecycle pass

Use account reads only. Do not create/delete agents, edit FAQs/skills, allocate
numbers, change routing or initiate calendar consent for this delivery check.

| Check | Expected result |
| --- | --- |
| Discovery after setup | Tools match account permissions; a read/write account exposes 32 business tools plus `sign_in`. |
| CLI and MCP read parity | Find the same account-owned agent and read it through both interfaces. If none exists, compare an owned knowledge base and record the agent-read gap. |
| Process restart | Stop only the test MCP process, reconnect, and repeat a read without signing in again. |
| Logout propagation | Run `./plugins/harmony/bin/harmony --profile production auth logout`; later account reads from the running MCP process fail. This clears the shared local profile session. |
| Login recovery | Repeat setup and the read; recover on the existing process, refreshing tools/reconnecting if the host requires it. |
| Natural expiry | With no usable refresh credential, wait until the reported expiry and repeat a read: `authentication_required` (401), with no automatic browser opening. |

If refresh legitimately keeps the session active, record that the no-refresh
expiry case was not exercised. Do not modify the auth service or request extra
scopes to manufacture a result. Do not replay raw tokens against endpoints.

Record archive SHA-256, displayed build version, OS/architecture/glibc, import
method, permitted tool count and each result/gap. Keep passwords, tokens, full
resource records and recording URLs out of the report. Login itself is explicit;
the automated offline checker never performs these account/lifecycle actions.

Actual anonymous GitHub release download, marketplace installation and their
network/startup timings remain separate post-approval deployment checks. Local
fixture timings measure the launcher and process, not GitHub transfer latency.


## Claude Desktop ZIP upload acceptance

Choose the versioned ZIP and `-setup.md` for the execution machine from the same
GitHub Release, verify their sidecars, then use **Customize → Plugins → Upload
plugin**. Drag/drop the ZIP, enable Harmony and start a fresh local Code session.
Paste the released setup prompt. Standard Desktop with Extensions can instead
install the release MCPB; third-party (3p) editions may require the ZIP route.

Check startup, explicit MCP `sign_in`, 33-tool discovery for a read/write account
(including create_agent/add_agent_skill), one owned read and restart/session reuse.
This checks no mutations or phone allocation. Distinguish an existing cache from
an actual first GitHub download. Record host/edition, OS/CPU, ZIP/native hashes,
Harmony version and exact gaps. Preserve other connections and credentials.

The owner reported successful private Mac ARM ZIP installation in the 3p app;
this is not anonymous public-release or other-platform evidence. The updated
workflow's existing installer checker tests extracted ZIP cold/cache/stdio on
each native runner; account login and actual client UI still require live checks.
The web-app's future Connect your Agent tab is separate work.

## Claude direct MCP acceptance

For clients without MCPB installation, follow the
[direct native setup guide](../docs/mcp.md#claude-code-direct-mcp-installation).
Use the existing installer or an already verified native runtime. Record the
native archive checksum/build identity and the actual host/version/edition.
For a private rehearsal, use the supplied verified native cache rather than
changing production pins or fetching an unavailable release.

Register its absolute executable with `claude mcp add --transport stdio` and
arguments `--profile production mcp serve`. Preserve existing entries; use user
scope or project scope (`.mcp.json`) as selected. Confirm saved command/args,
explicit MCP `sign_in`, tool discovery, one owned read/CLI equality and restart/session
reuse with the bounded read-only checks above. A fresh Code session may be needed.
Record registration scope and any trust/execution approval prompt. No MCPB/plugin
installation is required, and a successful run does not prove either worked.
Desktop's local Code tab is Claude Code acceptance, not Chat-extension acceptance.

## Claude bundle acceptance

Use the final workflow-reviewed MCPB and its SHA-256, with the matching native
archives from the same source. Record the bundle's selected targets: a Linux-only
bundle cannot validate a Mac or Windows installation. Retain the existing
Grok/Cursor checks; the Claude adapter does not replace that launch path.

1. For Claude Desktop, verify and install the MCPB through its custom-extension
   UI as described in [the MCP guide](../docs/mcp.md#claude-desktop-and-claude-code).
   For Claude Code, install from the custom marketplace once the exact versioned
   asset exists and is reachable. Disable older duplicate registrations.
   `claude mcp list` shows the resolved command and connection; `plugin details`
   can omit bundle-provided servers from its component count.
2. Locate the active bundle root from that expanded command/configuration or
   server logs. Follow its `SETUP.md` to run the existing bundled CLI's
   `--version`, explicit `--profile production setup`, and
   `--profile production auth status --verify --json`. Confirm the displayed
   native target/source matches its reviewed build manifest and host CPU/OS.
   The human completes browser sign-in on that machine; keep credentials out
   of chat and configuration. No extra scopes or auth-server changes are needed.
3. Refresh tools/reconnect. Confirm the catalog matches the user's permissions.
   Read one owned agent using `get_agent` and the same installed CLI's
   `--profile production agents get --agent-id OWNED_AGENT_ID --json`; compare
   the identity and relevant configuration. If no agent exists, compare one
   owned knowledge base instead and record the agent-read gap.
4. Restart only this test MCP connection and repeat the read without signing in
   again. Check cache reuse and that diagnostics do not enter protocol stdout.
   A valid existing session should be reused; if it expired, record the clean
   auth failure and sign in explicitly. Do not request refresh grants or wait
   through expiry solely for this packaging pass.

Record host/version, OS/CPU, bundle SHA-256, displayed Harmony build version,
install method (real GitHub URL or local copied fixture), cold/cached startup,
permitted tool count, read parity and restart/session result. Account operations
are read-only; do not create/retire agents, change routing or allocate numbers.
Store sanitized evidence internally, with no tokens, full records or raw keyrings.

Before public approval, a copied Claude Code marketplace may point to a local
review MCPB as in [the build guide](README.md#claude-plugin-metadata). That tests
installation/resolution without GitHub downloads. It does not prove production
URL access. An unsigned/unnotarized development runtime is not distribution-signing
evidence. Run the real GitHub cold-download path after visibility approval; do
not weaken OS protections or add a tunnel to bypass the current review boundary.


## Codex setup acceptance

Use an already installed review plugin, or install through the desktop Plugins
UI or the shared catalog CLI (`codex plugin marketplace add` and
`codex plugin add harmony@harmony-plugins`). Use a copied local marketplace while
the release is private. The discovered skill is `harmony:harmony-setup` in the
tested CLI; ask Codex to use that skill. It resolves its loaded path rather than
assuming the marketplace source and install cache are interchangeable.

The skill invokes the platform installer, reuses or creates the explicit Harmony
login, and uses `codex mcp add` to register the resulting absolute executable with
`--profile production mcp serve`. Confirm that `codex mcp get <selected-name> --json`
contains that command/argument list and that unrelated MCP entries remain intact.
List existing Harmony commands and preserve their actual names (for example
`harmony-local`). A conflicting profile or ambiguous match requires the user's
intended connection to be clear. For cache/session, browser or network sandbox
restrictions, request execution approval for the affected command and retry once.
If the approval category is disabled, record that policy blocker; do not label
it an authentication failure or require a particular permission-mode name.

Refresh MCP or start a new session. Reuse the bounded Claude/account rows above:
permission-filtered discovery, one owned read compared with the same installed
CLI, then restart the connection and read again without login when the session
is still valid. Do not create/retire resources or allocate numbers for this pass.
Record the native archive SHA, OS/CPU, Codex version, displayed Harmony build,
actual catalog/skill path, install/cache behavior, registration and read/restart
results. Local transport fixtures do not prove anonymous release access or live
authentication. Native hashes still marked `unreleased` must not be substituted.

The separately registered MCP survives plugin removal; remove it with
`codex mcp remove <selected-name>` when desired. Logout uses Harmony's installed CLI and
clears its shared profile session. Do not delete unrelated configuration or caches.


### Recorded Codex acceptance — 2026-11-09

Codex CLI/app-server 0.166.0 on Mac arm64 connected to the native review runtime
`0.1.0+962559f1d19b.macos-arm64.dirty`. After explicit Harmony browser setup:

| Check | Observed result |
| --- | --- |
| Authenticated discovery | 32 tools, matching native CLI/MCP build identity; no discovery error |
| Owned-resource read | `get_agent` succeeded for an agent selected by `find_agents(limit=1)` |
| CLI/MCP parity | The same cached executable's CLI returned identical agent data |
| Connection restart | A new Codex app-server/MCP connection read the same agent without another login |
| Mutation/configuration scope | Four read operations in the successful pass; no account writes or saved Codex configuration edits |
| Evidence hygiene | Only sanitized outcomes and a hash of the resource ID saved; no tokens or resource records |

The client used process-local MCP configuration overrides and an ephemeral
protocol thread. The CLI and MCP used the ordinary production profile/OS
credential store; no credentials were copied into that test configuration.
One earlier listing succeeded before the temporary acceptance reader stopped on
its own nested-result parsing. Correcting the reader produced the complete pass;
that was not a product failure or a retried mutation.

This proves authenticated Mac/CLI transport and session reuse for that review
runtime. It does not prove public GitHub download, the final release bytes,
Windows, Mac Intel hardware, desktop UI, or execution of the public copy/paste
prompt against a released repository. Local plugin installation/cold/cache
proof remains in the earlier setup acceptance evidence. The sanitized live report
is retained under `dist/codex-client-acceptance-20261109/`.
