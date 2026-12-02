# Harmony

Create and manage Harmony voice agents, lead-qualification skills and FAQ
knowledge bases. Inspect calls/leads and manage call routing through the same
account permissions as the Harmony CLI. A signed-in session exposes 32
business tools plus a `sign_in` tool. The Harmony API authorizes each request.
The plugin discovers the latest stable native release and connects it over stdio.

## Grok Bot / Cursor requirements

- Linux x86_64 with glibc 2.35 or newer, on the machine running the MCP process.
- A Harmony account with the permissions for the actions you want to perform.
- A browser on this or another device for device-code sign-in, plus a D-Bus
  session and unlocked Secret Service on the MCP host for secure session storage.
- Standard Linux tools, including curl, GNU tar/coreutils and `flock` from
  util-linux. A separate Python installation is not required.

For Grok Bot, setup and execution happen on the Bot's computer. Installing or
signing in on a different machine does not transfer its saved session.

## Install and sign in

Install the **Harmony** plugin through your host's
plugin manager. It registers one local stdio server. Disable any previous manual
Harmony registration, such as `user-harmony`, to avoid duplicate tool sets.

Find the installed Harmony plugin directory: it contains this README, `mcp.json`
and `bin/`. Use the resolved command path in the host's MCP configuration or logs
to locate it. On that same machine, open a terminal in this directory and run:

```sh
./bin/harmony --profile production-device setup
./bin/harmony --profile production-device auth status --verify --json
```

Open the displayed verification link in any browser and enter the user code.
Complete sign-in and MFA yourself. Do not put passwords or
tokens in chat, plugin settings or MCP configuration. Setup verifies Harmony API
access and saves the session in the OS credential store. There are no API keys
or token variables to configure for this plugin.

CLI setup is optional once MCP is connected: ask the agent to use `sign_in`
with `{"action":"start","method":"device"}`, complete device sign-in, then check
action `status` after its returned delay. Status includes the verification link
and user code while awaiting approval. Signed-out
MCP discovery offers only this tool; initialization never starts login. Refresh
tools or reconnect after success. A read/write account can see the 32 business
tools plus `sign_in`. Only one bounded login attempt runs per server process.

## How the server starts

`mcp.json` tells the host to launch:

```text
${CURSOR_PLUGIN_ROOT}/bin/harmony --profile production mcp serve
```

`${CURSOR_PLUGIN_ROOT}` is expanded by the host to this plugin's installed root.
It is not a value you need to set in a terminal or the plugin's Configure page.
The host launches the process and connects over stdin/stdout; you do not start a
separate HTTP server or configure a port.

For a remote or sandboxed browser, configure the launch arguments as
`--profile production-device mcp serve` to make device login the default. When
using the plugin's default `production` arguments, an explicit `method: device`
on `sign_in` selects the device client and saved session for that connection.
Use `production` browser login when a browser can reach this machine's localhost.

On first use, the launcher resolves GitHub's latest stable release, downloads
that release's `.sha256` sidecar and native archive, and verifies before extraction.
It keeps the executable beside `_internal` in your private user cache. Later
launches reuse that installation offline. Run `./bin/install-runtime` to check
for a newer release and update the selected cache; a failed update preserves
the working installation. Restart the MCP connection after an update. It does not compile
anything or open a browser during MCP startup. Download/cache diagnostics go to
stderr; stdout is reserved for MCP messages while serving.

## Sessions and troubleshooting

The CLI and MCP server share the saved session for the selected profile. Use
`production-device` for device login or `production` for browser login, including
subsequent CLI account commands and logout.

| Situation | Action |
| --- | --- |
| Checksum download or verification fails | Check that the selected GitHub Release contains the matching archive and `.sha256` sidecar. Do not bypass verification. |
| Download fails | Check network access and release availability, then retry. Do not bypass checksum verification. |
| Only `sign_in` is listed | Start login through that tool or run CLI setup, then refresh tools or reconnect. |
| Account calls return `authentication_required` (401) | Use `sign_in` or run setup again. Expiry does not open a browser automatically. |
| Credential store unavailable | Check that the user's D-Bus session and Secret Service are available and unlocked. |
| Permission denied | Check your Harmony account permissions. Repeated sign-in does not add missing permissions. |

