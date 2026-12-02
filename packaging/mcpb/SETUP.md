# Harmony bundle setup

This MCPB route is for Desktop editions with Extensions enabled. If your 3p
Desktop edition disables Extensions, use the matching Claude upload ZIP and
`-setup.md` from the same GitHub Release through Customize → Plugins → Upload
plugin, then a fresh local Code session. Both routes share the Harmony session.

Run Harmony on the same machine and under the same OS user as your MCP
host. Keep the installed bundle intact, including `server/` and `_internal/`.
No Python, Node.js or separate dependency installation is needed.

## Sign in from Claude

After installing/connecting the bundle, ask Claude to use `sign_in`. While signed
out it is the only advertised tool. Start with action `start`, complete sign-in
in the browser yourself, then let Claude check action `status` after its returned
delay. If the browser did not open, open the returned `authorization_url` on this
machine. Do not give Claude passwords, tokens or callback codes. The MCP process
verifies API access and stores credentials in the native OS store.

Refresh tools/reconnect after success if needed. A read/write account can see
32 business tools plus `sign_in`. Access tokens refresh automatically while the
saved refresh grant is valid; sign in again when it is no longer usable. Ordinary
account calls never open a browser. action `cancel` stops a pending login, and a
server disconnect cancels it too. This does not log out an existing session.

## Optional CLI setup

In Claude Code, `claude mcp list` shows the expanded Harmony command. In Claude
Desktop, find it in the MCP server configuration/logs. Use that executable path
to locate the installed bundle. The bundle root contains this file,
`manifest.json`, `bin/` and `server/`. Open a terminal in that directory.
For Claude Code the bundle is extracted beneath the installed plugin's
`.mcpb-cache/`; use the active server command rather than guessing a cache name.

On macOS or Linux:

```sh
./bin/harmony --profile production setup
./bin/harmony --profile production auth status --verify --json
```

On Windows, in PowerShell:

```powershell
.\server\windows-x86_64\harmony.exe --profile production setup
.\server\windows-x86_64\harmony.exe --profile production auth status --verify --json
```

If invoking an absolute path containing spaces in PowerShell, use the call
operator: `& "C:\path to bundle\server\windows-x86_64\harmony.exe" --profile production setup`.
The POSIX selector chooses the Mac/Linux CPU; Windows runs its bundled executable
directly. A missing runtime means the bundle does not include your platform.

Complete sign-in yourself in the browser that opens. Never put passwords,
authorization codes or tokens in chat, configuration or environment variables.
Setup verifies API access and saves the session in the OS credential store.
Linux requires an unlocked Secret Service and a usable browser/D-Bus session.

Refresh MCP tools or reconnect after setup. Signed-out discovery offers only
`sign_in`. Account calls require a current session and return
`authentication_required` (401) when automatic refresh cannot recover it; they
never open a browser automatically. Use `sign_in` or run setup again when necessary. Restarting MCP
reuses the saved session; the CLI and MCP must use the same `production` profile.

For logout, use the same executable with `--profile production auth logout`.
This removes the local session; already issued access tokens may remain valid
at the API until their expiry. Refresh depends on a grant issued by the service.

Support: [harmony@bandwidth.com](mailto:harmony@bandwidth.com).
Include the output of the same executable's `--version` and a sanitized error.
[Terms](https://harmony.labs.bandwidth.com/legal/terms) ·
[Privacy](https://harmony.labs.bandwidth.com/legal/terms#legal-innovation-studio-services-privacy-policy)
