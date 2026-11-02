# Shared operation parity

The functions below are available to Python callers and the 32 named business
CLI commands and local stdio MCP tools. Both interfaces use the same fixed
function table in operations/__init__.py. All 18 directly dispatched tools and
all 14 composed workflows are implemented under the existing 32 public names.
The shared-operation source/offline parity review and MCP adapter offline tests
are complete. Broader native/live and workstation-host acceptance remain separate.

## Implemented agent and skill operations

Paths below use the default `/v1` prefix; the shared client applies the selected
profile's prefix and API origin.

| Function | Private binding | Permission | Existing REST request | Behavior retained |
| --- | --- | --- | --- | --- |
| `agents.describe_agent_types` | `list_agent_types` | `harmony:read` | `GET /v1/agents/types` | Return supported types and their configuration metadata |
| `agents.get_agent` | `get_agent` | `harmony:read` | `GET /v1/agents/{agent_id}` | Preserve configuration, multiple skill IDs, routes, readiness, blockers, and projection state |
| `agents.create_agent` | `create_agent` | `harmony:write` | `POST /v1/agents` | Submit primitive agent fields once; preserve resource/event IDs and pending status |
| `agents.route_calls_to_agent` | `activate_agent` | `harmony:write` | `POST /v1/agents/{agent_id}/activate` | Send the selected existing endpoint; processing configuration remains backend-owned |
| `skills.get_skill` | `get_skill` | `harmony:read` | `GET /v1/skills/{skill_id}` | Preserve integration settings, type, tags, projection status, and last event |
| `skills.describe_skill_configuration` | `get_skill_integration_config_schema` | `harmony:read` | `GET /v1/skills/types/{skill_type}/integration-config-schema` | Preserve server metadata; augment Lead Qualification v1 with a payload schema and compatible example |
| `skills.add_agent_skill` | `create_and_attach_skill` | `harmony:write` | `POST /v1/agents/{agent_id}/skills` | One backend create-and-attach request; preserve skill and agent IDs and both event IDs |
| `skills.update_skill` | `update_skill` | `harmony:write` | `PATCH /v1/skills/{skill_id}` | Forward supplied fields only; preserve backend integration-config merge and nonempty tag-list replacement semantics |

## Implemented knowledge and connection operations

| Function | Private binding | Permission | Existing REST request | Behavior retained |
| --- | --- | --- | --- | --- |
| `knowledge.create_knowledge_base` | `create_knowledge_base` | `harmony:write` | `POST /v1/knowledgeBases` | Submit the supplied name/tags once; preserve resource/event IDs and pending status |
| `knowledge.get_knowledge_base` | `get_knowledge_base` | `harmony:read` | `GET /v1/knowledgeBases/{knowledge_base_id}` | Preserve projected metadata, readiness status, and last event |
| `knowledge.list_faqs` | `list_knowledge_base_faqs` | `harmony:read` | `GET /v1/knowledgeBases/{knowledge_base_id}/faqs` | Preserve FAQ text, answers, chunk IDs/tags, and cursor pagination |
| `knowledge.remove_faq` | `delete_knowledge_chunk` | `harmony:write` | `DELETE /v1/knowledgeBases/{knowledge_base_id}/chunks/{chunk_id}` | Preserve non-UUID chunk IDs and asynchronous deletion acceptance; never retry or infer projection completion |
| `connections.list_connections` | `list_credentials` | `harmony:read` | `GET /v1/credentials` | Return the backend's metadata-only credential page; no credential-management or secret-read request |
| `connections.list_calendars` | `list_connected_calendars` | `harmony:read` | `GET /v1/integrations/calendars/{credential_id}/list` | Preserve provider calendar metadata; backend owns credential resolution, refresh, and persistence |
| `connections.list_call_routes` | `list_endpoints` | `harmony:read` | `GET /v1/endpoints` | Preserve phone/SIP route metadata and cursor pagination without allocating, activating, or releasing routes |

