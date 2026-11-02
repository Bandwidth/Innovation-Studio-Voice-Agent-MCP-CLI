# Complete-agent creation

A versioned JSON document describes base agent settings, ordered skills, and
an optional knowledge base. The CLI and MCP submit it through the same sequential
workflow. `agents create-basic` and flat MCP `create_agent` arguments retain their
primitive behavior and write-only permission requirement.

See [Acceptance and follow-up](agent-creation-acceptance.md) for the two-skill,
30-FAQ CLI/MCP checks and completing partially configured agents with existing tools.

## Commands

```bash
harmony schema agent-definition
harmony agents validate --file examples/jenny.json --json
harmony agents validate --file examples/jenny.json --online --profile production --json
harmony agents create --file examples/jenny.json --profile production --json
```

Local validation needs no login, profile configuration, or network access. Use
`--file -` for explicit stdin input. Online preflight uses the normal saved
session and requires both `harmony:read` and `harmony:write`, matching the planned
complete creation workflow. It creates no account resources.

Successful validation and returned preflight results include
`configuration_submitted: false`. A successful online
result means the performed checks passed at that moment; it does not reserve
resources, guarantee submission, or allocate a phone number. Creation repeats
preflight before its first write; a separate validation command is optional.

For MCP, call the existing `create_agent` tool with `{"definition": DOCUMENT}`.
Supply only that property; do not mix it with primitive agent fields. The CLI
creation file contains DOCUMENT directly, without the `definition` wrapper.

## Document

| Field | Contract |
| --- | --- |
| `schema_version` | Required; currently `1` |
| `agent` | Required; existing agent creation fields except `skill_ids` and `knowledge_base_id` |
| `skills` | Optional ordered array; each entry is exactly `{"create": {...}}` or `{"existing_id": "UUID"}` |
| `knowledge_base` | Optional; exactly a new collection or an existing reference |

Agent personality and business details use the existing variables object:

```json
{
  "agent": {
    "variables": {
      "agent_role": "Friendly, patient, and concise.",
      "business_name": "Example Services",
      "business_description": "Provides residential repair and maintenance."
    }
  }
}
```

This fragment illustrates placement; it is not a complete definition. Personality
maps to `agent_role` and should remain a short personality description. These
values use `variables` in primitive create/update calls,
`definition.agent.variables` in MCP complete creation, and `agent.variables` in
a CLI definition file. Call `describe_agent_types` for the selected type's live
supported and required variable keys.

The convention is advertised in MCP initialization instructions, create/update
and type-discovery tool descriptions, create/update schema descriptions/examples,
and the offline CLI tool list, schemas, and command help. No separate top-level
personality/business aliases or new required fields are introduced. Update
variables retain the backend's merge-by-key behavior.

New skills use the existing create-and-attach fields without `agent_id`.
Complete definitions support the `FAQ` and `SCHEDULING` agent types. The raw
REST snapshot also advertises `FRAUD_DETECTION`; onboarding deliberately filters
that value because it is not a supported product capability.
Multiple Lead Qualification entries are supported; there is no uniqueness
restriction by skill type. Duplicate references to the same existing skill are
rejected, including UUIDs that differ only in letter case.

New knowledge bases use `name`, optional `tags`, and optional `faqs`, with each
FAQ containing `question` and `answer`. Reused knowledge bases accept only
`existing_id`; attaching one does not implicitly modify its FAQs. Use the
existing FAQ operations for explicit edits to a shared collection.

The schema preserves reviewed field types, enums, lengths, and UUID constraints.
Local validation also checks the combined greeting and duplicate references.
Fields for activation, arbitrary requests, direct attachment IDs inside `agent`,
or mixed create/reference entries are rejected.

`examples/jenny.json` contains two distinct Lead Qualification paths and three
sample FAQs for a fictional company. `examples/reuse-existing-resources.json`
uses illustrative UUIDs: replace them with accessible, ready resources before
running online preflight.

## FAQ metadata compatibility

Some backend versions return empty FAQ variable metadata while readiness still
requires `agent_role` (Personality), `business_name`, and `business_description`.
The client supplements only that empty FAQ entry, including optional
`business_type`, and marks it `variable_metadata_source: client_readiness_fallback`.
The original empty lists remain under `server_variable_metadata`. Nonempty live
metadata and other agent types are preserved. Both discovery and complete-agent
online preflight use the same effective metadata, so missing profile fields are
reported before creation writes. Primitive API validation is unchanged, and the
client continues reporting the server's `fully_configured` value as received.

## Recording disclosure

The backend currently supplies a fixed `greeting_disclosure` and includes it in
`resolved_greeting` independently of `recording_enabled`. Harmony reports those
fields unchanged. Setting recording to false does not remove that fixed text.
The text and recording flag are separate fields; neither observation alone
establishes what audio the provider actually persisted. This client change does
not alter disclosure wording, recording behavior, or backend policy.

## Online checks

Preflight uses the existing ProvisioningClient, Invocation, permission policy,
and private bindings. It checks the saved session before requests and rechecks
permissions on every request:

1. Read agent-type metadata and verify required business variables.
2. Read existing skill/knowledge references through tenant-scoped APIs; verify
   returned IDs, supported skill types, and ready status.
3. Validate each new skill configuration through the existing non-mutating
   `POST /skills/types/{skill_type}/integration-config/validate` endpoint.

