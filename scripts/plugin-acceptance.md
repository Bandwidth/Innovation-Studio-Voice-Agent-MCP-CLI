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
| Discovery after setup | Tools match account permissions; a read/write account exposes the 32-tool catalog. |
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
