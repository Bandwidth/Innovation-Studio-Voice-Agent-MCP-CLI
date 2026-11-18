"""Shared package version and optional frozen-runtime build identity."""

import json
import re
import sys
from collections.abc import Mapping
from importlib.metadata import version
from importlib.resources import files


def stamped_version(build: Mapping[str, object]) -> str:
    if set(build) != {"version", "target", "source_commit", "source_dirty"}:
        raise ValueError("Invalid native build identity fields.")
    package_version = build["version"]
    target = build["target"]
    commit = build["source_commit"]
    dirty = build["source_dirty"]
    if (
        not isinstance(package_version, str)
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+-]*", package_version) is None
        or not isinstance(target, str)
        or target not in {"macos-arm64", "macos-x86_64", "windows-x86_64", "linux-arm64", "linux-x86_64"}
        or (
            commit is not None
            and (not isinstance(commit, str) or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit) is None)
        )
        or (dirty is not None and not isinstance(dirty, bool))
    ):
        raise ValueError("Invalid native build identity values.")
    source = commit[:12] if isinstance(commit, str) else "unstamped"
    suffix = ".dirty" if dirty else ""
    separator = "." if "+" in package_version else "+"
    return f"{package_version}{separator}{source}.{target}{suffix}"


def runtime_version() -> str:
    package_version = version("innovation-studio-voice-agent-mcp-cli")
    if not getattr(sys, "frozen", False):
        return package_version
    build = json.loads(files("harmony_client").joinpath("_build.json").read_text(encoding="utf-8"))
    if not isinstance(build, dict) or build.get("version") != package_version:
        raise ValueError("Native build identity does not match package metadata.")
    return stamped_version(build)
