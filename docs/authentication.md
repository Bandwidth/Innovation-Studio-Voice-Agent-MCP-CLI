# Harmony authentication

Sign in explicitly through the normal Harmony browser flow. The local CLI and
MCP process share the resulting session through the OS credential store. Users
do not create API keys, copy tokens, or provide credentials to the model.

A fresh production installation can run `harmony setup` immediately. It includes
the existing public client registration `16241ecd-041b-4dd2-8526-9896c555e7fb`,
the `openid` and `profile` scopes, production endpoints, and the registered
`http://127.0.0.1:8765/callback` redirect. These are public application settings,
not user credentials or a client secret. Existing explicit profile settings
continue to override these defaults without rewriting the configuration file.

## Commands

Run these from the repository root with `uv run --frozen harmony`, or use
`harmony` directly after activating the project environment.

| Command | Behavior |
| --- | --- |
| `harmony setup` | Browser sign-in, token validation, account-scoped API verification, then secure persistence |
| `harmony auth login` | Same sign-in and verification flow as setup |
| `harmony auth status` | Verify the saved session, refreshing when needed; never opens a browser |
| `harmony auth status --verify` | Also check account-scoped provisioning API access |
| `harmony auth logout` | Remove the local session and attempt compatible server-side refresh-token revocation |

`--profile NAME` and `--json` can appear before or after the command.
`setup` and `auth login` accept `--timeout SECONDS` for browser sign-in; the
default is 180 seconds. Progress and diagnostics go to stderr; command results
go to stdout. JSON mode emits one `OperationResult` envelope.

```bash
uv run --frozen harmony setup
uv run --frozen harmony auth status --verify --json
uv run --frozen harmony --profile local auth login
uv run --frozen harmony --profile local auth logout
```

## Public application registration

An operator registers the distributed application once in the existing Harmony
service. Ordinary users then sign in with their accounts. The application uses:

- A public OAuth client, with no client secret.
- Authorization code with S256 PKCE.
- The exact redirect URI `http://127.0.0.1:8765/callback`.
- Approved scopes including `openid` and `profile`.
- The refresh-token grant and approved `offline_access` scope when refresh is enabled.
- The existing provisioning REST resource audience:

```text
https://auth.labs.bandwidth.com/services/9cbe4266-2685-4367-82bd-902e04ee41f6
```

The registered client and signed-in user must be allowed `harmony:read` for the
API verification. `harmony:read` and `harmony:write` are permission claims; they
are not automatically added as OAuth scopes. No auth-server or provisioning
audience-check changes are required.

For regular managed user clients, this auth service includes roles and permission
claims when `profile` is requested. `openid` alone signs the user in but omits
those claims. If permissions remain empty after requesting `profile`, check the
user's Harmony service roles and the client's permission restrictions/mappings.

## Developer configuration

Production users do not need a configuration file for the bundled registration.
For another environment or an explicitly approved registration/scope override,
use the OS-specific nonsecret configuration file:

| OS | File |
| --- | --- |
| macOS | `~/Library/Application Support/Harmony/config.json` |
| Windows | `%LOCALAPPDATA%\Harmony\config.json` |
| Linux | `$XDG_CONFIG_HOME/harmony/config.json`, defaulting to `~/.config/harmony/config.json` |

Create the parent directory if needed. An explicit production override is:

```json
{
  "default_profile": "production",
  "profiles": {
    "production": {
      "client_id": "16241ecd-041b-4dd2-8526-9896c555e7fb",
      "scopes": ["openid", "profile"],
      "callback_url": "http://127.0.0.1:8765/callback"
    }
  }
}
```

Only include scopes approved for that client. Add `offline_access` only when
approved and needed by the existing service's refresh policy. The default scope
set matches the existing working production profile; refresh remains conditional
on credentials actually issued by the service.

For an auth-enabled local REST stack, add a `local` entry under `profiles`:

```json
{
  "client_id": "<registered-public-client-id>",
  "scopes": ["openid", "profile", "offline_access"],
  "api_url": "http://localhost:8100",
  "web_url": "http://localhost:3002",
  "callback_url": "http://127.0.0.1:8765/callback"
}
```