Pagination is explicit: forward `cursor` and `limit` when supplied and return
`items`/`next_cursor` unchanged. Omitted limits retain backend defaults; null
cursors are omitted, and empty strings are forwarded. The client does not decode
cursors, follow pages, or impose stricter domain limits than the bundled schema.

Connection metadata is selected by the backend's tenant-scoped projection query
and `CredentialListItem` response model (ID, name, tags, timestamps). The local
wrapper preserves this response; it does not decrypt credentials or add a
parallel secret store. Calendar listing similarly returns `CalendarListResponse`
metadata, while provider tokens remain in the backend.

Calendar listing requires `harmony:read` but is not classified as read-only or
idempotent in the private binding: its GET can refresh and persist credentials.
It consumes a mutation event ID, is excluded from projection polling, is never
automatically retried, and returns `outcome_unknown` on an ambiguous transport
failure. This preserves the reference catalog's distinction between permissions
and side effects.

FAQ deletion checks knowledge-base/chunk ownership in the backend, removes the
vector entry, then publishes an asynchronous deletion event. A 202 retains the
chunk `resource_id`, backend `event_id`, message, and pending status. Projection
may still list the FAQ afterward; the wrapper does not add a polling loop,
rollback, retry, or speculative success. An uncertain response requires inspection
before another write, even though the existing binding has an idempotent hint.

## Implemented call and lead reads

| Function | Private binding | Permission | Existing REST request | Behavior retained |
| --- | --- | --- | --- | --- |
| `calls.find_calls` | `list_cdrs` | `harmony:read` | `GET /v1/cdrs` | Forward caller/direction filters and cursor pagination; preserve call metadata, feedback ratings, and backend order |
| `calls.get_call_recordings` | `get_call_recording_urls` | `harmony:read` | `POST /v1/cdrs/recordings` | Forward call IDs, optional expiry/verification; return temporary signed links and per-call `not_found` results |
| `calls.find_leads` | `list_leads` | `harmony:read` | `GET /v1/api/calls/leads` | Forward inclusive date and agent filters plus pagination; preserve completed-result metadata, review state, and typed response previews |

Unfiltered call/lead reads accept omitted arguments. Supplied query fields are
forwarded without inventing defaults; null filters/cursors are omitted and
non-null strings are preserved. Pagination remains explicit. The backend owns
cursor decoding, date-order checks, domain limits, filtering, and newest-first
selection. The wrapper does not sort, deduplicate, or combine results. In
particular, lead listing retains the backend's newest valid completed result
per tenant-owned call; it does not expand the response to one entry per skill.

The recording request is a read-only, idempotent POST. It requires the existing
public tool's `harmony:read` permission, does not consume a mutation event ID,
and is not eligible for the GET-only projection poller. Timeouts are failed reads
without `outcome_unknown` or automatic retries. The underlying CDR list/recording
REST routes require an authenticated principal; the local operations retain the
reference MCP facade's additional exact read-permission check.

Recording input preserves the supplied call ID order and optional fields. The
backend applies its default 900-second expiry and `verify: false` when omitted;
the bundled schema enforces the existing 60–3600-second expiry range and nonempty
call-ID array. The configured batch-size limit and tenant ownership checks remain
backend-owned. No S3 access, recording download, URL rewriting, or caching is added.

A successful recording response can contain both `items` and `not_found`. The
operation returns the completed read with both collections unchanged, including
signed URLs, `expires_in`, filenames, content types, and missing-recording reasons.
Completion does not imply that every requested recording exists or that a link
will remain valid. A caller can request fresh links using the same operation.

The function names, targets, permissions, hidden fields, HTTP methods, route
templates, parameter locations, and response IDs were compared against the
reference facade, catalog, adapter/server dispatch, REST handlers, and schemas.
All eighteen direct tools match the current router-derived bindings in full:
method/path, input schema and definitions, parameter locations, and required body.
Their public schemas match after removing the existing hidden activation parameter;
facade targets, permissions, descriptions, and annotations also match.
Runtime uses bundled contracts and the existing `ProvisioningClient`; it does
not import or modify the provisioning application.

## Implemented resource and lifecycle workflows

