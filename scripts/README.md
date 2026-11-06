# Contract regeneration

These scripts maintain the versioned client inputs. They do not publish tools,
start services, or mutate platform resources. The public inventory remains the
32 declarations in `harmony_client.registry`.

## Prerequisites

- Use the project's Python 3.13 environment.
- Have the reference voice-agent checkout available, with its provisioning API
  development dependencies installed. By default the exporter uses that package's
  `.venv/bin/python` (`.venv/Scripts/python.exe` on Windows). Override it with
  `--reference-python` when necessary.
- Supply a development OpenAPI JSON document, either from a running local stack
  or a saved file. Production execution never fetches OpenAPI.

## Export

```bash
uv run python scripts/export_contract.py \
  --openapi-url http://localhost:8100/v1/openapi.json \
  --source-dir "/path/to/voice-agent/provisioning/provisioning_api" \
  --source-revision "<full-reference-revision>"
```

Use `--openapi-file ./openapi.json` instead of `--openapi-url` for a saved
document. `--output` selects the destination directory; the default is
`src/harmony_client/contracts`. `--api-prefix` defaults to `/v1` and must match
the supplied OpenAPI document.

The exporter reads literal operation/facade declarations, checks them against
the client registry, and captures workflow input schemas in an isolated reference
Python subprocess. It does not instantiate the API application or execute a
workflow. Source files are read without writing bytecode.

`operations.json` includes the 32 public schemas and only their reachable private
REST bindings, plus read-only skill-config preflight. Private bindings are not
additional public MCP tools. Only referenced component definitions are bundled.

The exporter also derives `agent-definition.schema.json` from the reviewed agent,
skill, knowledge-base, and FAQ constraints. It strips conflicting attachment IDs
and adds the versioned new/reference document structure. Contract checks compare
this local schema with the same derivation without changing the REST bundle or
its source provenance. Package checks validate its inclusion and both examples.

`provenance.json` records the supplied source revision, captured source-file
hashes, exact OpenAPI checksum, workflow schema checksum, output checksum, and
exported inventories. The OpenAPI service's deployed revision is not inferred
from the caller's checkout. Review both inputs when regenerating.

## Check

```bash
uv run python scripts/check_contract.py
```

The default check is offline: bundle checksum, 32-tool metadata parity,
operation reachability, parameter bindings, and local schema references. It
does **not** claim that current backend source matches the snapshot.

To check source drift, provide the same reference options:

```bash
uv run python scripts/check_contract.py \
  --openapi-url http://localhost:8100/v1/openapi.json \
  --source-dir "/path/to/voice-agent/provisioning/provisioning_api" \
  --source-revision "<full-reference-revision>"
```

Source comparison regenerates in memory and checks selected schemas, metadata,
and source fingerprints without overwriting files. A source change requires
review of workflow dependencies/semantics, even if its JSON Schema is unchanged.
An unrelated OpenAPI change need not change the selected contracts.

The schema transformation follows the reference flat input format, including
required fields, nullable properties, `$defs`, and path/query/body membership.
It rejects unsupported body-root constraints rather than discarding them.
Custom backend validators remain authoritative; structural JSON Schema does
not reproduce every Pydantic/domain rule.