Unspecified issuer/resource settings retain the production auth service and
existing REST audience. The local API must accept tokens from that issuer.
Point `api_url` at the REST API origin, not an MCP endpoint. A successful read
against an auth-bypassed stack does not establish authentication compatibility.

Profile selection is explicit `--profile`, then `HARMONY_PROFILE`, then the
saved default, then `production`. Unknown profiles fail rather than falling
back to another account/environment. Configuration is read without rewriting
it, and credential fields are rejected.

## What setup verifies

Setup binds the registered callback before opening the browser. It checks state
and PKCE, exchanges the authorization code once, validates the ID token, and
validates the user access token with joserfc for the existing REST audience.
Signature, access-token type, issuer, audience, required user-session claims and
time claims are checked before identity or permissions are used. Scopes and roles
do not substitute for exact Harmony permissions.

The client uses Authlib for OAuth/OIDC and joserfc for access-token validation.
Both are public dependencies. The existing Harmony auth service, public-client
registration and API audience are retained.

The existing `ProvisioningClient` then sends `GET /v1/agents?limit=1`, adapting
the configured API prefix. This route requires `harmony:read` and derives tenant
scope from the token subject. An empty agent list is a valid success. Returned
agent records are discarded; output contains only session and verification
metadata. No agent or other account resource is created or modified.

Only after verification succeeds is the new session saved. A failed sign-in or
API check leaves an existing saved session unchanged. If secure storage fails,
the command fails rather than saving credentials to a file.

Failures after a verified login but before persistence attempt bounded,
best-effort revocation of the new refresh credential. The session manager owns
cleanup once persistence begins, so a cancelled caller does not revoke a
successfully saved credential. A failed save after successful refresh similarly
attempts to revoke the newly rotated credential and never replays the old one.
Cleanup failures preserve the original operation error. Refresh revocation does
not guarantee immediate invalidation of an already issued access JWT.

## Authentication metadata caching

Access-token verification caches discovery and public signing keys per verifier.
Metadata requests use the configured auth origin, five-second timeouts and no
redirects. Concurrent requests share metadata work; cancelling one waiter does
not cancel the other requests. Tokens cannot select a key-fetch URL.

The default cache lifetime is 15 minutes, capped at 24 hours and adjusted by
server cache headers. ETag/Last-Modified allow conditional revalidation. A failed
refresh may use a previously validated document for at most 24 hours beyond its
freshness period; it does not extend token expiration. No-store/no-cache and
must-revalidate directives restrict reuse. An unknown signing-key ID can trigger
one forced refresh per 30 seconds; a still-unknown key is rejected. Unavailable
metadata without a usable cache remains a service error, not a signed-out result.

## Session and output behavior

Native storage uses macOS Keychain, Windows Credential Manager, or Linux Secret
Service. OS access may require approval or unlocking. Credentials are bound to
the complete profile, so changes to endpoints, client ID, scopes, or callback
select a different saved session.

On Linux, Harmony checks `DBUS_SESSION_BUS_ADDRESS` first. If its local bus
has a running Secret Service, that address wins without scanning.
Otherwise it checks `$XDG_RUNTIME_DIR/bus`, `/run/user/<uid>/bus`, and
`/tmp/xdg-runtime-*/bus`. Fallback sockets must belong to the current user, sit
in a private user-owned directory, and have a running Secret Service. Discovery
checks service names only; it does not unlock, read, or create credentials.

Fallback selection requires exactly one working candidate. Probes have bounded
connection/authentication/reply waits and a four-second discovery budget, with
at most sixteen fallback candidates. Ambiguous, incomplete, or unsuccessful
searches fail with safe diagnostics and the eligible socket paths tried. Set
`DBUS_SESSION_BUS_ADDRESS` explicitly when several sessions have keyrings.
Harmony never changes the process environment or starts a session bus/daemon.

Each credential-store instance pins its selected address for subsequent reads,
writes, refreshes, and logout. A later locked, denied, or unavailable keyring
fails through the existing native-store error path rather than switching stores.
The native Secret Service backend still handles collections, prompts, and
credential CRUD. Neither CLI nor MCP needs separate bus configuration when
selection succeeds. Existing credential formats and OAuth flows are unchanged.