| Function | Workflow target | Permission | Ordered private bindings | Behavior retained |
| --- | --- | --- | --- | --- |
| `agents.find_agents` | `find_agents` | `harmony:read` | `list_agents` or `search_agents` | List without tags; search all supplied tags; return one page |
| `skills.find_skills` | `find_skills` | `harmony:read` | `list_skills` or `search_skills` | Same search intent and pagination for skills |
| `knowledge.find_knowledge_bases` | `find_knowledge_bases` | `harmony:read` | `list_knowledge_bases` or `search_knowledge_bases` | Same search intent and pagination for knowledge bases |
| `agents.update_agent` | `update_agent_configuration` | `harmony:read` and `harmony:write` | `update_agent` | One PATCH of supplied fields; backend checks ownership and merges current state |
| `agents.go_live_agent` | `go_live_agent` | `harmony:write` | `allocate_endpoint` | One allocation request; backend claims a number, creates the endpoint, and activates the agent |
| `agents.pause_agent` | `pause_agent` | `harmony:read` and `harmony:write` | `get_agent`, then `deactivate_agent` per unique projected route | Validate the entire snapshot, preserve route order, stop on failure, and require later verification |
| `agents.retire_agent` | `delete_agent_and_release_endpoint` | `harmony:write` | Optional `release_endpoint`, then `delete_agent` | Request deletion only after release succeeds; retain accepted release if deletion fails |

Searches treat missing, null, and empty tags as listing intent. Nonempty tags
select the corresponding read-only POST search; tags go in the body while
cursor/limit go in the query. Null query values are omitted, cursors are trimmed,
and the workflow's strict integer limit is 1–100. Pages and backend ordering are
retained; each invocation fetches one page.

Agent updates require at least one supplied configuration field and preserve
omission, explicit null, false, and replacement arrays. The **current reference
runner sends a single PATCH**; older reference tests and earlier planning text
still describe a read/copy-greeting sequence. Provisioning itself checks tenant
ownership from persisted state and validates combined greeting segments. The
local helper follows the current runner's request sequence and leaves field
normalization/domain validation in the existing REST handler. Variables merge
by key; supplied skill lists replace the selection. The backend treats empty or
null tags as no replacement, even though a nonempty supplied tag list replaces
the current list. Explicit null clears are preserved for the fields the backend
supports, including notification email, time zone, and fallback destination.

Go-live supplies `endpoint_channel: VOICE`, `is_test_mode: false`,
`passthrough: false`, and `passthrough_destination: null`. It forwards optional
area code and retains the returned phone number/event ID. Allocation and
activation already happen inside the backend allocation operation. Its 202 is
pending acceptance, and a lost response requires inspecting current state before
another allocation. The client adds neither a second activation nor a retry.

Pause uses one projected agent read. It validates every endpoint ID before
requesting any deactivation, removes duplicates while keeping order, and sends
deactivations sequentially. Missing/malformed snapshots return
`agent_endpoints_unavailable`. An empty snapshot is a no-op that still requires
verification: recently activated routes may not have projected. Results retain
`verification_required`, follow-up guidance, the snapshot, requested routes, and
unattempted routes. Successful deactivations remain pending after a later
failure. Pause preserves the phone numbers and does not run a release operation.

Retirement with an omitted/null phone number requests agent deletion directly.
With a number, release is requested first and deletion follows accepted release
without waiting for projection, matching the reference. Rejected, uncertain, or
body-reported release failure stops deletion. A later deletion failure retains
the release response and event. This is ordered orchestration, not an atomic
transaction; there is no client rollback or automatic retry.

`OperationContext.execute_workflow` selects only implemented public workflow
names. Its private execution helper restricts steps to the existing reviewed
dependency list and rechecks **all of the public tool's permissions on each
outbound session**, including before pause's initial read. Refresh/revocation
between steps therefore cannot silently bypass permissions. Validation uses a
detached argument snapshot, shared bundled schemas, and workflow-only intent
checks rather than a second backend validation model.

