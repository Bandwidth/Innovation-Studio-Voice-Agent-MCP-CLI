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
and Linux arm64/x86_64 and Windows x86_64 targets; a successful build on one target does not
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

Add `--archive` to produce a versioned macOS/Linux `.tar.gz` or Windows `.zip` and a
matching `.sha256` sidecar. `--target macos-arm64`, `macos-x86_64`, or
`windows-x86_64`, `linux-x86_64`, or `linux-arm64` checks the expected native machine/Python architecture before
freezing; it does not enable cross-compilation. For example:

```bash
uv run --frozen --no-sync python scripts/build_artifacts.py --version 0.1.0 --target macos-arm64 --archive --output-dir dist/review
```

The archive contains one versioned runtime directory. macOS/Linux tar archives retain
executable permissions and relative symlinks. The builder extracts the result
and reruns the isolated CLI/MCP checks before writing the archive and SHA-256
sidecar. Existing archives/checksums are preserved. This verifies packaging and
offline startup, not native login or live API access.

`uv build` and `scripts/check_package.py` continue to build/check the wheel and
source archive independently. Harness bundles remain separate.

### Linux runtime

Run the existing builder inside a matching Linux environment, not directly with
macOS Python. For a Linux x86-64 build:

```bash
uv sync --frozen --all-groups
uv run --frozen --no-sync python scripts/build_artifacts.py --version 0.1.0 --target linux-x86_64 --archive
```

Use `linux-arm64` for an ARM64 Linux environment. `--target` verifies rather than
changes the executing architecture. Native Linux containers, including an
emulated x86-64 container on an ARM Mac, can run this same build command.
Containers are build environments, not part of the downloaded product.

Build prerequisites include `ldd`, `objdump`, and `objcopy` (usually supplied by
`libc-bin` and `binutils`). The hosted Linux build targets Ubuntu 22.04, using
glibc 2.35 as its build baseline; PyInstaller does not bundle glibc. Validate the
actual VM's architecture and libraries before claiming compatibility. Alpine/musl
and older glibc systems are not verified targets.

The spec includes `keyring.backends.SecretService`; its SecretStorage/Jeepney
dependencies are already conditional Linux entries in `uv.lock`. The archive
includes those Python dependencies, not a desktop session, browser, D-Bus daemon,
or unlocked Secret Service. Interactive login and session persistence still need
testing on the actual Grok Bot computer. No plaintext token-store fallback or
new login grant is introduced. Offline smoke tests require no account and do
not access a real credential store.

## GitHub-hosted checks and runtime builds

`quality.yml` runs public PR/push/manual checks on GitHub-hosted Ubuntu without
Vault, internal runners, registry credentials, or an installed `labs-auth`.
It installs only the project's exact Ruff/pytest/pytest-asyncio/JSON Schema pins
from public PyPI, then checks lint, formatting, contract integrity, and the
dependency-independent build/archive tests. The public subset does not claim
full type, runtime-test, or package validation. Its public transitive dependencies
are resolved by pip/uv; the full project lock remains authoritative for releases.

`release.yml` is a manual **Build native runtime** workflow. Dispatch it from the
repository's default branch with a `version` matching `pyproject.toml` and a
target (default `linux-x86_64`, optional `linux-arm64`, `macos-arm64`,
`macos-x86_64`, `windows-x86_64`, or `all`).
It rejects other source refs/version mismatches before credentialed jobs run.
All jobs use GitHub-hosted machines; no workflow calls Vault or an internal runner.

The release workflow needs approved Artifactory reader credentials provided as
repository/organization Actions secrets `ARTIFACTORY_ACCESS_TOKEN_USERNAME` and
`ARTIFACTORY_ACCESS_TOKEN`. They are mapped to the existing named UV index
credential variables only for dependency sync and wheel/source build. The
workflow does not create credentials or change registry/network policies. Missing
credentials fail explicitly. Access from GitHub-hosted machines must be allowed
by the package owner; no such access is assumed from a successful local build.
Public PR workflows never reference these secrets or request an OIDC token.

A hosted Ubuntu job runs the full frozen-lock lint/format/types/contracts/tests
and wheel/source checks before native builds. The selected hosted target uses:

| Target | GitHub-hosted image | Python architecture | Archive |
| --- | --- | --- | --- |
| macOS arm64 | `macos-15` | `arm64` | `.tar.gz` |
| macOS x86_64 | `macos-15-intel` | `x64` | `.tar.gz` |
| Windows x86_64 | `windows-2025` | `x64` | `.zip` |
| Linux x86_64 | `ubuntu-22.04` | `x64` | `.tar.gz` |
| Linux arm64 | `ubuntu-22.04-arm` | `arm64` | `.tar.gz` |

Each target builds the current source and verifies its extracted runtime before
uploading only the archive/checksum as a seven-day Actions review artifact.
Names include the project version, target, and source SHA. Wheel/source artifacts
are uploaded separately. The workflow does not create tags, publish GitHub
Releases, sign with distribution credentials, or claim marketplace/clean-machine
acceptance. Current macOS outputs use PyInstaller's ad-hoc signing. Native
interactive acceptance remains required on each target before claiming support.

The images are selected from [GitHub's hosted runner reference](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).
Shipping the native tar/zip inside the Actions artifact preserves its internal
permissions/links; uploading a bare directory would lose permissions, as described
in [upload-artifact's documentation](https://github.com/actions/upload-artifact#permission-loss).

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
