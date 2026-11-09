---
name: harmony-setup
description: Install the pinned Harmony native runtime on this computer and connect its local MCP server to Codex, including explicit browser sign-in.
---

Use this skill for Harmony installation, sign-in or local Codex connection setup.
The plugin root is `../..` relative to this skill's directory. Resolve that
installed path; do not assume the source checkout or invent a root variable.

1. Run the matching installer from this plugin, capturing its stdout as the
   absolute Harmony executable path. Diagnostics go to stderr:
   - macOS or Linux x86_64: `"<plugin-root>/bin/install-runtime"`.
   - Windows x86_64: `powershell.exe -NoProfile -NonInteractive -File "<plugin-root>\bin\install-runtime.ps1"`.
   The installer uses `runtime.tsv`, verifies its pinned SHA-256, retains the
   complete `_internal` tree and reuses the user's cached installation. It needs
   no Python/Node installation. An `unreleased` pin is a maintainer release issue;
   stop and report it rather than substituting a URL, hash, package or build.
2. Run that executable with `--version` and
   `--profile production auth status --verify --json`. Reuse a verified current
   session. Otherwise run `--profile production setup`; the user completes
   browser sign-in. Do not type credentials for them, read
   browser credentials, or copy tokens into chat/configuration. Then run the
   same executable with `--profile production auth status --verify --json`.
   On PowerShell, invoke a quoted executable path with `&`.
3. Inspect `codex mcp get harmony --json`. If absent, register:
   `codex mcp add harmony -- "<absolute-executable>" --profile production mcp serve`.
   Reuse a matching entry. For an explicitly requested Harmony upgrade, update
   only that entry. Otherwise clarify a conflicting registration before replacing
   it. Preserve other servers.
   Use the Codex CLI rather than rewriting its configuration file. This is a
   normal local server registration separate from the installed setup plugin.
4. Verify the saved command/args with `codex mcp get harmony --json`, then refresh
   MCP connections or start a new Codex session. Use `/mcp` to confirm connection
   and permission-filtered tools. Disable older duplicate Harmony registrations
   only when the user requests it.

The host launches the installed executable over stdio. Do not start a separate
HTTP server, tunnel, or long-running terminal process. `codex mcp login` is not
the login path for this server; Harmony's setup command owns platform sign-in.
Installation adds no Harmony API key or new OAuth registration.

If a download/checksum, OS security or script-policy check fails, stop with the
specific error; do not weaken those checks. After expiry, use the same executable's
explicit setup command again. Business tools and discovery teach agent creation;
this skill does not create resources or allocate phone numbers during setup.
