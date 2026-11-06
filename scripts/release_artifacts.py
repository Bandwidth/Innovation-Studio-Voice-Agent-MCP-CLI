"""Validate native runtime artifacts and explicitly promote reviewed Linux releases."""

import argparse
import hashlib
import json
import re
import stat
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import BadZipFile, ZipFile

from build_artifacts import NATIVE_TARGETS, archive_extension, check_public_paths, source_identity, source_version

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from harmony_client.build_info import stamped_version

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGET = "linux-x86_64"


def validate_request(version: str, target: str, source: str, run_id: str, tag: str, digest: str) -> None:
    if target not in NATIVE_TARGETS:
        raise ValueError("Select a supported native runtime target.")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", source):
        raise ValueError("Supply the full reviewed source commit.")
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Supply a positive reviewed build run ID.")
    if tag != f"v{version}":
        raise ValueError("The release tag must be v followed by the project version.")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Supply the reviewed archive's SHA-256 checksum.")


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
        check_archive_paths([member.name for member in packed.getmembers()], stem)
        member = packed.getmember(stamp_path)
        if not member.isfile() or member.size > 16384:
            raise ValueError("The archived build identity must be a small regular file.")
        stamp = packed.extractfile(member)
        if stamp is None:
            raise ValueError("The archived build identity is unavailable.")
        with stamp:
            return json.load(stamp)


def validate_assets(
    directory: Path, version: str, source: str, digest: str, *, target: str = TARGET
) -> tuple[Path, ...]:
    stem = f"harmony-{version}-{target}"
    archive = directory / f"{stem}{archive_extension(target)}"
    checksum = directory / f"{archive.name}.sha256"
    manifest_file = directory / f"{stem}.build.json"
    assets = (archive, checksum, manifest_file)
    if set(directory.iterdir()) != set(assets) or any(path.is_symlink() or not path.is_file() for path in assets):
        raise ValueError("The candidate directory must contain exactly the archive, checksum and build manifest.")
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
    return assets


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


def publish_verified_release(assets: tuple[Path, ...], prefix: str, source: str, tag: str, release_id: int) -> None:
    uploaded = github(f"{prefix}/releases/{release_id}")
    expected = {
        path.name: (path.stat().st_size, "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()) for path in assets
    }
    actual = {
        item["name"]: (item["size"], item.get("digest"))
        for item in uploaded["assets"]
        if item.get("state") == "uploaded"
    }
    if (
        len(uploaded["assets"]) != len(assets)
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
    digest: str,
    repository: str,
    branch: str,
    *,
    publish: bool = False,
    release_id: int | None = None,
) -> tuple[Path, ...]:
    if release_id is not None and (publish or release_id <= 0):
        raise ValueError("Supply a positive draft release ID without --publish.")
    validate_request(version, TARGET, source, run_id, tag, digest)
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repository):
        raise ValueError("Supply the GitHub owner/repository name.")
    source_version(PROJECT_ROOT, version)
    if source_identity(PROJECT_ROOT, source) != (source, False):
        raise ValueError("Release validation requires an unchanged checkout of the reviewed source.")
    assets = validate_assets(directory, version, source, digest)
    prefix = f"repos/{repository}"
    run = github(f"{prefix}/actions/runs/{run_id}")
    validate_run(run, repository, branch, source, run_id)
    if release_id is not None:
        publish_verified_release(assets, prefix, source, tag, release_id)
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
            "body": f"Linux x86_64 runtime.\n\nSource: `{source}`\nBuild run: {run_id}\nArchive SHA-256: `{digest}`",
        },
    )
    subprocess.run(
        ["gh", "release", "upload", tag, "--repo", repository, *(str(path.resolve()) for path in assets)],
        check=True,
        timeout=300,
    )
    publish_verified_release(assets, prefix, source, tag, release["id"])
    return assets


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--archive-sha256", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--default-branch", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--publish", action="store_true", help="Create the tag and publish after validation; default is read-only"
    )
    mode.add_argument("--release-id", type=int, help="Verify an existing draft release and publish it")
    args = parser.parse_args()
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
