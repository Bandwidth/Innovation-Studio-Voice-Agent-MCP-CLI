# Complete-agent definition and preflight

A versioned JSON document describes base agent settings, ordered skills, and
an optional knowledge base. Local validation and explicit online preflight are
available. Complete submission/orchestration is not exposed yet; `create_agent`
and `agents create-basic` retain their existing primitive behavior.

## Commands

```bash
harmony schema agent-definition
harmony agents validate --file examples/jenny.json --json
harmony agents validate --file examples/jenny.json --online --profile production --json
```

Local validation needs no login, profile configuration, or network access. Use
`--file -` for explicit stdin input. Online preflight uses the normal saved
session and requires both `harmony:read` and `harmony:write`, matching the planned
complete creation workflow. It creates no account resources.

Successful validation and returned preflight results include
`configuration_submitted: false`. A successful online
result means the performed checks passed at that moment; it does not reserve
resources, guarantee submission, or allocate a phone number.

## Document

| Field | Contract |
| --- | --- |
| `schema_version` | Required; currently `1` |
| `agent` | Required; existing agent creation fields except `skill_ids` and `knowledge_base_id` |
| `skills` | Optional ordered array; each entry is exactly `{"create": {...}}` or `{"existing_id": "UUID"}` |
| `knowledge_base` | Optional; exactly a new collection or an existing reference |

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

Capability limits and compatibility remain backend-owned, including the
deployment's configurable Lead Qualification limit. Preflight does not copy
that policy, prove live calendar/provider access, or reproduce every custom
agent validator. Those remain authoritative during submission. Referenced
resources may also change after preflight.

## Contract ownership

`contracts/agent-definition.schema.json` is derived from the checked-in REST
constraints and FAQ input schema. The existing exporter regenerates it, and
contract/package checks verify it against those constraints. The source REST
bundle and its provenance remain unchanged.

The shared creation-input parser supports either flat primitive arguments or
an exclusive `definition` wrapper, with write-only permission requirements for
primitive mode and read/write requirements for complete mode. Its combined
schema is prepared for the complete execution path. The live MCP input and CLI
creation command continue advertising primitive creation until that path is
wired; no additional MCP tool is introduced. Offline `schema agent-definition`
is a CLI utility, not a 33rd tool.