Composed calls return the shared `OperationResult`. Its `data` retains the
reference workflow summary and full attempted response envelopes; a single-step
search/update response is under `data.data`. Typed `steps`, known resource and
event IDs, and request correlation are also available in the outer result.
Accepted mutations produce `pending`; failure after an accepted mutation produces
`partial_failure` with `pending: true`. Uncertain writes set `outcome_unknown`.
An ownership/snapshot read is never counted as an accepted mutation. Session
failure before sending is a known failure, unlike a lost consequential response.
Only server-returned phone/resource/event IDs populate the outer result metadata;
the requested agent/phone also remain explicit workflow input context in `data`.

## Implemented FAQ, calendar, and call workflows

| Function | Permission | Private workflow and requests | Behavior retained |
| --- | --- | --- | --- |
| `knowledge.add_faq` | `harmony:write` | `create_faq` → `create_knowledge_chunk` | Authored question/answer, empty chunk tags, `human_entered` strategy, pending chunk/event IDs |
| `knowledge.replace_faq` | `harmony:write` | `update_faq` → `delete_knowledge_chunk`, then `create_knowledge_chunk` | Validate replacement first; stop on failed deletion; retain accepted deletion if creation fails |
| `connections.connect_calendar` | `harmony:write` | `connect_calendar` → configured Harmony browser consent link | Check the shared session; return a browser-required result without creating provider credentials |
| `calls.inspect_call` | `harmony:read` | `inspect_call` → `get_cdr`, then optional `get_call_events`/`get_lead` | Establish ownership before related reads; keep sections and expected lead absence |
| `calls.get_call_analytics` | `harmony:read` | `get_cdr_analytics` → six reads plus optional `get_top_callers` | Parallel section reads, typed filters/defaults, and retained partial results |
| `calls.set_call_feedback` | `harmony:write` | `set_call_feedback` → `save_call_feedback` or `clear_call_feedback` | Explicit up/down/null intent; category deduplication and trimmed comments; pending response |
| `calls.set_lead_reviewed` | `harmony:write` | `set_lead_reviewed` → `mark_lead_reviewed` or `clear_lead_review` | Required boolean selects PUT/DELETE; retain asynchronous event response |

FAQ creation forwards the user's question and answer unchanged with
`chunk_tags: []` and `chunking_strategy: human_entered`. The backend owns indexing,
chunk IDs, and address normalization. Replacement validates the entire new input
before sending DELETE, then POSTs only after deletion succeeds. The two requests
use distinct mutation event IDs. A rejected/uncertain deletion prevents creation;
a later creation failure returns a partial failure with the deletion event and
previous chunk context. Existing content is not recreated automatically.

Calendar connection validates only the selected provider (`google` or `outlook`)
and builds its URL from the selected profile's `web_url` origin:
`/integrations/calendars/{provider}/oauth/start?return_to=%2Fskills%2Fcreate`.
Caller-controlled redirects, URLs, OAuth state/codes, and tokens are rejected.
The user opens that URL in a browser signed into the same Harmony account and
completes the existing provider consent flow. The returned instructions explain
how to use `list_calendars` after Harmony supplies the credential ID.

This zero-request workflow still checks the existing session, profile binding,
and exact write grant. `ProvisioningClient.check_session()` reuses the same
session checks as outbound requests without returning credentials. It makes no
provisioning/provider request, launches no browser, and creates no credential.
The successful result status is `requires_browser_authorization` with
`pending: false`: link preparation succeeded, while provider consent remains a
user action. The existing Profile requires HTTPS except loopback HTTP; the
calendar origin check also rejects malformed/backslash/control-character origins.

Call inspection reads the tenant-owned CDR before requesting related data.
A failed or unusable ownership response stops the workflow. Optional event and
lead reads can run concurrently after that gate. A lead 404 is marked
`expected_absence: true` in both the retained response and typed step, retains
its original status/body, and supplies
`lead: null` without failing an otherwise successful inspection. Other related
read failures remain partial failures; call data and successful sections survive.
Recording links remain the separate `get_call_recordings` operation.

