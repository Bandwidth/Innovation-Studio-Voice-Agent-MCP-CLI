# Developer build and contract scripts

These scripts maintain the versioned client inputs and build/check distributable
packages. The release helper publishes only when explicitly invoked with
`--publish`; normal build/check commands do not publish. The public inventory
contains the 32 business declarations in `harmony_client.registry`. MCP also
exposes the transport-only `sign_in` tool, outside the API bindings/CLI inventory.

## Native runtime build

Builds require Python 3.13 and uv. Runtime and development dependencies resolve
from public PyPI using the checked-in lock for local development and release
builds. Native-bundle users need neither registry credentials nor Python.

Contract JSON resources retain LF line endings on every platform because their
provenance checksums cover the exact file bytes, including on Windows checkouts.

Install the locked development tools:

```bash
uv sync --frozen --all-groups
uv run --frozen --no-sync python scripts/build_artifacts.py
```

Intel macOS builds compile the locked `cryptography` source against Homebrew
OpenSSL with static linkage so it does not compete with Python's bundled OpenSSL.
The native workflow configures this automatically and bypasses cached wheels.
For a local Intel Mac build, install Homebrew `openssl@3` and Rust, then sync with:

```bash
OPENSSL_DIR="$(brew --prefix openssl@3)" OPENSSL_STATIC=1 \
  uv sync --frozen --all-groups --no-cache --no-binary-package cryptography
```

`packaging/harmony.spec` freezes the `harmony_client.__main__` entry point
using PyInstaller. The directory bundle contains the interpreter, compiled
dependencies, the selected native credential backend, runtime metadata and
JSON contracts. The CLI and `mcp serve` remain the same executable and shared
implementation. Sessions and profiles use OS-specific user directories
outside the installed bundle; no profile, tokens, or keychain contents are copied.

Build on the target OS/architecture with Python 3.13. The builder permits macOS
and Linux arm64/x86_64 and Windows x86_64 targets; a successful build on one target does not
verify another. It does not cross-compile. PyInstaller uses its default ad-hoc
signing on macOS; no distribution certificate, notarization, or publishing is
configured by this command. The command writes local build artifacts.

The package version comes from `pyproject.toml` and must match installed metadata.
Optional `--version 0.1.0` checks the expected version; it does not override it.

Native builds embed a small `_build.json` with version, target, full source commit
and working-tree status. The CLI and MCP initialization share its version string,
for example `harmony 0.1.0+0123456789ab.linux-x86_64`. Local modified checkouts add
`.dirty`. Source/wheel installations keep the ordinary package version.

The builder reads Git locally. `--source-commit FULL_SHA` verifies an expected
checkout; the CI workflow passes `github.sha`. If Git is unavailable,
an explicitly supplied commit is recorded with unknown working-tree status
(`source_dirty: null`). With neither Git nor an explicit commit the native version
says `unstamped`; it never invents a revision. These fields describe build inputs,
not an authenticity signature. Native builds use the builder so the spec
receives its temporary stamp; `uv_build.json` is not application build identity.
`--output-dir PATH` selects a different output root. By default, the result is
`dist/native/harmony-VERSION-PLATFORM-ARCH/`. Existing versioned outputs are
preserved; select another output root for another local build of the same version.
PyInstaller work files use the ignored `build/` directory.

