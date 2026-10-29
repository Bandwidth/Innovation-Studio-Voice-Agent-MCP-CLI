# Developer build and contract scripts

These scripts maintain the versioned client inputs and build/check distributable
packages. They do not publish releases or mutate platform resources. The public
inventory remains the 32 declarations in `harmony_client.registry`.

## Native runtime build

Install the locked development tools with the existing approved registry setup:

```bash
uv sync --frozen --all-groups
uv run --frozen --no-sync python scripts/build_artifacts.py
```

`packaging/harmony.spec` freezes the existing `harmony_client.__main__` entry point
using PyInstaller. The directory bundle contains the interpreter, compiled
dependencies, selected native credential backend, runtime metadata, labs-auth,
and JSON contracts. The CLI and `mcp serve` remain the same executable and shared
implementation. Session/profile paths continue using the existing OS locations
outside the installed bundle; no profile, tokens, or keychain contents are copied.

Build on the target OS/architecture with Python 3.13. The builder permits macOS
arm64/x86_64 and Windows x86_64 targets; a successful build on one target does not
verify another. It does not cross-compile. PyInstaller uses its default ad-hoc
signing on macOS; no distribution certificate, notarization, or publishing is
configured by this command. These outputs are development review artifacts.

The package version comes from `pyproject.toml` and must match installed metadata.
Optional `--version 0.1.0` checks the expected version; it does not override it.
`--output-dir PATH` selects a different output root. By default, the result is
`dist/native/harmony-VERSION-PLATFORM-ARCH/`. Existing versioned outputs are
preserved; select another output root for another local build of the same version.
PyInstaller work files use the existing ignored `build/` directory.

The builder checks a relocated copy with spaces in its path, a temporary profile
directory, and an environment without Python or registry configuration. It
verifies the version, 32-operation discovery, complete-create schema, offline
definition validation, setup/auth help, and stdio initialization/call/ping/EOF.
The MCP validation call uses invalid arguments and stops before credential reads
or network dispatch. Startup constructs the HTTPS client, exercising bundled CA
data. No login, keychain read, live API request, or account mutation is performed.
Native browser login, credential access, authenticated requests, and installation
on a clean machine remain explicit acceptance work for each built target.

Keep the executable with its `_internal` directory. For a local inspection:

```bash
dist/native/harmony-0.1.0-macos-arm64/harmony --version
dist/native/harmony-0.1.0-macos-arm64/harmony tools list --json
```

`uv build` and `scripts/check_package.py` continue to build/check the wheel and
source archive independently. Release CI, archives, checksums, and harness bundles
are separate from this local freeze step.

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
