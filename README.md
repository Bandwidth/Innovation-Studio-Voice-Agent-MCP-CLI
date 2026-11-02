# Harmony voice-agent MCP and CLI

A local MCP server and CLI for managing Harmony voice agents through the
existing provisioning API. Both interfaces share the same operations and
user session.

## Current implementation

The package includes `harmony --help` / `--version`, typed
profiles/results/session interfaces, and bundled contracts for the existing
**32 public tools**. The 45 private REST bindings support those tools and
read-only onboarding preflight; they are not additional public tools.

`harmony setup` and `auth login/status/logout` provide browser sign-in, secure
shared sessions, refresh, and read-only API verification. See
[Authentication](docs/authentication.md) for configuration and development acceptance.

The shared HTTP adapter includes request correlation, safe result/error mapping,
and bounded projection polling. All 18 direct agent, skill, knowledge, connection,
call, and lead operations use the public schemas and permission policy through
that client. All 14 composed workflows cover resource search, agent updates,
lifecycle changes, FAQs, calendar consent links, call inspection/analytics, and
feedback/review with retained step results. See
[Shared operation parity](docs/tool-parity.md) for the completed source/offline
review, operation mappings, result behavior, and development acceptance limits.
The CLI exposes all 32 operations through named commands using the same saved
session. It accepts JSON argument files or explicit stdin and preserves partial
and uncertain results in output and exit statuses. `harmony mcp serve` exposes
the same 32 operations over local stdio, with permission-filtered discovery and
structured results. Complete-definition creation and marketplace packages remain
planned. Outbound API traffic uses HTTPS to Harmony.

Complete-agent documents can be checked with `harmony agents validate --file`
and optional `--online` preflight. The [definition guide](docs/agent-definition.md)
documents new/existing resources, examples, permissions, and the submission boundary.

Discovery is available offline through `harmony tools list` and
`harmony schema TOOL`. See the [CLI guide](docs/cli.md) for all command mappings,
input examples, profiles, readiness, and failure semantics. The
[manual live runners](tests/live-tests/README.md) exercise the same creation flow
through shared Python operations and CLI commands.

## MCP stdio lifecycle

```bash
harmony --profile production mcp serve
```

A host connects to this process over stdin/stdout. After explicit `harmony setup`,
`tools/list` exposes permitted tools and `tools/call` uses the shared operations
with current-session permission checks. Startup does not read credentials, open
a browser, or call the API. Stdout carries only MCP messages; diagnostics go to
stderr. See [Local MCP server](docs/mcp.md) for schemas, results, and checks.

