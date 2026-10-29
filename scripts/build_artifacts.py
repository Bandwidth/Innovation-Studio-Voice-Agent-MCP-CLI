"""Freeze and verify the shared CLI/MCP executable on its target workstation OS."""

import argparse
import asyncio
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def target_name(system: str, machine: str) -> str:
    architecture = {"arm64": "arm64", "aarch64": "arm64", "amd64": "x86_64", "x86_64": "x86_64"}.get(machine.lower())
    if system == "Darwin" and architecture in {"arm64", "x86_64"}:
        return f"macos-{architecture}"
    if system == "Windows" and architecture == "x86_64":
        return "windows-x86_64"
    raise ValueError(
        "Build on macOS arm64/x86_64 or Windows x86_64 with matching Python; cross-compilation is not supported."
    )


def project_version(root: Path, requested: str | None = None) -> str:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    if not isinstance(version, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]*", version) is None:
        raise ValueError("The project version cannot be used in an artifact name.")
    if requested is not None and requested != version:
        raise ValueError("--version must match pyproject.toml; update and sync the project before building.")
    if installed_version(project["name"]) != version:
        raise ValueError("Installed package metadata differs from pyproject.toml; run uv sync --frozen --all-groups.")
    return version


def clean_environment(directory: Path) -> dict[str, str]:
    environment = {
        "PATH": os.defpath,
        "HOME": str(directory),
        "USERPROFILE": str(directory),
        "LOCALAPPDATA": str(directory / "AppData/Local"),
        "XDG_CONFIG_HOME": str(directory / "config"),
        "TMPDIR": str(directory),
        "TMP": str(directory),
        "TEMP": str(directory),
    }
    for name in ("SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "LANG", "LC_ALL"):
        if name in os.environ:
            environment[name] = os.environ[name]
    return environment


async def check_stdio(executable: Path, directory: Path, environment: dict[str, str]) -> None:
    process = await asyncio.create_subprocess_exec(
        str(executable),
        "--profile",
        "production",
        "mcp",
        "serve",
        cwd=directory,
        env=environment,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=1024 * 1024,
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None

    async def request(identifier: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(
            (json.dumps({"jsonrpc": "2.0", "id": identifier, "method": method, "params": params}) + "\n").encode()
        )
        await process.stdin.drain()
        response = json.loads(await asyncio.wait_for(process.stdout.readline(), 30))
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
        if "tools" not in initialized.get("capabilities", {}):
            raise ValueError("Frozen MCP did not advertise its tools capability.")
        process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        # Invalid arguments exercise shared dispatch and UUID generation before any session read.
        called = await request(2, "tools/call", {"name": "get_agent", "arguments": {}})
        result = called.get("structuredContent", {})
        if result.get("error", {}).get("code") != "invalid_arguments" or not result.get("request_event_id"):
            raise ValueError("Frozen MCP did not return the expected safe validation result.")
        await request(3, "ping", {})
        process.stdin.close()
        await asyncio.wait_for(process.wait(), 10)
        if process.returncode or await process.stdout.read():
            raise ValueError("Frozen MCP failed clean EOF shutdown or wrote non-protocol stdout.")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def check_runtime(bundle: Path, version: str) -> None:
    forbidden = {".env", ".venv", ".git", ".aws", ".codex", "markdown", "direct_url.json"}
    unsafe = [
        str(path.relative_to(bundle)) for path in bundle.rglob("*") if forbidden & set(path.relative_to(bundle).parts)
    ]
    if unsafe:
        raise ValueError(
            f"Runtime includes local configuration, environment, or editable-install metadata: {', '.join(unsafe)}"
        )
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

        if run("--version").strip() != f"harmony {version}":
            raise ValueError("Frozen CLI version differs from project metadata.")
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
        asyncio.run(check_stdio(executable, directory, environment))


def build_artifacts(output: Path, requested_version: str | None = None) -> Path:
    version = project_version(PROJECT_ROOT, requested_version)
    target = target_name(platform.system(), platform.machine())
    destination = output.resolve() / f"harmony-{version}-{target}"
    if destination.exists():
        raise ValueError("The versioned runtime directory already exists; choose another output directory.")
    build_directory = PROJECT_ROOT / "build"
    build_directory.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="harmony-freeze-", dir=build_directory) as temporary:
        staging = Path(temporary)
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
            check=True,
        )
        bundle = staging / "dist/harmony"
        check_runtime(bundle, version)
        output.mkdir(parents=True, exist_ok=True)
        shutil.copytree(bundle, destination, symlinks=True)
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", help="Expected version; must match project metadata")
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "dist/native")
    args = parser.parse_args()
    try:
        destination = build_artifacts(args.output_dir, args.version)
    except (OSError, ValueError, subprocess.SubprocessError, TimeoutError) as error:
        parser.exit(1, f"Runtime build failed: {error}\n")
    print(f"Verified runtime: {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