On macOS, replacement uses `SecItemUpdate` and inserts only when the item is
absent. This preserves an existing item when an update fails, instead of deleting
it first. Reads/deletes still use the selected native keyring backend. Windows
transactions additionally hold a service-wide cross-process lock because its
keyring backend migrates a shared service slot across profile usernames. The
stored service/username format is unchanged, so existing saved sessions need no
migration. A concurrently running older Windows client does not take the new
service lock; close older CLI/MCP processes before using the updated Windows build.

CLI and MCP requests reread the shared session. Refresh starts near access-token
expiry when a refresh token exists. Cross-process locks protect rotation and
logout. An uncertain refresh exchange is never replayed; it requires another
explicit login. An API failure never automatically launches a browser.

`auth status` may fetch public discovery/JWKS metadata, but does not contact the
provisioning API unless `--verify` is present. `authenticated: true` means the
saved JWT passed local verification. `api_verified: true` additionally confirms
the current API read; `null` means no API check was performed. A valid JWT can
still receive an API rejection, so these fields are reported separately.

Login results include `session_saved`. Logout results report local removal and
remote revocation separately. Failed remote revocation emits a warning while
local logout remains successful. Remote revocation is attempted only when a
refresh credential is stored; `revocation: not_attempted` means no such attempt
was made. Subsequent CLI/MCP account calls require a saved session, but local
logout does not guarantee immediate invalidation of an access JWT copied
elsewhere. Access-token lifetime is determined by the issuer. Local logout does
not clear browser cookies; an already dispatched API request may still finish.

No access/refresh tokens, authorization codes, state, PKCE verifiers, or backend
agent records appear in result envelopes or diagnostics. Do not enable external
HTTP tracing that records authorization headers or token-exchange bodies.

| Exit | Meaning |
| --- | --- |
| 0 | Successful read, browser-authorization link, or accepted writes; backend processing may still be pending |
| 2 | Invalid invocation or configuration |
| 3 | Missing/unusable session or unsuccessful login |
| 4 | Missing Harmony permission or API access denied |
| 5 | Metadata, credential-store, API, or transport failure without retained successful workflow work |
| 6 | Partial workflow failure; inspect retained step results |
| 7 | Incomplete operation, deadline, or unknown mutation outcome; inspect state before another write |
| 130 | User interruption |

Argument-parser errors use stderr and exit 2, including in JSON mode. Parsed
commands return structured errors in JSON mode. Raw exception messages and
rejected command arguments are not echoed. Unknown outcomes take precedence over
partial failures, and partial failures take precedence over a later step's
permission or validation error. JSON envelopes retain resource/event IDs and
step progress. An accepted/pending result does not imply call readiness.

## Development acceptance

Use an explicit development account/profile for live acceptance:

1. Run `harmony --profile local setup --json`. Confirm `ok`, `authenticated`,
   `api_verified`, and `session_saved` are true. Record the subject and expiry.
2. Start a second terminal process and run
   `harmony --profile local auth status --verify --json`. Confirm the same subject
   and API access without another browser login.
3. With refresh enabled, run status again near/after access-token expiry. Confirm
   a later expiry and the same subject without a browser. Do not edit stored
   credentials to simulate expiry.
4. Run `harmony --profile local auth logout --json`, then status. Confirm the
   saved session is absent and status exits 3 without opening a browser.

Offline tests cover callback validation/cleanup, signed token checks, exact
permissions, API 401/403 handling, secure-storage failures, expiry, refresh
rotation/rejection, cross-process locking, cancellation, and CLI output. These
use generated test credentials, temporary loopback ports, and an in-memory
credential backend. They do not open the real browser or modify account data.
Native OS storage, live refresh/revocation, and the real gateway/API read remain
separate development acceptance checks.


## Support and service terms

For assistance, contact [harmony@bandwidth.com](mailto:harmony@bandwidth.com).
Keep passwords, access/refresh tokens and full account journals out of support
messages. Share the version and sanitized error/correlation ID instead.

[Terms of service](https://harmony.labs.bandwidth.com/legal/terms) ·
[Privacy policy](https://harmony.labs.bandwidth.com/legal/terms#legal-innovation-studio-services-privacy-policy).
