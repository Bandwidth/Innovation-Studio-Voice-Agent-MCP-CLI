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

`packaging/harmony.spec` freezes the existing `harmony_client.__main__` entry point
using PyInstaller. The directory bundle contains the interpreter, compiled
dependencies, the selected native credential backend, runtime metadata and
JSON contracts. The CLI and `mcp serve` remain the same executable and shared
implementation. Session/profile paths continue using the existing OS locations
outside the installed bundle; no profile, tokens, or keychain contents are copied.

Build on the target OS/architecture with Python 3.13. The builder permits macOS
and Linux arm64/x86_64 and Windows x86_64 targets; a successful build on one target does not
verify another. It does not cross-compile. PyInstaller uses its default ad-hoc
signing on macOS; no distribution certificate, notarization, or publishing is
configured by this command. These outputs are development review artifacts.

The package version comes from `pyproject.toml` and must match installed metadata.
Optional `--version 0.1.0` checks the expected version; it does not override it.

Native builds embed a small `_build.json` with version, target, full source commit
and working-tree status. The CLI and MCP initialization share its version string,
for example `harmony 0.1.0+0123456789ab.linux-x86_64`. Local modified checkouts add
`.dirty`. Source/wheel installations keep the ordinary package version.

The builder reads Git locally. `--source-commit FULL_SHA` verifies an expected
checkout; the existing CI workflow passes `github.sha`. If Git is unavailable,
an explicitly supplied commit is recorded with unknown working-tree status
(`source_dirty: null`). With neither Git nor an explicit commit the native version
says `unstamped`; it never invents a revision. These fields describe build inputs,
not an authenticity signature. Native builds use the existing builder so the spec
receives its temporary stamp; `uv_build.json` is not application build identity.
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
retaining public examples, live-test scripts and fixtures. Aggregate public
contract provenance is still checked by the existing contract validator.

## Claude upload ZIP and prompt

The existing native build workflow also produces a small Claude plugin ZIP and
setup/prompt download for each selected desktop target: macOS arm64/x86_64,
Windows x86_64 and Linux x86_64. Linux ARM stays native-only. No new runner,
release service, package registry, OAuth client or hosted MCP is introduced.
Standard Desktop with Extensions can still use the optional MCPB; 3p Desktop
uses the uploaded ZIP in its local Code tab. Native CLI/Codex/Grok distribution
is unchanged.

Package an already reviewed, clean-source native archive using the existing
build entry point. The source ID and native checksum must match its sidecars:

```sh
uv run --frozen --no-sync python scripts/build_artifacts.py \
  --claude-plugin-assets dist/native --output-dir dist/claude \
  --version 0.1.0 --target macos-arm64 --source-commit FULL_REVIEWED_COMMIT \
  --runtime-sha256 macos-arm64=REVIEWED_NATIVE_SHA256
```

For each target, output is:

- `harmony-VERSION-claude-TARGET.zip` and `.zip.sha256`
- `harmony-VERSION-claude-TARGET-setup.md` and `.md.sha256`
- `harmony-VERSION-claude-TARGET.build.json`

The ZIP has one `.claude-plugin/plugin.json`, root `.mcp.json`, `runtime.tsv`,
README and launch/setup scripts under `server/`. The external setup file equals
that README, so the web-app can download instructions for the exact same release.
The native pin is generated from the verified input archive, not copied from an
unreleased catalog row. ZIP metadata records its source, native digest and the
ZIP/prompt digests. The standard native archive remains a separate release asset.

Upload rules prohibit top-level `bin/` and nested ZIPs. The adapter copies the
existing installers under `server/`; its POSIX copy changes only the Linux
launcher path to `/bin/sh server/harmony`. Original Codex/Grok scripts are not
modified. Windows uses the existing PowerShell installer with a UTF-8 stdio
launcher. No executable or PyInstaller `base_library.zip` is embedded in the
upload. The installer downloads/verifies/caches the ordinary native archive.

The native matrix tests the actual extracted ZIP on its own OS using the
existing fixture checker (one cold install, cached restart, CLI and stdio/EOF):