Initialization includes profile-specific setup instructions. After CLI setup,
refresh the host's tools or reconnect; subsequent requests use the shared saved
session. The [development host configuration](docs/mcp.md#configure-a-local-host-during-development)
example generates an absolute command path for this checkout.

## Business commands

Run `harmony <group> --help` or `harmony <group> <command> --help` for syntax.
`--profile` and `--json` work before or after command groups and leaf commands.

| Group | Commands |
| --- | --- |
| `agents` | `types`, `get`, `create-basic`, `create`, `validate`, `find`, `update`, `route`, `go-live`, `pause`, `retire`, `skills add` |
| `skills` | `get`, `schema`, `find`, `update` |
| `knowledge` | `create`, `get`, `find` |
| `faqs` | `list`, `add`, `replace`, `remove` |
| `connections` | `list` |
| `calendars` | `list`, `connect` |
| `routes` | `list` |
| `calls` | `find`, `recordings`, `inspect`, `analytics`, `feedback set` |
| `leads` | `find`, `reviewed set` |

```bash
harmony agents find --limit 10 --json
harmony agents get "<agent-id>" --json
harmony skills schema LEAD_QUALIFICATION --json
harmony agents create-basic --file agent.json --json
harmony agents skills add --agent-id "<agent-id>" --file skill.json --json
harmony faqs add --knowledge-base-id "<knowledge-base-id>" --file faq.json --json
```

Files contain the existing public operation's JSON argument object. Use `--file -`
to read stdin. Combine file fields with positional IDs or flags only when the
fields are distinct; duplicates are rejected before dispatch. Primary identifiers
shown in help can also be supplied through their field flag or JSON. Field flags
replace underscores with hyphens, such as `agent_id` becoming `--agent-id`.

Boolean flags have positive and negative forms, such as `--reviewed` and
`--no-reviewed`. Array/object flags take JSON, such as `--skill-ids '[]'`.
Use JSON files for explicit nulls; feedback also supports `--rating null` to
clear a rating. Omitted fields stay omitted rather than inheriting parser defaults.

Creation returns accepted work; number allocation is the separate explicit
`agents go-live` command. `agents create-basic` takes the primitive agent fields;
`agents create --file examples/jenny.json` configures an agent, ordered new/existing
skills, and an optional knowledge base with FAQs. See [Agent definitions](docs/agent-definition.md)
for validation, progress, and partial-failure follow-up. Commands do not
initiate a login automatically: use `harmony setup` first.

## Development setup

Prerequisites: Python 3.13, uv, and the organization's existing read access to
the configured Artifactory Python index. Use the approved registry credential
setup; credentials belong outside source files.

From the project root:

```bash
uv sync --frozen --all-groups
source .venv/bin/activate
harmony --help
harmony --version
python -m harmony_client --version
```

`uv sync` creates or updates the root `.venv` and installs the project plus
locked development tools. On Windows, activate with
`.venv\Scripts\Activate.ps1`, or run commands through `uv run` without activating.
If your approved credential setup exposes the UV index environment variables,
this index is named `pypi`: `UV_INDEX_PYPI_USERNAME` and `UV_INDEX_PYPI_PASSWORD`.

The package version is declared once in `pyproject.toml`; CLI output reads
installed package metadata. Labs auth, HTTPX, JSON Schema validation, and UUIDv7 generation use the same
versions resolved in the provisioning API's lockfile. Ruff and Pyright are
development dependencies pinned to versions already resolved in that lockfile,
alongside pytest and pytest-asyncio for offline adapter, polling, and auth coverage.

## Local quality checks

After syncing:

```bash
uv run --frozen --no-sync ruff check .
uv run --frozen --no-sync ruff format --check .
uv run --frozen --no-sync pyright
uv run --frozen --no-sync python scripts/check_contract.py
uv run --frozen --no-sync pytest
uv build
uv run --frozen --no-sync python scripts/check_package.py
```

For intentional formatting changes, run `uv run --frozen --no-sync ruff format .`.
Update `uv.lock` with `uv lock` whenever declared dependencies change, then sync
again. Generated `dist/`, `.venv/`, and local `markdown/` plans are gitignored.

The contract check is offline by default. The package check inspects the wheel
and source archive, then loads the wheel from an isolated working directory to
check bundled contracts and CLI help/version. It uses locked dependencies from
the current environment and disables editable-package startup; the imported
client must come from the wheel. These local checks require no API stack,
browser login, reference checkout, or account mutations.

`uv build` retains the Python wheel and source archive in `dist/`.
To freeze the same CLI and stdio MCP entry point for the current native platform:

```bash
uv run --frozen --no-sync python scripts/build_artifacts.py
```

The script uses the pinned PyInstaller spec and verifies a relocated runtime
without the project Python environment, profile, or registry settings. The
versioned directory under `dist/native/` contains `harmony` (`harmony.exe` on
Windows) and its `_internal` dependencies; keep the directory together. The build
refuses to overwrite an existing versioned runtime. See
[build instructions](scripts/README.md#native-runtime-build) for scope and checks.
Matching-platform builds are required. The builder supports macOS/Linux
arm64/x86_64 and Windows x86_64. Linux release builds use Ubuntu 22.04 (glibc
2.35); the Linux spec includes the existing Secret Service backend. A usable
browser, D-Bus session, and unlocked credential service remain OS prerequisites
for interactive login. Grok Bot login/storage and clean-machine acceptance are
separate from offline executable checks. See the
[Linux build notes](scripts/README.md#linux-runtime).

## Profiles and contracts

Profile selection is defined as explicit name, then `HARMONY_PROFILE`, then the
saved default, then `production`. An unknown selected profile fails rather than
silently selecting production. Profile files contain public endpoints and OAuth
application metadata; credentials stay in the OS credential store.

Nonsecret configuration locations:

| OS | Location |
| --- | --- |
| macOS | `~/Library/Application Support/Harmony/config.json` |
| Windows | `%LOCALAPPDATA%\Harmony\config.json` |
| Linux | `$XDG_CONFIG_HOME/harmony/config.json`, otherwise `~/.config/harmony/config.json` |

Configure profiles in this file, then run `harmony --profile NAME setup`.
The CLI selects profiles without rewriting the configuration file.

Fresh production installs already include the approved public client ID,
`openid`/`profile` scopes, and loopback callback. Run `harmony setup` directly;
profile files are needed for overrides or other environments. User credentials
remain in the OS credential store.

See [scripts/README.md](scripts/README.md) for contract regeneration and optional
source-drift comparison. The installed client loads `operations.json` and
`provenance.json` from its own package; it does not fetch OpenAPI at runtime.

## Internal HTTP request adapter

`harmony_client.api.catalog.load_catalog()` materializes the 45 selected private
bindings from the checked-in bundle. It reuses the existing `Operation` and
`OperationBinding` types and applies the selected profile's API prefix.

`ProvisioningClient` owns one HTTPX client per async lifecycle. Its
`execute(operation_name, arguments, invocation=None)` method validates inputs,
gets a current verified session, sends one request, and returns `ApiResult`.
Raw HTTPX responses/exceptions remain private. This completes the earlier
request-only boundary; use `execute` in future operations and workflows.

Pass the same `Invocation` across one workflow's REST steps. Its first mutation
uses the invocation's event ID, while later mutations use distinct UUIDv7 IDs.
Prerequisite reads do not consume the first mutation ID. An optional request ID
is forwarded unchanged. Input, auth, and serialization failures before sending
do not consume a mutation event ID. Invocation contains no principal or token.

The result envelope retains `status_code` and `data`, adding explicit
`outcome_unknown`, `request_event_id`, and optional `request_id`. Generated
request correlation stays outside `data`, preserving server-returned resource
and event IDs. Successful JSON/204 and existing async status are retained.
401/403 results use safe auth/permission codes; 422 retains only validation
locations/types. Non-JSON/redirect bodies, exception text, validation values,
and arbitrary backend 5xx content are not returned. Known backend IDs survive
5xx sanitization.

A timeout, transport failure, 5xx, or unusable response after dispatch of a
mutation can mean it was accepted. Such results set `outcome_unknown=true`;
callers inspect state before another write. Validation/auth failures before
dispatch and read-only failures do not acquire that uncertainty marker.
Consume the explicit marker rather than inferring uncertainty from a mapped
HTTP status alone. Neither errors nor 401 responses trigger an automatic
mutation retry or browser login. Read responses retain parsed Retry-After
delays as optional retry_after_seconds metadata. No new public operation is introduced.

The session provider is responsible for verification and refresh. This adapter
does not initiate login or accept tokens/tenant identifiers as operation input.
It rejects a session for another profile. Initializing the adapter creates no
session, browser interaction, or API request.

Shared operations validate the public input schema, then supply a permission
callback to the adapter. The callback checks the verified principal associated
with the actual outbound token before a request is sent. Existing private
callers can omit this callback; the provisioning API remains authoritative.

The source comparison is the provisioning API's `mcp_server/adapter.py` flow:

| Concern | Reference | Local adapter |
| --- | --- | --- |
| Bindings | Generated from in-process OpenAPI | Same binding types loaded from reviewed bundled contracts |
| Validation | Draft 2020-12 JSON Schema and format checks; safe field paths/rules | Same validator/format behavior and safe issue fields before session access |
| Path values | Encode each identifier; allow slashes only for a `:path` route; reject traversal/control characters | Preserve these rules and also reject unsafe percent-decoded forms across the gateway decoding hop |
| Query/body | Repeat list query keys, lowercase booleans, omit null query values; include only supplied body keys | Same serialization and omitted/null/list behavior |
| Hidden arguments | Kept in private bindings; removed from public tool schemas | Same separation; future public dispatch must validate the bundled public schema |
| Authentication | Inject a verified principal into a private ASGI application | Ask the shared session provider for a bearer token accepted by the existing REST API |
| HTTP lifecycle | One ASGI HTTPX client per invocation | One network HTTPX client per application context, closed on exit |
| Correlation | First mutation uses caller event ID; independent later mutations get distinct UUIDv7 IDs | Same per-invocation sequence and optional request header; server response IDs remain separate |
| Results | status_code/data; safe validation errors; conservative mutation timeouts | Retain status/data with explicit request/outcome metadata; classify HTTP, transport, and malformed-response failures |
| Deadlines | 60-second invocation deadline | Preserve a 60-second HTTP request deadline and bounded HTTPX timeouts |
| Destination/redirects | Fixed private ASGI destination; redirects disabled | Fixed configured API origin; redirects disabled; no per-request URL override or retry loop |

The network/session boundary and reused connection lifecycle are the intended
standalone-client adaptations. They require no provisioning auth, gateway, or
shared infrastructure changes. Additional result metadata separates client
correlation from authoritative server IDs. Error sanitization also covers the
external gateway boundary. Business permission policy and the public tool
dispatcher are separate from the HTTP adapter.

## Labs token verification and permissions

`AccessTokenVerifier(profile).verify(access_token)` is the internal boundary
that turns an acquired access token into `UserSession`, a profile-bound
`VerifiedSession[labs_auth.Principal]`. `UserSessionProvider` names the concrete
application provider interface; the generic interfaces remain usable by
controlled transport tests. `auth/manager.py` now supplies the concrete
`SessionManager` implementation using OS storage and automatic refresh.

The released `labs-auth==2.0.0` base package is pinned without FastAPI extras.
Its verifier/policy/runtime modules were compared with the supplied SDK source
and provisioning's existing auth configuration before integration. A verifier
instance is reused per profile so discovery/JWKS caches stay SDK-owned.

| Concern | Existing provisioning / Labs behavior | Local integration |
| --- | --- | --- |
| Identity verification | LabsAuth/LabsAuthSettings and SDK token verifier | Same public SDK APIs, not copied JWT or claim parsing |
| Issuer/audience | Existing REST issuer audience by default | profile.issuer and profile.resource; default resource is the same REST issuer |
| JWT checks | RS256, access-token typ/use, signature, standard claims, JTI and user-session contract | SDK-owned rules and clock-skew handling retained; expiry comes from the verified principal |
| Permissions | Exact harmony:read / harmony:write grants through Labs policy | Same grants and helpers; scopes, roles, wildcard strings, and identity type add no implied access |
| Local login identity | Workstation user flow | SDK require_user rejects client-credentials principals; API-key verification is disabled locally |

`auth/policy.py` checks a permission, filters the canonical 32 declarations, or
requires all grants for a named tool. These helpers do not register tools or
invoke REST operations. Future dispatchers must check permissions as well as
tool visibility. The backend remains authoritative for ownership and access.

Verifier construction performs no network request. `verify` may fetch public
OIDC/JWKS metadata; tokens and principal claims are not included in errors or
session representations. Invalid/expired/non-user tokens produce
`authentication_required`. Verification infrastructure failures produce
`authentication_unavailable` (503), with no login or mutation retry. The verifier
stores no credentials on disk and performs no token acquisition or refresh.

The Python SDK excludes interactive OAuth login/code exchange. The narrow OAuth
adapter supplies those mechanics using the same auth service, leaving token
verification and permissions in labs-auth.

## Prerequisite polling

`wait_for_projection(client, operation, arguments, expected=resource_ready, ...)`
reuses the same HTTP client and session provider. Only reviewed read-only GET
bindings qualify; a write or read-only POST is rejected before any request.
Pass the workflow's `Invocation` to preserve correlation without consuming its
first mutation ID.

`PollPolicy` defaults to a 30-second total deadline, 30 attempts, and intervals
starting at 0.2 seconds and increasing by 1.5 up to 1 second. The deadline covers
in-flight reads as well as waits. Transient read statuses (404, 408, 425, 429,
500, 502, 503, 504) can retry within both limits. Auth/input/permanent failures
stop. Retry-After delta seconds and HTTP dates are honored; a server delay beyond
the remaining budget returns pending without retrying early.

Predicates inspect expected state. `resource_ready` checks provisioning status,
independently of phone/call readiness. `has_skill_ids` checks expected attachment
IDs, so a newer unrelated last_event_id cannot hide a completed attachment.
Failed resource status and malformed resource responses stop explicitly.

`PollResult` distinguishes ready, pending (deadline/attempt budget), and failed
read/projection observations, retaining the last safe API result. It does not
change the outcome of an earlier write. Callers retain accepted resource/event
IDs and report incomplete/pending configuration instead of repeating creation.
Cancellation propagates; there is no workflow journal, rollback, or mutation
retry mechanism.

The reference UI's bounded GET polling and backend integration helpers are the
starting pattern. This client adds a total async deadline, explicit result
states, safe-GET enforcement, semantic predicates, and server Retry-After support
for the standalone request boundary. It does not add a background service.

`tests/unit/` covers the adapter and polling with controlled HTTPX transports
and session stubs. No running API, real tokens, reference runtime, or backend
mutations are involved. CI runs this suite using the existing quality job.

## Browser-login implementation

`BrowserLogin(profile).login()` in `auth/oauth_client.py` is the private,
explicit browser-login entrypoint. No import, constructor, API request, or MCP
startup invokes it. CLI setup/login commands call it explicitly.

The profile must supply the existing service registration's public `client_id`,
approved `scopes` including `openid` and `profile`, REST `resource`, and exact `callback_url`.
Production defaults intentionally contain no guessed client ID/scopes. There
is no client secret, manual bearer-token input, or new API audience.

The implementation reads issuer discovery, requires the advertised public
authorization-code/S256 flow, and accepts login endpoints on that issuer's
origin. It binds the registered callback before opening the default browser,
sends independent state/nonce/PKCE values, and exchanges the code once. Both
authorization and token requests include the configured resource; the token
request repeats the exact callback URI and supplies the public client ID.

`auth/loopback.py` accepts a single matching GET callback on HTTP loopback and
checks its path, Host, state, and response issuer when supplied/advertised.
Duplicate parameters and malformed responses cannot consume the login. The
default callback is `http://127.0.0.1:8765/callback`; this exact URI must be
registered. IPv6 loopback is supported; `localhost` binds IPv4 loopback. A fixed
registered port has a temporary listener lifetime. Bind failure, browser-launch
failure, denial, timeout (180 seconds by default), and cancellation all close
the listener. Responses contain fixed text and never echo credentials.

[Authlib](https://github.com/authlib/authlib/tree/v1.9.1) provides the
transport-independent OAuth helpers and authorization-code ID-token claims
checks; [joserfc](https://jose.authlib.org/en/guide/jwt/) verifies the RS256 ID
token signature. These use the existing HTTPX stack rather than a second HTTP
transport. ID-token checks cover issuer, client audience, expiry/issued-at,
nonce, authorized party, and access-token hash when present. The access token
is verified separately by labs-auth using the unchanged REST audience; its
subject and client must match this login.

`LoginResult` carries the verified session, optional refresh token, and login
nonce privately in memory, with credentials omitted from representations. It
is not an output envelope. `BrowserLogin` remains available for a login without
persistence; `SessionManager.login()` saves the result securely. CLI setup/login
also verify a read-only account-scoped API request before saving the new session.

## Secure shared workstation session

`auth/store.py` stores tokens together in one OS credential entry, keyed by a
hash of the complete profile: environment name, endpoints, issuer, resource,
client ID, scopes, and callback. Changing those settings selects a different
session. Tokens are never written to config, plugin directories, or a plaintext
fallback. Backend selection is explicitly macOS Keychain, Windows Credential
Manager, or Linux Secret Service; environment-selected third-party/null/file
backends are ignored. Locked, denied, unavailable, or oversized OS-store writes
fail with a safe error. Platform support still requires native release checks.

`auth/manager.py` keeps session orchestration separate from the existing
verifier/provider interfaces in `auth/session.py`. Its internal methods are:

- `login()`: explicit browser sign-in followed by verified secure persistence.
- `save_login(result)`: persist a previously acquired login result after access-token verification.
- `get_session(profile)`: reread the shared store, verify the token with labs-auth,
  and refresh when within 60 seconds of expiry and a refresh token is available.
- `status()`: return safe subject/expiry/permission metadata, refreshing when
  needed. Metadata/storage outages remain errors. This does not prove online
  revocation status or provisioning access.
- `logout()`: delete local credentials and attempt refresh-token revocation
  when discovery advertises a compatible public-client endpoint. The return
  value distinguishes local deletion from a failed/unsupported remote attempt.

These methods form the shared core behind the auth commands. `get_session()` and
`status()` never open a browser. No in-memory token cache bypasses a later
logout; every new request rereads the store. An already dispatched API request
may still complete after logout.

Transactions use a native `filelock` lock shared across processes. Lock files
contain no tokens and are retained to avoid unlink races. Browser consent runs
outside the lock; refresh rereads the latest credentials while holding it and
persists rotation before releasing it. Cancellation waits for an in-progress
credential transaction to settle before releasing the lock. Discovery and the
refresh exchange share a 30-second time budget, and lock acquisition waits at
most 40 seconds. OS credential writes finish before unlocking even if a caller
cancels or an OS approval dialog delays completion.

Before an exchange is sent, the old refresh token is removed from the stored
record. A successful, verified response restores the current credential pair.
A crash or uncertain response cannot replay the rotating token; another login
is required if refresh cannot be completed safely. Discovery failure before
exchange preserves the unspent token. The implementation makes no automatic
refresh/revocation retries. Refreshed access tokens must retain the original
subject and client; returned ID tokens are also validated, including nonce
when supplied. Scope changes cannot broaden the original grant.

Automatic refresh requires the auth service to issue a refresh token. Enable
the registered refresh grant and request approved `offline_access` where
required. The `profile` scope includes the existing user's roles/permission claims
for regular managed clients. Without refresh access, another explicit login is
needed at access-token expiry.

After configuring the registered public client:

```bash
uv run --frozen harmony setup
uv run --frozen harmony auth status --verify --json
uv run --frozen harmony auth logout
```

OS credential access may prompt for user approval/unlock. Later processes using
the same profile can call `get_session()`/`status()` without another browser
login. Never print `LoginResult`, stored records, or access tokens. Offline
session tests use an in-memory backend and controlled HTTP responses; they
cover rotation, failures, cancellation/logout races, and actual process lock
exclusion without touching the user's OS credential store or account. Callback,
signed-token, permission, and auth CLI checks also run offline. Native storage,
live refresh/revocation, and gateway/API acceptance use the procedure in
[Authentication](docs/authentication.md#development-acceptance).

## CI and reference conventions

`.github/workflows/quality.yml` runs on PR updates against any base branch,
pushes to `main`, and manual dispatch using GitHub-hosted Ubuntu. It needs no
internal runner, Vault action, registry credentials, or `labs-auth` installation.
It installs the exact public check-tool pins from `pyproject.toml` using public
PyPI and runs Ruff lint/format, bundled-contract integrity, and the independent
build/archive tests. Full type/runtime/package checks remain in the trusted build
because the project's locked dependencies include private packages.

`.github/workflows/release.yml` is a manual **Build native runtime** workflow.
It requires the default branch, an exact project version, and a selected target.
A GitHub-hosted Ubuntu job runs the full locked checks and wheel/source build;
matching GitHub-hosted macOS/Windows/Linux jobs then freeze and verify the selected
runtime archives. Artifacts include a SHA-256 sidecar and are uploaded for seven
days with version/target/source-SHA names. Nothing is published or deployed.
See [build instructions](scripts/README.md#github-hosted-checks-and-runtime-builds)
for target images, required approved registry-reader secrets, and execution scope.

The trusted build retains the validation sequence in Gizmo Shed's
`.github/workflows/reusable-python-publish.yml`, with the existing voice-agent
workflows as a reference for repository-owned CI and artifact uploads. The
following fields/commands were compared when adapting it:

| Concern | Existing reference | This repository |
| --- | --- | --- |
| Runner | `BW_RUNNER_GLORG_EKS_PROD_UBUNTU_2404_AMD64_XS` | GitHub-hosted Ubuntu for checks; matching hosted macOS/Windows/Linux for native builds |
| Checkout | `actions/checkout@9c091bb21b7c1c1d1991bb908d89e4e9dddfe3e0` | Same action pin |
| Python | `actions/setup-python@a309ff8b426b58ec0e2a45f0f869d46889d02405`, Python 3.13 | Same pin/version |
| uv | `astral-sh/setup-uv@fac544c07dec837d0ccb6301d7b5580bf5edae39`, Python 3.13 | Same pin/configuration |
| Registry access | `Bandwidth/vault-provider-action@v1`, `identity-source: repo`, `readers` | No registry access in public checks; approved reader secrets mapped to the same UV credential variables in manual trusted build steps |
| Permissions | `contents: read`, `id-token: write` | `contents: read` only; no Vault/OIDC request or release-publication permission |
| Sync | `uv sync --frozen --all-packages --all-groups` from `packages/python` | `uv sync --frozen --all-groups` from the root of this single package |
| Lint/format | `uv run ruff check .`, `uv run ruff format --check .` | Same project pins in public checks; `--frozen --no-sync` after explicit sync in trusted builds |
| Types | Reference workflow uses an isolated Pyright invocation; provisioning locks Pyright 1.1.414 | Run the locally locked Pyright 1.1.414 through uv so developer and CI tooling match |
| Build | `uv build` with reader credentials and a runner temporary output path | Same build mechanism/credential variables; use ignored `dist/` for identical local and CI commands |
| Artifacts | Existing voice-agent workflows use `actions/upload-artifact@v4` | Same action family for seven-day wheel/source and verified native archive/checksum review artifacts |

Intentional adaptations: the intended public repository uses GitHub-hosted
machines and separates credential-free public checks from manual trusted builds.
This replaces the earlier internal runner/Vault dependency. Registry credentials
are supplied through approved Actions secrets rather than assuming hosted
machines can reach internal Vault. Their availability and hosted registry access
are operator prerequisites, not infrastructure provisioned by the workflow.
Public checks cover a documented subset while private dependencies remain private.
This is a single root package, PRs can target earlier stacked branches, and
superseded quality runs can be canceled. Reference publication jobs are not
invoked. Ruff uses the
provisioning rules/120-character setting, retaining the existing long-string
exception; import-position exceptions apply only to developer scripts that
bootstrap `src/`. Pyright uses the provisioning baseline `basic` mode and checks
`src/`, `scripts/`, and `tests/` without suppressing missing imports.

The current source can be built into platform-specific archives locally with
`scripts/build_artifacts.py --archive`; the builder checks the extracted runtime
and preserves executable permissions/relative links in macOS tar archives.
These build checks do not establish native login, clean-machine, signing, or
marketplace acceptance. No internal infrastructure, IAM, or auth-server changes
are part of these workflows.
