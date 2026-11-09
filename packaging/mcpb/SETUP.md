# Harmony bundle setup

Run these commands on the same machine and under the same OS user as your MCP
host. Keep the installed bundle intact, including `server/` and `_internal/`.
No Python, Node.js or separate dependency installation is needed.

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

Refresh MCP tools or reconnect after setup. Signed-out discovery returns
`-32001` and can appear as no callable tools. Account calls require a current
session and return `authentication_required` (401) after expiry; they never
open a browser automatically. Run setup again when necessary. Restarting MCP
reuses the saved session; the CLI and MCP must use the same `production` profile.

For logout, use the same executable with `--profile production auth logout`.
This removes the local session; already issued access tokens may remain valid
at the API until their expiry. Refresh depends on a grant issued by the service.

Support: [harmony@bandwidth.com](mailto:harmony@bandwidth.com).
Include the output of the same executable's `--version` and a sanitized error.
[Terms](https://harmony.labs.bandwidth.com/legal/terms) ·
[Privacy](https://harmony.labs.bandwidth.com/legal/terms#legal-innovation-studio-services-privacy-policy)
