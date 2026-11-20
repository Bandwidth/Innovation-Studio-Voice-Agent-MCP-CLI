"""Build native CLI/MCP runtimes and package reviewed Claude adapters."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import tomllib
from collections.abc import Iterable, Sequence
from contextlib import suppress
from importlib.metadata import distribution
from importlib.metadata import version as installed_version
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from harmony_client.build_info import stamped_version

NATIVE_TARGETS = ("macos-arm64", "macos-x86_64", "windows-x86_64", "linux-arm64", "linux-x86_64")


def archive_extension(target: str) -> str:
    if target not in NATIVE_TARGETS:
        raise ValueError("Select a supported native runtime target.")
    return ".zip" if target == "windows-x86_64" else ".tar.gz"


def target_name(system: str, machine: str) -> str:
    architecture = {"arm64": "arm64", "aarch64": "arm64", "amd64": "x86_64", "x86_64": "x86_64"}.get(machine.lower())
    if system == "Darwin" and architecture in {"arm64", "x86_64"}:
        return f"macos-{architecture}"
    if system == "Windows" and architecture == "x86_64":
        return "windows-x86_64"
    if system == "Linux" and architecture in {"arm64", "x86_64"}:
        return f"linux-{architecture}"
    raise ValueError(
        "Build on macOS/Linux arm64/x86_64 or Windows x86_64 with matching Python; cross-compilation is not supported."
    )


def source_version(root: Path, requested: str | None = None) -> str:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    if not isinstance(version, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]*", version) is None:
        raise ValueError("The project version cannot be used in an artifact name.")
    if requested is not None and requested != version:
        raise ValueError("--version must match pyproject.toml; update and sync the project before building.")
    return version


def project_version(root: Path, requested: str | None = None) -> str:
    version = source_version(root, requested)
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    if installed_version(project["name"]) != version:
        raise ValueError("Installed package metadata differs from pyproject.toml; run uv sync --frozen --all-groups.")
    return version


def source_identity(root: Path, requested: str | None = None) -> tuple[str | None, bool | None]:
    if requested is not None and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", requested) is None:
        raise ValueError("--source-commit must be a full hexadecimal Git commit ID.")
    try:
        head = subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"], cwd=root, text=True, stderr=subprocess.DEVNULL, timeout=5
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return requested, None
    if requested is not None and requested != head:
        raise ValueError("--source-commit does not match the checked-out commit.")
    try:
        dirty = bool(
            subprocess.check_output(
                ["git", "status", "--porcelain", "--untracked-files=normal"],
                cwd=root,
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=5,
            ).strip()
        )
    except (OSError, subprocess.SubprocessError):
        dirty = None
    return head, dirty


def read_build_identity(bundle: Path, version: str) -> dict[str, Any]:
    metadata = json.loads((bundle / "_internal/harmony_client/_build.json").read_text(encoding="utf-8"))
    if not isinstance(metadata, dict) or metadata.get("version") != version:
        raise ValueError("Native build identity differs from the expected package version.")
    stamped_version(metadata)
    return metadata


def clean_environment(directory: Path) -> dict[str, str]:
    environment = {
        "PATH": os.defpath,
        "HOME": str(directory),
        "USERPROFILE": str(directory),
        "APPDATA": str(directory / "AppData/Roaming"),
        "LOCALAPPDATA": str(directory / "AppData/Local"),
        "XDG_CONFIG_HOME": str(directory / "config"),
        "TMPDIR": str(directory),
        "TMP": str(directory),
        "TEMP": str(directory),
    }
    for name in ("SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "LANG", "LC_ALL"):
        if name in os.environ:
            environment[name] = os.environ[name]
    if sys.platform == "win32":
        for name in ("APPDATA", "LOCALAPPDATA"):
            Path(environment[name]).mkdir(parents=True, exist_ok=True)
    return environment


async def check_stdio(
    executable: Path,
    directory: Path,
    environment: dict[str, str],
    *,
    expected_version: str | None = None,
    arguments: Sequence[str] | None = None,
    startup_timeout: float = 30,
) -> None:
    selected = arguments if arguments is not None else ("--profile", "production", "mcp", "serve")
    process = await asyncio.create_subprocess_exec(
        str(executable),
        *selected,
        cwd=directory,
        env=environment,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=1024 * 1024,
        start_new_session=sys.platform != "win32",
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    stderr_task = asyncio.create_task(_stdio_stderr(process.stderr))
    stage = "initialize"
    failure: Exception | None = None
    cleanup_failure: Exception | None = None
    stderr = ""

    async def request(identifier: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        nonlocal stage
        stage = method
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(
            (json.dumps({"jsonrpc": "2.0", "id": identifier, "method": method, "params": params}) + "\n").encode()
        )
        await process.stdin.drain()
        response = json.loads(
            await asyncio.wait_for(process.stdout.readline(), startup_timeout if identifier == 1 else 30)
        )
        if response.get("id") != identifier or "error" in response:
            raise ValueError("Frozen MCP returned an unexpected protocol response.")
        return response["result"]

    try:
        initialized = await request(
            1,
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "harmony-runtime-check", "version": "1"},
            },
        )
        if expected_version is not None and initialized.get("serverInfo", {}).get("version") != expected_version:
            raise ValueError("Frozen MCP build identity differs from CLI/package metadata.")
        if "tools" not in initialized.get("capabilities", {}):
            raise ValueError("Frozen MCP did not advertise its tools capability.")
        process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        # Invalid arguments exercise shared dispatch and UUID generation before any session read.
        called = await request(2, "tools/call", {"name": "get_agent", "arguments": {}})
        result = called.get("structuredContent", {})
        if result.get("error", {}).get("code") != "invalid_arguments" or not result.get("request_event_id"):
            raise ValueError("Frozen MCP did not return the expected safe validation result.")
        await request(3, "ping", {})
        stage = "EOF shutdown"
        process.stdin.close()
        await asyncio.wait_for(process.wait(), 10)
        if process.returncode or await asyncio.wait_for(process.stdout.read(), 5):
            raise ValueError("Frozen MCP failed clean EOF shutdown or wrote non-protocol stdout.")
    except Exception as error:
        failure = error
    finally:
        try:
            await _stop_stdio_tree(process)
        except Exception as error:
            cleanup_failure = error
        try:
            stderr = await asyncio.wait_for(asyncio.shield(stderr_task), 5)
        except Exception:
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)
    if failure is not None or cleanup_failure is not None:
        error = failure if failure is not None else cleanup_failure
        details = f"Frozen MCP {stage} failed: {type(error).__name__}: {error}"
        if cleanup_failure is not None:
            details += f"; process cleanup: {cleanup_failure}"
        if stderr.strip():
            details += f"; stderr: {stderr.strip()}"
        raise ValueError(details) from error


async def _stdio_stderr(stream: asyncio.StreamReader) -> str:
    tail = bytearray()
    while chunk := await stream.read(4096):
        tail.extend(chunk)
        del tail[:-8192]
    return tail.decode("utf-8", errors="replace")


async def _stop_stdio_tree(process: asyncio.subprocess.Process) -> None:
    """Stop the owned launcher and its descendants before deleting their runtime files."""
    if sys.platform == "win32":
        if process.returncode is None:
            taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/taskkill.exe"
            killer = await asyncio.create_subprocess_exec(
                str(taskkill),
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(killer.wait(), 5)
            finally:
                if killer.returncode is None:
                    killer.kill()
                    await killer.wait()
            if killer.returncode and process.returncode is None:
                process.kill()
                await asyncio.wait_for(process.wait(), 5)
                raise ValueError("Could not terminate the complete Windows launcher process tree.")
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    await asyncio.wait_for(process.wait(), 5)


def check_public_paths(names: Iterable[str]) -> None:
    forbidden = {
        ".env",
        ".venv",
        "node_modules",
        ".mcpb-cache",
        ".git",
        ".aws",
        ".codex",
        ".agents",
        ".bandwidth",
        "AGENTS.md",
        "markdown",
        "direct_url.json",
        "contract-reference.json",
        "catalog-info.yaml",
        "catalog-info.yml",
    }
    for name in names:
        parts = PurePosixPath(name.replace("\\", "/")).parts
        journal = any(parts[i : i + 3] == ("tests", "live-tests", "runs") for i in range(len(parts)))
        if forbidden.intersection(parts) or journal:
            raise ValueError(f"Package includes local configuration, journals, or internal metadata: {name}")


def runtime_notices(binaries: Sequence[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    python_license = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
    if not python_license.is_file():
        python_license = Path(sys.base_prefix) / "LICENSE.txt"
    package = distribution("pyinstaller")
    copying = next((item for item in package.files or () if str(item).endswith("licenses/COPYING.txt")), None)
    if copying is None:
        raise ValueError("The installed PyInstaller distribution is missing COPYING.txt.")
    notices = [
        (python_license, "licenses/CPython/LICENSE.txt"),
        (Path(str(package.locate_file(copying))), "licenses/PyInstaller/COPYING.txt"),
    ]
    if any(Path(name).name.startswith("libgcc_s") for name, _, _ in binaries):
        notices.extend(
            [
                (Path("/usr/share/doc/libgcc-s1/copyright"), "licenses/libgcc/copyright"),
                (Path("/usr/share/common-licenses/GPL-3"), "licenses/libgcc/GPL-3"),
            ]
        )
    for source, _ in notices:
        if not source.is_file():
            raise ValueError(f"Required native runtime notice is unavailable in the build environment: {source}")
    return [(name, str(source), "DATA") for source, name in notices]


def check_runtime_layout(bundle: Path) -> None:
    check_public_paths(path.relative_to(bundle).as_posix() for path in bundle.rglob("*"))
    required_notices = ["licenses/CPython/LICENSE.txt", "licenses/PyInstaller/COPYING.txt"]
    if any((bundle / "_internal").glob("libgcc_s*")):
        required_notices.extend(["licenses/libgcc/copyright", "licenses/libgcc/GPL-3"])
    for name in required_notices:
        notice = bundle / "_internal" / name
        if not notice.is_file() or not notice.stat().st_size:
            raise ValueError(f"Runtime is missing its native license material: {name}")


def check_runtime(bundle: Path, version: str) -> None:
    check_runtime_layout(bundle)
    expected_version = stamped_version(read_build_identity(bundle, version))
    with tempfile.TemporaryDirectory(prefix="harmony runtime check ") as temporary:
        directory = Path(temporary)
        relocated = directory / "relocated runtime"
        shutil.copytree(bundle, relocated, symlinks=True)
        executable = relocated / ("harmony.exe" if sys.platform == "win32" else "harmony")
        environment = clean_environment(directory)

        def run(*arguments: str) -> str:
            result = subprocess.run(
                [str(executable), *arguments],
                cwd=directory,
                env=environment,
                capture_output=True,
                input="",
                text=True,
                timeout=30,
                check=False,
            )
            if result.returncode:
                raise ValueError(f"Frozen command failed: {' '.join(arguments)}: {result.stderr.strip()}")
            return result.stdout

        if run("--version").strip() != f"harmony {expected_version}":
            raise ValueError("Frozen CLI build identity differs from package metadata.")
        tools = json.loads(run("tools", "list", "--json"))["data"]
        if tools["count"] != 32 or len({tool["name"] for tool in tools["tools"]}) != 32:
            raise ValueError("Frozen CLI must expose exactly 32 operation names.")
        schema = json.loads(run("schema", "create_agent"))
        if "definition" not in schema["properties"]:
            raise ValueError("Frozen runtime is missing complete creation inputs.")
        fixture = directory / "definition.json"
        shutil.copyfile(PROJECT_ROOT / "examples/jenny.json", fixture)
        validation = json.loads(run("agents", "validate", "--file", str(fixture), "--json"))
        if not validation.get("ok") or validation.get("configuration_submitted") is not False:
            raise ValueError("Frozen definition validation failed.")
        for path in (("setup", "--help"), ("auth", "status", "--help"), ("agents", "create", "--help")):
            if "usage: harmony" not in run(*path):
                raise ValueError("Frozen CLI command help is incomplete.")
        if run("mcp", "serve"):
            raise ValueError("Frozen MCP EOF wrote non-protocol stdout.")
        asyncio.run(check_stdio(executable, directory, environment, expected_version=expected_version))


def archive_runtime(bundle: Path, version: str, target: str) -> Path:
    if target not in NATIVE_TARGETS or bundle.name != f"harmony-{version}-{target}":
        raise ValueError("The runtime directory must match its version and target.")
    extension = archive_extension(target)
    archive = bundle.with_name(bundle.name + extension)
    checksum = archive.with_name(archive.name + ".sha256")
    manifest = bundle.with_name(bundle.name + ".build.json")
    if archive.exists() or checksum.exists() or manifest.exists():
        raise ValueError("The versioned archive/checksum/manifest already exists; choose another output directory.")
    identity = read_build_identity(bundle, version)
    if identity["target"] != target:
        raise ValueError("Native build identity differs from the archive target.")
    with tempfile.TemporaryDirectory(prefix="harmony-archive-", dir=bundle.parent) as temporary:
        staging = Path(temporary)
        packed = staging / archive.name
        if extension == ".zip":
            with ZipFile(packed, "w", compression=ZIP_DEFLATED) as destination:
                for path in sorted(bundle.rglob("*")):
                    if path.is_symlink():
                        raise ValueError("Windows ZIP runtimes must not contain symbolic links.")
                    destination.write(path, path.relative_to(bundle.parent))
            with ZipFile(packed) as source:
                source.extractall(staging / "unpacked")
        else:
            with tarfile.open(packed, "w:gz") as destination:
                destination.add(bundle, arcname=bundle.name)
            with tarfile.open(packed, "r:gz") as source:
                source.extractall(staging / "unpacked", filter="data")
        check_runtime(staging / "unpacked" / bundle.name, version)
        with packed.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        staged_checksum = staging / checksum.name
        staged_checksum.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
        staged_manifest = staging / manifest.name
        staged_manifest.write_text(
            json.dumps(
                {
                    **identity,
                    "runtime_version": stamped_version(identity),
                    "archive": archive.name,
                    "sha256": digest,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        # Hard links publish complete files without replacing an existing version.
        published: list[Path] = []
        try:
            for source, destination in ((packed, archive), (staged_checksum, checksum), (staged_manifest, manifest)):
                os.link(source, destination)
                published.append(destination)
        except OSError:
            for destination in reversed(published):
                destination.unlink()
            raise
    return archive


def build_artifacts(
    output: Path,
    requested_version: str | None = None,
    *,
    requested_target: str | None = None,
    source_commit: str | None = None,
    archive: bool = False,
) -> Path:
    version = project_version(PROJECT_ROOT, requested_version)
    target = target_name(platform.system(), platform.machine())
    if requested_target is not None and requested_target != target:
        raise ValueError("--target must match the build machine and Python architecture.")
    destination = output.resolve() / f"harmony-{version}-{target}"
    if destination.exists():
        raise ValueError("The versioned runtime directory already exists; choose another output directory.")
    commit, dirty = source_identity(PROJECT_ROOT, source_commit)
    identity = {"version": version, "target": target, "source_commit": commit, "source_dirty": dirty}
    stamped_version(identity)
    build_directory = PROJECT_ROOT / "build"
    build_directory.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="harmony-freeze-", dir=build_directory) as temporary:
        staging = Path(temporary)
        stamp = staging / "_build.json"
        stamp.write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")
        environment = os.environ.copy()
        environment["HARMONY_BUILD_METADATA"] = str(stamp)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--clean",
                "--distpath",
                str(staging / "dist"),
                "--workpath",
                str(staging / "work"),
                str(PROJECT_ROOT / "packaging/harmony.spec"),
            ],
            cwd=PROJECT_ROOT,
            env=environment,
            check=True,
        )
        bundle = staging / "dist/harmony"
        check_runtime(bundle, version)
        output.mkdir(parents=True, exist_ok=True)
        shutil.copytree(bundle, destination, symlinks=True)
    if archive:
        archive_runtime(destination, version, target)
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", help="Expected version; must match project metadata")
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "dist/native")
    parser.add_argument("--source-commit", help="Expected full Git commit; CI supplies its checked-out source SHA")
    parser.add_argument(
        "--target",
        choices=NATIVE_TARGETS,
        help="Expected native target",
    )
    parser.add_argument(
        "--archive", action="store_true", help="Also verify a platform archive and write its SHA-256 sidecar"
    )
    packaging = parser.add_mutually_exclusive_group()
    packaging.add_argument(
        "--mcpb-assets", type=Path, help="Pack reviewed native archives instead of running PyInstaller"
    )
    packaging.add_argument(
        "--claude-plugin-assets",
        type=Path,
        help="Package a Claude upload ZIP and setup prompt from reviewed native assets",
    )
    parser.add_argument(
        "--runtime-sha256",
        action="append",
        default=[],
        metavar="TARGET=SHA256",
        help="Reviewed packaging input; repeat per target",
    )
    args = parser.parse_args()
    if args.mcpb_assets is not None:
        if args.target or args.archive or not args.source_commit or not args.runtime_sha256:
            parser.error("--mcpb-assets requires --source-commit/--runtime-sha256; omit --target/--archive.")
    elif args.claude_plugin_assets is not None:
        if args.archive or not args.target or not args.source_commit or len(args.runtime_sha256) != 1:
            parser.error(
                "--claude-plugin-assets requires --target/--source-commit and one --runtime-sha256; omit --archive."
            )
    elif args.runtime_sha256:
        parser.error("--runtime-sha256 requires a packaging input directory.")
    try:
        if args.claude_plugin_assets is not None:
            from release_artifacts import pack_claude_plugin

            target, separator, digest = args.runtime_sha256[0].partition("=")
            if not separator or target != args.target:
                raise ValueError("The Claude runtime checksum must match --target.")
            destination = pack_claude_plugin(
                args.claude_plugin_assets,
                args.output_dir,
                source_version(PROJECT_ROOT, args.version),
                args.source_commit,
                target,
                digest,
            )
            print(f"Verified Claude ZIP and setup prompt: {destination}")
            return 0
        if args.mcpb_assets is not None:
            from release_artifacts import pack_mcpb

            checksums = {}
            for selected in args.runtime_sha256:
                target, separator, digest = selected.partition("=")
                if not separator or target in checksums:
                    raise ValueError("Supply each MCPB runtime once as TARGET=SHA256.")
                checksums[target] = digest
            destination = pack_mcpb(
                args.mcpb_assets,
                args.output_dir,
                source_version(PROJECT_ROOT, args.version),
                args.source_commit,
                checksums,
            )
            print(f"Verified MCPB: {destination}")
            return 0
        destination = build_artifacts(
            args.output_dir,
            args.version,
            requested_target=args.target,
            source_commit=args.source_commit,
            archive=args.archive,
        )
    except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError, BadZipFile, TimeoutError) as error:
        parser.exit(1, f"Runtime build failed: {error}\n")
    print(f"Verified runtime: {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
