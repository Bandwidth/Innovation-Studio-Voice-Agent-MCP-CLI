---
name: harmony-setup
description: Install the latest stable Harmony native runtime on this computer and connect its local MCP server to Codex, including explicit browser sign-in.
---

Use this skill for Harmony installation, sign-in or local Codex connection setup.
The plugin root is `../..` relative to this skill's directory. Resolve its loaded
path; do not assume the marketplace source and installed cache are the same.
If this plugin is already installed, continue setup without repeating installation.

Setup may need network access, writes to the user's cache/session directories,
native credential storage and browser launch. Use the host's execution-approval
mechanism for commands needing access outside its sandbox. On a demonstrated
sandbox restriction, request approval and retry that command once; text consent
alone does not change execution permissions. If sandbox approval is disabled
(for example `sandbox_approval=false`) or denied, explain the blocked capability
and let the user choose an allowed permission mode. UI labels alone do not prove
that requests are enabled. Do not edit permission policies or select Full Access.

1. Run the matching installer, capturing stdout as the absolute executable path:
   - macOS or Linux x86_64: `"<plugin-root>/bin/install-runtime"`.
   - Windows x86_64: `powershell.exe -NoProfile -NonInteractive -File "<plugin-root>\bin\install-runtime.ps1"`.
   Diagnostics go to stderr. The installer resolves GitHub's latest stable release and verifies its archive
   using the published `.sha256` sidecar, retains `_internal` and reuses the verified
   native cache on later launches without network access or Python/Node. Rerunning
   the installer checks latest again. A missing release or invalid
   checksum stops setup; report it rather than substituting a URL, hash or build.
2. Run the returned executable with `--version` and
   `--profile production auth status --verify --json`. Reuse a verified session.
   Run `--profile production setup` when sign-in is required or the user requests
   a fresh sign-in; the user completes browser login and native-store prompts. A session-coordination or
   store-access error is not evidence of sign-out. A blocked browser launch
   from restricted execution can require approval; it does not establish broken
   credentials. Use the approval handling above, then stop if it persists.
   Keep credentials/codes/tokens out of chat and configuration; do not inspect raw
   keyring values or type the user's login information. Verify status again after setup.
   In PowerShell, invoke a quoted executable path with `&`.
3. Use `codex mcp list --json` to find existing Harmony stdio entries. Inspect
   names and command/args without printing environment values or credentials.
   Recognize native `harmony`/`harmony.exe` commands and Python commands running
   `-m harmony_client ... mcp serve`; an entry need not be named `harmony`.
   Confirm its effective production profile; do not assume omitted profile args
   mean production.
   Reuse a matching entry under its existing name. For the requested setup or
   upgrade, update only that entry to the returned native executable. If matches
   are ambiguous or use another profile, ask which connection the user intends.
   With no existing match, use `harmony` only if that name is available.
   Register or update using:
   `codex mcp add <selected-name> -- "<absolute-executable>" --profile production mcp serve`.
   Preserve unrelated servers and use the Codex CLI rather than rewriting config.
4. Verify command/args using `codex mcp get <selected-name> --json` without printing
   unrelated settings. Refresh/reconnect or start a new session as the host needs.
   Use `/mcp` to confirm connection and the signed-in tool catalog. If a new session
   is required, report that boundary and provide a continuation with the selected
   entry name. Disable duplicate registrations only when requested.

The host launches the executable over stdio. Do not start an HTTP server, tunnel,
or long-running terminal server. `codex mcp login` is not this server's login path;
Harmony setup owns sign-in. Installation adds no API key or OAuth registration.
Do not weaken checksum, OS-security or script-policy checks. Use explicit setup
when status requires sign-in after automatic refresh. Business discovery teaches
creation; setup itself creates no account resources or phone numbers.