```sh
uv run --frozen --no-sync python scripts/check_plugin.py --installer \
  --archive dist/native/harmony-VERSION-TARGET.tar.gz --sha256 NATIVE_SHA256 \
  --claude-plugin dist/claude/harmony-VERSION-claude-TARGET.zip \
  --output-dir /absolute/path/to/new-private-check
```

Use the native `.zip` archive instead of `.tar.gz` on Windows. This uses a local
archive transport fixture and no user keyring, browser login or public download.
The generated ZIP itself contains no fixture/URL override. Real client and
Windows/Intel/Linux acceptance remain per-platform evidence, not inferred passes.

Build review artifacts with the usual workflow; ZIPs are automatic for supported
selected targets. For a desktop release offering both Claude options, select
`target=desktop` and **`include_mcpb=true`** for both build and promotion. Native,
Claude ZIP and MCPB review artifacts remain separate Actions artifacts, so the
MCPB packer still consumes only native inputs. Review all outputs from the same
successful source/run before publishing.

Promotion downloads the selected native artifacts, their matching Claude plugin
artifacts and the optional MCPB. It passes `--include-claude-zip` to the existing
release helper and refuses missing/extra files, changed scripts/configuration,
wrong native pins, altered setup instructions, bad checksums or source drift.
The helper uploads these exact reviewed files together and checks GitHub's asset
names/sizes/digests before publishing the draft. Native owner-approved checksums
and source-exact plugin contents bind the ZIP; no extra workflow checksum input
is required. Lower-level native-only helper calls remain available for legacy
review sets; the normal workflow requires the new Claude assets.

No release is published by packaging or testing. Source must be merged/clean,
then the owner builds, reviews and promotes through the existing workflow. Public
GitHub download/client acceptance still follows repository visibility approval.

## MCPB packaging

The Grok/Cursor plugin and its Linux release launcher are unchanged. MCPB is an
additional artifact containing the same reviewed native executables and complete
`_internal` directories. It does not add a second application or auth flow.

On a macOS or Linux build machine, install Node.js/npm, then use the existing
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

