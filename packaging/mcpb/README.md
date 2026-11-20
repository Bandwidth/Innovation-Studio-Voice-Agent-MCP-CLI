# MCPB build dependencies

`package.json` and `package-lock.json` belong to the build tool, not the installed
Harmony runtime. The existing packer installs them with `npm ci --ignore-scripts`
in a temporary directory outside the bundle payload. Update both files together
and keep their CLI version aligned with `MCPB_CLI_VERSION`.

The `tmp` override selects 0.2.7, covering GHSA-52f5-9888-hmc6,
GHSA-ph9p-34f9-6g65 and GHSA-7c78-jf6q-g5cm without changing the pack command.

The official MCPB CLI 2.1.2 still requires Zod 3. Its version remains within the
affected range of [GHSA-mrhx-c7xc-m3w5](https://github.com/advisories/GHSA-mrhx-c7xc-m3w5).
The available fix is Zod 4.6.6, which is outside that supported dependency range.
This project passes only its source-controlled, generated manifest to `mcpb pack`;
it does not accept untrusted manifest collections or ship the packer's JavaScript
dependencies. Retain this build-only advisory disposition until the upstream CLI
supports a fixed Zod release; do not force an incompatible major-version override.