The fixed preflight operation set must remain marked read-only in the reviewed
catalog. It includes no resource creation, attachment, FAQ write, phone allocation,
provider credential refresh, or activation. It stops on the first failed check.
Pending references produce an incomplete result with `pending: true` and CLI
exit status `7`; preflight does not poll them automatically.

Results contain a count summary and check statuses, not the submitted skill
configuration or the validation endpoint's echoed configuration/error messages.
Field/rule diagnostics identify invalid input without reflecting its values.
API permission/not-found errors retain their normal safe error handling.

Skill validation errors retain the backend's field paths and rule codes under
`error.details`, with paths prefixed by the definition location. For example:

```json
{
  "path": ["skills", 0, "create", "integration_config", "information_gathering", "items"],
  "rule": "required"
}
```

The failing check is marked failed even when the validation endpoint returned
HTTP 200 with `valid: false`; the preflight result reports status 422. Sanitized
HTTP 422 validation errors use the same paths. Malformed/missing field details
fall back to `server_configuration` at the skill's configuration root. Results
exclude raw backend messages, parameters, and echoed configurations.

For lead qualification, call `describe_skill_configuration` (CLI:
`harmony skills schema LEAD_QUALIFICATION --json`) before constructing the skill.
The response adds `integration_config_schema` and, when compatible with the live
metadata, `integration_config_example`. These describe the configuration object
itself; place it inside the skill's `integration_config` field.



Capability limits and compatibility remain backend-owned, including the
deployment's configurable Lead Qualification limit. Preflight does not copy
that policy, prove live calendar/provider access, or reproduce every custom
agent validator. Those remain authoritative during submission. Referenced
resources may also change after preflight.

## Submission and progress

```mermaid
flowchart TD
    INPUT["CLI file or MCP definition"] --> PREFLIGHT["Validate and preflight"]
    PREFLIGHT --> AGENT["Create agent and observe projection"]
    AGENT --> KB["Create or reuse knowledge base; attach and observe"]
    KB --> FAQ["Add new FAQs sequentially"]
    FAQ --> SKILLS["Create or attach skills sequentially; observe each attachment"]
    SKILLS --> FINAL["Read final agent; return retained progress"]
    FINAL --> ACTIVATE["Optional separate go-live action"]
```

Knowledge and skills are optional. Reusing knowledge leaves its FAQ contents
unchanged. Each attachment waits for the requested IDs to appear in the agent
projection; a preexisting `ready` status alone does not confirm the change.
Existing skill attachment uses a replacement list retaining the preceding observed
attachments. These are sequential requests, not an atomic transaction across
resources; concurrent external edits can still race a replacement list.

The workflow uses the existing REST bindings, permission checks, Invocation,
workflow step handling, and projection poller. It requires read and write before
preflight and rechecks both on every subsequent write and projection read. It
uses the normal shared session; no new login path or backend route is involved.

CLI step progress goes to stderr; MCP progress uses request progress notifications
when requested by the host. The workflow has a five-minute total deadline,
including preflight and requests; each prerequisite poll is bounded to 30 seconds.
Host cancellation can end the request sooner. Cancellation is not a rollback;
inspect resources before repeating writes.

The result includes:

- `configuration_submitted`: every planned configuration write was accepted.
  This can be true while projection/indexing is pending or final verification fails.
- `resources`: known agent/knowledge IDs and ordered skill/FAQ IDs with their
  zero-based input indexes. Each skill also records whether creation was requested
  or an existing skill was reused; step outcomes remain authoritative.
- FAQ IDs are opaque strings preserved exactly as returned by the API. Use the
  returned ID directly for removal or replacement; do not convert it to a UUID.
- `steps`, `event_ids`, and request correlation; accepted, pending, failed, and
  unattempted step names, plus unattempted FAQ/skill input indexes.
- Each attempted step retains its available outbound `request_event_id` and
  `request_id`, including a write interrupted by the workflow deadline. The
  aggregate request event ID remains the first invocation ID; backend event IDs
  remain separate. Use the uncertain step's correlation when investigating it.
- A bounded final agent projection summary and ordinary follow-up tool names.
  Submitted configurations, validation echoes, and credentials are not returned.

An accepted full submission returns `pending`, not a claim that the agent is
call-ready or every FAQ has finished indexing. A prerequisite projection timeout
returns `incomplete` and stops dependent writes. A later failure returns
`partial_failure` when earlier writes were accepted. A lost mutation response
sets `outcome_unknown`; the request is never automatically repeated. A deadline
expiring during a write is also unknown.

Created resources are retained. Read the returned IDs, inspect `list_faqs` and
skill/agent reads, then use `update_agent`, `add_agent_skill`, or `add_faq` for
missing configuration. If the initial creation response was lost, use
`find_agents` before another creation attempt. There is no rollback or resume
command. Phone allocation/activation requires the separate explicit
`go_live_agent` tool or `harmony agents go-live` command.

## Contract ownership

`contracts/agent-definition.schema.json` is derived from the checked-in REST
constraints and FAQ input schema. The existing exporter regenerates it, and
contract/package checks verify it against those constraints. The source REST
bundle and its provenance remain unchanged.

The shared creation-input parser supports either flat primitive arguments or
an exclusive `definition` wrapper, with write-only permission requirements for
primitive mode and read/write requirements for complete mode. MCP and
`harmony schema create_agent` advertise this combined local schema. The CLI
`create-basic` fields still use the primitive schema, and `agents create --file`
uses the standalone definition schema. No additional MCP tool is introduced.
Offline `schema agent-definition` is a CLI utility, not a 33rd tool.
