"""Check a copied plugin against a local native archive without login or network downloads."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any
from zipfile import BadZipFile, ZipFile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from build_artifacts import archive_extension, check_stdio, clean_environment, source_version, target_name
from release_artifacts import archived_identity, check_claude_zip, claude_payload

from harmony_client.build_info import stamped_version

FIXTURE_CURL = r"""#!/bin/sh
set -eu
if [ -n "${HARMONY_PLUGIN_FIXTURE_LOG:-}" ]; then
    { printf 'REQUEST\n'; printf '%s\n' "$@"; } >> "$HARMONY_PLUGIN_FIXTURE_LOG"
fi
output=
url=
while [ "$#" -gt 0 ]; do
    case "$1" in
        --output) output=$2; shift 2 ;;
        https://*) url=$1; shift ;;
        *) shift ;;
    esac
done
case "${HARMONY_PLUGIN_FIXTURE_MODE:-copy}" in
    http) exit 22 ;;
    wait) exec sleep 30 ;;
esac
repository=https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI
if [ "$url" = "$repository/releases/latest" ]; then
    version=${HARMONY_PLUGIN_FIXTURE_URL#"$repository/releases/download/v"}
    version=${version%%/*}
    printf '%s' "${HARMONY_PLUGIN_FIXTURE_LATEST_URL:-$repository/releases/tag/v$version}"
    exit 0
fi
[ -n "$output" ] || exit 22
case "$url" in
    "$HARMONY_PLUGIN_FIXTURE_URL.sha256")
        cp "${HARMONY_PLUGIN_FIXTURE_SIDECAR:-$HARMONY_PLUGIN_FIXTURE_ARCHIVE.sha256}" "$output" ;;
    "$HARMONY_PLUGIN_FIXTURE_URL")
        case "${HARMONY_PLUGIN_FIXTURE_MODE:-copy}" in
            partial) printf partial > "$output"; exit 18 ;;
            corrupt) printf corrupt > "$output" ;;
            *) cp "$HARMONY_PLUGIN_FIXTURE_ARCHIVE" "$output" ;;
        esac ;;
    *) exit 22 ;;
esac
"""


def plugin_configuration(root: Path) -> tuple[Path, str, list[str]]:
    marketplace = json.loads((root / ".cursor-plugin/marketplace.json").read_text())
    entries = marketplace["plugins"]
    if len(entries) != 1 or entries[0]["name"] != "harmony":
        raise ValueError("The marketplace must contain one Harmony plugin.")
    source = Path(entries[0]["source"])
    plugin = (root / source).resolve()
    if source.is_absolute() or ".." in source.parts or not plugin.is_relative_to(root.resolve()):
        raise ValueError("Plugin source must stay inside the repository.")
    manifest = json.loads((plugin / ".cursor-plugin/plugin.json").read_text())
    config_path = Path(manifest["mcpServers"])
    if manifest["name"] != entries[0]["name"] or config_path.is_absolute() or ".." in config_path.parts:
        raise ValueError("Plugin identity or MCP config path is invalid.")
    config = json.loads((plugin / config_path).read_text())
    if list(config["mcpServers"]) != ["harmony"]:
        raise ValueError("The plugin must define one Harmony server.")
    server = config["mcpServers"]["harmony"]
    if set(server) != {"command", "args"}:
        raise ValueError("This acceptance checker supports the plugin's command/args configuration only.")
    command, arguments = server["command"], server["args"]
    prefix = "${CURSOR_PLUGIN_ROOT}/"
    if not isinstance(command, str) or not command.startswith(prefix):
        raise ValueError("The MCP command must use the installed plugin root.")
    relative = Path(command.removeprefix(prefix))
    executable = (plugin / relative).resolve()
    if relative.is_absolute() or ".." in relative.parts or not executable.is_relative_to(plugin):
        raise ValueError("The MCP command must stay inside the plugin.")
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError("The plugin launcher is missing or is not executable.")
    if not isinstance(arguments, list) or not all(isinstance(item, str) for item in arguments):
        raise ValueError("MCP arguments must be strings.")
    if arguments != ["--profile", "production", "mcp", "serve"]:
        raise ValueError("Offline acceptance requires the production stdio invocation, never a login command.")
    return plugin, command, arguments


def fixture_release(version: str, *, target: str = "linux-x86_64") -> tuple[str, str]:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]*", version) is None:
        raise ValueError("Invalid fixture release version.")
    url = f"https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/download/v{version}/harmony-{version}-{target}{archive_extension(target)}"
    return version, url


def prepare_fixture(
    root: Path, archive: Path, digest: str, output: Path
) -> tuple[Path, list[str], dict[str, Any], str]:
    with archive.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or actual != digest:
        raise ValueError("The local archive differs from the supplied SHA-256.")
    plugin, command, arguments = plugin_configuration(root)
    relative = plugin.relative_to(root.resolve())
    output.mkdir(parents=True, exist_ok=False)
    (output / ".cursor-plugin").mkdir()
    shutil.copy2(root / ".cursor-plugin/marketplace.json", output / ".cursor-plugin/marketplace.json")
    copied = output / relative
    shutil.copytree(plugin, copied, symlinks=True)
    version, url = fixture_release(source_version(root))
    with tarfile.open(archive, "r:gz") as packed:
        member = packed.getmember(f"harmony-{version}-linux-x86_64/_internal/harmony_client/_build.json")
        if not member.isfile() or member.size > 16384:
            raise ValueError("The native archive has no valid build identity.")
        stream = packed.extractfile(member)
        if stream is None:
            raise ValueError("The native build identity is unavailable.")
        identity = json.load(stream)
    stamped_version(identity)
    if identity["version"] != version or identity["target"] != "linux-x86_64":
        raise ValueError("The archive version/target differs from the fixture release.")
    fixtures = output / "fixtures"
    fixtures.mkdir()
    shutil.copy2(archive, fixtures / "runtime.tar.gz")
    (fixtures / "runtime.tar.gz.sha256").write_text(f"{digest}  {url.rsplit('/', 1)[-1]}\n")
    tools = output / "fixture-bin"
    tools.mkdir()
    (tools / "curl").write_text(FIXTURE_CURL)
    (tools / "curl").chmod(0o755)
    (output / "ACCEPTANCE.md").write_text((root / "scripts/plugin-acceptance.md").read_text())
    preparation = """#!/bin/sh
set -eu
harmony_fixture_root=$(CDPATH= cd -P "$(dirname "$0")" && pwd -P)
harmony_fixture_launcher=%s
PATH="$harmony_fixture_root/fixture-bin:$PATH" \\
HARMONY_PLUGIN_FIXTURE_ARCHIVE="$harmony_fixture_root/fixtures/runtime.tar.gz" \\
HARMONY_PLUGIN_FIXTURE_URL=%s \\
    "$harmony_fixture_root/$harmony_fixture_launcher" --version
"""
    launcher_relative = relative / command.removeprefix("${CURSOR_PLUGIN_ROOT}/")
    (output / "prepare.sh").write_text(preparation % (shlex.quote(launcher_relative.as_posix()), shlex.quote(url)))
    (output / "prepare.sh").chmod(0o755)
    return output / launcher_relative, arguments, identity, url


def check_plugin(archive: Path, digest: str, output: Path) -> dict[str, Any]:
    if target_name(platform.system(), platform.machine()) != "linux-x86_64":
        raise ValueError("Run native plugin acceptance on Linux x86_64.")
    executable, arguments, identity, url = prepare_fixture(PROJECT_ROOT, archive, digest, output)
    runtime_version = stamped_version(identity)
    with tempfile.TemporaryDirectory(prefix="harmony plugin acceptance ") as temporary:
        directory = Path(temporary)
        environment = clean_environment(directory) | {
            "XDG_CACHE_HOME": str(directory / "cache with spaces"),
            "PATH": str(output / "fixture-bin") + os.pathsep + os.defpath,
            "HARMONY_PLUGIN_FIXTURE_ARCHIVE": str(output / "fixtures/runtime.tar.gz"),
            "HARMONY_PLUGIN_FIXTURE_URL": url,
            "HARMONY_PLUGIN_FIXTURE_LOG": str(directory / "requests"),
        }
        started = time.monotonic()
        asyncio.run(
            check_stdio(executable, directory, environment, expected_version=runtime_version, arguments=arguments)
        )
        cold_seconds = time.monotonic() - started
        request_count = (directory / "requests").read_text().count("REQUEST\n")
        environment["HARMONY_PLUGIN_FIXTURE_MODE"] = "http"
        started = time.monotonic()
        result = subprocess.run(
            [str(executable), "tools", "list", "--json"],
            cwd=directory,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        warm_seconds = time.monotonic() - started
        if json.loads(result.stdout)["data"]["count"] != 32 or request_count != 3:
            raise ValueError("The cold plugin launch or native tool inventory is invalid.")
        if (directory / "requests").read_text().count("REQUEST\n") != request_count:
            raise ValueError("Cached plugin startup attempted another download.")
        prepared = subprocess.run(
            [str(output / "prepare.sh")],
            cwd=output,
            env=clean_environment(directory) | {"XDG_CACHE_HOME": str(directory / "handoff cache")},
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        if prepared.stdout.strip() != "harmony " + runtime_version:
            raise ValueError("The standalone handoff preparation command did not launch the reviewed runtime.")
    report = {
        "archive_sha256": digest,
        "build_identity": identity,
        "runtime_version": runtime_version,
        "cold_fixture_seconds": round(cold_seconds, 3),
        "cached_inventory_seconds": round(warm_seconds, 3),
        "tool_count": 32,
        "fixture_downloads": request_count,
        "real_github_download": False,
        "login_or_account_calls": False,
        "actual_grok_import": False,
        "standalone_handoff_prepare": True,
    }
    (output / "offline-report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


FIXTURE_POWERSHELL = r"""$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
function global:curl.exe {
    $arguments = @($args)
    [IO.File]::AppendAllText($env:HARMONY_PLUGIN_FIXTURE_LOG, "REQUEST`n")
    if ($env:HARMONY_PLUGIN_FIXTURE_MODE -eq 'http') { $global:LASTEXITCODE = 22; return }
    $index = [Array]::IndexOf($arguments, '--output')
    if ($index -lt 0) {
        $global:LASTEXITCODE = 22; return
    }
    if ($arguments[-1] -ceq 'https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/latest') {
        $version = ($env:HARMONY_PLUGIN_FIXTURE_URL -split '/releases/download/v', 2)[1].Split('/')[0]
        $latest = $env:HARMONY_PLUGIN_FIXTURE_LATEST_URL
        if (-not $latest) { $latest = "https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/tag/v$version" }
        Write-Output $latest
        $global:LASTEXITCODE = 0
        return
    }
    if ($arguments[-1] -ceq ($env:HARMONY_PLUGIN_FIXTURE_URL + '.sha256')) {
        $fixtureSource = $env:HARMONY_PLUGIN_FIXTURE_SIDECAR
        if (-not $fixtureSource) { $fixtureSource = $env:HARMONY_PLUGIN_FIXTURE_ARCHIVE + '.sha256' }
    } elseif ($arguments[-1] -ceq $env:HARMONY_PLUGIN_FIXTURE_URL) {
        $fixtureSource = $env:HARMONY_PLUGIN_FIXTURE_ARCHIVE
    } else { $global:LASTEXITCODE = 22; return }
    if (-not (Test-Path -LiteralPath $fixtureSource -PathType Leaf)) { $global:LASTEXITCODE = 22; return }
    Copy-Item -LiteralPath $fixtureSource -Destination $arguments[$index + 1]
    $global:LASTEXITCODE = 0
}
if ($args.Count -eq 1 -and $args[0] -eq '-Cached') { & $env:HARMONY_PLUGIN_FIXTURE_INSTALLER -Cached }
else { & $env:HARMONY_PLUGIN_FIXTURE_INSTALLER @args }
exit $LASTEXITCODE
"""


def check_installer(archive: Path, digest: str, output: Path, *, claude_plugin: Path | None = None) -> dict[str, Any]:
    target = target_name(platform.system(), platform.machine())
    if target == "linux-arm64":
        raise ValueError("The automated Codex setup currently supports the four desktop targets.")
    with archive.open("rb") as stream:
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("The local archive differs from the supplied SHA-256.")
    plugin, _, _ = plugin_configuration(PROJECT_ROOT)
    output.mkdir(parents=True, exist_ok=False)
    copied = output / "plugin with spaces"
    if claude_plugin is None:
        shutil.copytree(plugin, copied, symlinks=True)
    else:
        version = source_version(PROJECT_ROOT)
        check_claude_zip(claude_plugin, claude_payload(version, target, digest))
        with ZipFile(claude_plugin) as packed:
            packed.extractall(copied)
    version, url = fixture_release(source_version(PROJECT_ROOT), target=target)
    identity = archived_identity(archive, f"harmony-{version}-{target}", target)
    runtime_version = stamped_version(identity)
    if identity["version"] != version or identity["target"] != target:
        raise ValueError("Native archive identity differs from the installer target/version.")
    tools = output / "fixture-bin"
    tools.mkdir()
    (tools / "curl").write_text(FIXTURE_CURL)
    (tools / "curl").chmod(0o755)
    (tools / "installer.ps1").write_text(FIXTURE_POWERSHELL)
    (tools / "runtime.sha256").write_text(f"{digest}  {url.rsplit('/', 1)[-1]}\n")
    with tempfile.TemporaryDirectory(prefix="harmony installer acceptance ") as temporary:
        directory = Path(temporary)
        installer = copied / "bin" / ("install-runtime.ps1" if sys.platform == "win32" else "install-runtime")
        if claude_plugin is not None:
            installer = copied / "server" / ("launch.ps1" if sys.platform == "win32" else "launch.sh")
        command = (
            [
                shutil.which("powershell.exe") or "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(tools / "installer.ps1"),
            ]
            if sys.platform == "win32"
            else (["/bin/sh", str(installer)] if claude_plugin is not None else [str(installer)])
        )
        invocation = command + (["--version"] if claude_plugin is not None else [])
        startup_timeout = 60 if sys.platform == "win32" and claude_plugin is not None else 30
        environment = clean_environment(directory) | {
            "PATH": str(tools) + os.pathsep + os.defpath,
            "XDG_CACHE_HOME": str(directory / "cache with spaces"),
            "HARMONY_PLUGIN_FIXTURE_ARCHIVE": str(archive),
            "HARMONY_PLUGIN_FIXTURE_SIDECAR": str(tools / "runtime.sha256"),
            "HARMONY_PLUGIN_FIXTURE_URL": url,
            "HARMONY_PLUGIN_FIXTURE_LOG": str(directory / "requests"),
            "HARMONY_PLUGIN_FIXTURE_INSTALLER": str(installer),
        }
        if sys.platform == "win32":
            for name in ("PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432"):
                if name in os.environ:
                    environment[name] = os.environ[name]
        first = subprocess.run(
            invocation,
            cwd=output,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=160,
            check=True,
        )
        if claude_plugin is None:
            executable = Path(first.stdout.strip())
        else:
            cache = (
                (Path(environment["LOCALAPPDATA"]) / "Harmony")
                if sys.platform == "win32"
                else (Path(environment["XDG_CACHE_HOME"]) / "harmony")
            )
            executable = (
                cache
                / "runtimes"
                / f"{version}-{target}-{digest}"
                / ("harmony.exe" if sys.platform == "win32" else "harmony")
            )
            if first.stdout.strip() != "harmony " + runtime_version:
                raise ValueError("The uploaded plugin did not launch the reviewed native version.")
        if not executable.is_absolute() or not executable.is_relative_to(directory) or not executable.is_file():
            raise ValueError("Installer stdout must contain only the absolute cached executable path.")
        expected = subprocess.check_output(
            [str(executable), "--version"], env=environment, text=True, timeout=30
        ).strip()
        if expected != "harmony " + runtime_version:
            raise ValueError("Installed executable differs from the reviewed native build.")
        cached_invocation = invocation + (
            ["-Cached" if sys.platform == "win32" else "--cached"] if claude_plugin is None else []
        )
        later = subprocess.run(
            cached_invocation,
            cwd=output,
            env=environment | {"HARMONY_PLUGIN_FIXTURE_MODE": "http"},
            capture_output=True,
            text=True,
            timeout=startup_timeout,
            encoding="utf-8",
            check=True,
        )
        expected_requests = 3
        if later.stdout != first.stdout or (directory / "requests").read_text().count("REQUEST\n") != expected_requests:
            raise ValueError("Cached setup changed the installation or attempted another download.")
        runtime_command = command if claude_plugin is not None else [str(executable)]
        asyncio.run(
            check_stdio(
                Path(runtime_command[0]),
                directory,
                environment,
                expected_version=runtime_version,
                arguments=[*runtime_command[1:], "--profile", "production", "mcp", "serve"],
                startup_timeout=startup_timeout,
            )
        )
        tools_result = subprocess.check_output(
            [*runtime_command, "tools", "list", "--json"], env=environment, text=True, timeout=startup_timeout
        )
        if json.loads(tools_result)["data"]["count"] != 32:
            raise ValueError("The installed CLI must preserve the 32-tool catalog.")
    report = {
        "target": target,
        "build_identity": identity,
        "archive_sha256": digest,
        "cold_install_and_cache_reuse": "passed",
        "offline_cli_and_stdio": "passed",
        "scope": "local reviewed archive fixture; no login, account calls or public GitHub download",
    }
    (output / "offline-report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output-dir", type=Path, required=True, help="New private fixture/handoff directory")
    parser.add_argument(
        "--installer", action="store_true", help="Check native Codex setup instead of the Linux MCP launcher"
    )
    parser.add_argument("--claude-plugin", type=Path, help="With --installer, check the extracted Claude upload ZIP")
    args = parser.parse_args()
    if args.claude_plugin is not None and not args.installer:
        parser.error("--claude-plugin requires --installer.")
    try:
        checker = check_installer if args.installer else check_plugin
        options = {"claude_plugin": args.claude_plugin.resolve()} if args.claude_plugin is not None else {}
        report = checker(args.archive.resolve(), args.sha256, args.output_dir.resolve(), **options)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        tarfile.TarError,
        BadZipFile,
        TimeoutError,
    ) as error:
        traceback.print_exc()
        seen: set[int] = set()
        cause: BaseException | None = error
        while cause is not None and id(cause) not in seen:
            seen.add(id(cause))
            if isinstance(cause, (subprocess.CalledProcessError, subprocess.TimeoutExpired)) and cause.stderr:
                stderr = (
                    cause.stderr.decode("utf-8", errors="replace") if isinstance(cause.stderr, bytes) else cause.stderr
                )
                print(f"Subprocess stderr: {stderr[-8192:]}", file=sys.stderr)
            cause = cause.__cause__ or cause.__context__
        parser.exit(1, f"Plugin acceptance failed: {error}\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
