# Harmony CLI

Use the installed `harmony` command after activating `.venv`, or
`uv run --frozen --no-sync harmony`. `python -m harmony_client` runs the same
entry point. Python 3.13 and the locked environment are required for source use.
See the [README](../README.md) for build and quality-check commands.

## Login and profiles

```bash
harmony setup
harmony auth status --verify --json
harmony --profile local setup
```

Setup uses the selected profile's login method and saves the session after API
verification. The distributed application includes both public OAuth registrations; users do not
register a client, mint API keys or copy tokens. Default browser sign-in uses
authorization code with S256 PKCE and the registered
`http://127.0.0.1:8765/callback` redirect. That mode needs a free callback port
and a browser that can reach the host, or manual callback completion below.
Use `--device-code` when the browser cannot reach the host's localhost.

| Command | Behavior |
| --- | --- |
| `harmony setup` or `harmony auth login` | Use the selected profile's login method; `production` defaults to browser PKCE |
| `harmony --profile production-device auth login` | Device sign-in from any browser, without a localhost callback |
| `harmony setup --device-code` or `harmony auth login --device-code` | Select device login; the bundled `production` profile switches to `production-device` |
| `harmony auth status` | Check the local session, refreshing when needed, without opening a browser |
| `harmony auth status --verify` | Also verify current API read access |
| `harmony auth complete` | Privately relay a browser redirect into an existing login on this host |
| `harmony auth logout` | Remove the local session and attempt refresh-token revocation when one is stored |

Setup/login accept `--timeout SECONDS` (default 600 for browser, 900 for device).
Device login also stops when the server-issued code expires. Setup requires the account's
`harmony:read` permission for API verification. Writes require `harmony:write`;
some composed operations require both. These are account permission claims, not
OAuth scopes. Repeating login does not add missing account permissions.

The client validates the OIDC ID token and uses it for login identity. Access
tokens are opaque bearer credentials: the client does not decode their claims
or enforce permissions locally. Local expiry comes from the token endpoint's
positive `expires_in`; the backend validates tokens and authorizes resources.
ID-token validation still fetches the issuer's public signing keys (JWKS).
Reusing an unexpired saved session requires no discovery or JWKS request.

`authenticated: true` means an unexpired local session is available; it does not
establish backend acceptance. With `--verify`, `api_verified: true` confirms an
API read; `null` means no API check was performed. An empty agent list is valid.
Status does not report permissions extracted from access tokens.
No account resources are created by setup. The session is saved only after
verification succeeds; secure-storage failure never falls back to a file.

Setup/login print the authorization link to stderr before trying to open a browser.
The launch result cannot confirm that a visible window appeared. Open the printed
link manually if necessary; the default client browser window is ten minutes.
`--timeout SECONDS` can change the CLI wait; auth-service expiration still applies.

### Device sign-in for remote or sandboxed browsers

Run this on the machine that will run the MCP server:

```bash
harmony --profile production-device auth login
harmony --profile production-device auth status --verify
harmony --profile production-device mcp serve
```

The command prints a verification link and user code to stderr. Open the link
in any browser or on another device, enter the code and complete sign-in and
MFA. Leave the command running; it polls privately and verifies Harmony API
access before saving the shared CLI/MCP session. No browser auto-launch or
localhost listener is used. For MCP-only sign-in use
`{"action":"start","method":"device"}` with the `sign_in` tool instead.

Only the verification link and user code are shown. The private device code,
access token and refresh token never appear in CLI results or MCP inputs/results.
Polling honors the server interval and increases its delay on `slow_down` and
network timeouts. Expiration, denial or cancellation requires a new attempt;
The `production` profile defaults to browser login; `production-device` defaults
to device login. The flow never switches during MFA. CLI `--device-code` also
selects the device client; with the bundled profiles its session is saved under
`production-device`. Use that profile for subsequent status, logout and resource
commands. Setting `HARMONY_PROFILE=production-device` selects it for all commands.

### Manual browser callback completion

If the browser cannot reach `127.0.0.1:8765` on the MCP host, keep the original
CLI login or MCP `sign_in` attempt running. After completing browser consent,
copy the full final `http://127.0.0.1:8765/callback?...` address, even if the browser
shows connection refused. In a separate user-operated terminal on the MCP host:

```bash
harmony --profile production auth complete
```

Use the same profile and executable installation as the pending attempt. Paste
the final redirect only at the hidden-input prompt; never put it in a command
argument, shell history, Grok chat, or MCP tool input. The command sends it only
to the profile's exact registered loopback address with proxies and redirects
disabled. The listener still validates state and issuer, and the original flow
performs the one-time PKCE exchange. A delivered callback is not a completed
login: check the original command or MCP `sign_in` status for the final result.
An expired or cancelled attempt requires a fresh link and new browser consent.

Pending MCP status includes the configured issuer, public client ID and callback
address for checking the selected environment. After login, `auth status` reports
the validated ID-token subject. The auth service and browser account session
choose the account and 2FA destination; the client does not select an email or
infer tenant permissions from the access token. Confirm the intended browser
account before approving consent if an unfamiliar account appears.

Credentials use macOS Keychain, Windows Credential Manager or Linux Secret
Service. Linux needs a working user D-Bus session and unlocked Secret Service.
Harmony checks the inherited bus first and can discover an unambiguous secure
user-owned fallback. Unlock/approve the OS store if access fails; do not supply
tokens through tool arguments or configuration.

The CLI and MCP reread the same profile-bound session. Business commands never
start login automatically. Refresh occurs only when the service issued a usable
refresh token; ordinary access-only sessions require explicit sign-in after
expiry. Logout affects subsequent local CLI/MCP calls, but does not guarantee
immediate server-side invalidation of an access token or clear browser cookies.
An already dispatched request may still finish.

Selection is `--profile NAME`, then `HARMONY_PROFILE`, the saved default, and
finally `production`. Unknown profiles fail. Configuration stays in the
OS-specific Harmony config file; selecting a profile does not rewrite it.
`--profile` and `--json` can appear at any command depth:

```bash
harmony --profile local agents get '<agent-id>' --json
harmony agents --profile local get '<agent-id>' --json
harmony agents get '<agent-id>' --profile local --json
```

### Profile configuration

Both built-in profiles use the bundled endpoints and request `openid`, `profile`
and `offline_access` scopes.
No configuration file is required. Login mode depends on connectivity, not the
MCP application's name or operating system. The same executable supports both:

| Profile | Default login | Public OAuth client ID |
| --- | --- | --- |
| `production` | Browser, authorization code with PKCE | `965d84f9-c124-4009-8c6e-02ea56173ff5` |
| `production-device` | Device code | `16241ecd-041b-4dd2-8526-9896c555e7fb` |

The profiles keep separate saved sessions. Refresh and logout use the client that
issued each session. The OAuth registrations must allow `offline_access` and the
`refresh_token` grant with a `grant_lifetime` refresh policy. The client refreshes
on a session request when the access token has expired or has at most 60 seconds
left. Access-token and refresh-grant lifetimes are controlled by the auth service.

When enabling `offline_access` for an access-only installation, restart the MCP
process and sign in once to obtain a refresh-enabled session. An explicit `scopes` entry
in an existing configuration overrides the defaults; include `offline_access`
there to request refresh access. Changing scopes selects a separate saved session.

Nonsecret overrides use:

| OS | File |
| --- | --- |
| macOS | `~/Library/Application Support/Harmony/config.json` |
| Windows | `%LOCALAPPDATA%\Harmony\config.json` |
| Linux | `$XDG_CONFIG_HOME/harmony/config.json`, default `~/.config/harmony/config.json` |

For example, an explicitly registered public-client override is:

```json
{
  "default_profile": "production",
  "profiles": {
    "production": {
      "client_id": "REGISTERED_PUBLIC_CLIENT_ID",
      "login_method": "browser",
      "scopes": ["openid", "profile", "offline_access"],
      "callback_url": "http://127.0.0.1:8765/callback"
    }
  }
}
```

Use only the settings/scopes registered for that client. A custom registration
without refresh access can override `scopes` to `["openid", "profile"]`; that
session requires another explicit sign-in after the access token expires.
Never place passwords, access/refresh tokens or a client secret in this file.
`login_method` accepts `browser` or `device`. Named profiles without a custom
client ID select the matching bundled registration. An explicit custom client ID
or issuer remains an override; use only the grants registered for that client.
Changing profile endpoints, client, scopes or callback selects a different saved
session; run setup again and restart the MCP process after configuration changes.

