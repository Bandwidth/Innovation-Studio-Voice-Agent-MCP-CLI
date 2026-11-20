"""Native build version/platform boundaries and isolation from local credentials."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts/build_artifacts.py"
spec = importlib.util.spec_from_file_location("harmony_build_artifacts", SCRIPT)
assert spec is not None and spec.loader is not None
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
build_info = importlib.import_module("harmony_client.build_info")


@pytest.mark.skipif(os.name == "nt", reason="The dependency installation harness uses POSIX shell functions")
@pytest.mark.parametrize("target", ["macos-x86_64", "macos-arm64", "windows-x86_64", "linux-x86_64"])
def test_native_install_uses_static_openssl_only_for_intel_mac(tmp_path, monkeypatch, target):
    workflow = (SCRIPT.parents[1] / ".github/workflows/release.yml").read_text()
    native = workflow.split("\n  native:\n", 1)[1].split("\n  mcpb:\n", 1)[0]
    step = native.split("      - name: Install locked dependencies from PyPI\n", 1)[1].split("      - name:", 1)[0]
    command = step.split("        run: ", 1)[1]
    command = textwrap.dedent(command[2:]) if command.startswith("|\n") else command.strip()
    for name in ("OPENSSL_STATIC", "OPENSSL_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("RELEASE_TARGET", target)
    monkeypatch.setenv("TEST_PYTHON", sys.executable)
    monkeypatch.setenv("TEST_OPENSSL", str(tmp_path / "OpenSSL prefix"))
    stub = """
