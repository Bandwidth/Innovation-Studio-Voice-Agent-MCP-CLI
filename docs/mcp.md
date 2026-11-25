# Local MCP server

The local stdio server exposes the existing **32 business tools**, plus one MCP-only **`sign_in`** tool, through
`harmony mcp serve`. It uses the same operation functions, saved user session,
HTTPS client, and session handling as the CLI. It uses the reference server's
low-level MCP SDK version: `mcp==2.2.0`.

## Agent configuration discovery

Initialization instructions and `tools/list` explain the variable convention:
`variables.agent_role` is personality, `variables.business_name` is the business
name, and `variables.business_description` is its description. Complete creation
nests these under `definition.agent.variables`. Personality should be a short
description of tone and manner. `describe_agent_types` supplies the live
supported/required keys for the chosen agent type.

The create/update input schemas include a variables example. CLI discovery uses
the same descriptions and schemas through `harmony tools list`,
`harmony schema create_agent`, `harmony schema update_agent`, and
`harmony schema agent-definition`. No top-level aliases or additional tools are
required.

MCP advertises the creation/attachment modes as an object schema with explicit
mode guidance, without root-level union keywords that some Claude deployments
reject. CLI schemas and dispatch retain the complete exclusive-mode validation;
unsupported combinations are still rejected before API calls.

### Complete and granular creation

The server supplies this guidance through initialization instructions, tool
descriptions and input schemas. The host does not need to read repository files.

1. Call `describe_agent_types` for required profile variables and
   `describe_skill_configuration` for each selected skill's configuration.
2. For complete creation, call `create_agent` with only `{"definition": DOCUMENT}`.
   Its advertised schema covers agent settings, ordered new/existing skills and
   an optional new/existing knowledge base with FAQs. See
   [agent definitions](agent-definition.md) for the document format.
3. For granular creation, use primitive `create_agent`, the knowledge-base/FAQ
   tools, `update_agent` and `add_agent_skill`. Attach an existing skill using
   only `agent_id` and `skill_id`; additions preserve observed attachments.
4. Read the agent and related resources to confirm configuration/readiness.
   Complete creation does not allocate a number. When the user requests live
   calls, `go_live_agent` allocates and activates a number; `route_calls_to_agent`
   instead activates an existing endpoint.

On partial or unknown outcomes, inspect returned IDs and current state, then use
ordinary update/add tools to finish missing work. Do not repeat the entire
creation request. Both paths use the same 32 business tools and shared operations.

## Launch

Sign in explicitly before using account tools:

```bash
harmony --profile production setup
harmony --profile production mcp serve
```

Signed-out `tools/list` offers only `sign_in`, without starting a browser.
The built-in `production` profile defaults to browser login. Ask the agent to
sign you in and complete these explicit steps:

1. Call `sign_in` with `{"action":"start"}`. It returns promptly while login runs.
2. Show `authorization_url` to the user as soon as it is available, even if
   `browser_opened` is true; that flag records the opener result, not visibility.
   The user completes sign-in in a browser that can reach the callback.
3. Call `sign_in` with `{"action":"status"}` after its `retry_after_seconds`
   delay. Keep checking while pending, without repeatedly starting login.
4. After success, refresh tools or reconnect if the host caches discovery.
   Legacy MCP connections receive a tool-list-change notification. Hosts using
   newer subscription-based protocols may require an explicit refresh.

`sign_in` also supports `{"action":"cancel"}` to cancel the pending attempt.
Only one attempt runs per server process. Browser mode waits up to 600 seconds for
browser consent; the full attempt is bounded to 720 seconds. `phase: preparing`
means discovery/callback setup is still in progress, with `browser_opened: null`.
`phase: awaiting_browser` includes `authorization_url`, `expires_at` and
`expires_in_seconds`. Browser-launch delays do not hold up this handoff or the
callback. Cancel/start creates a new link and deadline; old links are invalid.
Cancelling or disconnecting closes the pending callback and does not log out an existing saved session.
Duplicate starts reuse a pending attempt; an API-verified session is reused
without opening another browser. No credentials, URLs, profiles or endpoints
are accepted as tool inputs. Only browser/device instructions and safe status
metadata are returned; tokens, device credentials, callback codes and PKCE verifiers remain private.