Refresh is used only when the authorization service has issued a usable refresh
credential. Otherwise, sign in again after expiry. Session lifetime is determined
by the authorization service.

To remove the local session:

```sh
./bin/harmony --profile production-device auth logout
```

Later account requests from an already running MCP process observe logout. A
host may retain cached tool names, but that does not preserve account access.
Run setup again to recover; refresh the tool list or reconnect if the host needs
it. Restarting the MCP process normally reuses a valid saved session.

## CLI access

The same launcher supports the ordinary CLI without another installation:

```sh
./bin/harmony --help
./bin/harmony tools list --json
./bin/harmony schema create_agent
```

Tool inventory and schemas work without sign-in once the runtime is installed.
The command does not need to be placed on your global PATH. Agent configuration
and phone-number allocation remain separate operations.

## Claude clients

The same plugin folder also contains `.claude-plugin/plugin.json`. Claude Code
uses it to download the latest Harmony MCPB; Cursor uses
`.cursor-plugin/plugin.json` and Linux launcher.

Use Claude Code's custom marketplace:

```text
/plugin marketplace add Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI
/plugin install harmony@harmony-plugins
```

Claude Desktop offers two options: standard Desktop with Extensions installs
MCPB; third-party (3p) Desktop can upload the platform-specific ZIP through
**Customize → Plugins → Upload plugin**, then use a fresh local Code session.
GitHub Releases supply `harmony-VERSION-claude-TARGET.zip` plus its matching
`-setup.md` prompt and checksum sidecars. The ZIP contains a standard `.mcp.json`
adapter to the native installer/cache; it does not import an MCPB.
The Git-based Claude marketplace uses the MCPB.
Claude Code also supports [direct MCP installation](../../docs/mcp.md#claude-code-direct-mcp-installation)
without this plugin or an MCPB. Reuse `bin/install-runtime` on macOS/Linux or
`bin/install-runtime.ps1` on Windows, then register the returned native executable
through `claude mcp add`. Use the connected `sign_in` tool for browser login
without an agent-controlled terminal; CLI setup remains available. Project scope writes
`.mcp.json`, with the leading dot; user scope works across local projects. Do not
copy Cursor's `mcp.json` or its root placeholder, or use the Linux-only launcher
on macOS. Restricted Desktop editions can test this through their local Code tab
when direct stdio MCP is permitted; this does not enable Chat or extensions.

Follow the [Claude installation and setup guide](../../docs/mcp.md#claude-desktop-and-claude-code)
and the installed bundle's `SETUP.md` for the exact macOS/Linux or Windows sign-in
commands. The Grok launcher commands earlier in this README apply to Grok/Cursor;
Claude runs either its ZIP-installed native cache or its MCPB-bundled executable. Keep the full native
runtime together and use the same `production` profile for setup and MCP.

## Codex

Codex uses the Claude catalog with this folder's
`.codex-plugin/plugin.json`. Install it with:

```bash
codex plugin marketplace add Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI
codex plugin add harmony@harmony-plugins
```

Ask Codex to use the Harmony setup skill in a new session. It installs the latest stable
native archive, guides explicit browser sign-in, and registers the cached absolute
MCP command. It preserves unrelated servers and does not import the Claude MCPB.
Mac/Linux and Windows use the supplied platform installers. Rerun setup to
check for a new release and update the registered executable.
Follow the [Codex setup guide](../../docs/mcp.md#codex-local-plugin-setup) for
supported platforms, session behavior, upgrades and removal. The guide also
contains the [copy/paste setup prompt](../../docs/mcp.md#copypaste-setup-prompt-for-codex).
Use it in a local coding session with terminal access and the Codex CLI available.

## Support and service information

Contact [harmony@bandwidth.com](mailto:harmony@bandwidth.com). Include the output
of `./bin/harmony --version` and a sanitized error/reproduction description.
Do not include tokens or full account records.

[Harmony](https://harmony.labs.bandwidth.com) ·
[Terms of service](https://harmony.labs.bandwidth.com/legal/terms) ·
[Privacy policy](https://harmony.labs.bandwidth.com/legal/terms#legal-innovation-studio-services-privacy-policy)

Licensed under the [MIT License](LICENSE). Copyright (c) 2026 Bandwidth.
Third-party components retain their respective licenses.
