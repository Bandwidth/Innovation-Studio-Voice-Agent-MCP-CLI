# Connect Harmony to Claude Desktop

Harmony {{VERSION}} — {{TARGET}}. Choose the package for the computer that runs
Claude's local tools, not a remote chat session.

## Choose an installation option

- **Standard Claude Desktop with Extensions enabled:** download
  `harmony-{{VERSION}}.mcpb` and its checksum from the same GitHub Release. Open it
  with Claude, or use the app's Install Extension file picker. This connects the
  bundled local MCP server. Menu placement depends on the Desktop version.
- **Third-party (3p) Desktop, or an app using Upload plugin:** download
  `harmony-{{VERSION}}-claude-{{TARGET}}.zip` and its checksum. Open **Customize →
  Plugins → Upload plugin** and drag/drop or select the ZIP. Enable Harmony and
  start a fresh **local Code session**. Extensions/MCPB installation is unnecessary.
  This route does not enable local tools in ordinary Chat.

Use one Harmony connection for the test. Report an older duplicate before
changing it; do not remove other plugins or clear the shared login automatically.

The ZIP is a small Claude adapter. Its root `.mcp.json` starts the existing native
installer and then the cached executable over stdio. On first use, the installer
discovers the latest stable GitHub Release, verifies its archive SHA-256 and
records the selected runtime in the normal user cache. Later launches work
offline. For a ZIP installation, check for updates with
`/bin/sh ./server/install-runtime` on macOS/Linux or
`& .\server\install-runtime.ps1` in Windows PowerShell, then restart the MCP
connection. For MCPB installations, use the host's extension update procedure. Keep the installed plugin intact. No Python, Node.js,
API key, hosted MCP endpoint or terminal login workaround is required.

The installer verifies the selected release's published checksum. Credentials
remain in the OS store. The ZIP version identifies this adapter; the installed
runtime version comes from the latest stable release.
The MCPB instead carries its native runtime inside the bundle. Both routes use
the same Harmony account, explicit browser login and business operations.

## Paste into a fresh local Claude session

```text
Connect to the installed Harmony plugin/extension for version {{VERSION}}.
Identify its active MCP connection and preserve other settings. If this is the
uploaded ZIP, use a fresh local Code session with the Harmony plugin enabled.
Report the actual startup error if it did not load; do not silently substitute
another server, runtime, package, URL or checksum, or build from source.

I authorize starting Harmony browser sign-in through its sign_in tool when
needed. Call action=start, let me handle the browser/native-store prompts, then
check action=status after retry_after_seconds until complete. Show the returned
authorization_url if the browser did not open; I will open it on this machine.
Reuse a valid session. Do not request passwords, tokens or callback codes, read
raw keyrings, use Terminal UI workarounds or change permission policies.

Refresh tool discovery after sign-in. A read/write account should see 33 MCP
tools: sign_in plus 32 business tools, including create_agent and add_agent_skill.
The Harmony API enforces account permissions. Confirm one owned
resource read; if the account is empty, report that without creating fixtures.
Do not create/update/retire agents, allocate numbers or change routing as part of
connection setup. Report the native version, connection route, tool visibility,
read result and any gaps. Keep account records and credentials out of the report.
```

If the native store or browser is blocked in the MCP process, report the actual
host/OS policy error. Ordinary account calls never open a browser automatically.
Access tokens refresh automatically while the saved refresh grant is valid.
Use `sign_in` again when that grant is no longer usable. Removing a plugin does
not log out the shared Harmony session or remove a cached runtime.

Support: [harmony@bandwidth.com](mailto:harmony@bandwidth.com).
[Terms](https://harmony.labs.bandwidth.com/legal/terms) ·
[Privacy](https://harmony.labs.bandwidth.com/legal/terms#legal-innovation-studio-services-privacy-policy)
