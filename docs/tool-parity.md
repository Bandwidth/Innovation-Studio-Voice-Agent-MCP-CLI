# Shared operation parity

The functions below are available to internal Python callers in the local
MCP/CLI package. Business CLI commands and MCP registration are separate
adapters. The public catalog remains the same 32 names.

## Implemented agent and skill operations

Paths below use the default `/v1` prefix; the shared client applies the selected
profile's prefix and API origin.

| Function | Permission | Existing REST request | Behavior retained |
| --- | --- | --- | --- |
| `agents.describe_agent_types` | `harmony:read` | `GET /v1/agents/types` | Return supported types and their configuration metadata |
| `agents.get_agent` | `harmony:read` | `GET /v1/agents/{agent_id}` | Preserve configuration, multiple skill IDs, routes, readiness, blockers, and projection state |
| `agents.create_agent` | `harmony:write` | `POST /v1/agents` | Submit primitive agent fields once; preserve resource/event IDs and pending status |
| `agents.route_calls_to_agent` | `harmony:write` | `POST /v1/agents/{agent_id}/activate` | Send the selected existing endpoint; processing configuration remains backend-owned |
| `skills.get_skill` | `harmony:read` | `GET /v1/skills/{skill_id}` | Preserve integration settings, type, tags, projection status, and last event |
| `skills.describe_skill_configuration` | `harmony:read` | `GET /v1/skills/types/{skill_type}/integration-config-schema` | Return the backend's current skill configuration metadata |
| `skills.add_agent_skill` | `harmony:write` | `POST /v1/agents/{agent_id}/skills` | One backend create-and-attach request; preserve skill and agent IDs and both event IDs |
| `skills.update_skill` | `harmony:write` | `PATCH /v1/skills/{skill_id}` | Forward supplied fields only; preserve backend integration-config merge and nonempty tag-list replacement semantics |

## Implemented knowledge and connection operations

| Function | Permission | Existing REST request | Behavior retained |
| --- | --- | --- | --- |
| `knowledge.create_knowledge_base` | `harmony:write` | `POST /v1/knowledgeBases` | Submit the supplied name/tags once; preserve resource/event IDs and pending status |
| `knowledge.get_knowledge_base` | `harmony:read` | `GET /v1/knowledgeBases/{knowledge_base_id}` | Preserve projected metadata, readiness status, and last event |
| `knowledge.list_faqs` | `harmony:read` | `GET /v1/knowledgeBases/{knowledge_base_id}/faqs` | Preserve FAQ text, answers, chunk IDs/tags, and cursor pagination |
| `knowledge.remove_faq` | `harmony:write` | `DELETE /v1/knowledgeBases/{knowledge_base_id}/chunks/{chunk_id}` | Preserve non-UUID chunk IDs and asynchronous deletion acceptance; never retry or infer projection completion |
| `connections.list_connections` | `harmony:read` | `GET /v1/credentials` | Return the backend's metadata-only credential page; no credential-management or secret-read request |
| `connections.list_calendars` | `harmony:read` | `GET /v1/integrations/calendars/{credential_id}/list` | Preserve provider calendar metadata; backend owns credential resolution, refresh, and persistence |
| `connections.list_call_routes` | `harmony:read` | `GET /v1/endpoints` | Preserve phone/SIP route metadata and cursor pagination without allocating, activating, or releasing routes |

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

| Function | Permission | Existing REST request | Behavior retained |
| --- | --- | --- | --- |
| `calls.find_calls` | `harmony:read` | `GET /v1/cdrs` | Forward caller/direction filters and cursor pagination; preserve call metadata, feedback ratings, and backend order |
| `calls.get_call_recordings` | `harmony:read` | `POST /v1/cdrs/recordings` | Forward call IDs, optional expiry/verification; return temporary signed links and per-call `not_found` results |
| `calls.find_leads` | `harmony:read` | `GET /v1/api/calls/leads` | Forward inclusive date and agent filters plus pagination; preserve completed-result metadata, review state, and typed response previews |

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
All eighteen direct tools' bundled operation metadata entries match the reference catalog.
Runtime uses bundled contracts and the existing `ProvisioningClient`; it does
not import or modify the provisioning application.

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
distinct UUIDv7 IDs. Operations do not implicitly poll, allocate phone numbers,
or perform complete-definition onboarding.

Offline tests use controlled user sessions and HTTPX responses to check all eighteen
request mappings, omitted/null/empty values, hidden-field rejection, permission
changes, two Lead Qualification additions, pagination, metadata preservation, async
IDs, readiness preservation, uncertain outcomes, calendar polling exclusion,
call/lead filters, temporary recording links, mixed recording results, read-only
POST behavior, and correlation.
Real resource writes, provider refresh, recording signing, and projection remain
development acceptance work.