Analytics reads `get_cdr_stats`, `get_call_volume_stats`, `get_peak_call_times`,
`get_sip_status_stats`, `get_termination_reason_stats`, and
`get_call_feedback_stats`, plus optional `get_top_callers`. It retains the current
UI result shape: `stats`, `volume`, `peakHours`, `peakDays`, `sipStatus`,
`terminations`, `feedbackStats`, and `topCallers`. Failed sections return null
while successful sections and every attempted response remain available.
An intentionally skipped top-callers section returns `[]` and is listed in
`skipped_sections`.

Dates must be valid YYYY-MM-DD values with start no later than end. Caller
filters are trimmed. Granularity defaults to `day`; top-callers limit defaults
to 10 and is a strict integer from 1–100. Top callers default to included when
no caller is selected, and skipped for a selected caller unless explicitly
requested. All filters are validated before launching any reads. Parallel
execution preserves requested section order in both the summary and typed steps,
even when responses complete in another order; it is restricted to reviewed
read-only dependencies.

Lead review requires an explicit true/false value. Feedback requires an explicit
rating: `up`, `down`, or null to clear. Supplied categories are deduplicated;
comments are trimmed and blank comments become null. Categories are allowed only
for down ratings. Clearing feedback rejects nonempty categories/comments before
any write. Omitted optional fields stay omitted. Both review operations retain
the backend's pending event response and do not retry an uncertain mutation.

## Validation and authorization

`OperationContext` validates a detached copy of the arguments against the public
tool schema before credential access. The shared HTTP client also validates the
private REST binding and handles path/query/body serialization. Unknown fields,
including `processing_config_id`, tenant overrides, arbitrary URLs, and an
immutable `skill_type` on updates, are rejected at the public boundary.

The reference server checks its request-bound principal before schema
validation. The standalone package retains its existing validation-before-
credential-access behavior and checks tool permissions on the actual session
returned for the outbound request. The optional authorization callback in the
shared client runs after session acquisition and before sending or consuming a
mutation event ID. It does not launch login or change backend authorization.

There is no local integration-config merge, skill deduplication by type,
processing-config lookup, or read/patch substitute for create-and-attach.
Detailed skill configuration, ownership, combined greeting constraints, and
other domain rules remain server-authoritative.

Skill PATCH behavior follows the existing backend: integration settings merge
shallowly at the top level. A supplied nested object or array replaces that value;
the client does not recursively merge or append items. Nonempty tag lists replace
tags; omitted, null, and empty tag lists produce no tag replacement in the backend.
The client forwards these distinct inputs unchanged. Invalid combined settings
remain a backend rejection rather than triggering a client-side read/merge/write.

## Deliberate adapter differences

| Concern | Hosted reference | Local client |
| --- | --- | --- |
| Execution boundary | Private in-process ASGI application with a context-bound principal | Configured HTTPS REST API with the existing verified user session; no application imports |
| Validation order | Request authentication/permission check before schema validation | Public schema validation before credential access; permissions checked on the actual outbound session |
| Result envelope | API status/data | `OperationResult` adds completion, pending/unknown outcome, resources, and separate request correlation; successful API data is retained |
| Error output | Structured API data, with FastAPI validation-list sanitization | Normalized safe auth/error messages; 5xx responses retain known IDs rather than raw details; ambiguous consequential requests are unknown outcomes |
| Domain validation | `detail.errors` includes field/rule information and explanatory messages | Preserve string `path` and `code` only; FastAPI lists preserve `loc`/`type`; unstructured validation messages are omitted |
| Agent-update normalization | Workflow validates/normalizes fields before its single PATCH; the REST schema validates again | Workflow checks schema and supplied-change intent; the existing REST schema owns email/time-zone/phone/greeting normalization and domain rejection |
| Unknown outcomes | Workflow summary conservatively treats failed mutation steps with 5xx as uncertain | Use the shared client's sent-request classification; session/permission failure before send remains known |
| Path handling | Validate literal identifiers before ASGI dispatch | Also validate repeatedly decoded forms because remote gateways can add URL-decoding hops |