The builder invokes `npm exec --yes --package=@anthropic-ai/mcpb@2.1.2 -- mcpb pack`
against that staging directory. The pinned official CLI validates the manifest
and creates the bundle. CI obtains this pinned build tool from public npm;
local builds use their configured npm registry; customer machines need neither Node.js nor npm. No npm application or
customer runtime dependency is introduced. Packing requires a Unix host because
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
sign or notarize them, change the plugin release pin, or validate Claude host
installation. The existing explicit browser setup and OS credential storage
remain required before tool discovery. The bundled `SETUP.md` supplies the
macOS/Linux and PowerShell commands using the installed executable. Host-specific
installation/setup is documented in [the MCP guide](../docs/mcp.md#claude-desktop-and-claude-code);
The same release workflow can optionally build/promote the reviewed MCPB, as
described below. Live client acceptance remains separate from local packing.

### Claude plugin metadata

`.claude-plugin/marketplace.json` lists the same `plugins/harmony/` source as the
Cursor catalog. The folder contains a manifest for each host: Cursor selects
`mcp.json`, while Claude Code selects the versioned GitHub MCPB URL. Metadata
checks keep the shared identity, version and publisher fields aligned. A new
runtime/package version requires updating the Cursor, Claude and Codex manifests,
the native catalog versions/URLs and the MCPB URL;
release wiring must publish that exact asset before claiming installation works.
There is no additional hosted MCP endpoint or customer-side downloader here.

With a Claude Code version supporting MCPB plugin references, validate both:

```bash
claude plugin validate ./plugins/harmony --strict
claude plugin validate . --strict
```

For private offline review, copy the catalog/plugin into a disposable directory,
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

### Native verification coverage

The version 0.1.0 review builds checked on 2026-11-03 have this coverage:

| Target | Offline runtime/archive checks | Browser login and saved-session acceptance |
| --- | --- | --- |
| macOS arm64 | Passed | Passed API access, CLI/MCP reads and MCP restart/session reuse |
| Linux x86_64 | Passed, including a network-disabled Ubuntu 22.04 container without external Python | Reported passed on Grok Bot: login/keyring, CLI/MCP read parity, restart, logout/recovery and natural expiry |

Other targets have not been revalidated with this auth build. The Grok account
had no agents, so its read check used matching empty lists and an existing
knowledge base. Live refresh and direct API token replay after logout were not
tested; controlled tests cover refresh/rotation. Check existing sessions with
`harmony auth status --verify --json` after installing a new build.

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

`quality.yml` runs PR/push/manual checks on GitHub-hosted Ubuntu using public
dependencies and no registry credentials.
It installs only the project's exact Ruff/pytest/pytest-asyncio/JSON Schema pins
from public PyPI, then checks lint, formatting, contract integrity, and the
dependency-independent build/archive tests. The public subset does not claim
full type, runtime-test, or package validation. Its public transitive dependencies
are resolved by pip/uv; the full project lock remains authoritative for releases.

`release.yml` is a manual **Build and release native runtime** workflow. Dispatch it from a
repository branch with `operation=build` (the default), a `version`
matching `pyproject.toml` and a target (default `linux-x86_64`, optional
`linux-arm64`, `macos-arm64`, `macos-x86_64`, `windows-x86_64`, `desktop`, or
`all`). `desktop` selects both Mac architectures, Windows x86_64 and Linux
x86_64. `all` also includes Linux arm64. Optional `include_mcpb=true` adds one
packaging job after the native matrix. The default is native-only.
It rejects non-branch refs and version mismatches before package and native builds run.
All jobs use GitHub-hosted machines.

To test changes before merging, commit and push the branch, then select it under
**Run workflow → Use workflow from** with `operation=build`. Branch builds produce
review artifacts only. After merging, build again on the default branch before
publishing: promotion requires a successful default-branch build of that exact
commit and rejects review builds from feature branches.

Release jobs use the same `uv sync --frozen --all-groups` command as local setup.
Python dependencies come from public PyPI using the versions and distribution
hashes in `uv.lock`. The MCPB job resolves its pinned npm packer from the public
npm registry with dependency install scripts disabled. Build jobs need no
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
Windows first checks the PowerShell launcher's MCP pipes, argument handling,
exit status and child-process cleanup. Acceptance failures retain their original
exception and bounded native stderr; cleanup stops the owned launcher tree
before removing the temporary runtime cache.
Windows checks also compare direct Python, minimal .NET and Claude launches with
both virtualenv and base Python. Startup/exit events, arguments and a synthetic
stdin handshake are saved in the `windows-launcher-diagnostics-SOURCE_SHA`
Actions artifact, including when checks fail. Precheck failures allow native
acceptance to run for comparison, then fail the job before review artifact uploads.
`HARMONY_LAUNCH_TRACE` enables launcher JSONL events; use it only with offline
fixtures because it records command arguments. Python startup probes run only
in test subprocesses, never in frozen-runtime acceptance or normal launches.
Names include the project version, target, and source SHA. With `include_mcpb`,
the Ubuntu packaging job downloads those same-run native triples, uses Node 24
and the pinned MCPB CLI, and uploads a separate
`harmony-VERSION-mcpb-SOURCE_SHA` review artifact. That artifact contains the
MCPB/checksum/build manifest; native files remain separate. Wheel/source artifacts
are uploaded separately. Build mode does not create tags or GitHub Releases.
Promotion copies the reviewed Linux files into a tagged GitHub Release using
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
validation. Every selected target must pass before GitHub mutation. Actual native
login, signing and installed-host support remain separate acceptance checks.
The workflow accepts the same selection through its `target` input and a
`runtime_sha256` JSON map; the legacy Linux `archive_sha256` input still works.

## Promoting a reviewed MCPB with its runtimes

This extends the existing native promotion. Native-only commands below still
work. For Claude delivery, include the bundle in the **initial** release of that
version; this helper does not append assets to an existing tag/release.

1. From the default branch, build with the intended target set and
   `include_mcpb=true`. For Mac Intel/ARM, Windows x86_64 and Linux x86_64,
   select `desktop`; `all` also includes Linux arm64. A single-target bundle
   supports only that target; the selector cannot supply missing runtimes.
2. Review the native triples, Claude ZIP/prompt assets and separate MCPB review
   triple from that same successful run/source. Record every native SHA-256 and the **MCPB** SHA-256.
   Packing uses Node only in this job. No native code is rebuilt at promotion.
3. Promote on that exact default-branch source with the same target selection,
   `include_mcpb=true`, its `mcpb_sha256`, the native `runtime_sha256` map, run ID
   and unused `vVERSION` tag. An omitted or invalid bundle hash is rejected.
4. The existing promotion job downloads the selected native artifacts plus the
   exact named MCPB artifact from that run into one flat directory. The helper
   accepts the native triples, five Claude ZIP/prompt files per desktop target,
   and the three MCPB files.
   All checksum/sidecar/build identities must match. It compares the complete
   bundle inventory and every file's bytes against the selected native archives
   and current packaging templates, checks Unix execute bits, and verifies that
   the Claude wrapper points to this repository/tag/MCPB asset. Extra, missing,
   modified or mismatched files fail before any GitHub write.
5. The same tag/draft/upload/digest-verification sequence promotes the whole set
   once. Existing upload-drift and moved-tag checks apply to the bundle too.
   After publication, update the Grok Linux pin using its native archive hash,
   as before. The Claude manifest points directly to the versioned MCPB.

Example build (owner action after merge):

```bash
gh workflow run release.yml --ref main \
  -f operation=build -f version=0.1.0 -f target=desktop \
  -f include_mcpb=true
```

With `reviewed-runtime-checksums.json` containing the exact selected native map,
run the corresponding promotion from the same source:

```bash
gh workflow run release.yml --ref main \
  -f operation=publish -f version=0.1.0 -f target=desktop \
  -f include_mcpb=true -f mcpb_sha256=REVIEWED_MCPB_SHA256 \
  -f review_run_id=REVIEWED_RUN_ID -f tag=v0.1.0 \
  -F runtime_sha256=@reviewed-runtime-checksums.json
```

For the normal workflow's downloaded set, pass `--include-claude-zip` and add
`--mcpb-sha256 REVIEWED_MCPB_SHA256`
to the existing `scripts/release_artifacts.py` command with its native checksum
flags. Without `--publish` it remains read-only, including GitHub run/tag checks.
The MCPB triples are `harmony-VERSION.mcpb`, `harmony-VERSION.mcpb.sha256` and
`harmony-VERSION.build.json`. Omit the MCPB files/hash for native-only validation;
an unselected bundle is rejected as an unexpected file.

These jobs do not sign/notarize, change repository visibility, dispatch themselves
or alter the runtime pin. Official CLI schema/packing tests and release checks do
not establish native OS compatibility or live host access. Follow the existing
[plugin acceptance guide](plugin-acceptance.md#claude-bundle-acceptance) for the
bounded Claude check; anonymous delivery waits for repository visibility approval.

## Promoting a reviewed Linux build

The existing Linux publish command remains supported. The same `release.yml`
workflow now also accepts one target, `desktop` or `all` with reviewed checksums
for that exact selection. It downloads only matching native artifacts from an
earlier successful default-branch build in the same repository, together with
that run's matching Claude ZIP/prompt artifacts. It does not
rebuild or upload wheel/source packages. The default remains `operation=build`.
Only the promotion job receives `contents: write` and `actions: read`; other jobs
retain read-only contents permission. It uses the built-in workflow token, not
customer credentials or a new publishing service.

After the code is merged, prepare the release while the repository is still private:

1. Dispatch **Build and release native runtime** on the default branch with `operation=build`,
   `version=0.1.0` (or the current project version), and `target=linux-x86_64`.
2. Download the native review artifact. Review the archive, notices, build
   manifest, native checks and acceptance results. Record the build run ID and
   archive SHA-256 from that exact set. Review artifacts expire after seven days.
3. Dispatch the same workflow on the same default-branch commit with
   `operation=publish`, that version/target, `review_run_id`, the unused tag
   `vVERSION`, and `archive_sha256` set to the reviewed Linux checksum (or use
   `runtime_sha256` for the complete selected target set). If the default
   branch has advanced, build/review a new candidate; source mismatches fail.
4. Promotion downloads the selected named native artifacts from that run into
   one directory. It checks the successful trusted workflow, clean source
   identity, version/targets, exact three-files-per-target boundary, checksums,
   sidecars and embedded/manifest identities. The workflow creates the reviewed
   source tag, then `softprops/action-gh-release` creates a draft release and
   uploads the exact validated file list. The helper verifies GitHub's asset
   names, sizes, SHA-256 digests, release tag and source commit before publishing
   the draft with `--release-id`. Existing tags/releases are never overwritten.

Publish the private release before merging a checksum-pin change: promotion
requires the default branch to still identify the reviewed build commit. After
promotion succeeds, replace `unreleased` in `plugins/harmony/runtime.tsv` with
that archive's SHA-256. Keep its version and canonical release URL consistent.
Merge this plugin-only pin change before making the repository public; do not
rebuild or replace the already published native bytes to include their own hash.
Normal branch development can continue once promotion is complete.

Owner command example, with reviewed values substituted (this does not change repository visibility):

```bash
gh workflow run release.yml --ref main \
  -f operation=publish -f version=0.1.0 -f target=linux-x86_64 \
  -f review_run_id=REVIEWED_RUN_ID -f tag=v0.1.0 \
  -f archive_sha256=REVIEWED_ARCHIVE_SHA256
```

Use the repository's actual default branch if it differs from `main`. This
workflow does not change visibility, create commits or choose a version bump.
If upload or post-upload verification fails, the tag/draft may remain for owner
inspection; it is not published or automatically deleted/replaced. Inspect and
resolve that partial state before retrying. Publication is deliberately not an
automatic retry or a second build of the reviewed candidate.

The maintainer helper also supports a read-only validation run. From a clean
checkout of the exact reviewed source, place the native triple and the five
matching Claude ZIP/prompt files in a separate directory and run:

```bash
python scripts/release_artifacts.py \
  --directory /path/to/reviewed-runtime \
  --version 0.1.0 --source-commit FULL_REVIEWED_SHA \
  --run-id REVIEWED_RUN_ID --tag v0.1.0 \
  --archive-sha256 REVIEWED_ARCHIVE_SHA256 \
  --include-claude-zip \
  --repository OWNER/REPOSITORY --default-branch main
```

Local maintainer validation needs Python 3.13 and an authenticated GitHub CLI;
Harmony runtime users do not need these release tools. Without `--publish` or
`--release-id`, the helper reads metadata but creates, uploads and publishes nothing.
`--release-id` explicitly verifies and publishes the action-created draft; it
never creates another tag or uploads another copy. The offline tests mock those
GitHub calls; no public repository or anonymous download is required to verify the decision paths. Native freeze,
archive extraction, relocation, CLI and MCP checks remain in the existing builder.
The final anonymous GitHub download and plugin-launcher checks happen after
visibility approval. Their expected asset layout is:

```text
https://github.com/OWNER/REPOSITORY/releases/download/vVERSION/harmony-VERSION-linux-x86_64.tar.gz
https://github.com/OWNER/REPOSITORY/releases/download/vVERSION/harmony-VERSION-linux-x86_64.tar.gz.sha256
https://github.com/OWNER/REPOSITORY/releases/download/vVERSION/harmony-VERSION-linux-x86_64.build.json
```

This follows [GitHub's draft-first release guidance](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)
and [cross-run artifact download support](https://github.com/actions/download-artifact/tree/v4#download-artifacts-from-other-workflow-runs-or-repositories).

## Promoting selected platform runtimes

The same helper can validate and publish several runtimes together. Obtain all
selected artifacts from one successful default-branch build of the same source
commit/version. Put their files together in a flat directory: exactly one
native archive, its `.sha256` and its `.build.json` per selected target, plus the
five Claude ZIP/prompt files per supported desktop target. Windows native archives
use `.zip`; macOS/Linux use `.tar.gz`. Extra files, unselected targets and missing
files fail validation. Keep review notes and other downloads outside this directory.

For example, from the clean checkout of the reviewed source:

```bash
python scripts/release_artifacts.py \
  --directory /path/to/reviewed-runtimes \
  --version 0.1.0 --source-commit FULL_REVIEWED_SHA \
  --run-id REVIEWED_RUN_ID --tag v0.1.0 \
  --runtime-sha256 'linux-x86_64=REVIEWED_LINUX_SHA256' \
  --runtime-sha256 'macos-arm64=REVIEWED_MAC_ARM_SHA256' \
  --runtime-sha256 'macos-x86_64=REVIEWED_MAC_INTEL_SHA256' \
  --runtime-sha256 'windows-x86_64=REVIEWED_WINDOWS_SHA256' \
  --include-claude-zip \
  --repository OWNER/REPOSITORY --default-branch main
```

Replace the checksum placeholders with the reviewed 64-character lowercase
hashes. Select only the platforms intended for this version; Linux ARM64 may be
added with its own `--runtime-sha256` entry. A selection need not include Linux.
Duplicate targets and mixing the two checksum flag forms are rejected.

Without `--publish`, this checks the full local set and reads trusted run/tag
metadata without creating a release. Adding `--publish` creates **one** tag and
draft release, uploads only the complete validated set, verifies server-side
asset names/sizes/digests against fingerprints recorded before upload, checks
the tag and then publishes. Upload failure, asset drift or a moved tag leaves
the release unpublished. A partially created tag/draft may require maintainer
inspection; it is not overwritten or automatically retried.

Include all intended native targets in the initial promotion. Do not first
publish Linux and then try to append other platforms to that version: existing
tags/releases remain immutable to this helper. Runtime code, browser login,
permission policy and plugin release pins are unaffected by this command.
The GitHub Actions publish job supports the same selected-set operation through
its validated JSON input, described below.

## Multi-platform workflow inputs

After merging the workflow, build the four desktop runtimes from the default
branch using the existing action:

```bash
gh workflow run release.yml --ref main \
  -f operation=build -f version=0.1.0 -f target=desktop
```

Review that run's exact archives/checksums/manifests. Prepare a local checksum
file outside the candidate asset directory, replacing every placeholder with the
reviewed lowercase SHA-256:

```json
{
  "macos-arm64": "REVIEWED_MAC_ARM_SHA256",
  "macos-x86_64": "REVIEWED_MAC_INTEL_SHA256",
  "windows-x86_64": "REVIEWED_WINDOWS_SHA256",
  "linux-x86_64": "REVIEWED_LINUX_SHA256"
}
```

Publish from the same default-branch commit:

```bash
gh workflow run release.yml --ref main \
  -f operation=publish -f version=0.1.0 -f target=desktop \
  -f review_run_id=REVIEWED_RUN_ID -f tag=v0.1.0 \
  -F runtime_sha256=@/path/to/reviewed-checksums.json
```

For `target=all`, include Linux arm64 too. For a single target, include only its
key. The map must match the selection exactly: duplicates, missing/extra targets,
non-string/invalid hashes, and combining both checksum inputs fail before
artifact download. Linux-only callers may still use `archive_sha256` instead.

The preparation step derives an exact-name or selected-target extglob pattern
containing the version/source SHA. The existing `download-artifact@v4` action
uses that pattern and `merge-multiple: true` to download only those native
artifacts from `review_run_id`. Its [implementation uses Minimatch](https://github.com/actions/download-artifact/blob/v4/src/download-artifact.ts)
and its [documented merge option](https://github.com/actions/download-artifact/tree/v4#download-multiple-filtered-artifacts-to-the-same-directory)
produces the flat asset directory required by the publisher. Missing or unexpected
files still fail the publisher's complete-set check before any release mutation.
Input values are passed through environment variables and Python argument lists,
not interpolated into executable shell text. Existing read/write job permissions,
source/run validation and immutable-release behavior are unchanged.

The native job summary explicitly reports verification scope. No distribution
signing or notarization mechanism is configured; macOS builds remain ad-hoc signed.
Automated archive/CLI/MCP checks do not prove real browser login, native keyring
access or installed-host behavior. Retain the existing Linux/Mac ARM acceptance
records and validate new claimed platform/package combinations on actual machines.
Signing integration awaits the organization's existing identity/process; no new
signing credentials, shared security resources or auth grants are introduced here.

## Plugin runtime launcher

`plugins/harmony/bin/harmony` runs the downloaded native executable with the
caller's arguments, working directory, environment and stdin/stdout. It requires
Linux x86_64 with glibc 2.35 or newer. It does not open a browser or authenticate
on its own; explicit `setup` and `auth` arguments reach the ordinary native CLI.
For the stdio server the command is:

```bash
plugins/harmony/bin/harmony --profile production mcp serve
```

The launcher uses Linux shell utilities, `flock` from util-linux, and GNU tar.
Cold installation additionally needs curl, sha256sum, timeout and mktemp. It
does not require external Python, jq, a compiler, package-registry credentials or
customer GitHub credentials. The installed plugin does not need to be writable.

`plugins/harmony/runtime.tsv` contains four tab-separated fields per runtime:
version, target, SHA-256 and HTTPS URL. Only the matching Linux x86_64 row is used;
duplicate selections or invalid values fail. The URL must match the versioned
archive in this repository's GitHub Releases. There is no URL/catalog override
through CLI arguments or environment variables, and no unpinned latest lookup.
The `unreleased` checksum value deliberately stops before any download. Replace
it only with the final approved clean build's checksum, updating version and URL
together when necessary. A local review archive is not an approved release pin.

The same wrapper supports explicit human commands once a release is pinned:

```bash
plugins/harmony/bin/harmony --profile production setup
plugins/harmony/bin/harmony --profile production auth status --verify --json
```

Runtimes live under `${XDG_CACHE_HOME:-$HOME/.cache}/harmony/runtimes/`, keyed by
version, target and SHA-256. The cache is private to the current user. A bounded
per-runtime lock serializes installation; its inode remains in place and the lock
is released before exec, so a running MCP server does not block another launch.

On a cache miss, curl downloads only the pinned HTTPS archive with bounded
connection/transfer/redirect handling. SHA-256 is checked before GNU tar lists
and extracts its single versioned runtime directory into private staging.
The executable and its `_internal` directory are kept together. Installation
becomes visible by one rename after validation, with a completion marker for the
pinned checksum. Failed/interrupted work is removed and never executed.

Cache hits use the completed user-owned installation without another download.
The cache relies on the current account's filesystem permissions; it is not a
boundary against that same account editing its own executable or launcher.
Bootstrap diagnostics use stderr. After exec, CLI output/exit codes and MCP
protocol traffic are the native executable's own. Auth/session/keyring behavior
and the existing 32 tools are unchanged.

## Offline plugin acceptance and private handoff

`scripts/check_plugin.py` validates the complete marketplace/manifest/MCP command
path against a supplied Linux x86_64 native archive. Run it in the existing Linux
Python 3.13 development environment with a reviewed archive and known checksum:

```sh
uv run --frozen --no-sync python scripts/check_plugin.py \
  --archive /path/to/harmony-VERSION-linux-x86_64.tar.gz \
  --sha256 REVIEWED_ARCHIVE_SHA256 \
  --output-dir /path/to/new-private-fixture
```

It verifies the archive before execution, copies the actual plugin files,
changes only the copy's pin and serves the local archive through a test-only curl
fixture. The existing stdio checker now accepts the manifest's argument list;
its ordinary native-build default is unchanged. Cold initialization, safe
validation, ping and EOF are checked through the real launcher/runtime. A cached
32-tool CLI inventory must succeed even when the fixture downloader would fail.
Timings describe this local fixture, not real GitHub network latency.

The same check runs after Linux x86_64 archive creation in the existing native
workflow. Public source CI runs the dependency-independent plugin tests; no new
workflow, credential or platform API permission is required. Other native targets
retain their existing checks. The test module keeps distinct process behaviors
separate and groups shared invalid-input/archive cases without a large matrix.

The new output directory includes `offline-report.json` and a private handoff
copy. `prepare.sh` populates the receiving machine's ordinary cache using the
same launcher and local archive for that one command. It requires no external
Python on the receiving machine, does not sign in, and does not persist fixture
PATH variables. The subsequent user login and MCP launch use the ordinary
profile/keyring environment. The production catalog remains untouched.

Follow [private plugin acceptance](plugin-acceptance.md) for transfer,
explicit user login, bounded read parity, restart, logout/recovery and expiry
checks on Grok Bot. Record actual host/import coverage separately from offline
fixture success. Do not add GitHub credentials, new scopes or a public tunnel to
work around the private repository. Anonymous release delivery and marketplace
installation remain post-approval checks.

## Codex metadata and native setup

The existing `.claude-plugin/marketplace.json` is accepted by Codex 0.166.0;
there is no additional catalog or private `.agents`/`.codex` configuration in the
source tree. The same plugin folder adds `.codex-plugin/plugin.json` declaring
`./codex-skills/`. The documented compatibility format avoids making Cursor
`mcp.json` the portable Codex MCP configuration. Its setup skill resolves the plugin root from its loaded
`SKILL.md` path, so neither a Cursor placeholder nor an assumed cache path is used.
The local Codex CLI may report skills at the marketplace source location rather
than the install-cache location; both keep the same relative layout.

Direct MCPB loading did not register a server in the tested Codex version. A JSON
control registered one. The adapter therefore uses the planned setup fallback:
install a native runtime once and register its absolute stdio command through
`codex mcp add`. The existing Claude MCPB and Grok paths remain independent.
The optional automatic onboarding metadata did not resolve in this CLI, so the
manifest exposes the ordinary setup skill and makes no automatic-setup claim.

`bin/install-runtime` reuses the existing Linux x86_64 launcher. On Mac it reads
the same pinned catalog, locks installation with native `shlock`, verifies the
HTTPS download/SHA-256 and safe archive layout, stages the complete runtime and
atomically moves it into the user cache. Windows uses `install-runtime.ps1` with
an exclusive file lock, SHA-256/.NET ZIP checks and a native user-cache directory.
Both print only the absolute cached executable path on stdout. They do not open
a browser, register Codex or run account operations themselves. The skill keeps
those steps explicit, reuses a verified saved session and preserves other MCP
entries. No runtime package-manager dependency or server supervisor is added.

The Mac native setup helper retries silent `shlock` contention within its existing
150-second bound. Reported lock errors stop immediately with cache-access and
execution-approval guidance. The setup skill handles permission requests and
existing connection names; no native runtime rebuild is needed for those changes.

The fixed `runtime.tsv` now has Mac arm64/x86_64 and Windows x86_64 rows as well
as the original Linux row. Keep pins `unreleased` until their genuine native
archives are reviewed/published; then set each desired row's actual native hash
and keep its version/URL aligned. The optional Linux ARM build still has manual
native installation; it is not claimed by the automated setup skill.

Use the extended existing checker on the matching native host:

```bash
uv run --frozen --no-sync python scripts/check_plugin.py --installer \
  --archive /path/to/harmony-VERSION-TARGET.tar.gz \
  --sha256 REVIEWED_NATIVE_SHA256 \
  --output-dir /path/to/new-private-installer-review
```

Use `.zip` for Windows. It copies the real plugin, pins only that private copy
and substitutes local transport at the process boundary (a curl fixture or
PowerShell function). Cold install, cached startup without another download,
native version, static 32-tool inventory and offline stdio checks must pass.
No runtime URL override, login, account request or production catalog edit is used.
The existing native workflow runs it after archive creation on the four desktop
targets; Linux keeps the original Grok check too. Actual Windows execution still
needs that Windows runner or a Windows workstation. Windows script signing and
policy compatibility are separate platform acceptance, not something the helper
bypasses. The existing [acceptance guide](plugin-acceptance.md#recorded-codex-acceptance--2026-11-09)
records a passed authenticated Mac/CLI read/restart check. Real GitHub delivery,
final release bytes and other host/platform combinations remain owner acceptance.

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