uv() {
    "$TEST_PYTHON" -c 'import json, os, sys; print(json.dumps({"args": sys.argv[1:], "static": os.getenv("OPENSSL_STATIC"), "prefix": os.getenv("OPENSSL_DIR")}))' "$@"
}
brew() { printf '%s\\n' "$TEST_OPENSSL"; }
"""
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run([bash, "-e", "-c", stub + command], check=True, capture_output=True, text=True)
    invocation = json.loads(result.stdout)
    assert invocation["args"][:3] == ["sync", "--frozen", "--all-groups"]
    if target == "macos-x86_64":
        assert invocation["static"] == "1" and invocation["prefix"] == str(tmp_path / "OpenSSL prefix")
        assert "--no-cache" in invocation["args"]
        assert invocation["args"][invocation["args"].index("--no-binary-package") + 1] == "cryptography"
    else:
        assert invocation["static"] is None and invocation["prefix"] is None
        assert "--no-binary-package" not in invocation["args"]


@pytest.mark.parametrize(
    "system,machine,expected",
    [
        ("Darwin", "arm64", "macos-arm64"),
        ("Darwin", "x86_64", "macos-x86_64"),
        ("Windows", "AMD64", "windows-x86_64"),
        ("Linux", "x86_64", "linux-x86_64"),
        ("Linux", "aarch64", "linux-arm64"),
        ("Linux", "arm64", "linux-arm64"),
    ],
)
def test_matching_native_target_names(system, machine, expected):
    assert build.target_name(system, machine) == expected


@pytest.mark.parametrize(
    "system,machine", [("Linux", "ppc64le"), ("Windows", "ARM64"), ("Darwin", "ppc"), ("FreeBSD", "amd64")]
)
def test_unplanned_targets_are_rejected(system, machine):
    with pytest.raises(ValueError, match="matching Python"):
        build.target_name(system, machine)


def project(tmp_path, version="0.1.0"):
    (tmp_path / "pyproject.toml").write_text(f'[project]\nname = "harmony-fixture"\nversion = "{version}"\n')
    return tmp_path


def test_release_version_uses_both_source_and_installed_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "installed_version", lambda name: "0.1.0")
    root = project(tmp_path)
    assert build.project_version(root) == "0.1.0"
    assert build.project_version(root, "0.1.0") == "0.1.0"
    with pytest.raises(ValueError, match="--version must match"):
        build.project_version(root, "0.2.0")
    monkeypatch.setattr(build, "installed_version", lambda name: "0.0.9")
    with pytest.raises(ValueError, match="Installed package metadata"):
        build.project_version(root)


@pytest.mark.parametrize("version", ["../old", "1/2", "..", "", "0.1.0 evil"])
def test_version_cannot_escape_artifact_directory(tmp_path, version):
    with pytest.raises(ValueError, match="artifact name"):
        build.project_version(project(tmp_path, version))


def test_runtime_checks_do_not_inherit_profile_python_or_registry_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("UV_INDEX_PYPI_PASSWORD", "private-registry-value")
    monkeypatch.setenv("PYTHONPATH", "/source/checkout")
    monkeypatch.setenv("PYTHONHOME", "/existing/python")
    monkeypatch.setenv("HARMONY_PROFILE", "production")
    environment = build.clean_environment(tmp_path)
    assert environment["HOME"] == environment["USERPROFILE"] == str(tmp_path)
    assert environment["APPDATA"] == str(tmp_path / "AppData/Roaming")
    assert environment["LOCALAPPDATA"] == str(tmp_path / "AppData/Local")
    if sys.platform == "win32":
        assert Path(environment["APPDATA"]).is_dir() and Path(environment["LOCALAPPDATA"]).is_dir()
    assert all(not name.startswith(("UV_", "PYTHON", "HARMONY_")) for name in environment)
    assert "private-registry-value" not in environment.values()


def test_existing_versioned_runtime_is_preserved_without_running_freezer(tmp_path, monkeypatch):
    root = project(tmp_path)
    destination = root / "output/harmony-0.1.0-macos-arm64"
    destination.mkdir(parents=True)
    existing = destination / "keep.txt"
    existing.write_text("existing runtime")
    monkeypatch.setattr(build, "PROJECT_ROOT", root)
    monkeypatch.setattr(build, "installed_version", lambda name: "0.1.0")
    monkeypatch.setattr(build.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(build.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(
        build.subprocess, "run", lambda *a, **kw: pytest.fail("Existing artifacts must not be replaced.")
    )
    with pytest.raises(ValueError, match="already exists"):
        build.build_artifacts(root / "output")
    assert existing.read_text() == "existing runtime" and not (root / "build").exists()


def test_bundle_verification_rejects_local_files_before_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(build.subprocess, "run", lambda *a, **kw: pytest.fail("An unsafe artifact must not execute."))
    filenames = [
        ".env",
        ".mcpb-cache/cached-server",
        "node_modules/example/index.js",
        "markdown/notes.md",
        "sample.dist-info/direct_url.json",
        ".aws/credentials",
        ".bandwidth/component.yaml",
        "catalog-info.yaml",
        "tests/live-tests/runs/response.json",
        "harmony_client/contracts/contract-reference.json",
    ]
    for index, filename in enumerate(filenames):
        bundle = tmp_path / str(index)
        target = bundle / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("private fixture")
        with pytest.raises(ValueError, match="local configuration"):
            build.check_runtime(bundle, "0.1.0")
        with pytest.raises(ValueError, match="local configuration"):
            build.check_public_paths([f"source-package/{filename}"])
    build.check_public_paths(
        [
            "src/harmony_client/api/catalog.py",
            "tests/live-tests/fixtures/complete-agent.json",
            "docs/agent-definition.md",
            "licenses/PyInstaller/COPYING.txt",
        ]
    )


def test_native_verification_rejects_missing_notices_before_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(
        build.subprocess, "run", lambda *a, **kw: pytest.fail("An incomplete artifact must not execute.")
    )
    with pytest.raises(ValueError, match="native license material"):
        build.check_runtime(tmp_path, "0.1.0")


def test_source_identity_validates_ci_commit_and_preserves_unknown_state(tmp_path, monkeypatch):
    commit = "a" * 40

    def git(arguments, **kwargs):
        return commit if "rev-parse" in arguments else " M source.py\n"

    monkeypatch.setattr(build.subprocess, "check_output", git)
    assert build.source_identity(tmp_path, commit) == (commit, True)
    with pytest.raises(ValueError, match="does not match"):
        build.source_identity(tmp_path, "b" * 40)
    with pytest.raises(ValueError, match="full hexadecimal"):
        build.source_identity(tmp_path, "invalid")

    def unavailable(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(build.subprocess, "check_output", unavailable)
    assert build.source_identity(tmp_path, commit) == (commit, None)
    assert build.source_identity(tmp_path) == (None, None)


def test_runtime_version_uses_native_stamp_and_keeps_source_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(build_info, "version", lambda _: "0.1.0")
    monkeypatch.setattr(build_info, "files", lambda _: tmp_path)
    monkeypatch.setattr(build_info.sys, "frozen", False, raising=False)
    assert build_info.runtime_version() == "0.1.0"
    identity = {"version": "0.1.0", "target": "linux-x86_64", "source_commit": "a" * 40, "source_dirty": False}
    monkeypatch.setattr(build_info.sys, "frozen", True)
    stamp = tmp_path / "_build.json"
    for changes, expected in [
        ({}, f"0.1.0+{'a' * 12}.linux-x86_64"),
        ({"source_dirty": True}, f"0.1.0+{'a' * 12}.linux-x86_64.dirty"),
        ({"source_commit": None, "source_dirty": None}, "0.1.0+unstamped.linux-x86_64"),
    ]:
        stamp.write_text(json.dumps(identity | changes))
        assert build_info.runtime_version() == expected
    for changes in [{"version": "0.2.0"}, {"source_commit": "bad"}, {"private_path": "/private/build"}]:
        stamp.write_text(json.dumps(identity | changes))
        with pytest.raises(ValueError):
            build_info.runtime_version()
