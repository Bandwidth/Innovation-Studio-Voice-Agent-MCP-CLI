"""Native archive round trips preserve runtime layout and downloadable checksums."""

import hashlib
import importlib.util
import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts/build_artifacts.py"
sys.path.insert(0, str(SCRIPT.parent))
release = importlib.import_module("release_artifacts")
spec = importlib.util.spec_from_file_location("harmony_archive_build", SCRIPT)
assert spec is not None and spec.loader is not None
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


def runtime(tmp_path, target):
    bundle = tmp_path / f"harmony-0.1.0-{target}"
    bundle.mkdir()
    executable = bundle / ("harmony.exe" if target.startswith("windows") else "harmony")
    executable.write_bytes(b"runtime fixture")
    executable.chmod(0o755)
    (bundle / "_internal").mkdir()
    (bundle / "_internal/contracts.json").write_text('{"fixture": true}')
    metadata = bundle / "_internal/harmony_client/_build.json"
    metadata.parent.mkdir()
    metadata.write_text(
        json.dumps(
            {
                "version": "0.1.0",
                "target": target,
                "source_commit": "a" * 40,
                "source_dirty": False,
            }
        )
    )
    return bundle, executable


@pytest.mark.parametrize("target", ["macos-arm64", "macos-x86_64", "windows-x86_64", "linux-x86_64", "linux-arm64"])
def test_platform_archives_extract_complete_runtime_and_exact_checksum(tmp_path, monkeypatch, target):
    bundle, executable = runtime(tmp_path, target)
    checked = []

    def check(restored, version):
        assert restored.name == bundle.name and version == "0.1.0"
        assert (restored / executable.name).read_bytes() == executable.read_bytes()
        assert (restored / "_internal/contracts.json").read_text() == '{"fixture": true}'
        if not target.startswith("windows") and os.name != "nt":
            assert (restored / executable.name).stat().st_mode & stat.S_IXUSR
        checked.append(restored)

    monkeypatch.setattr(build, "check_runtime", check)
    archive = build.archive_runtime(bundle, "0.1.0", target)
    assert checked and archive.name == bundle.name + (".zip" if target.startswith("windows") else ".tar.gz")
    checksum = archive.with_name(archive.name + ".sha256")
    assert checksum.read_text() == f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n"
    manifest = json.loads(bundle.with_name(bundle.name + ".build.json").read_text())
    assert manifest == {
        "version": "0.1.0",
        "target": target,
        "source_commit": "a" * 40,
        "source_dirty": False,
        "runtime_version": f"0.1.0+{'a' * 12}.{target}",
        "archive": archive.name,
        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    }
    reviewed = tmp_path / "reviewed"
    reviewed.mkdir()
    assets = (archive, checksum, bundle.with_name(bundle.name + ".build.json"))
    for path in assets:
        shutil.copy2(path, reviewed / path.name)
    assert release.validate_assets(reviewed, "0.1.0", "a" * 40, manifest["sha256"], target=target) == tuple(
        reviewed / path.name for path in assets
    )
    assert executable.exists() and not list(tmp_path.glob("harmony-archive-*"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX tar preserves native executable links")
@pytest.mark.parametrize("target", ["macos-arm64", "linux-x86_64", "linux-arm64"])
def test_posix_archive_preserves_relative_runtime_symlinks(tmp_path, monkeypatch, target):
    bundle, executable = runtime(tmp_path, target)
    (bundle / "_internal/runtime-link").symlink_to("../harmony")

    def check(restored, version):
        link = restored / "_internal/runtime-link"
        assert link.is_symlink() and link.read_bytes() == executable.read_bytes()

    monkeypatch.setattr(build, "check_runtime", check)
    build.archive_runtime(bundle, "0.1.0", target)


@pytest.mark.parametrize("target", ["linux-arm64", "linux-x86_64"])
def test_linux_target_is_not_cross_compiled_on_macos(tmp_path, monkeypatch, target):
    monkeypatch.setattr(build, "project_version", lambda *args: "0.1.0")
    monkeypatch.setattr(build.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(build.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(
        build.subprocess, "run", lambda *args, **kwargs: pytest.fail("A Linux build needs Linux Python.")
    )
    with pytest.raises(ValueError, match="build machine"):
        build.build_artifacts(tmp_path, "0.1.0", requested_target=target)


@pytest.mark.parametrize("existing", ["archive", "checksum", "manifest"])
def test_existing_archive_or_checksum_is_preserved(tmp_path, monkeypatch, existing):
    bundle, _ = runtime(tmp_path, "macos-arm64")
    archive = bundle.with_name(bundle.name + ".tar.gz")
    path = {
        "archive": archive,
        "checksum": archive.with_name(archive.name + ".sha256"),
        "manifest": bundle.with_name(bundle.name + ".build.json"),
    }[existing]
    path.write_bytes(b"existing artifact")
    monkeypatch.setattr(
        build,
        "check_runtime",
        lambda *a: pytest.fail("Existing outputs must not be replaced."),
    )
    with pytest.raises(ValueError, match="already exists"):
        build.archive_runtime(bundle, "0.1.0", "macos-arm64")
    assert path.read_bytes() == b"existing artifact"


def test_failed_extracted_runtime_check_does_not_publish_archive(tmp_path, monkeypatch):
    bundle, executable = runtime(tmp_path, "macos-arm64")

    def fail(*args):
        raise ValueError("Archive runtime did not pass verification.")

    monkeypatch.setattr(build, "check_runtime", fail)
    with pytest.raises(ValueError, match="did not pass"):
        build.archive_runtime(bundle, "0.1.0", "macos-arm64")
    assert executable.exists() and list(tmp_path.iterdir()) == [bundle]


@pytest.mark.parametrize("target", ["windows-arm64", "macos-x86_64"])
def test_mismatched_bundle_target_is_rejected(tmp_path, monkeypatch, target):
    bundle, _ = runtime(tmp_path, "macos-arm64")
    monkeypatch.setattr(
        build,
        "check_runtime",
        lambda *a: pytest.fail("Mismatched archives must not be checked."),
    )
    with pytest.raises(ValueError, match="must match"):
        build.archive_runtime(bundle, "0.1.0", target)


def test_expected_target_checks_host_before_freezing(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "project_version", lambda *args: "0.1.0")
    monkeypatch.setattr(build.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(build.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(
        build.subprocess,
        "run",
        lambda *a, **kw: pytest.fail("Cross-compilation must not start."),
    )
    with pytest.raises(ValueError, match="build machine"):
        build.build_artifacts(tmp_path, "0.1.0", requested_target="macos-x86_64", archive=True)


@pytest.mark.skipif(os.name == "nt", reason="Fixture requires creating a symbolic link")
def test_windows_archive_refuses_links_instead_of_losing_their_semantics(tmp_path):
    bundle, _ = runtime(tmp_path, "windows-x86_64")
    (bundle / "link").symlink_to("harmony.exe")
    with pytest.raises(ValueError, match="symbolic links"):
        build.archive_runtime(bundle, "0.1.0", "windows-x86_64")
    assert list(tmp_path.iterdir()) == [bundle]
