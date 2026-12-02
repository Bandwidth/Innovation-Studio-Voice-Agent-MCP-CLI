"""Validate and explicitly publish reviewed native and Claude client artifacts."""

import argparse
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from collections import deque
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import IO, Any
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from build_artifacts import (
    NATIVE_TARGETS,
    archive_extension,
    check_public_paths,
    check_runtime_layout,
    source_identity,
    source_version,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from harmony_client.build_info import stamped_version

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGET = "linux-x86_64"
MCPB_CLI_VERSION = "2.1.2"
CLAUDE_TARGETS = tuple(target for target in NATIVE_TARGETS if target != "linux-arm64")


def validate_request(version: str, target: str, source: str, run_id: str, tag: str, digest: str) -> None:
    if target not in NATIVE_TARGETS:
        raise ValueError("Select a supported native runtime target.")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", source):
        raise ValueError("Supply the full reviewed source commit.")
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Supply a positive reviewed build run ID.")
    if tag != f"v{version}":
        raise ValueError("The release tag must be v followed by the project version.")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Supply the reviewed archive's SHA-256 checksum.")


def workflow_checksums(legacy: str, runtime_json: str, targets: list[str]) -> dict[str, str]:
    if legacy and runtime_json:
        raise ValueError("Choose archive_sha256 or runtime_sha256, not both.")
    if legacy:
        if targets != [TARGET]:
            raise ValueError("archive_sha256 is supported only for the Linux x86_64 selection.")
        return {TARGET: legacy}

    def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Runtime checksum targets must be unique.")
            result[key] = value
        return result

    checksums = json.loads(runtime_json, object_pairs_hook=unique_fields)
    if (
        not isinstance(checksums, dict)
        or not checksums
        or set(checksums) != set(targets)
        or any(target not in NATIVE_TARGETS for target in targets)
        or not all(isinstance(value, str) for value in checksums.values())
    ):
        raise ValueError("runtime_sha256 must map every selected target to its reviewed checksum.")
    return {target: checksums[target] for target in targets}


def validate_run(run: dict[str, Any], repository: str, branch: str, source: str, run_id: str) -> None:
    expected = {
        "id": int(run_id),
        "event": "workflow_dispatch",
        "path": ".github/workflows/release.yml",
        "head_branch": branch,
        "head_sha": source,
        "status": "completed",
        "conclusion": "success",
    }
    if any(run.get(name) != value for name, value in expected.items()):
        raise ValueError("The reviewed run must be a successful default-branch runtime build of this exact source.")
    if run.get("repository", {}).get("full_name") != repository:
        raise ValueError("The reviewed build belongs to another repository.")


def check_archive_paths(names: list[str], stem: str) -> None:
    check_public_paths(names)
    if len(names) != len(set(names)) or any(
        PurePosixPath(name).is_absolute()
        or ".." in PurePosixPath(name).parts
        or "\\" in name
        or PurePosixPath(name).parts[:1] != (stem,)
        for name in names
    ):
        raise ValueError("The archive must contain only its versioned runtime directory.")


def archived_identity(archive: Path, stem: str, target: str) -> Any:
    stamp_path = f"{stem}/_internal/harmony_client/_build.json"
    if archive_extension(target) == ".zip":
        with ZipFile(archive) as packed:
            members = packed.infolist()
            check_archive_paths([member.filename for member in members], stem)
            if any(
                stat.S_IFMT(member.external_attr >> 16) not in {0, stat.S_IFREG, stat.S_IFDIR} for member in members
            ):
                raise ValueError("Windows ZIP runtimes must not contain symbolic links or special files.")
            member = packed.getinfo(stamp_path)
            if (
                member.is_dir()
                or stat.S_IFMT(member.external_attr >> 16) not in {0, stat.S_IFREG}
                or member.file_size > 16384
            ):
                raise ValueError("The archived build identity must be a small regular file.")
            with packed.open(member) as stamp:
                return json.load(stamp)
    with tarfile.open(archive, "r:gz") as packed:
        check_tar_members(packed.getmembers(), stem)
        member = packed.getmember(stamp_path)
        if not member.isfile() or member.size > 16384:
            raise ValueError("The archived build identity must be a small regular file.")
        stamp = packed.extractfile(member)
        if stamp is None:
            raise ValueError("The archived build identity is unavailable.")
        with stamp:
            return json.load(stamp)


def check_tar_members(members: list[tarfile.TarInfo], stem: str) -> None:
    """Validate archive structure and resolve links without touching the filesystem."""
    check_archive_paths([member.name for member in members], stem)
    entries = {member.name.rstrip("/"): member for member in members}
    if len(entries) != len(members):
        raise ValueError("The native archive must not contain duplicate paths.")
    directories = {stem}
    for name, member in entries.items():
        path = PurePosixPath(name)
        if path.as_posix() != name or not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
            raise ValueError(
                "Native archives require canonical paths and regular files, directories, or internal links."
            )
        for parent in path.parents:
            if parent == PurePosixPath("."):
                break
            ancestor = entries.get(parent.as_posix())
            if ancestor is not None and not ancestor.isdir():
                raise ValueError("Native archive member paths must not traverse links or files.")
            directories.add(parent.as_posix())
        if member.isdir():
            directories.add(name)
        if member.issym() or member.islnk():
            if (
                not member.linkname
                or PurePosixPath(member.linkname).is_absolute()
                or "\\" in member.linkname
                or any(ord(char) < 32 or ord(char) == 127 for char in member.linkname)
            ):
                raise ValueError("Native archive links must use relative, internal targets.")

    def resolve(name: str) -> str:
        pending = deque(PurePosixPath(name).parts)
        resolved: list[str] = []
        links = 0
        while pending:
            part = pending.popleft()
            if part == "..":
                if len(resolved) <= 1:
                    raise ValueError("Native archive links must resolve inside their runtime directory.")
                resolved.pop()
                continue
            resolved.append(part)
            key = "/".join(resolved)
            if resolved[0] != stem or (key not in entries and key not in directories):
                raise ValueError("Native archive links must resolve inside their runtime directory.")
            entry = entries.get(key)
            if entry is not None and (entry.issym() or entry.islnk()):
                links += 1
                if links > 40:
                    raise ValueError("Native archive links must not contain cycles or excessive indirection.")
                if entry.issym():
                    resolved.pop()
                else:
                    resolved.clear()
                pending.extendleft(reversed(PurePosixPath(entry.linkname).parts))
            elif pending and entry is not None and not entry.isdir():
                raise ValueError("Native archive links must not traverse regular files.")
        return "/".join(resolved)

    for name, member in entries.items():
        if member.issym() or member.islnk():
            target = entries.get(resolve(name))
            if member.islnk() and (target is None or not target.isfile()):
                raise ValueError("Native archive hardlinks must resolve to regular files.")


def runtime_assets(directory: Path, version: str, target: str) -> tuple[Path, Path, Path]:
    stem = f"harmony-{version}-{target}"
    archive = directory / f"{stem}{archive_extension(target)}"
    return archive, directory / f"{archive.name}.sha256", directory / f"{stem}.build.json"


def validate_runtime_assets(
    assets: tuple[Path, Path, Path], version: str, source: str, digest: str, target: str
) -> None:
    archive, checksum, manifest_file = assets
    stem = f"harmony-{version}-{target}"
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("The archive differs from the owner-approved checksum.")
    if checksum.read_text(encoding="utf-8") != f"{digest}  {archive.name}\n":
        raise ValueError("The checksum sidecar does not match the approved archive.")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    identity = {"version": version, "target": target, "source_commit": source, "source_dirty": False}
    expected = {**identity, "runtime_version": stamped_version(identity), "archive": archive.name, "sha256": digest}
    if not isinstance(manifest, dict) or manifest != expected or manifest.get("source_dirty") is not False:
        raise ValueError("The manifest must identify the clean reviewed source, version, target and archive.")
    archived = archived_identity(archive, stem, target)
    if (
        not isinstance(archived, dict)
        or archived != identity
        or stamped_version(archived) != manifest["runtime_version"]
    ):
        raise ValueError("The archived build identity does not match the reviewed manifest.")


def validate_asset_set(
    directory: Path,
    version: str,
    source: str,
    checksums: Mapping[str, str],
    *,
    mcpb_digest: str | None = None,
    include_claude_zip: bool = False,
) -> tuple[Path, ...]:
    if not checksums or set(checksums) - set(NATIVE_TARGETS):
        raise ValueError("Select a nonempty set of supported native runtime targets.")
    selected = {target: runtime_assets(directory, version, target) for target in NATIVE_TARGETS if target in checksums}
    assets = tuple(path for paths in selected.values() for path in paths)
    if include_claude_zip:
        assets += tuple(
            path
            for target in CLAUDE_TARGETS
            if target in checksums
            for path in claude_assets(directory, version, target)
        )
    if mcpb_digest is not None:
        assets += mcpb_assets(directory, version)
    if set(directory.iterdir()) != set(assets) or any(path.is_symlink() or not path.is_file() for path in assets):
        raise ValueError(
            "The candidate directory must contain exactly the selected archives, checksums and build manifests."
        )
    for target, paths in selected.items():
        validate_runtime_assets(paths, version, source, checksums[target], target)
    if include_claude_zip:
        for target in CLAUDE_TARGETS:
            if target in checksums:
                validate_claude_assets(directory, version, source, target, checksums[target])
    if mcpb_digest is not None:
        validate_mcpb_assets(directory, version, source, checksums, mcpb_digest)
    return assets


def validate_assets(
    directory: Path, version: str, source: str, digest: str, *, target: str = TARGET
) -> tuple[Path, ...]:
    return validate_asset_set(directory, version, source, {target: digest})


def claude_assets(directory: Path, version: str, target: str) -> tuple[Path, ...]:
    stem = f"harmony-{version}-claude-{target}"
    return (
        directory / f"{stem}.zip",
        directory / f"{stem}.zip.sha256",
        directory / f"{stem}-setup.md",
        directory / f"{stem}-setup.md.sha256",
        directory / f"{stem}.build.json",
    )


def claude_payload(version: str, target: str, digest: str) -> dict[str, bytes]:
    if target not in CLAUDE_TARGETS or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Claude ZIP requires a supported desktop target and native SHA-256.")
    manifest = json.loads((PROJECT_ROOT / "plugins/harmony/.claude-plugin/plugin.json").read_text(encoding="utf-8"))
    manifest.pop("mcpServers", None)
    manifest["version"] = version
    windows = target == "windows-x86_64"
    launcher = "launch.ps1" if windows else "launch.sh"
    command = "powershell.exe" if windows else "/bin/sh"
    args = (["-NoProfile", "-NonInteractive", "-File"] if windows else []) + [
        "${CLAUDE_PLUGIN_ROOT}/server/" + launcher,
        "--profile",
        "production",
        "mcp",
        "serve",
    ]
    prompt = (PROJECT_ROOT / "packaging/claude/SETUP.md").read_text(encoding="utf-8")
    for name, value in (("VERSION", version), ("TARGET", target), ("RUNTIME_SHA256", digest)):
        prompt = prompt.replace("{{" + name + "}}", value)
    config = {"mcpServers": {"harmony": {"type": "stdio", "command": command, "args": args}}}
    files = {
        ".claude-plugin/plugin.json": (json.dumps(manifest, indent=2) + "\n").encode(),
        ".mcp.json": (json.dumps(config, indent=2) + "\n").encode(),
        "README.md": prompt.encode(),
        "LICENSE": (PROJECT_ROOT / "LICENSE").read_text(encoding="utf-8").encode(),
        f"server/{launcher}": (PROJECT_ROOT / "packaging/claude" / launcher).read_text(encoding="utf-8").encode(),
    }
    if windows:
        files["server/install-runtime.ps1"] = (
            (PROJECT_ROOT / "plugins/harmony/bin/install-runtime.ps1").read_text(encoding="utf-8").encode()
        )
    else:
        files["server/install-runtime"] = (
            (PROJECT_ROOT / "plugins/harmony/bin/install-runtime").read_text(encoding="utf-8").encode()
        )
    return files


def check_claude_zip(archive: Path, files: Mapping[str, bytes]) -> None:
    with ZipFile(archive) as packed:
        members = packed.infolist()
        if len(members) != len(files) or {item.filename for item in members} != set(files):
            raise ValueError("The Claude ZIP must contain exactly the reviewed plugin files.")
        if sum(item.file_size for item in members) > 200_000_000 or len(members) > 5000:
            raise ValueError("The Claude upload exceeds the file or uncompressed size limit.")
        for item in members:
            name = item.filename
            if (
                not re.fullmatch(r"[A-Za-z0-9 _./(),-]+", name)
                or len(name) > 472
                or len(PurePosixPath(name).parts) > 12
                or any(len(part) > 255 for part in PurePosixPath(name).parts)
                or name.startswith("bin/")
                or name.endswith(".zip")
                or stat.S_IFMT(item.external_attr >> 16) == stat.S_IFLNK
                or item.flag_bits & 1
                or item.compress_type not in {ZIP_DEFLATED, ZIP_STORED}
                or item.file_size != len(files[name])
                or packed.read(item) != files[name]
            ):
                raise ValueError("The Claude ZIP layout or contents differ from the reviewed source.")
    if archive.stat().st_size > 200_000_000:
        raise ValueError("The Claude ZIP exceeds the upload size limit.")


def validate_claude_assets(directory: Path, version: str, source: str, target: str, digest: str) -> None:
    archive, checksum, prompt, prompt_checksum, metadata = claude_assets(directory, version, target)
    files = claude_payload(version, target, digest)
    check_claude_zip(archive, files)
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    prompt_digest = hashlib.sha256(files["README.md"]).hexdigest()
    expected = {
        "version": version,
        "target": target,
        "source_commit": source,
        "source_dirty": False,
        "tested_runtime_sha256": digest,
        "archive": archive.name,
        "sha256": actual,
        "prompt": prompt.name,
        "prompt_sha256": prompt_digest,
    }
    if (
        checksum.read_text() != f"{actual}  {archive.name}\n"
        or prompt.read_bytes() != files["README.md"]
        or prompt_checksum.read_text() != f"{prompt_digest}  {prompt.name}\n"
        or json.loads(metadata.read_text()) != expected
    ):
        raise ValueError("The Claude ZIP/prompt checksums or source metadata differ from the reviewed inputs.")


def pack_claude_plugin(directory: Path, output: Path, version: str, source: str, target: str, digest: str) -> Path:
    files = claude_payload(version, target, digest)
    validate_runtime_assets(runtime_assets(directory, version, target), version, source, digest, target)
    if output.resolve().is_relative_to(directory.resolve()):
        raise ValueError("Keep Claude ZIP output outside the reviewed native asset directory.")
    destinations = claude_assets(output, version, target)
    if any(path.exists() for path in destinations):
        raise ValueError("The versioned Claude ZIP/prompt already exists; choose another output directory.")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="harmony-claude-", dir=output) as temporary:
        staging = Path(temporary)
        archive, checksum, prompt, prompt_checksum, metadata = claude_assets(staging, version, target)
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as packed:
            for name, data in sorted(files.items()):
                entry = ZipInfo(name)
                entry.create_system = 3
                entry.external_attr = (stat.S_IFREG | 0o644) << 16
                packed.writestr(entry, data, compress_type=ZIP_DEFLATED)
        sha = hashlib.sha256(archive.read_bytes()).hexdigest()
        prompt_sha = hashlib.sha256(files["README.md"]).hexdigest()
        checksum.write_text(f"{sha}  {archive.name}\n", encoding="utf-8")
        prompt.write_bytes(files["README.md"])
        prompt_checksum.write_text(f"{prompt_sha}  {prompt.name}\n", encoding="utf-8")
        metadata.write_text(
            json.dumps(
                {
                    "version": version,
                    "target": target,
                    "source_commit": source,
                    "source_dirty": False,
                    "tested_runtime_sha256": digest,
                    "archive": archive.name,
                    "sha256": sha,
                    "prompt": prompt.name,
                    "prompt_sha256": prompt_sha,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        validate_claude_assets(staging, version, source, target, digest)
        published: list[Path] = []
        try:
            for src, dest in zip(claude_assets(staging, version, target), destinations, strict=True):
                os.link(src, dest)
                published.append(dest)
        except OSError:
            for dest in reversed(published):
                dest.unlink()
            raise
    return destinations[0]


def mcpb_assets(directory: Path, version: str) -> tuple[Path, ...]:
    archive = directory / f"harmony-{version}.mcpb"
    return (
        archive,
        archive.with_name(archive.name + ".sha256"),
        archive.with_suffix(".build.json"),
        directory / "harmony.mcpb",
        directory / "harmony.mcpb.sha256",
    )


def mcpb_manifest(version: str, targets: list[str]) -> dict[str, Any]:
    manifest = json.loads((PROJECT_ROOT / "packaging/mcpb/manifest.json").read_text(encoding="utf-8"))
    manifest["version"] = version
    platforms = {"macos": "darwin", "windows": "win32", "linux": "linux"}
    manifest["compatibility"] = {"platforms": sorted({platforms[target.split("-")[0]] for target in targets})}
    if "windows-x86_64" in targets:
        manifest["server"]["mcp_config"]["platform_overrides"] = {
            "win32": {"command": "${__dirname}/server/windows-x86_64/harmony.exe"}
        }
    return manifest


def mcpb_identity(version: str, source: str, checksums: Mapping[str, str], digest: str) -> dict[str, Any]:
    targets = [target for target in NATIVE_TARGETS if target in checksums]
    return {
        "version": version,
        "source_commit": source,
        "source_dirty": False,
        "targets": targets,
        "runtime_sha256": {target: checksums[target] for target in targets},
        "mcpb_cli_version": MCPB_CLI_VERSION,
        "archive": f"harmony-{version}.mcpb",
        "sha256": digest,
    }


def content_digest(stream: IO[bytes]) -> bytes:
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.digest()


def check_mcpb_files(
    archive: Path, files: Mapping[str, tuple[bytes, int | None]], *, permission_mask: int = 0o777
) -> None:
    with ZipFile(archive) as bundle:
        if set(bundle.namelist()) != set(files) or len(bundle.namelist()) != len(files):
            raise ValueError("The MCPB has missing, duplicate or unexpected payload files.")
        for name, (expected_digest, expected_mode) in files.items():
            entry = bundle.getinfo(name)
            expected_type = stat.S_IFMT(expected_mode or 0)
            allowed = {stat.S_IFLNK} if expected_type == stat.S_IFLNK else {0, stat.S_IFREG}
            if stat.S_IFMT(entry.external_attr >> 16) not in allowed:
                raise ValueError(f"The MCPB changed a payload entry type: {name}")
            with bundle.open(entry) as stream:
                if content_digest(stream) != expected_digest:
                    raise ValueError(f"The MCPB changed a payload file: {name}")
            if (
                expected_mode is not None
                and (entry.external_attr >> 16) & permission_mask != expected_mode & permission_mask
            ):
                raise ValueError(f"The MCPB changed native file permissions: {name}")


def validate_mcpb_assets(directory: Path, version: str, source: str, checksums: Mapping[str, str], digest: str) -> None:
    archive, checksum, identity, alias, alias_checksum = mcpb_assets(directory, version)
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("The MCPB differs from the owner-approved checksum.")
    if checksum.read_text(encoding="utf-8") != f"{digest}  {archive.name}\n":
        raise ValueError("The MCPB checksum sidecar differs from the reviewed bundle.")
    if json.loads(identity.read_text(encoding="utf-8")) != mcpb_identity(version, source, checksums, digest):
        raise ValueError("The MCPB build manifest differs from the selected native source/targets/checksums.")
    with alias.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("The stable MCPB alias differs from the reviewed bundle.")
    if alias_checksum.read_text(encoding="utf-8") != f"{digest}  {alias.name}\n":
        raise ValueError("The stable MCPB checksum differs from the reviewed bundle.")
    targets = [target for target in NATIVE_TARGETS if target in checksums]
    manifest = (json.dumps(mcpb_manifest(version, targets), indent=2) + "\n").encode()
    files: dict[str, tuple[bytes, int | None]] = {"manifest.json": (hashlib.sha256(manifest).digest(), 0o644)}
    files["LICENSE"] = (hashlib.sha256((PROJECT_ROOT / "LICENSE").read_bytes()).digest(), 0o644)
    for name, mode in (("bin/harmony", 0o755), ("SETUP.md", 0o644)):
        files[name] = (hashlib.sha256((PROJECT_ROOT / "packaging/mcpb" / name).read_bytes()).digest(), mode)
    for target in targets:
        native, _, _ = runtime_assets(directory, version, target)
        stem = f"harmony-{version}-{target}/"
        if archive_extension(target) == ".zip":
            with ZipFile(native) as packed:
                for member in packed.infolist():
                    if not member.is_dir():
                        with packed.open(member) as stream:
                            files[f"server/{target}/" + member.filename.removeprefix(stem)] = (
                                content_digest(stream),
                                None,
                            )
        else:
            with tarfile.open(native, "r:gz") as packed:
                for member in packed.getmembers():
                    if member.isdir():
                        continue
                    name = f"server/{target}/" + member.name.removeprefix(stem)
                    if member.issym():
                        link = PurePosixPath(member.linkname)
                        resolved = PurePosixPath(posixpath.normpath(str(PurePosixPath(member.name).parent / link)))
                        if link.is_absolute() or "\\" in member.linkname or resolved.parts[:1] != (stem.rstrip("/"),):
                            raise ValueError("Native symlinks must remain inside their runtime directory.")
                        files[name] = (
                            hashlib.sha256(os.fsencode(member.linkname)).digest(),
                            stat.S_IFLNK | member.mode,
                        )
                        continue
                    if not (member.isfile() or member.islnk()):
                        raise ValueError("MCPB native inputs cannot contain special files.")
                    stream = packed.extractfile(member)
                    if stream is None:
                        raise ValueError("A native payload file is unavailable.")
                    with stream:
                        files[f"server/{target}/" + member.name.removeprefix(stem)] = (
                            content_digest(stream),
                            member.mode,
                        )
    check_mcpb_files(archive, files, permission_mask=0o111)


def pack_mcpb(directory: Path, output: Path, version: str, source: str, checksums: Mapping[str, str]) -> Path:
    if os.name == "nt":
        raise ValueError("Pack MCPB on macOS or Linux to preserve native Unix executable modes.")
    validate_asset_set(directory, version, source, checksums)
    output = output.resolve()
    if output.is_relative_to(directory.resolve()):
        raise ValueError("Keep MCPB output outside the reviewed native asset directory.")
    archive, checksum, manifest_file, alias, alias_checksum = mcpb_assets(output, version)
    if any(path.exists() for path in mcpb_assets(output, version)):
        raise ValueError("The versioned MCPB/checksum/manifest already exists; choose another output directory.")
    targets = [target for target in NATIVE_TARGETS if target in checksums]
    template = PROJECT_ROOT / "packaging/mcpb"
    tool_package = json.loads((template / "package.json").read_text(encoding="utf-8"))
    tool_lock = json.loads((template / "package-lock.json").read_text(encoding="utf-8"))
    if (
        tool_package.get("dependencies", {}).get("@anthropic-ai/mcpb") != MCPB_CLI_VERSION
        or tool_lock.get("packages", {}).get("node_modules/@anthropic-ai/mcpb", {}).get("version") != MCPB_CLI_VERSION
    ):
        raise ValueError("The MCPB build package and lock must match the reviewed CLI version.")
    manifest = mcpb_manifest(version, targets)
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="harmony-mcpb-", dir=output) as temporary:
        staging = Path(temporary)
        payload = staging / "payload"
        (payload / "bin").mkdir(parents=True)
        shutil.copy2(template / "bin/harmony", payload / "bin/harmony")
        shutil.copy2(template / "SETUP.md", payload / "SETUP.md")
        shutil.copy2(PROJECT_ROOT / "LICENSE", payload / "LICENSE")
        (payload / "bin/harmony").chmod(0o755)
        (payload / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        for target in targets:
            native, _, _ = runtime_assets(directory, version, target)
            extracted = staging / target
            if archive_extension(target) == ".zip":
                with ZipFile(native) as packed:
                    packed.extractall(extracted)
            else:
                with tarfile.open(native, "r:gz") as packed:
                    packed.extractall(extracted, filter="data")
            runtime = extracted / f"harmony-{version}-{target}"
            for path in runtime.rglob("*"):
                if path.is_symlink():
                    try:
                        resolved = path.resolve(strict=True)
                    except (OSError, RuntimeError) as error:
                        raise ValueError("Native symlinks must resolve inside their runtime directory.") from error
                    if not resolved.is_relative_to(runtime):
                        raise ValueError("Native symlinks must remain inside their runtime directory.")
            check_runtime_layout(runtime)
            executable = runtime / ("harmony.exe" if target.startswith("windows-") else "harmony")
            if not executable.is_file() or (
                not target.startswith("windows-") and not executable.stat().st_mode & 0o111
            ):
                raise ValueError("The native runtime is missing its executable or Unix execute permission.")
            (payload / "server").mkdir(exist_ok=True)
            shutil.move(runtime, payload / "server" / target)
        packed = staging / archive.name
        npm = shutil.which("npm")
        if npm is None:
            raise ValueError("Install Node.js/npm on the build machine to run the pinned MCPB CLI.")
        tools = staging / "build-tools"
        tools.mkdir()
        for name in ("package.json", "package-lock.json"):
            shutil.copy2(template / name, tools / name)
        subprocess.run(
            [npm, "ci", "--prefix", str(tools), "--ignore-scripts", "--no-audit", "--no-fund"],
            check=True,
            timeout=300,
        )
        files: dict[str, tuple[bytes, int | None]] = {}
        links: dict[str, tuple[bytes, int]] = {}
        for path in payload.rglob("*"):
            if path.is_symlink():
                links[path.relative_to(payload).as_posix()] = (os.fsencode(os.readlink(path)), path.lstat().st_mode)
            elif path.is_file():
                with path.open("rb") as stream:
                    files[path.relative_to(payload).as_posix()] = (
                        hashlib.file_digest(stream, "sha256").digest(),
                        path.stat().st_mode & 0o777,
                    )
        # The packer dereferences links; append their Unix ZIP entries after packing regular files.
        for name in links:
            (payload / name).unlink()
        subprocess.run(
            [
                str(tools / "node_modules/.bin/mcpb"),
                "pack",
                str(payload),
                str(packed),
            ],
            check=True,
            timeout=300,
        )
        check_mcpb_files(packed, files)
        if links:
            with ZipFile(packed, "a", compression=ZIP_STORED) as bundle:
                for name, (data, mode) in links.items():
                    entry = ZipInfo(name)
                    entry.create_system = 3
                    entry.external_attr = mode << 16
                    bundle.writestr(entry, data)
                    files[name] = (hashlib.sha256(data).digest(), mode)
            check_mcpb_files(packed, files)
        with packed.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        staged_checksum = staging / checksum.name
        staged_checksum.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
        staged_manifest = staging / manifest_file.name
        staged_manifest.write_text(
            json.dumps(mcpb_identity(version, source, checksums, digest), indent=2) + "\n",
            encoding="utf-8",
        )
        staged_alias = staging / alias.name
        os.link(packed, staged_alias)
        staged_alias_checksum = staging / alias_checksum.name
        staged_alias_checksum.write_text(f"{digest}  {alias.name}\n", encoding="utf-8")
        published: list[Path] = []
        try:
            for src, dest in (
                (packed, archive),
                (staged_checksum, checksum),
                (staged_manifest, manifest_file),
                (staged_alias, alias),
                (staged_alias_checksum, alias_checksum),
            ):
                os.link(src, dest)
                published.append(dest)
        except OSError:
            for dest in reversed(published):
                dest.unlink()
            raise
    return archive


def github(path: str, *, payload: dict[str, Any] | None = None, missing_ok: bool = False, method: str = "POST") -> Any:
    arguments = ["gh", "api", path]
    if payload is not None:
        arguments.extend(["--method", method, "--input", "-"])
    result = subprocess.run(
        arguments,
        input=None if payload is None else json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode:
        if missing_ok and "(HTTP 404)" in result.stderr:
            return None
        raise ValueError("GitHub request failed; verify repository permissions and release state.")
    return json.loads(result.stdout)


def publish_verified_release(
    expected: Mapping[str, tuple[int, str]], prefix: str, source: str, tag: str, release_id: int
) -> None:
    uploaded = github(f"{prefix}/releases/{release_id}")
    actual = {
        item["name"]: (item["size"], item.get("digest"))
        for item in uploaded["assets"]
        if item.get("state") == "uploaded"
    }
    if (
        len(uploaded["assets"]) != len(expected)
        or actual != expected
        or uploaded.get("draft") is not True
        or uploaded.get("tag_name") != tag
    ):
        raise ValueError("Uploaded assets differ from the reviewed files; the release remains a draft.")
    reference = github(f"{prefix}/git/ref/tags/{tag}")
    if reference.get("object", {}).get("type") != "commit" or reference.get("object", {}).get("sha") != source:
        raise ValueError("The release tag no longer identifies the reviewed source; the release remains a draft.")
    github(f"{prefix}/releases/{release_id}", payload={"draft": False, "make_latest": "true"}, method="PATCH")


def deliver(
    directory: Path,
    version: str,
    source: str,
    run_id: str,
    tag: str,
    digest: str | None,
    repository: str,
    branch: str,
    *,
    publish: bool = False,
    release_id: int | None = None,
    runtime_checksums: Mapping[str, str] | None = None,
    mcpb_digest: str | None = None,
    include_claude_zip: bool = False,
) -> tuple[Path, ...]:
    if release_id is not None and (publish or release_id <= 0):
        raise ValueError("Supply a positive draft release ID without --publish.")
    if runtime_checksums is None:
        if digest is None:
            raise ValueError("Supply a reviewed archive checksum or an explicit runtime checksum set.")
        checksums = {TARGET: digest}
    else:
        if digest is not None:
            raise ValueError("Choose the Linux archive checksum or the runtime checksum set, not both.")
        checksums = dict(runtime_checksums)
    if not checksums:
        raise ValueError("Select at least one reviewed native runtime.")
    for target, checksum in checksums.items():
        validate_request(version, target, source, run_id, tag, checksum)
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repository):
        raise ValueError("Supply the GitHub owner/repository name.")
    if mcpb_digest is not None:
        validate_request(version, next(iter(checksums)), source, run_id, tag, mcpb_digest)
    if (publish or release_id is not None) and (
        not set(CLAUDE_TARGETS).issubset(checksums) or mcpb_digest is None or not include_claude_zip
    ):
        raise ValueError("Publishing latest requires all four desktop runtimes, Claude ZIPs, and the MCPB.")
    source_version(PROJECT_ROOT, version)
    if source_identity(PROJECT_ROOT, source) != (source, False):
        raise ValueError("Release validation requires an unchanged checkout of the reviewed source.")
    assets = validate_asset_set(
        directory, version, source, checksums, mcpb_digest=mcpb_digest, include_claude_zip=include_claude_zip
    )
    if mcpb_digest is not None:
        wrapper = json.loads((PROJECT_ROOT / "plugins/harmony/.claude-plugin/plugin.json").read_text(encoding="utf-8"))
        url = f"https://github.com/{repository}/releases/latest/download/harmony.mcpb"
        if wrapper.get("version") != version or wrapper.get("name") != "harmony" or wrapper.get("mcpServers") != url:
            raise ValueError("The Claude wrapper must reference this repository's stable latest MCPB URL.")
    expected = {
        path.name: (path.stat().st_size, "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()) for path in assets
    }
    for target, checksum in checksums.items():
        if expected[runtime_assets(directory, version, target)[0].name][1] != "sha256:" + checksum:
            raise ValueError("An archive changed after validation; nothing was published.")
    if mcpb_digest is not None:
        bundle, _, _, alias, _ = mcpb_assets(directory, version)
        if any(expected[path.name][1] != "sha256:" + mcpb_digest for path in (bundle, alias)):
            raise ValueError("The MCPB changed after validation; nothing was published.")
    prefix = f"repos/{repository}"
    run = github(f"{prefix}/actions/runs/{run_id}")
    validate_run(run, repository, branch, source, run_id)
    if release_id is not None:
        publish_verified_release(expected, prefix, source, tag, release_id)
        return assets
    for path in (f"{prefix}/releases/tags/{tag}", f"{prefix}/git/ref/tags/{tag}"):
        if github(path, missing_ok=True) is not None:
            raise ValueError("The release/tag already exists; existing versions are never overwritten.")
    if not publish:
        return assets
    github(f"{prefix}/git/refs", payload={"ref": f"refs/tags/{tag}", "sha": source})
    release = github(
        f"{prefix}/releases",
        payload={
            "tag_name": tag,
            "target_commitish": source,
            "name": f"Harmony {version}",
            "draft": True,
            "prerelease": False,
            "body": f"Native runtimes{' and MCPB' if mcpb_digest else ''}.\n\nSource: `{source}`\nBuild run: {run_id}\n\nArchive SHA-256:\n"
            + "\n".join(
                f"- `{runtime_assets(directory, version, target)[0].name}`: `{checksums[target]}`"
                for target in NATIVE_TARGETS
                if target in checksums
            )
            + (f"\n- `harmony-{version}.mcpb`: `{mcpb_digest}`" if mcpb_digest else "")
            + (
                "\n\nClaude Desktop: ZIP plugins and setup prompts are included for the selected desktop targets. Standard Desktop can alternatively use the MCPB when included."
                if include_claude_zip
                else ""
            ),
        },
    )
    subprocess.run(
        ["gh", "release", "upload", tag, "--repo", repository, *(str(path.resolve()) for path in assets)],
        check=True,
        timeout=300,
    )
    publish_verified_release(expected, prefix, source, tag, release["id"])
    return assets


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--tag", required=True)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--archive-sha256", help="Reviewed Linux x86_64 archive SHA-256")
    selection.add_argument(
        "--runtime-sha256",
        action="append",
        metavar="TARGET=SHA256",
        help="Reviewed runtime checksum; repeat for each selected target",
    )
    parser.add_argument("--mcpb-sha256", help="Also include this reviewed MCPB and its sidecars")
    parser.add_argument(
        "--include-claude-zip", action="store_true", help="Include the reviewed desktop ZIP plugins and setup prompts"
    )
    parser.add_argument("--repository", required=True)
    parser.add_argument("--default-branch", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--publish", action="store_true", help="Create the tag and publish after validation; default is read-only"
    )
    mode.add_argument("--release-id", type=int, help="Verify an existing draft release and publish it")
    args = parser.parse_args()
    checksums = None
    if args.runtime_sha256 is not None:
        checksums = {}
        for entry in args.runtime_sha256:
            target, separator, digest = entry.partition("=")
            if not separator or target in checksums:
                parser.error("Each runtime checksum requires a unique TARGET=SHA256 entry.")
            checksums[target] = digest
    try:
        assets = deliver(
            args.directory,
            args.version,
            args.source_commit,
            args.run_id,
            args.tag,
            args.archive_sha256,
            args.repository,
            args.default_branch,
            publish=args.publish,
            release_id=args.release_id,
            runtime_checksums=checksums,
            mcpb_digest=args.mcpb_sha256,
            include_claude_zip=args.include_claude_zip,
        )
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError, BadZipFile) as error:
        parser.exit(1, f"Release delivery failed: {error}\n")
    print(
        ("Published" if args.publish or args.release_id is not None else "Validated without publishing")
        + ": "
        + ", ".join(path.name for path in assets)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