These changes reuse the shared client/result boundary. They do not change server
permissions, domain validation, tenant ownership, or event publication. The
read-only POST for recordings and consequential GET for calendars keep their
reference classifications; HTTP method alone never determines side effects.

## Results and asynchronous behavior

Each function returns `OperationResult`, retaining the shared client's HTTP
status and API data. Server-returned IDs populate `resource_id`, `resources`,
and `event_ids` when present. `request_event_id` is request correlation (reserved
if rejected before sending) and remains separate from backend event IDs.

A 202 response is `accepted` with `pending: true`; it does not prove projection
or provisioning has finished. A successful GET is `complete` because the read
finished, while its data retains the resource's readiness/status. A read of a
pending resource also retains `pending: true`. Read success does not imply that
an agent is ready for calls or that a failed resource has recovered.

Skill creation/attachment preserves both backend event IDs. When adding several
skills to an agent, follow the existing tool guidance: serialize additions and
wait for the relevant skill/agent projections before the next dependent change.
Multiple Lead Qualification skills are forwarded independently.

Timeouts and ambiguous mutation failures return `outcome_unknown`, preserve
known IDs, and never trigger retries or rollback. Known API rejections retain
their status and safe validation details. No resource or backend event ID is
invented from caller input or the request header.

## Internal use

```python
from harmony_client.api.client import ProvisioningClient
from harmony_client.auth.manager import SessionManager
from harmony_client.config import load_profile
from harmony_client.operations import OperationContext, agents


async def inspect_types():
    profile = load_profile()
    async with ProvisioningClient(profile, SessionManager(profile)) as client:
        context = OperationContext(client)
        return await agents.describe_agent_types(context)
```

Use one client/context per application lifecycle. Pass the same `Invocation`
through dependent operations when they belong to one logical action. Prerequisite
reads preserve the first mutation's event ID; subsequent mutations receive
distinct UUIDv7 IDs. Workflows return without projection polling. Number allocation
is explicit through `go_live_agent`; complete-definition onboarding remains planned.

Offline tests use controlled user sessions and HTTPX responses to check all eighteen
request mappings, omitted/null/empty values, hidden-field rejection, permission
changes, two Lead Qualification additions, pagination, metadata preservation, async
IDs, readiness preservation, uncertain outcomes, calendar polling exclusion,
call/lead filters, temporary recording links, mixed recording results, read-only
POST behavior, and correlation.
Real resource writes, provider refresh, recording signing, and projection remain
development acceptance work.

## Review evidence and checks

The source/offline review is complete for all 32 public names: 18 direct
operations and 14 composed workflows. The tables above record each dispatch
target, exact permission set, request path or step order, and retained behavior.
The local adapter differences are explicit rather than inferred as byte-for-byte
hosted-server response equivalence.

The read-only review on 2026-10-27 used the voice-agent checkout at revision
`119739d1f106179fee1f7203bd2b00ed115d8d12`. It followed that repository's
`tests/mcp/test_schema.py` pattern to build a FastAPI route collection and its
OpenAPI document **without starting application lifespan**. The existing
`scripts/check_contract.py` source-comparison mode passed against those inputs,
including selected schemas, facade metadata, parameter bindings, workflow
annotations, and captured source fingerprints. All 32 public schemas and all
45 reachable private bindings match current reference definitions.

The execution review covered facade → adapter → REST handler → owning
service/projection behavior. Forty-four fresh controlled scenarios ran against
both the current reference runners and the local implementations. Request
arguments/order, pending and partial-failure states, expected lead absence,
consent URLs, and analytics sections matched. Error-body sanitization, request
correlation, browser instruction wording, and deferred agent-field normalization
retain the documented local-adapter differences. Older reference tests that
expect greeting-copy reads are stale relative to the current single-PATCH runner.

The full offline suite has **460 passing cases**. The final regression pass adds
11 cases for cancellation, per-step permission changes, parallel dependency
guards, and failure signals inside successful HTTP responses. It required no
runtime changes. The reference and auth-server repositories remain unchanged.