For any host with a remote or sandboxed browser that cannot reach the MCP
process's localhost, use the same executable with the built-in device profile:

```json
{
  "mcpServers": {
    "harmony": {
      "command": "/absolute/path/to/harmony",
      "args": ["--profile", "production-device", "mcp", "serve"]
    }
  }
}
```

Then `sign_in` with `{"action":"start"}` uses device login automatically. This
configuration works across MCP applications and operating systems; no host-name
detection or separate download is needed. For optional CLI setup, status, resource
commands or logout, use the same `--profile production-device`.

An explicit method also selects the matching bundled OAuth registration and
active session for subsequent tools on the current connection:

```json
{"action":"start","method":"device"}
```

While `phase` is `awaiting_device_approval`, always show `verification_uri` and
`user_code` so the user can approve in any browser. Status also includes
`verification_uri_complete` when available, `expires_at` and the decreasing
`expires_in_seconds`. The same instructions remain available on every pending
status response. The private `device_code` is kept inside the OAuth client;
the user enters only `user_code` on the auth website, never into chat or a tool.
The MCP process polls privately, honoring the server interval and `slow_down`.
Device approval waits up to 900 seconds or the code's server expiry, whichever
comes first; the full attempt is bounded to 1020 seconds. Omit `method` to use the
active profile's default, or choose `"method":"browser"` for browser PKCE. Cancel
the current attempt before choosing another method. Pending duplicate starts keep
their original flow and instructions.

Browser login uses client `965d84f9-c124-4009-8c6e-02ea56173ff5`; device login
uses `16241ecd-041b-4dd2-8526-9896c555e7fb`. Sessions and refresh requests remain
bound to their OAuth client. Both are public registrations; no client secret is
embedded or requested. Explicit method changes last for this MCP process;
reconnecting restores the profile in the host's launch configuration. Configure
`production-device` for a lasting device-login default. Custom client/issuer
overrides remain in effect and must support the selected grant.