## CLI access after plugin installation

The plugin's cached native executable is also the complete CLI. It need not be
on PATH, and no source checkout or Python environment is required. In Codex,
`codex mcp get harmony --json` gives the saved executable in `transport.command`.
Use that exact path for CLI commands and the same `production` profile:

```sh
"/absolute/path/to/harmony" --profile production auth status --verify --json
"/absolute/path/to/harmony" --profile production agents find --limit 1 --json
```

In PowerShell use `&` before a quoted executable path:

```powershell
& "C:\path to runtime\harmony.exe" --profile production auth status --verify --json
```

Grok/Cursor users can invoke the installed plugin's `./bin/harmony` launcher.
Claude bundle users follow the bundled `SETUP.md` to locate its executable.
See [client setup](mcp.md#codex-local-plugin-setup) and the
[copy/paste prompt](mcp.md#copypaste-setup-prompt-for-codex) for installation.
A missing release or invalid checksum is an installation issue; signing in does
not fix it. If automatic refresh cannot recover the session, use the installed
executable's explicit `setup` command.

## MCP stdio lifecycle

```bash
harmony --profile production mcp serve
```

This entry point reserves stdout for the MCP protocol and exits when its host
closes stdin. It does not print a CLI result; --json is rejected. Initialization
needs no login and starts no browser/API request. After explicit setup, the
server lists all 32 supported tools and dispatches the same operations as the CLI.
See [Local MCP server](mcp.md) for discovery, authorization, and result behavior.

Use the same `--profile` for setup and the host command. After setup completes,
refresh the host's tools or reconnect. CLI logout affects subsequent MCP calls
using that profile. The [development command example](mcp.md#configure-a-local-host-during-development)
generates an absolute interpreter path, so the host does not depend on shell
activation or a `harmony` executable on its PATH.

## Offline discovery

```bash
harmony tools list
harmony tools list --json
harmony schema create_agent > agent-input.schema.json
harmony schema add_agent_skill --json
harmony agents skills add --help
```

`tools list` reports the local 32-tool catalog, CLI paths, permissions, and
annotations. This inventory is not filtered by a login and does not establish
that the account has a listed permission. The shared operations validate public
inputs before credential access and obtain the current session for each API
request. The provisioning API enforces permissions and resource ownership.

`schema TOOL` prints that public tool's bundled input JSON Schema. Its default
stdout is an exportable JSON Schema document; `--json` wraps it in the ordinary
result envelope at `data.input_schema`. Discovery and help need no profile,
credentials, browser, or API request. Private REST operation names are not standalone CLI or MCP commands.

The bundled schema describes operation arguments. `harmony skills schema
LEAD_QUALIFICATION --json` instead makes an authenticated read of the server's
current skill configuration fields. Use it to design `integration_config`.
The server remains authoritative for domain and ownership validation.

## Inputs and omission

Use kebab-case flags for the schema's snake_case fields. For example,
`knowledge_base_id` becomes `--knowledge-base-id`. Primary IDs shown in help may
be positional, flags, or JSON fields. Required fields are checked by the shared
operation schema after the input sources are combined.

```bash
harmony agents get '<agent-id>' --json
harmony agents get --agent-id '<agent-id>' --json
harmony agents get --file get-agent.json --json
harmony agents update '<agent-id>' --file patch.json --json
harmony faqs add --knowledge-base-id '<knowledge-base-id>' --file faq.json --json
```

`--file -` explicitly reads a UTF-8 JSON object from stdin:

```bash
printf '%s\n' '{"limit":10}' | harmony agents find --file - --json
```

Files and flags can supply distinct fields. Supplying a field in more than one
source, including a positional ID and its flag, fails before session/API access
for the operation. Duplicate JSON keys and nonfinite numbers are rejected.
No file means an empty argument object; stdin is not consumed implicitly.

Omitted optional fields stay omitted. Booleans support both forms, such as
`--recording-enabled` / `--no-recording-enabled` and `--reviewed` / `--no-reviewed`.
Array/object flags take JSON, such as `--skill-ids '[]'`, `--variables '{}'`, or
`--call-sids '["<call-id>"]'`. Use a JSON document for explicit nulls. Nullable
enum flags also accept the word `null`, notably `--rating null` to clear feedback.
A literal string field such as `--name null` remains the string `null`.

An example `patch.json`:

```json
{
  "notification_email": null,
  "recording_enabled": false,
  "skill_ids": []
}
```

Here `false`, null, and the empty list are intentional supplied values. Agent
skill lists replace the existing list; inspect it before choosing a replacement.
Variables merge by key.

## Create, configure, and activate

First create a knowledge base and save its returned resource ID:

```bash
harmony knowledge create --name 'Example FAQs' --json
```

An example primitive `agent.json`, replacing the knowledge-base placeholder with
the returned UUID:

```json
{
  "name": "Example Receptionist",
  "agent_type": "SCHEDULING",
  "voice": "bw/jane.wav",
  "greeting": "Hello, thank you for calling Example Company. How can I help?",
  "knowledge_base_id": "<knowledge-base-id>",
  "timezone": "America/New_York",
  "variables": {
    "business_name": "Example Company",
    "business_type": "Home services",
    "business_description": "Example Company helps customers with home service requests.",
    "agent_role": "Answer company questions and collect service requests for team follow-up."
  }
}
```

```bash
harmony agents types --json
harmony agents create-basic --file agent.json --json
harmony agents get '<agent-id>' --json
```

Read the knowledge base and agent until their projected status is ready before
dependent writes. `agents types` supplies current type/variable metadata.
`create-basic` accepts primitive agent fields. `agents create --file` accepts
a complete definition and runs preflight, creation, attachments, and FAQs through
the shared workflow. It requires both read and write; primitive creation still
requires only write. Phone allocation remains separate.

Complete-definition validation is available separately:

```bash
harmony schema agent-definition
harmony agents validate --file examples/jenny.json --json
harmony agents validate --file examples/jenny.json --online --profile production --json
harmony agents create --file examples/jenny.json --profile production --json
```

The first two commands work offline without a session or profile configuration.
`--online` explicitly performs non-mutating API checks with the saved session;
it requires both read and write permissions for the intended complete creation.
It does not submit the configuration. Use `--file -` to validate JSON from stdin.
See [Agent definitions](agent-definition.md) for supported fields and preflight limits.

The creation file is the definition itself, without an MCP `definition` wrapper.
`--file -` also supports creation from stdin. Progress goes to stderr, while
`--json` stdout retains one result envelope with known IDs, unattempted indexes,
and `configuration_submitted`. Creation has a five-minute total deadline and
30-second prerequisite polling limits. Inspect accepted resources after partial,
incomplete, or unknown results; use normal update/add commands to finish them.

Inspect the current lead-qualification configuration before constructing a skill:

```bash
harmony skills schema LEAD_QUALIFICATION --json
```

Alongside the backend editor metadata, `data.integration_config_schema` describes
the `integration_config` payload and `data.integration_config_example` provides a
valid example when it fits the live metadata. The payload uses
`schema_version: 1` and `information_gathering.items`, an array of questions.
Generate a unique canonical UUID for each question key. The generated schema
covers the current editor fields; the backend remains authoritative for validation.
Other skill types and unrecognized metadata versions retain their existing metadata.

A minimal `skill.json` for the existing create-and-attach operation:

```json
{
  "skill_name": "General Intake",
  "description": "Collect the caller's name for team follow-up.",
  "skill_type": "LEAD_QUALIFICATION",
  "integration_config": {
    "schema_version": 1,
    "information_gathering": {
      "items": [{
        "key": "21ed3415-940b-4216-80c2-0c6c7f31f052",
        "type": "full_name",
        "label": "Caller name",
        "question": "May I have your full name?",
        "required": true
      }]
    }
  }
}
```

```bash
harmony agents skills add --agent-id '<agent-id>' --file skill.json --json
harmony skills get '<skill-id>' --json
harmony agents get '<agent-id>' --json
```

To attach an existing ready skill, supply only the two IDs:

```bash
harmony agents skills add --agent-id '<agent-id>' --skill-id '<existing-skill-id>' --json
```

MCP uses the same `add_agent_skill` tool with
`{"agent_id": "UUID", "skill_id": "UUID"}`. This mode requires both
`harmony:read` and `harmony:write`. Creation mode retains its existing write-only
permission requirement. Creation fields cannot be combined with `skill_id`.

The client reads the skill and agent, preserves the observed attachment IDs,
appends the existing skill once, and observes the requested attachment projecting.
Already attached is a no-op. It does not create or change the reused skill.
A bounded observation timeout returns pending with retained IDs/event metadata;
inspect the agent before another write. An uncertain write is not retried.
Avoid concurrent edits to the same agent: the existing backend updates the full
`skill_ids` list and provides no atomic append/compare-and-swap guarantee.

For multiple skills, wait for each skill and its agent attachment to project
before the next addition. Additions to the same agent must be sequential.

An example `faq.json`:

```json
{"question":"How can I request service?","answer":"Leave your contact details and describe the service needed; our team will follow up."}
```

```bash
harmony faqs add --knowledge-base-id '<knowledge-base-id>' --file faq.json --json
harmony faqs list '<knowledge-base-id>' --limit 100 --json
harmony agents go-live '<agent-id>' --json
harmony agents get '<agent-id>' --json
```

Go-live explicitly allocates a number and requests activation. An optional
`--area-code 919` asks for an available number in that area. Check the subsequent
agent read for `ready_for_calls`, readiness blockers, and assigned endpoints.
`status: ready` alone is resource readiness, not proof that calls can be received.
The operation does not poll automatically or retry allocation.

The [manual live runners](../tests/live-tests/README.md) exercise creation with
two qualification skills and 30 fictional FAQs through shared Python and
CLI interfaces. They retain IDs and stop on failure.

## Reads, consent, and reviews

```bash
harmony agents find --limit 20 --json
harmony agents find --tags '[{"key":"team","value":"sales"}]' --json
harmony calls find --direction inbound --limit 20 --json
harmony calls inspect '<call-id>' --no-include-events --json
harmony calls recordings --call-sids '["<call-id>"]' --expires-in 300 --json
harmony calls analytics --start-date 2026-10-01 --end-date 2026-10-27 --json
harmony calls feedback set '<call-id>' --rating up --json
harmony calls feedback set '<call-id>' --rating null --json
harmony leads reviewed set '<call-id>' --reviewed --json
harmony leads reviewed set '<call-id>' --no-reviewed --json
harmony calendars connect google --json
```

Pagination is explicit: supply the returned `next_cursor` with `--cursor` to fetch
another page. Search without tags uses ordinary listing. Calendar connect
returns the existing Harmony browser consent link with
`requires_browser_authorization`; follow the link to finish provider consent.
Preparing that link does not mean the calendar is connected. Recording links
expire and can be requested again.

## Results and failure handling

Stdout contains the result; progress and diagnostics use stderr. `--json` emits
one `OperationResult` envelope with status, data, known resource/event IDs, step
results, and pending/unknown indicators. Inspect nested workflow results for the
underlying backend responses.

| Exit | Meaning |
| --- | --- |
| 0 | Successful read, prepared browser-consent link, or accepted writes; processing may still be pending |
| 2 | Invalid invocation/configuration/arguments |
| 3 | Login required or unusable session |
| 4 | Permission denied |
| 5 | API, transport, metadata, or credential-store failure without retained successful workflow work |
| 6 | Partial workflow failure; inspect retained steps |
| 7 | Incomplete work, deadline, or unknown mutation outcome |
| 130 | User interruption |

Unknown outcomes take precedence over partial failure; partial failure takes
precedence over a later validation or permission error. Parser errors use stderr
and exit 2 even with `--json`. JSON errors after parsing use the result envelope.

Accepted writes do not prove final provisioning or indexing succeeded. A timeout
or 5xx after a mutation may mean it was accepted. Inspect known IDs and backend
state before another write. Commands perform no automatic mutation retries or
rollback. Preserve resource IDs when completing a partially configured agent.

`faqs replace` deletes the old entry and then creates its replacement. If creation
fails after deletion is accepted, the old FAQ may already be gone; the retained
step results identify what happened. Replacement is non-atomic. `agents retire`
with `--phone-number` releases that route before deletion and stops if release
fails. `agents pause` preserves allocated numbers. These keep existing backend
and shared-workflow semantics.
