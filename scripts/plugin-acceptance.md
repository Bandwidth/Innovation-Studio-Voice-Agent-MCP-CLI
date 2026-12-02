# Plugin installation and validation

Use this guide to validate native downloads, plugin installation, sign-in and
saved-session behavior. Offline checks use an isolated archive fixture; host
checks use the installed runtime and an authorized Harmony account.

## Offline maintainer check

On Linux x86_64 with the project's Python 3.13 development environment, run:

```sh
uv run --frozen --no-sync python scripts/check_plugin.py \
  --archive /path/to/harmony-VERSION-linux-x86_64.tar.gz \
  --sha256 ARCHIVE_SHA256 \
  --output-dir /path/to/new-plugin-check
```

The output directory must not already exist. The checker verifies the archive,
copies the marketplace/plugin files and supplies a test-only latest-release
redirect, checksum and local archive at the curl boundary.
It runs cold MCP initialization, invalid-input handling, ping and EOF, then checks
cached CLI discovery without another download. Configuration and cache locations
are isolated; these checks do not use the account, browser or native keyring.

The output contains the copied plugin, archive, test-only transport,
`prepare.sh`, this guide as `ACCEPTANCE.md` and `offline-report.json`. Inspect
retained output on failure and use a new output directory for a retry.

For the platform installers or a Claude upload ZIP, run the checker on the
matching OS as described in the [build guide](README.md#codex-metadata-and-native-setup).
Offline fixture success verifies local packaging and transport. Test the real
release URL separately to verify anonymous download access.

## Local archive fixture

Copy the complete generated fixture directory to the Linux x86_64 MCP host.
From that directory, run:

```sh
./prepare.sh
./plugins/harmony/bin/harmony --version
```

`prepare.sh` supplies the local archive to the launcher for that command. The
launcher verifies its checksum and populates the user cache; subsequent commands
reuse the cached runtime. It does not sign in or persist transport overrides.

Register the fixture's absolute launcher path with the host and arguments
`--profile production-device mcp serve` for device login, or
`--profile production mcp serve` for a browser that can reach the MCP host's
localhost. Preserve unrelated MCP connections.

## Native release and device login

For Grok Bot or another remote/sandboxed MCP host:

1. Obtain the matching native archive and `.sha256` from GitHub Releases without
   GitHub credentials. Verify the checksum, extract the archive and keep the
   executable beside `_internal`.
2. Run the extracted executable with `--version`. Register its absolute path as
   a local stdio server with `--profile production-device mcp serve`.
3. Connect and list tools. A signed-out session offers only `sign_in`.
4. Call `sign_in` with `{"action":"start"}`. Omit `method` to check the profile
   default. Poll `{"action":"status"}` after `retry_after_seconds`.
5. While awaiting approval, show `verification_uri` and `user_code` to the user.
   Confirm `method: device`, stable instructions across pending responses and a
   decreasing expiry. The user signs in and approves in any browser.
6. After successful authentication and API verification, refresh discovery.
   Expect 32 business tools plus `sign_in`, then perform the read-only checks below.

Device login uses no localhost callback or browser launch on the MCP host.
The host still needs a D-Bus session and unlocked Secret Service to store the
session. Passwords, access/refresh tokens, private device codes and keyring
contents stay outside chat and test reports.

The repository's automatic installer discovers GitHub's latest stable release,
downloads its versioned `.sha256` sidecar and verifies the archive before extraction. A missing or invalid checksum stops
installation. Test cold and cached starts separately; a cached start does not
test release URL availability.

## Bounded account and lifecycle pass

Use account reads. Installation validation does not create or delete resources,
allocate numbers, change routing, edit shared configuration or initiate consent.

| Check | Expected result |
| --- | --- |
| Signed-in discovery | All 32 business tools plus `sign_in`; API requests enforce account permissions. |
| CLI/MCP parity | Read the same owned agent through both interfaces. An empty list is valid. |
| Restart | Restart only the selected MCP connection and repeat a read without another login. |
| Logout | Run the installed CLI's `--profile PROFILE auth logout`; later account calls require authentication. |
| Recovery | Sign in explicitly, refresh tools if needed and repeat the read. |
| Expiry | Without a usable refresh token, an expired session requires explicit sign-in. |

Use the active profile for CLI reads, status and logout: `production-device` for
device login, `production` for browser login. Logout clears that shared local
profile session. Reuse a valid refresh token normally; do not modify auth-service
settings to force an expiry scenario.

Record the version, OS/CPU, archive checksum, actual download/install route,
tool count, sanitized errors and read/restart results. Keep resource records,
recording URLs and credentials out of reports. A permission denial is distinct
from failed authentication.

## Claude Desktop ZIP upload validation

Download the versioned ZIP and matching `-setup.md` for the execution machine
from the same GitHub Release and verify their checksum sidecars. Use
**Customize → Plugins → Upload plugin**, enable Harmony and start a local Code
session. Follow the released setup prompt. Desktop editions with Extensions
can instead install the MCPB.

Check startup, explicit `sign_in`, 33-tool discovery, one owned read and
restart/session reuse. Record the host edition/version, OS/CPU, native and ZIP
checksums and any policy error. These checks do not change account resources.

## Claude direct MCP validation

Follow the [direct native setup guide](../docs/mcp.md#claude-code-direct-mcp-installation).
Register the verified executable with `claude mcp add --transport stdio` and
arguments `--profile production mcp serve`. Preserve existing entries and use
the intended user or project scope. Project scope writes `.mcp.json`.

Confirm the saved command and arguments, explicit sign-in, discovery, a CLI/MCP
read comparison and restart/session reuse. Record any execution or trust prompt.
The local Code tab requires local stdio access; ordinary Chat and extension
installation use their own host capabilities.

## Claude bundle validation

Use the MCPB, checksum and native build metadata from the same release. Confirm
the bundle contains the execution machine's target. Locate the active bundle
root from the host's expanded command or server logs and follow its `SETUP.md`.

Verify the displayed native version and target, explicit user sign-in, discovery,
one owned read compared with the bundled CLI, and a restart without another
login. Use one Harmony connection to avoid duplicate tool sets. Preserve OS
security policies and report the exact error when execution is blocked.

## Codex setup validation

Install Harmony from the shared catalog through the desktop Plugins UI or the
supported CLI, then ask Codex to use `harmony:harmony-setup`. The skill resolves
its installed path, installs the latest stable native runtime and registers its absolute
stdio command with `codex mcp add`.

Confirm `codex mcp get SELECTED_NAME --json` identifies that executable and
`--profile production mcp serve`. Preserve unrelated entries and the name of an
existing matching Harmony connection. Refresh MCP or start a new session, then
check discovery, one owned read, CLI parity and restart/session reuse.

Setup requires network, cache/session and native credential-store access. Use
the host's command-approval mechanism when a demonstrated sandbox restriction
blocks setup. Record policy failures separately from authentication failures.

Removing the plugin does not remove a separately registered server or saved
Harmony session. Use `codex mcp remove SELECTED_NAME` to remove that connection
and Harmony's selected-profile `auth logout` command to clear its session.