| Coverage | Owning offline tests |
| --- | --- |
| Eight agent/skill mappings, multiple Lead Qualification skills, PATCH omission/null/list semantics, async IDs, readiness | [test_agent_operations.py](../tests/unit/test_agent_operations.py) |
| Seven knowledge/connection/route mappings, pagination, metadata, FAQ deletion, calendar refresh classification | [test_knowledge_connection_operations.py](../tests/unit/test_knowledge_connection_operations.py) |
| Three call/lead mappings, filters, pagination, recording expiry/options and mixed results, read-only POST | [test_call_operations.py](../tests/unit/test_call_operations.py) |
| Direct-function inventory, private/workflow rejection, session failures, unusable responses, domain errors, encoded-path rejection | [test_direct_operations.py](../tests/unit/test_direct_operations.py) |
| Shared HTTP serialization, correlation, permission/validation failure sanitization, transport outcomes | [test_api_client.py](../tests/unit/test_api_client.py) |
| Search/list routing, PATCH intent, detached inputs, and rejecting a complete invalid parallel batch before any request starts | [test_resource_workflows.py](../tests/unit/test_resource_workflows.py) |
| Allocation defaults/no retries, pause snapshot/partial results, ordered retirement, and body-reported release failures | [test_lifecycle_workflows.py](../tests/unit/test_lifecycle_workflows.py) |
| FAQ replacement/failure retention and cancellation; calendar URL, permissions, profile/session checks, and no-token behavior | [test_faq_calendar_workflows.py](../tests/unit/test_faq_calendar_workflows.py) |
| Exact 32-function inventory, owned-call gate, expected absence, parallel ordering/cancellation, analytics partial results, and feedback/review intent | [test_call_workflows.py](../tests/unit/test_call_workflows.py) |

Cancellation propagates to the caller and cancels outstanding read requests.
Cancelling after an accepted write does not retry or undo it. No aggregate success
is fabricated on cancellation. A call-ownership read that succeeds before a
permission change is retained, while follow-up reads are denied on their current
sessions. A body-reported failed release stops retirement even when HTTP is 200.
Parallel batches validate every dependency before launching any request and
cannot contain mutations or another workflow's private reads.

Run the complete offline review without an API account or reference checkout:

```bash
uv run --frozen --no-sync pytest
uv run --frozen --no-sync python scripts/check_contract.py
```

The [standard quality checks](../README.md#local-quality-checks) also run lint,
formatting, type checks, builds, and isolated wheel validation. The package check
loads exactly the 32 named operation functions and all 14 workflow runners from
the wheel independently of provisioning. Default contract checks validate bundle
integrity; they do not repeat the source comparison. For a fresh comparison,
use the [existing reference/OpenAPI options](../scripts/README.md), for example:

```bash
uv run --frozen --no-sync python scripts/check_contract.py \
  --openapi-file "/path/to/development-openapi.json" \
  --source-dir "/path/to/voice-agent/provisioning/provisioning_api" \
  --source-revision "<full-reference-revision>"
```

These results establish source and offline client parity, not production or
native-platform acceptance. Real account permissions/tenant isolation,
projection, native credential storage/refresh, provider consent, and recording
signing still require development acceptance. The operations are Python
callables exposed through the named CLI commands and local stdio MCP tools.
Complete-definition onboarding and release/plugin distribution follow separately. The catalog remains at 32:
no skill deletion, private credential management, or raw-HTTP public operation.


Existing-skill reuse is an additional mode of `add_agent_skill`, preserving the
32 public names and 45 existing REST bindings. `agent_id` plus `skill_id` uses
only `get_skill`, `get_agent`, and `update_agent`, requires read/write permission
before every dispatch, preserves observed attachments, and polls the requested
attachment. New-skill mode retains the original create-and-attach binding.
No API routes or arbitrary-operation inputs are added.

Read result `resource_id` prefers an explicit backend `resource_id`, then the
object's own `id`, before related ID fields. Related identifiers remain in the
original data and resource metadata. FAQ type discovery supplements the known
empty-metadata case transparently; the same fallback is used in online preflight.