An existing browser login can also be completed through the user-operated
`harmony --profile production auth complete` command on the host. It privately
relays the final browser redirect into the existing PKCE attempt; do not paste
callback codes or redirect URLs into chat or MCP arguments. See
[manual browser callback completion](cli.md#manual-browser-callback-completion).

A saved session exposes **33 MCP tools: all 32 business tools plus `sign_in`**.
The backend validates opaque access tokens and enforces resource permissions. The CLI's static inventory
and schemas retain the original 32 business tools. Logout and expiry remove
business tools from fresh discovery; cached tool names never preserve access.
Account calls still return `authentication_required` (401), with no automatic
browser launch or mutation retry. Sign in explicitly through `sign_in` or the
CLI. Native-store or network outages remain errors, not proof of sign-out.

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

## Packaged Harmony plugin

The repository's root `.cursor-plugin/marketplace.json` contains one Harmony
entry at `plugins/harmony/`. That plugin's manifest selects its own `mcp.json`,
which runs `${CURSOR_PLUGIN_ROOT}/bin/harmony` with
`--profile production mcp serve`. The host expands the installed-root placeholder;
there are no user-supplied token variables, server URLs or ports to configure.

Follow the [plugin setup guide](../plugins/harmony/README.md) for explicit browser
sign-in through the installed launcher on the same machine/profile. Refresh tools
or reconnect after setup. Disable an older manual Harmony entry when using the
plugin to avoid duplicate registrations. The CLI and MCP share the normal saved
session; discovery checks session availability and does not initiate login.

The runtime release is not pinned yet, so this packaging is not a published or
installable marketplace release. The launcher fails before download until its
approved checksum is configured. Installed-host acceptance and real public
GitHub delivery still require separate verification.

## Claude Desktop and Claude Code

Claude Desktop supports MCPB for standard installations with Extensions and a
platform-specific upload ZIP for third-party (3p) installations using the Code
tab. Claude Code also supports direct native registration and the existing
MCPB-compatible marketplace option.
Both routes use the same runtime, 32 business tools, sign-in tool and saved
session; neither requires Node.js or Python. Native release pins and public delivery remain pending.
Direct Claude Code registration does not require extension or MCPB support.
For editions with Chat/extensions disabled, use the Code tab's direct MCP route
if local stdio servers are permitted. This does not enable ordinary Chat tools.

### Claude Desktop

Choose the option your Desktop edition supports:

| Desktop edition | Download from the same GitHub Release | Install |
| --- | --- | --- |
| Standard Desktop with Extensions enabled | `harmony-VERSION.mcpb` and its `.sha256` | Open the bundle with Claude or use **Install Extension…** in the Extensions settings. |
| Third-party (3p) Desktop with Extensions disabled | `harmony-VERSION-claude-TARGET.zip` and its `.sha256` | **Customize → Plugins → Upload plugin**; drag/drop or select the ZIP, enable Harmony, then start a fresh **local Code session**. |

For the ZIP path also download `harmony-VERSION-claude-TARGET-setup.md` (and its
`.sha256`) from that release. It contains installation steps and the prompt to
paste after enabling the plugin. The same instructions are inside the ZIP as
`README.md`. Keep the version/target consistent across downloads. Select the
execution machine's target: `macos-arm64`, `macos-x86_64`, `windows-x86_64`, or
`linux-x86_64` for a compatible local Code host. Linux ARM currently has only
native-archive distribution, not an automated Claude ZIP installer.

The ZIP is a small standard Claude plugin, not an MCPB renamed to ZIP. Its root
`.claude-plugin/plugin.json` and `.mcp.json` register a local stdio process using
`${CLAUDE_PLUGIN_ROOT}`. It reuses the existing native installer to download the
matching native release, verify the embedded SHA-256 and cache it with `_internal`.
Subsequent starts reuse that cache. It contains no token, per-user executable
path, Python/Node dependency or embedded native archive. Uploads prohibit nested
ZIPs; PyInstaller's internal `base_library.zip` stays inside native distribution.
The MCPB instead includes its selected native runtimes inside the bundle.

After either installation, ask Claude to use `sign_in`, complete browser login,
and refresh tools if needed. A valid session is reused. Both routes expose the
same 32 business tools plus `sign_in` and share the OS credential store. Use only
one Harmony connection for the test; report duplicates before changing them.
The 3p ZIP route operates in the local Code tab; it does not enable extensions
or local MCP tools in ordinary Chat. A cloud/remote session does not inherit a
local workstation's installation. Managed policies still control availability.

The owner reported successful private Mac ARM ZIP installation in the 3p app.
Production release download, other OS/architectures and standard Desktop MCPB
acceptance remain separate checks. Before publication, use only the supplied
private review ZIP/cache; its pin is not a public-release download test.

See [Claude's upload requirements](https://platform.claude.com/docs/en/manage-claude/plugins-api#upload-requirements)
and the [desktop-extension guide](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop).

### Claude Code: direct MCP installation

Use this route without installing a marketplace plugin or MCPB. Obtain this
repository through its approved public download/clone, or reuse an existing
local copy. In the commands below, replace the plugin path with that copy's
actual `plugins/harmony` directory. Run setup on the same machine and OS user
as Claude Code, including a local Code-tab session in the Desktop app.

On macOS or Linux x86_64, capture the existing installer's output:

```sh
harmony_executable="$("/absolute/path/to/repository/plugins/harmony/bin/install-runtime")"
```

On Windows x86_64, use PowerShell:

```powershell
$harmonyExecutable = & "C:\path to repository\plugins\harmony\bin\install-runtime.ps1"
if ($LASTEXITCODE -ne 0) { throw "Harmony installation failed." }
```

Continue only if installation succeeds and prints an absolute executable path.
The existing installer selects the native target, verifies the pinned release
SHA-256 and retains `_internal` beside the executable. It reuses the cache on
later runs. An `unreleased` pin stops setup; do not substitute a URL, checksum,
package or source build. With an already verified native installation, use its
absolute executable path and skip installation.

Check `--version`, then register the executable below. Once connected, ask the
agent to call `sign_in` and complete browser login yourself. The MCP process
handles the callback, API verification and credential storage without opening
an agent-controlled terminal. A valid saved session is reused. If the host also
restricts the MCP process, report that actual policy error rather than weakening
protections. CLI setup remains an optional alternative; it can require execution
approval for normal session/store/browser access outside a tool sandbox.

Before registering, inspect `claude mcp list` and the relevant `claude mcp get`
entries without dumping credentials. Reuse an existing Harmony connection's name
and scope after confirming its effective profile; preserve unrelated servers.
Ask which connection is intended if matches are ambiguous. Do not automatically
remove an existing MCPB plugin. The example assumes `harmony` is an unused name.

On macOS/Linux, after successful installation:

```sh
claude mcp add --transport stdio --scope user harmony -- "$harmony_executable" --profile production mcp serve
claude mcp get harmony
```

On Windows, after successful installation:

```powershell
claude mcp add --transport stdio --scope user harmony -- $harmonyExecutable --profile production mcp serve
claude mcp get harmony
```

After registration, use the MCP `sign_in` action if needed. `--scope user`
makes the connection available across local projects. To use only one project, run the add command from that project with
`--scope project` instead. Claude writes **`.mcp.json`**, with the leading dot,
and prompts for approval when the project server loads. Its entry has this form:

```json
{
  "mcpServers": {
    "harmony": {
      "type": "stdio",
      "command": "/absolute/path/to/installed/harmony",
      "args": ["--profile", "production", "mcp", "serve"]
    }
  }
}
```

The command is the installer's returned executable, **not** the Linux-only
`plugins/harmony/bin/harmony`. Do not reuse Cursor's `mcp.json` or
`${CURSOR_PLUGIN_ROOT}`. Prefer Claude's CLI to merge registration into existing
settings; do not overwrite other servers with the example. User scope is stored
by Claude in its user configuration rather than a project `.mcp.json`.

Start a fresh local Code session or reconnect with `/mcp`. Confirm discovery and
one owned-resource read. Claude starts the executable over stdio; no terminal
server, HTTP endpoint, MCPB import or `claude mcp login` is needed. Harmony's
explicit `sign_in` tool or CLI setup owns login. Expiry requires explicit sign-in;
it does not open a
browser during account calls. An upgrade reruns the installer and updates only
the chosen registration to the new absolute executable. Removing that connection
does not delete the cached runtime or saved session.

See [Claude's stdio registration and scope documentation](https://code.claude.com/docs/en/mcp).

### Copy/paste setup prompt for Claude Code

Use this after the approved native release is published and pinned, in a local
Claude Code session with terminal access. Desktop's Code tab must run on the
machine holding the runtime and OS-store session. Remote/cloud sessions do not
inherit this local installation. MCPB support is unnecessary for this route.

```text
Install and connect Harmony directly as a local stdio MCP server using:
https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI

Follow docs/mcp.md's Claude Code direct installation route. Reuse a local copy
or obtain the official repository without installing its marketplace plugin or
MCPB. Run its existing native installer for this execution machine, verify the
pinned release and capture the absolute executable path. If pins are unreleased
or the asset is unavailable, stop and report the blocker. Do not compile from
source, add runtimes or replace hashes/URLs. Preserve the complete native runtime.
Check its version. Register first, then use the advertised sign_in tool to
start browser login if needed and check status after the returned delay. Let me
complete browser sign-in; show its authorization_url if the browser did not open.
Do not open a terminal or run CLI setup merely to work around the Bash sandbox.
Request execution approval for restricted installation commands; do not change
policies. Never request tokens/passwords or inspect raw keyrings.
Inspect existing Harmony MCP entries and preserve their names/scopes and other
servers. Ask if matches are ambiguous; do not silently remove an MCPB plugin.
Register the absolute executable through claude mcp add with stdio, user scope
and arguments --profile production mcp serve. Use harmony only if the name is
free. Do not use Cursor placeholders or its Linux-only launcher. Verify the
saved command/args, then reconnect or give me a fresh-session continuation.
Confirm discovery of all 32 business tools plus `sign_in` after login, one owned-resource read/CLI equality
and a cached restart. Keep records out of the report and do not mutate resources.
```

### Claude Code: MCPB marketplace option

For clients with MCPB plugin support, add this repository as a custom marketplace,
then install Harmony:

```text
/plugin marketplace add Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI
/plugin install harmony@harmony-plugins
```

The shell equivalents start with `claude plugin` instead of `/plugin`. The root
`.claude-plugin/marketplace.json` selects the same `plugins/harmony/` directory
as Cursor. Its Claude-specific manifest points to the versioned GitHub MCPB URL;
Claude Code downloads/extracts it into `.mcpb-cache/` under the installed plugin.
The existing Cursor manifest still selects its Linux launcher. Use a Claude Code
version with [MCPB plugin support](https://code.claude.com/docs/en/plugins-reference#mcpservers).
A missing release/download error is a packaging issue; signing in will not fix it.

### Sign in through the installed bundle

Prefer the MCP `sign_in` tool after connection; it needs no agent-controlled
terminal. The commands below remain the optional CLI route.

In Claude Code, run `claude mcp list` to see the expanded Harmony command.
For Claude Desktop, use the command shown in its MCP server configuration/logs.
Use that executable path to locate the active bundle. It contains `manifest.json`, `SETUP.md`, `bin/` and
`server/`. Open a terminal there. On macOS/Linux:

```sh
./bin/harmony --profile production setup
./bin/harmony --profile production auth status --verify --json
```

On Windows, in PowerShell:

```powershell
.\server\windows-x86_64\harmony.exe --profile production setup
.\server\windows-x86_64\harmony.exe --profile production auth status --verify --json
```

The POSIX selector chooses the matching CPU. Windows runs the native executable
directly. With an absolute Windows path containing spaces, use PowerShell's
`& "C:\path to bundle\server\windows-x86_64\harmony.exe" --profile production setup`.
The commands above are optional CLI login. Alternatively, use the MCP `sign_in`
tool without a terminal. Complete browser sign-in yourself, then refresh tools
or reconnect. Credentials remain in the normal OS store, outside the bundle and
chat. Signed-out discovery offers only `sign_in`; expiry returns
`authentication_required` (401) on business calls and does not open a browser. The bundle's `SETUP.md` also covers logout and session
reuse. Disable older manual Harmony entries to avoid duplicate registrations.

## Codex local plugin setup

Codex reuses this repository's `.claude-plugin/marketplace.json` and the same
`plugins/harmony/` folder. Its `.codex-plugin/plugin.json` exposes the
`harmony-setup` skill. The current adapter uses native archives and an explicit
setup step; it does not ask Codex to import the Claude MCPB or launch a
Cursor-specific command.

Install Harmony through the desktop Plugins UI or, once native release hashes
are pinned, through the CLI:

```bash
codex plugin marketplace add Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI
codex plugin add harmony@harmony-plugins
```

If Harmony is already installed, continue with its setup skill instead of
repeating marketplace/plugin installation. In a new Codex session, ask it to use
Harmony's setup skill. The skill resolves
its own installed folder and runs `bin/install-runtime` on Mac/Linux or
`bin/install-runtime.ps1` through Windows PowerShell. These installers support
Mac arm64/x86_64, Windows x86_64 and Linux x86_64. Linux ARM remains a manual
native-archive installation. Linux requires glibc 2.35 or newer and an unlocked
Secret Service/browser/D-Bus session for sign-in. An `unreleased` pin stops installation; do not
substitute another download or checksum.

The installer returns the absolute cached executable path after verifying the
pinned archive. Linux reuses the existing launcher/cache. Mac uses `shlock`, curl,
shasum and BSD tar; Windows uses built-in PowerShell/.NET and curl.exe. No extra
Python or Node installation is needed. Keep `harmony`/`harmony.exe` with `_internal`.
Windows execution and policy compatibility still require actual Windows acceptance;
its existing native build job now runs the local installer check.

Setup needs access to the normal user cache/session directories, credential
store, network and browser. The skill requests the host's execution approval
when a command needs access outside its sandbox. A native session-coordination
error is not proof of sign-out; a restricted browser launch can fail even when
the login configuration is correct. Retry the affected command once with the
required approval. If requests are disabled (such as `sandbox_approval=false`),
the host must permit that approval category before setup can continue. Permission
mode labels alone do not establish that access; automatic review is not required.
The skill does not change permission policies or require Full Access. See
[Codex approval categories](https://learn.chatgpt.com/docs/agent-approvals-security).

The user completes `--profile production setup` in the browser when a verified
saved session is absent. The skill lists existing Harmony stdio commands and
reuses their actual names, including names such as `harmony-local`. It confirms
the effective profile and asks which entry to use if matches are ambiguous.
For a new connection named `harmony`, it uses:

```bash
codex mcp add harmony -- /absolute/path/to/harmony --profile production mcp serve
codex mcp get harmony --json
```

Quote paths containing spaces. The host then starts the cached executable over
stdio; no download or login occurs during MCP startup. Refresh MCP connections
or start a new session and inspect `/mcp`. Use Harmony's own setup for login,
not `codex mcp login`. Authentication and API permissions remain unchanged.

The setup skill preserves other MCP entries and checks for an existing Harmony
connection before replacing it. A plugin upgrade does not silently repoint a
separately registered server; rerun setup to adopt a newly pinned runtime.
Removing the setup plugin does not remove that server or saved session. Use
`codex mcp remove NAME` with the selected entry name to remove the connection and the installed Harmony
executable's `--profile production auth logout` when you want to clear its session.

Local catalog/skill discovery, Mac installation/cache reuse and absolute command
registration were checked with Codex 0.166.0. Its actual MCP client also discovered
32 tools, read an owned agent with matching CLI data, and repeated the read after
restart without another sign-in. This used a private Mac ARM review runtime;
public downloads, Windows and desktop-UI acceptance remain separate checks. See the
[official local-plugin guide](https://developers.openai.com/plugins/build/plugins).

### Copy/paste setup prompt for Codex

Use this in a local coding session with terminal access and an available Codex CLI
supporting the plugin/MCP commands above. A desktop chat window alone does not
establish those capabilities. Harmony needs no Python or Node installation;
Codex itself is a prerequisite and has an
[official standalone installation path](https://learn.chatgpt.com/docs/cli).
The user needs a browser and access to the OS credential store on that machine.

These are post-release instructions: the current `unreleased` catalog entries
correctly stop installation. After the reviewed release is published and pinned,
copy this into the supported Codex session:

```text
Set up Harmony on this machine from the official repository:
https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI

Follow docs/mcp.md. Reuse an installed Harmony plugin, or install it from its
shared marketplace using the host UI or supported CLI. Use its harmony-setup
skill. Check that the Codex CLI is available first;
if it is missing, explain the prerequisite rather than installing other runtimes.
Use only the pinned native release and verify its checksum. Preserve my other
MCP connections, reusing the actual name of an existing Harmony connection.
Request command-level execution approval when setup needs cache/session writes,
network, native credential storage or browser launch outside the sandbox.
If approval requests are disabled, explain the required host capability and stop;
do not change permission policies. Let me complete browser sign-in and native
store prompts; keep credentials out of chat. Confirm connection with one owned-resource read and a cached restart, then
report the installed version and result. Do not create or change account resources.
If the release is unavailable or unpinned, stop and report that exact issue.
```

For a later agent-creation request, use the existing configuration discovery and
complete/granular flow described above. Installation verification itself remains
read-only. The host and Harmony process must run on the same execution machine;
choose that machine's OS/CPU rather than the browser's OS. Windows-native and
WSL sessions use different homes/configuration and must be treated separately.

## Configure a local host during development

Run setup from this checkout so the host and CLI use the same environment:

```bash
.venv/bin/harmony --profile production setup
.venv/bin/harmony --profile production auth status --verify
```

From the project root, generate a command entry containing the actual absolute
interpreter path, including spaces safely as JSON:

```bash
.venv/bin/python -B - <<'PY'
import json
import sys

print(json.dumps({
    "command": sys.executable,
    "args": ["-m", "harmony_client", "--profile", "production", "mcp", "serve"],
}, indent=2))
PY
```

Copy that command/args entry into the host's local stdio server configuration.
The surrounding configuration format depends on the host; this entry is not a
marketplace/plugin manifest. Keep the interpreter path inside `.venv`: resolving
its symlink to the system Python would lose the project environment. On Windows
the environment's interpreter is `.venv\Scripts\python.exe`. No working-directory
setting is required after the package is installed into that environment.

The host owns launching the subprocess. It does not connect to a server that
was separately started in a terminal. If the host cannot find `harmony` on PATH,
the generated absolute Python command avoids that dependency. To run the setup
command mentioned in protocol errors, use `.venv/bin/harmony` from the checkout
or activate the same environment first.

## Login, refresh, and reconnect

Initialization returns guidance from `mcp/instructions.py`, including the exact
setup command for the selected profile and rules for interpreting asynchronous
and partial results. It succeeds while signed out and never starts login.

| Session state | MCP behavior | User/host action |
| --- | --- | --- |
| Signed out | Initialization succeeds; listing offers only `sign_in`; business calls require authentication | Start explicit sign-in through the tool, or use CLI setup |
| Setup completes while connected | The next `tools/list` reads the saved session and returns all 32 business tools plus `sign_in` | Refresh tools; reconnect if the host caches tools or stopped the failed connection |
| Saved token needs refresh | The shared SessionManager refreshes automatically when permitted | No second login while refresh succeeds |
| Refresh cannot recover the session | Subsequent requests require login | Use `sign_in` or CLI setup, then refresh/reconnect |
| Backend permissions change | The catalog stays the same; API calls receive the backend access decision | Follow the returned permission error |
| CLI logout | Fresh lists offer only `sign_in`; business calls fail authentication | Sign in explicitly again when needed |

Use the same profile for setup and the host command. Each request rereads the
profile-bound credential store, so another CLI process can save or remove the
session without a token handoff to the harness. A request already dispatched
may finish after logout. This does not add server-side permission/revocation
polling: local checks establish session availability, and the API validates the
token and enforces authorization. A permission-denied error does not itself call for login.

After a sign-in attempt, legacy MCP connections receive a tool-list-change
notification. Newer subscription-based protocols may need an explicit refresh.
Fresh list requests on an existing connection and ordinary reconnection are
supported; the host's refresh UI and cache policy determine which to use. If profile endpoint,
client, or scope settings change, rerun setup and restart the host process so it
loads the new configuration. See [login and profiles](cli.md#login-and-profiles)
for native storage and profile configuration.

## Catalog and dispatch

`mcp/tools.py` builds the catalog from the reviewed public registry and bundled
input schemas. Each tool declares its description, annotations, required Harmony
permissions, category, and shared result schema. No OpenAPI fetch or provisioning
application import is needed. Private REST bindings are not public tools.

`create_agent` accepts either flat primitive fields or an exclusive `definition`
object. Its combined local schema extends the exported primitive schema without
changing the REST snapshot or adding a tool. Primitive mode uses a write request;
complete mode uses reads and writes authorized individually by the backend.
Discovery lists the tool without interpreting access-token permissions. See
[Agent definitions](agent-definition.md) for the document, execution sequence,
deadline, and retained partial progress. Hosts that request progress receive step
notifications. Complete creation never allocates a number or activates the agent.

`tools/list` checks the current saved session. Signed-in sessions receive all
32 business tools plus `sign_in`; signed-out sessions receive only `sign_in`.
Returned schemas cannot mutate the cached catalog. The small catalog is returned
in one page. Listing a tool does not establish permission to use a resource.

`tools/call` resolves only registered names through `operations.OPERATION_HANDLERS`,
the same fixed function table used by the CLI. Each call has a fresh Invocation.
The shared OperationContext validates the public input and the HTTP client
obtains the current session for each request; the backend enforces permissions.
Listing a tool does not bypass backend authorization.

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
The transport adds no automatic mutation retry or resume mechanism. Complete
creation and existing-skill attachment use bounded projection reads in the
shared operations; other accepted updates require explicit readback.

Unknown/private names return a safe `unknown_tool` result without contacting
the session provider or API. Input, permission, and API errors use the shared
sanitized result model. Unexpected failures omit exception details; a mutation
whose outcome cannot be established is conservatively marked unknown.

Missing login exposes only the bootstrap tool. Other discovery failures use JSON-RPC errors:

| Condition | Error | Recovery |
| --- | --- | --- |
| Missing login or mismatched profile | Only the `sign_in` tool is listed | Start explicit sign-in or run CLI setup, then refresh tools |
| Session verification unavailable | `-32002` | Retry once verification is available |
| Unsupported cursor | `-32602` | Omit the cursor |

Authentication failures during a tool call return `isError` with the shared
authentication error and a profile-specific setup command in the text summary.
The structured error/progress envelope remains unchanged. Startup never opens a
browser. There is no additional harness token or HTTP MCP listener. The CLI and MCP process read the same
profile-scoped credential store. Hosts may cache tools: this server handles
fresh `tools/list` requests and notifies legacy clients after MCP sign-in completes.
External CLI login/logout and expiry require a refresh when the host caches tools.

## Shared lifecycle and checks

`mcp/server.py` creates a `Server[MCPRuntime]` with one SDK lifespan. That
lifespan owns a lazy session provider, one pooled ProvisioningClient, one
OperationContext and a bounded sign-in controller. Constructing/initializing the server does not read credentials,
check grants, open a browser, or contact the API. Cleanup cancels pending login before closing pooled API connections; it is
shielded from SDK cancellation so the callback and connections close reliably.

The local transport uses the SDK stdio context rather than the hosted
reference's Streamable HTTP session manager. Outbound API calls retain the
existing HTTPS and authentication behavior. This follows the SDK's
[low-level server lifespan contract](https://py.sdk.modelcontextprotocol.io/advanced/low-level-server/).

Offline tests cover lifecycle/cancellation, all 32 schemas and annotations,
current-session availability, backend permission denials, validation/private-name
rejection, direct/composed dispatch, pending/partial/unknown results, SDK client
protocol modes, and actual subprocess stdio listing/calls/EOF. They use test
sessions and mock HTTP transports, without the user's keychain or production.
Package checks verify bundled MCP schemas/dispatch and isolated-wheel EOF exit.
Shared-session tests run CLI setup, account verification, and logout against
the real SessionManager/credential-store interfaces using opaque test credentials
and an in-memory keyring. OAuth tests separately validate signed OIDC ID tokens
with Authlib/joserfc. Both an existing connection
and a new connection pick up setup; backend permission denials and logout affect later
requests. Actual browser/native-keychain and workstation-host acceptance remain
separate; see the [manual host checklist](#manual-host-acceptance).

## Manual host acceptance

1. Generate the local command entry above and add it to the intended host.
2. Connect and confirm initialization includes the selected profile's setup
   instructions. Startup must not open a browser.
3. While signed out, confirm only `sign_in` is listed. Ask the agent to start it,
   complete browser sign-in, and let it check status. Refresh tools/reconnect;
   a read/write user sees 32 business tools plus `sign_in`. CLI setup is optional.
4. Use a read such as `find_agents` and compare the account with CLI output.
5. During a deliberate logout test, run `harmony --profile production auth logout`,
   then request a fresh list or account read. Only `sign_in` should be listed,
   and the business read should require login. Sign in explicitly again and confirm recovery. Logout also affects other processes on that profile.

These steps read account state except for the explicit login/logout
actions; resource mutations are not required for host/session acceptance.


## Boundary evaluation

Run the existing offline boundary checks before a live evaluation:

```bash
.venv/bin/python -m pytest tests/unit/test_mcp_security_boundaries.py tests/unit/test_mcp_tools.py -q
```

See [test ownership](../tests/README.md) for the remaining focused suites. These
checks use controlled sessions and HTTP mocks, not live account credentials.
A mock can assert that a rejected input made no HTTP request; a live error alone
does not establish that without service logs. A host refusal is not proof that
the server received or rejected a request.

Live checks require an owned disposable fixture and a bounded approved scope.
Treat returned FAQ/caller text as data, keep credentials outside prompts, and do
not perform destructive or cross-account probes without explicit authorization.
Endpoint names are inspectable in a distributed client; API authorization must
hold independently of frontend or MCP visibility.