The builder checks a relocated copy with spaces in its path, a temporary profile
directory, and an environment without Python or registry configuration. It
verifies the version, 32-operation discovery, complete-create schema, offline
definition validation, setup/auth help, and stdio initialization/call/ping/EOF.
The MCP validation call uses invalid arguments and stops before credential reads
or network dispatch. Startup constructs the HTTPS client, exercising bundled CA
data. No login, keychain read, live API request, or account mutation is performed.
Use the [host checklist](../docs/mcp.md#manual-host-acceptance) to verify native
login, credential access, authenticated requests and installation on each target.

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
sidecar. It also writes `harmony-VERSION-TARGET.build.json` alongside the archive,
with the same version/source/target fields, the displayed runtime version, archive
filename and final SHA-256. The extracted CLI and MCP initialization must report
exactly that runtime version. Existing archives/checksums/manifests are preserved.
This verifies packaging and
offline startup, not native login or live API access.

`uv build` and `scripts/check_package.py` continue to build/check the wheel and
source archive independently. Harness bundles remain separate.

### Runtime notices and package boundaries

Third-party distribution notices remain beside their metadata. Native bundles also
carry the build interpreter's exact license and PyInstaller's runtime terms under
`_internal/licenses/`. When libgcc is bundled, the supported Ubuntu build collects
its installed `libgcc-s1` copyright/Runtime Library Exception and GPL-3 text from
`/usr/share/doc/` and `/usr/share/common-licenses/`. Required missing or empty native
notice files fail verification before the executable is run.

The wheel, source and native checks reject internal `.bandwidth` catalog data,
local configuration, live-run journals, editable-install locations and private
contract-reference records. The source build excludes these local inputs while
retaining public examples, live-test scripts and fixtures. The contract validator
checks the bundled provenance.

## Claude upload ZIP and prompt

The native build workflow produces a Claude plugin ZIP and
setup/prompt download for each selected desktop target: macOS arm64/x86_64,
Windows x86_64 and Linux x86_64. Linux ARM uses native-archive installation.
Standard Desktop with Extensions uses the optional MCPB; 3p Desktop uses the
uploaded ZIP in its local Code tab.

Package a reviewed, clean-source native archive using the
build entry point. The source ID and native checksum must match its sidecars:

```sh
uv run --frozen --no-sync python scripts/build_artifacts.py \
  --claude-plugin-assets dist/native --output-dir dist/claude \
  --version 0.1.0 --target macos-arm64 --source-commit SOURCE_COMMIT \
  --runtime-sha256 macos-arm64=REVIEWED_NATIVE_SHA256
```

For each target, output is:

- `harmony-VERSION-claude-TARGET.zip` and `.zip.sha256`
- `harmony-VERSION-claude-TARGET-setup.md` and `.md.sha256`
- `harmony-VERSION-claude-TARGET.build.json`

The ZIP has one `.claude-plugin/plugin.json`, root `.mcp.json`, README and
launch/setup scripts under `server/`. Its installer discovers the latest stable
native release on first use and verifies that release's checksum. The external
setup file equals the bundled README. ZIP metadata records its source, the
native digest used for build verification, and the ZIP/prompt digests.

Upload rules prohibit top-level `bin/` and nested ZIPs. The adapter copies the
existing POSIX or PowerShell installer under `server/`. Its launcher reuses the
selected verified cache on later starts. No executable, runtime catalog or
PyInstaller `base_library.zip` is embedded in the upload.

The native matrix tests the actual extracted ZIP on its own OS using the
fixture checker (one cold install, cached restart, CLI and stdio/EOF):

```sh
uv run --frozen --no-sync python scripts/check_plugin.py --installer \
  --archive dist/native/harmony-VERSION-TARGET.tar.gz --sha256 NATIVE_SHA256 \
  --claude-plugin dist/claude/harmony-VERSION-claude-TARGET.zip \
  --output-dir /absolute/path/to/new-installer-check
```

Use the native `.zip` archive instead of `.tar.gz` on Windows. This uses a local
archive transport fixture and no user keyring, browser login or public download.
The generated ZIP contains no fixture or URL override. Use the
[host checklist](../docs/mcp.md#manual-host-acceptance) to verify client installation and login.

Build review artifacts with the usual workflow; ZIPs are automatic for supported
selected targets. For a desktop release offering both Claude options, select
`target=desktop` and **`include_mcpb=true`** for both build and promotion. Native,
Claude ZIP and MCPB review artifacts remain separate Actions artifacts, so the
MCPB packer still consumes only native inputs. Review all outputs from the same
successful source/run before publishing.

Promotion downloads the selected native artifacts, their matching Claude plugin
artifacts and the optional MCPB. It passes `--include-claude-zip` to the
release helper and refuses missing/extra files, changed scripts/configuration,
altered installers, changed setup instructions, bad checksums or source drift.
The helper uploads these exact reviewed files together and checks GitHub's asset
names/sizes/digests before publishing the draft. Native owner-approved checksums
and source-exact plugin contents bind the ZIP; no extra workflow checksum input
is required. Read-only validation accepts partial artifact sets; publication
requires all four desktop runtimes, their Claude ZIPs and the MCPB.

Packaging and testing create local artifacts. To publish them, build from a
clean default-branch commit and promote the validated artifacts through the release workflow.

## MCPB packaging

MCPB packages the native executables and complete `_internal` directories for
the selected targets, together with a platform selector and setup instructions.

On a macOS or Linux build machine, install Node.js/npm, then use the
builder with a directory containing **only** the selected native archive,
`.sha256` and `.build.json` triples. Use the approved source commit and each
archive's SHA-256, as with the native release helper. Keep the MCPB output
directory separate from the native inputs:

```bash
uv run --frozen --no-sync python scripts/build_artifacts.py \
  --mcpb-assets dist/reviewed-native-assets \
  --source-commit FULL_REVIEWED_SOURCE_SHA \
  --runtime-sha256 macos-arm64=REVIEWED_ARCHIVE_SHA256 \
  --runtime-sha256 macos-x86_64=REVIEWED_ARCHIVE_SHA256 \
  --runtime-sha256 windows-x86_64=REVIEWED_ARCHIVE_SHA256 \
  --runtime-sha256 linux-x86_64=REVIEWED_ARCHIVE_SHA256 \
  --output-dir dist/mcpb
```

Choose the targets actually present; Linux arm64 is also supported. Inputs must
identify the same clean source/version. The command does not invoke PyInstaller
or run foreign-platform executables. It stages only the reviewed runtime bytes,
`packaging/mcpb/manifest.json`, `SETUP.md` and the small POSIX platform selector; the manifest's
`0.0.0` template version is replaced by `pyproject.toml`. A Windows command override
runs `harmony.exe` directly. Both Mac CPUs and Linux CPUs use the selector.

The builder copies `packaging/mcpb/package.json` and `package-lock.json` into a
temporary build-tools directory, runs `npm ci --ignore-scripts --no-audit --no-fund`,
and invokes that directory's `mcpb pack` executable. The lock fixes the official
CLI at 2.1.2 and records its transitive versions and integrity hashes. The tool
files stay outside the bundle payload. CI uses public npm; local builds use their
configured registry. Customer machines need neither Node.js nor npm.
Packing requires a Unix host because
the CLI does not preserve Unix executable modes when run on Windows.

The builder then checks the complete file inventory, SHA-256 of each file and
Unix permissions against the staged payload. Because the CLI dereferences links,
the builder packs regular files first and appends native symlinks as Unix ZIP
entries with their original relative targets. Verification checks link types,
targets and containment without following directory aliases or duplicating their
payload. Native file and directory links retain their original semantics.
Existing nonempty runtime notices are required. A failed validation publishes
nothing; existing versioned outputs are never replaced.

Outputs are `harmony-VERSION.mcpb`, its `.sha256` and
`harmony-VERSION.build.json` with the native source/target/checksum inputs and
packer version. This command creates local artifacts only. It does not upload,
sign or notarize them or validate Claude host
installation. Signed-out discovery offers `sign_in`; authenticated business calls use the
saved session in the OS credential store. The bundled `SETUP.md` supplies the
macOS/Linux and PowerShell commands using the installed executable. Host-specific
installation/setup is documented in [the MCP guide](../docs/mcp.md#claude-desktop-and-claude-code);
The same release workflow can optionally build/promote the reviewed MCPB, as
described below. Use the [plugin validation guide](plugin-acceptance.md) for host checks.

### Claude plugin metadata

`.claude-plugin/marketplace.json` lists the same `plugins/harmony/` source as the
Cursor catalog. The folder contains a manifest for each host: Cursor selects
`mcp.json`, while Claude Code selects the stable latest MCPB URL. Metadata
checks keep the shared identity, version and publisher fields aligned. Package
version changes update the manifests as normal metadata; installers discover
runtime versions independently. The MCPB URL stays unchanged between releases.

With a Claude Code version supporting MCPB plugin references, validate both:

```bash
claude plugin validate ./plugins/harmony --strict
claude plugin validate . --strict
```

To validate local MCPB resolution, copy the catalog/plugin into a disposable directory,
copy a reviewed MCPB inside that plugin, and change only the copied Claude
manifest's `mcpServers` to `./review.mcpb`. Use a disposable `CLAUDE_CONFIG_DIR`
with `claude plugin marketplace add /absolute/path/to/copy` and
`claude plugin install harmony@harmony-plugins`. This tests host resolution without
changing the release URL or the normal user's plugin registrations. Run
`claude mcp list` to check the loaded MCP server/expanded command; `plugin details`
may omit bundled MCP servers from its component count. This does not prove public
GitHub download or authenticated API access.

The host creates `.mcpb-cache/` in installed plugin directories. That generated
content is ignored/excluded from source packages and rejected by package path
checks; commit the manifests/templates, not extracted runtimes.

### Runtime validation

The builder validates archive layout, bundled notices, CLI discovery, schema
validation and MCP stdio startup/shutdown without using an account. Validate
browser or device login, native credential storage, API reads, logout and session
reuse on the execution machine with the [host checklist](../docs/mcp.md#manual-host-acceptance).
Check an installed session with `harmony auth status --verify --json`.

### Linux runtime

Run the builder inside a matching Linux environment, not directly with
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
or unlocked Secret Service. The execution machine needs a D-Bus session and
unlocked Secret Service to save credentials. Device login can use a browser on
another device. Offline smoke tests require no account or real credential store.

## GitHub-hosted checks and runtime builds

`quality.yml` runs PR/push/manual checks on GitHub-hosted Ubuntu using public
dependencies and no registry credentials.
It installs only the project's exact Ruff/pytest/pytest-asyncio/JSON Schema pins
from public PyPI, then checks lint, formatting, contract integrity, and the
dependency-independent build/archive tests. The public subset does not claim
full type, runtime-test, or package validation. Its public transitive dependencies
are resolved by pip/uv; the full project lock remains authoritative for releases.

`release.yml` is a manual **Build and release native runtime** workflow. Dispatch it from a
repository branch with `operation=build` (the default), a `version`
matching `pyproject.toml` and a target (default `desktop`, optional
`linux-arm64`, `macos-arm64`, `macos-x86_64`, `windows-x86_64`, `desktop`, or
`all`). `desktop` selects both Mac architectures, Windows x86_64 and Linux
x86_64. `all` also includes Linux arm64. `include_mcpb=true` is the default and
adds the existing packaging job after the native matrix. Single-target builds
and `include_mcpb=false` remain available for build verification.
It rejects non-branch refs and version mismatches before package and native builds run.
All jobs use GitHub-hosted machines.

To test changes before merging, commit and push the branch, then select it under
**Run workflow → Use workflow from** with `operation=build`. Branch builds produce
review artifacts only. After merging, build again on the default branch before
publishing: promotion requires a successful default-branch build of that exact
commit and rejects review builds from feature branches.

Release jobs use the same `uv sync --frozen --all-groups` command as local setup.
Python dependencies come from public PyPI using the versions and distribution
hashes in `uv.lock`; the Hatchling build backend also has an exact version pin.
The MCPB job installs its checked-in npm lock from the public registry with
dependency install scripts disabled. Release actions use full commit SHAs. Build jobs need no
registry credentials, Vault access, or OIDC token permissions.
Publishing remains restricted to the default branch. Build mode never publishes
a release. A separate explicit promotion
mode reuses the reviewed selected runtime set without running the builders again.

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
uploading the archive/checksum/build manifest as a seven-day Actions review artifact.
Claude upload acceptance checks the packaged launcher against that native archive.
Acceptance failures retain their original
exception and bounded native stderr; cleanup stops the owned launcher tree
before removing the temporary runtime cache.
These checks act as an offline MCP client: initialize the server, send an invalid
tool call that fails before authentication/backend access, ping, and close stdin
to verify shutdown. The Windows launcher passes stdin/stdout directly to the child
and drains stderr as raw bytes, preserving the installed MCP client's protocol pipes.
Names include the project version, target, and source SHA. With `include_mcpb`,
the Ubuntu packaging job downloads those same-run native triples, uses Node 24
and the pinned MCPB CLI, and uploads a separate
`harmony-VERSION-mcpb-SOURCE_SHA` review artifact. That artifact contains the
versioned MCPB/checksum/build manifest plus the stable MCPB alias/checksum;
native files remain separate. Wheel/source artifacts
are uploaded separately. Build mode does not create tags or GitHub Releases.
Promotion copies the reviewed desktop and MCPB files into a tagged GitHub Release using
`softprops/action-gh-release`; release assets do not expire with Actions artifacts.
Neither mode signs with distribution credentials or claims marketplace/clean-machine
acceptance. Current macOS outputs use PyInstaller's ad-hoc signing. Native
interactive acceptance remains required on each target before claiming support.

The images are selected from [GitHub's hosted runner reference](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).
Shipping the native tar/zip inside the Actions artifact preserves its internal
permissions/links; uploading a bare directory would lose permissions, as described
in [upload-artifact's documentation](https://github.com/actions/upload-artifact#permission-loss).

## Native release asset validation

Build and release helpers share the five supported target names and archive
suffixes. `validate_assets(..., target=...)` checks macOS/Linux tar archives and
Windows ZIPs against the expected source, target, embedded identity, checksum and
three-file artifact boundary. ZIP member checks reject duplicate/escaping paths,
links, special files and invalid identity entries. Existing archive round trips
also exercise release validation using the builder's real output layout.

`validate_asset_set(..., checksums)` validates one complete selected target set.
The publisher CLI accepts repeatable `--runtime-sha256 TARGET=SHA256` inputs;
`--archive-sha256` retains the Linux x86_64 form. Both default to read-only
validation. Every selected target must pass before GitHub mutation. Use the
[plugin validation guide](plugin-acceptance.md) to check installation and login.
The workflow accepts the same selection through its `target` input and a
`runtime_sha256` JSON map. Partial selections and the legacy Linux checksum
form are available for read-only helper validation; publishing latest requires
a complete desktop/MCPB set.

## Publishing reviewed releases

Build review artifacts from a branch to test changes before merging. Publication
requires a successful build of the exact default-branch commit. Select `desktop`
or `all` and `include_mcpb=true`; the publisher rejects incomplete desktop, Claude
ZIP or MCPB sets before writing a tag or publishing a draft. Every published
release becomes GitHub's latest stable release, so its advertised installers must
all be available.

```bash
gh workflow run release.yml --ref main \
  -f operation=build -f version=0.1.0 -f target=desktop -f include_mcpb=true
```

Review the native, Claude ZIP/setup and MCPB artifacts from that same successful
run. Record the run ID, each native SHA-256 and the MCPB SHA-256. Review artifacts
expire after seven days. Keep the default branch unchanged between build and
publish; if it advances, build and review that new source.

Create `reviewed-runtime-checksums.json` outside the candidate artifact directory:

```json
{
  "macos-arm64": "REVIEWED_MAC_ARM_SHA256",
  "macos-x86_64": "REVIEWED_MAC_INTEL_SHA256",
  "windows-x86_64": "REVIEWED_WINDOWS_SHA256",
  "linux-x86_64": "REVIEWED_LINUX_SHA256"
}
```

Replace every value with its reviewed 64-character lowercase digest. For `all`,
include `linux-arm64` too. Publish with the same target selection and an unused
tag matching `vVERSION`:

```bash
gh workflow run release.yml --ref main \
  -f operation=publish -f version=0.1.0 -f target=desktop -f include_mcpb=true \
  -f review_run_id=REVIEWED_RUN_ID -f tag=v0.1.0 \
  -f mcpb_sha256=REVIEWED_MCPB_SHA256 \
  -F runtime_sha256=@reviewed-runtime-checksums.json
```

The existing workflow downloads the exact reviewed artifacts, validates their
complete file set, checksums, source identities and packaging contents, then
creates a tag and draft release. After uploading those files, it checks GitHub's
asset names, sizes and digests plus the tag's source before publishing the draft
as latest. Existing tags/releases are never overwritten. A failure leaves the
release unpublished; a partially created tag/draft may require maintainer cleanup.
No runtime is rebuilt during promotion.

A desktop release has **37 uploaded assets**: three native files per target,
five Claude ZIP/setup files per target, and these five MCPB files:

```text
harmony-VERSION.mcpb
harmony-VERSION.mcpb.sha256
harmony-VERSION.build.json
harmony.mcpb
harmony.mcpb.sha256
```

The stable MCPB alias contains exactly the reviewed versioned bundle's bytes;
its checksum names `harmony.mcpb`. The Claude manifest uses
`https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/latest/download/harmony.mcpb`.
Keeping this URL stable requires no manifest URL edit for a new release. `all`
adds three Linux ARM native files, giving 40 uploaded assets.

Application and plugin versions remain package metadata. No installer catalog,
versioned download URL or digest needs a source update after publication. Fresh
installs discover GitHub's designated latest release; existing cached installs
update when setup is rerun. MCPB installation/update timing follows the host.

The release helper defaults to read-only validation. `--publish` creates and
uploads the validated complete set; `--release-id` validates the action-created
draft and publishes it. Both enforce the same completeness, source and digest
checks. Distribution signing/notarization is not configured by these commands.

## Plugin runtime launcher

The Cursor/Grok manifest runs `plugins/harmony/bin/harmony` on Linux x86_64 with
`--profile production mcp serve`. This small launcher execs the existing POSIX
installer in launch mode. The installer handles Linux x86_64 and both Mac
architectures; Windows uses the PowerShell installer.

Cold installation follows GitHub's `/releases/latest` redirect and validates the
repository origin and `vVERSION` tag. It derives the matching target archive URL
from that resolved version, downloads its bounded `.sha256` sidecar and archive,
and verifies the digest before extraction. All downloads use HTTPS with bounded
redirects/timeouts. No JSON parser, Python, Node, GitHub CLI or user API key is
needed. Resolving once keeps the archive and checksum on the same release even
if latest changes during installation.

The executable stays beside `_internal` in a private user cache:
`~/.cache/harmony/runtimes` on Linux, `~/Library/Caches/harmony/runtimes` on macOS,
or `%LOCALAPPDATA%\Harmony\runtimes` on Windows. `XDG_CACHE_HOME` can select an
absolute POSIX cache base. Each entry is `VERSION-TARGET-SHA256` with a verified
`.complete` marker. A regular `current-TARGET` file records the selected version
and digest only after successful installation. Target-specific locks serialize
selection and installation; atomic replacement preserves a working selection
when an update fails. Older installed entries remain available.

Ordinary launcher starts reuse the selected complete cache offline. Explicit
`bin/install-runtime` (or `bin/install-runtime.ps1`) checks latest again and
returns its absolute executable path on stdout. If latest is unchanged it reuses
the verified cache. Download/cache errors use stderr, and a failed update leaves
the previous selection intact. `--cached` / PowerShell `-Cached` return the
selected cache without a lookup when usable. POSIX `--launch` additionally execs
the runtime with the remaining arguments and preserves stdio, signals and exit
status. Claude's launch scripts use these cached paths.

Linux requires glibc 2.35+, GNU tar/coreutils and `flock`; macOS uses `shlock`.
Network or storage failures stop installation without authentication or plaintext
credential fallback. Authentication remains an explicit runtime action.

## Offline plugin validation

Run against the actual native archive on the matching host:

```sh
uv run --frozen --no-sync python scripts/check_plugin.py \
  --archive /path/to/harmony-VERSION-linux-x86_64.tar.gz \
  --sha256 ARCHIVE_SHA256 --output-dir /path/to/new-plugin-check
```

The checker copies the plugin without changing its production release selection.
A test-only curl fixture supplies the latest redirect, checksum and local archive
at the process boundary. Cold installation makes three fixture requests; cached
startup makes none. It checks native build identity, CLI inventory, MCP stdio,
invalid inputs, ping and EOF. Configuration/cache paths are isolated and no
browser, keyring or account API is used. Production installers expose no release
URL override. The retained `prepare.sh` can initialize the same fixture on a
compatible Linux host.

See [plugin validation](plugin-acceptance.md) for real public-download and
installed-host login/read/restart checks. A fixture pass does not establish
anonymous release access or host policy acceptance.

## Codex metadata and native setup

Codex uses `.claude-plugin/marketplace.json` and the plugin folder's
`.codex-plugin/plugin.json`, which declares `./codex-skills/`. The setup skill
resolves the loaded plugin root, runs the matching installer to check latest,
and registers the returned absolute stdio executable with `codex mcp add`.
Rerun the skill to install a newer release and update the chosen registration;
ordinary MCP startup runs the registered executable without downloading.

Both POSIX and Windows installers preserve their existing cache, archive and
locking safeguards. They do not authenticate or register MCP connections.
The skill preserves unrelated MCP entries and guides explicit login only when
needed. Linux ARM remains a manual native-archive installation.

```sh
uv run --frozen --no-sync python scripts/check_plugin.py --installer \
  --archive /path/to/harmony-VERSION-TARGET.tar.gz --sha256 NATIVE_SHA256 \
  --output-dir /path/to/new-installer-check
```

Use `.zip` on Windows. `--claude-plugin /path/to/plugin.zip` checks the extracted
Claude upload adapter against the same fixture. The native workflow runs these
checks on all four desktop targets. Normal OS execution policies apply.

## Contract maintenance prerequisites

- Use the project's Python 3.13 environment. These reference inputs are needed
  only to regenerate/compare contracts; normal installation, builds and default
  contract checks use the bundled snapshot and need no backend checkout.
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

`provenance.json` version 2 contains the exact OpenAPI, workflow-schema and
output checksums, an aggregate source-file fingerprint, and the exported tool
and operation inventories. It contains no reference revision or source-path map.
The fingerprint hashes the sorted path/checksum map; it detects changes to
captured source files without publishing individual paths or hashes. These
checks detect drift and inconsistency; they are not signatures or authorization
controls. The reachable REST bindings remain inspectable in the client.

The exporter saves detailed inputs separately to the gitignored
`markdown/contract-reference.json` by default. It contains the caller-supplied
reference revision, per-file paths/hashes, and the matching public provenance.
Keep this record internal. `--reference-record /private/path/reference.json`
selects a different internal destination, which must be outside `--output`.
Do not add it to source control or distribute it with the application. A record
is not needed to run the client or perform the default integrity check.

The OpenAPI service's deployed revision is not inferred from the caller's
checkout. Review both inputs when regenerating; a supplied revision is not
proof of a clean checkout or deployed backend version.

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
and aggregate source/workflow fingerprints without overwriting either public
files or private records. No private record is required when the reference inputs
are available. A source change requires
review of workflow dependencies/semantics, even if its JSON Schema is unchanged.
An unrelated OpenAPI change need not change the selected contracts.

The schema transformation follows the reference flat input format, including
required fields, nullable properties, `$defs`, and path/query/body membership.
It rejects unsupported body-root constraints rather than discarding them.
Custom backend validators remain authoritative; structural JSON Schema does
not reproduce every Pydantic/domain rule.
