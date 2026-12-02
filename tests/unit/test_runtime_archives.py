"""Native archive round trips preserve runtime layout and downloadable checksums."""

import hashlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile, ZipInfo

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


def mcpb_assets(tmp_path, monkeypatch, targets):
    assets = tmp_path / "assets"
    assets.mkdir()
    checksums = {}
    monkeypatch.setattr(build, "check_runtime", lambda *args: None)
    for target in targets:
        bundle, _ = runtime(tmp_path, target)
        for name in ("CPython/LICENSE.txt", "PyInstaller/COPYING.txt"):
            notice = bundle / "_internal/licenses" / name
            notice.parent.mkdir(parents=True, exist_ok=True)
            notice.write_text("runtime notice")
        archive = build.archive_runtime(bundle, "0.1.0", target)
        paths = release.runtime_assets(tmp_path, "0.1.0", target)
        for path in paths:
            shutil.copy2(path, assets / path.name)
        checksums[target] = hashlib.sha256(archive.read_bytes()).hexdigest()
    return assets, checksums


def fixture_mcpb_pack(arguments, **kwargs):
    if len(arguments) > 1 and arguments[1] == "ci":
        return subprocess.CompletedProcess(arguments, 0)
    payload, output = map(Path, arguments[-2:])
    with ZipFile(output, "w") as bundle:
        for path in payload.rglob("*"):
            if path.is_file():
                entry = ZipInfo(path.relative_to(payload).as_posix())
                entry.create_system = 3
                entry.external_attr = (path.stat().st_mode & 0o777) << 16
                bundle.writestr(entry, path.read_bytes())


@pytest.mark.skipif(os.name == "nt", reason="MCPB packaging uses a Unix host")
@pytest.mark.parametrize("filename", ["package.json", "package-lock.json"])
def test_mcpb_tool_version_mismatch_fails_before_install(tmp_path, monkeypatch, filename):
    assets, checksums = mcpb_assets(tmp_path, monkeypatch, ["macos-arm64"])
    root = tmp_path / "project"
    template = root / "packaging/mcpb"
    shutil.copytree(SCRIPT.parents[1] / "packaging/mcpb", template)
    path = template / filename
    document = json.loads(path.read_text())
    if filename == "package.json":
        document["dependencies"]["@anthropic-ai/mcpb"] = "0.0.0"
    else:
        document["packages"]["node_modules/@anthropic-ai/mcpb"]["version"] = "0.0.0"
    path.write_text(json.dumps(document))
    monkeypatch.setattr(release, "PROJECT_ROOT", root)
    monkeypatch.setattr(release.subprocess, "run", lambda *a, **kw: pytest.fail("Unreviewed tool must not install"))
    with pytest.raises(ValueError, match="reviewed CLI version"):
        release.pack_mcpb(assets, tmp_path / "output", "0.1.0", "a" * 40, checksums)
    assert not (tmp_path / "output").exists()


@pytest.mark.skipif(os.name == "nt", reason="The official packer needs Unix to preserve native Unix modes")
def test_mcpb_reuses_reviewed_assets_and_preserves_all_native_files(tmp_path, monkeypatch):
    targets = ["macos-arm64", "macos-x86_64", "windows-x86_64", "linux-x86_64"]
    assets, checksums = mcpb_assets(tmp_path, monkeypatch, targets)
    calls = []

    def pack(arguments, **kwargs):
        assert kwargs == {"check": True, "timeout": 300}
        calls.append(arguments)
        if arguments[1] == "ci":
            assert arguments[2] == "--prefix"
            assert arguments[4:] == ["--ignore-scripts", "--no-audit", "--no-fund"]
            assert (Path(arguments[3]) / "package-lock.json").is_file()
        else:
            assert Path(arguments[0]).name == "mcpb" and arguments[1] == "pack"
        fixture_mcpb_pack(arguments, **kwargs)

    monkeypatch.setattr(release.shutil, "which", lambda _: "/usr/bin/npm")
    monkeypatch.setattr(release.subprocess, "run", pack)
    output = tmp_path / "output with spaces"
    archive = release.pack_mcpb(assets, output, "0.1.0", "a" * 40, checksums)
    assert len(calls) == 2
    with ZipFile(archive) as bundle:
        assert bundle.read("SETUP.md") == (SCRIPT.parents[1] / "packaging/mcpb/SETUP.md").read_bytes()
        manifest = json.loads(bundle.read("manifest.json"))
        assert manifest["version"] == "0.1.0" and manifest["server"]["type"] == "binary"
        assert manifest["compatibility"]["platforms"] == ["darwin", "linux", "win32"]
        config = manifest["server"]["mcp_config"]
        assert config["command"] == "${__dirname}/bin/harmony"
        assert config["args"] == ["--profile", "production", "mcp", "serve"]
        assert config["platform_overrides"] == {"win32": {"command": "${__dirname}/server/windows-x86_64/harmony.exe"}}
        for target in targets:
            executable = "harmony.exe" if target.startswith("windows-") else "harmony"
            assert bundle.read(f"server/{target}/{executable}") == b"runtime fixture"
            assert bundle.read(f"server/{target}/_internal/licenses/CPython/LICENSE.txt") == b"runtime notice"
            assert (
                json.loads(bundle.read(f"server/{target}/_internal/harmony_client/_build.json"))["source_commit"]
                == "a" * 40
            )
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert archive.with_name(archive.name + ".sha256").read_text() == f"{digest}  {archive.name}\n"
    metadata = json.loads(archive.with_suffix(".build.json").read_text())
    assert metadata["runtime_sha256"] == checksums and metadata["sha256"] == digest
    assert metadata["mcpb_cli_version"] == "2.1.2" and metadata["source_commit"] == "a" * 40
    with pytest.raises(ValueError, match="already exists"):
        release.pack_mcpb(assets, output, "0.1.0", "a" * 40, checksums)
    with pytest.raises(ValueError, match="outside the reviewed"):
        release.pack_mcpb(assets, assets, "0.1.0", "a" * 40, checksums)
    assert len(calls) == 2 and not list(output.glob("harmony-mcpb-*"))


@pytest.mark.skipif(os.name == "nt", reason="The official packer needs Unix to preserve native Unix modes")
def test_mcpb_refuses_unreviewed_bytes_and_invalid_links_before_running_tool(tmp_path, monkeypatch):
    monkeypatch.setattr(
        release.subprocess, "run", lambda *args, **kwargs: pytest.fail("Invalid inputs must not run npm")
    )
    assets, checksums = mcpb_assets(tmp_path, monkeypatch, ["macos-arm64"])
    archive, _, _ = release.runtime_assets(assets, "0.1.0", "macos-arm64")
    original = archive.read_bytes()
    archive.write_bytes(original + b"changed")
    with pytest.raises(ValueError, match="checksum"):
        release.pack_mcpb(assets, tmp_path / "output", "0.1.0", "a" * 40, checksums)
    archive.write_bytes(original)
    for path in release.runtime_assets(tmp_path, "0.1.0", "macos-arm64"):
        path.unlink()
    runtime_dir = tmp_path / "harmony-0.1.0-macos-arm64"
    (runtime_dir / "_internal/link").symlink_to("missing-target")
    build.archive_runtime(runtime_dir, "0.1.0", "macos-arm64")
    for path in release.runtime_assets(tmp_path, "0.1.0", "macos-arm64"):
        shutil.copy2(path, assets / path.name)
    checksums["macos-arm64"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="links must resolve inside"):
        release.pack_mcpb(assets, tmp_path / "output", "0.1.0", "a" * 40, checksums)
    assert not (tmp_path / "output").exists()


@pytest.mark.skipif(os.name == "nt", reason="The official packer needs Unix to preserve native Unix modes")
def test_mcpb_packer_failure_or_payload_loss_never_publishes_outputs(tmp_path, monkeypatch):
    assets, checksums = mcpb_assets(tmp_path, monkeypatch, ["linux-x86_64"])
    monkeypatch.setattr(release.shutil, "which", lambda _: "/usr/bin/npm")
    for failure in ("tool", "missing", "permissions"):

        def pack(arguments, failure=failure, **kwargs):
            if len(arguments) > 1 and arguments[1] == "ci" and failure != "tool":
                return subprocess.CompletedProcess(arguments, 0)
            if failure == "tool":
                raise subprocess.CalledProcessError(1, arguments)
            payload = Path(arguments[-2])
            executable = payload / "server/linux-x86_64/harmony"
            if failure == "missing":
                executable.unlink()
            if failure == "permissions":
                executable.chmod(0o644)
            fixture_mcpb_pack(arguments, **kwargs)

        monkeypatch.setattr(release.subprocess, "run", pack)
        output = tmp_path / failure
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            release.pack_mcpb(assets, output, "0.1.0", "a" * 40, checksums)
        assert not list(output.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="The platform selector is a POSIX shell script")
def test_mcpb_selector_chooses_cpu_forwards_arguments_and_fails_cleanly(tmp_path):
    payload = tmp_path / "bundle with spaces"
    (payload / "bin").mkdir(parents=True)
    selector = payload / "bin/harmony"
    shutil.copy2(SCRIPT.parents[1] / "packaging/mcpb/bin/harmony", selector)
    selector.chmod(0o755)
    commands = tmp_path / "commands"
    commands.mkdir()
    uname = commands / "uname"
    uname.write_text('#!/bin/sh\ncase "$1" in -s) echo "$TEST_SYSTEM" ;; -m) echo "$TEST_CPU" ;; esac\n')
    uname.chmod(0o755)
    cases = [
        ("Darwin", "arm64", "macos-arm64"),
        ("Darwin", "x86_64", "macos-x86_64"),
        ("Linux", "aarch64", "linux-arm64"),
        ("Linux", "x86_64", "linux-x86_64"),
    ]
    for system, cpu, target in cases:
        native = payload / "server" / target / "harmony"
        native.parent.mkdir(parents=True)
        native.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$@"\n')
        native.chmod(0o755)
        environment = {
            **os.environ,
            "PATH": str(commands) + os.pathsep + os.defpath,
            "TEST_SYSTEM": system,
            "TEST_CPU": cpu,
        }
        result = subprocess.run(
            [str(selector), "--profile", "space name", "mcp", "serve"],
            env=environment,
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stdout.splitlines() == [str(native), "--profile", "space name", "mcp", "serve"]
        assert not result.stderr
    for system, cpu in [("Other", "x86_64"), ("Linux", "ppc64le"), ("Linux", "amd64")]:
        if cpu == "amd64":
            (payload / "server/linux-x86_64/harmony").unlink()
        result = subprocess.run(
            [str(selector)], capture_output=True, text=True, env={**environment, "TEST_SYSTEM": system, "TEST_CPU": cpu}
        )
        assert result.returncode == 1 and not result.stdout and "Harmony bundle" in result.stderr


def test_claude_zip_uses_latest_installer_and_produces_versioned_setup_assets(tmp_path, monkeypatch, capsys):
    targets = list(release.CLAUDE_TARGETS)
    assets, checksums = mcpb_assets(tmp_path, monkeypatch, targets)
    originals = {path.name: path.read_bytes() for path in assets.iterdir()}
    output = tmp_path / "Claude output with spaces"
    for index, target in enumerate(targets):
        if index == 0:
            monkeypatch.setattr(
                sys,
                "argv",
                [
                    "build_artifacts.py",
                    "--claude-plugin-assets",
                    str(assets),
                    "--output-dir",
                    str(output),
                    "--version",
                    "0.1.0",
                    "--source-commit",
                    "a" * 40,
                    "--target",
                    target,
                    "--runtime-sha256",
                    target + "=" + checksums[target],
                ],
            )
            assert build.main() == 0 and "Verified Claude ZIP" in capsys.readouterr().out
        else:
            release.pack_claude_plugin(assets, output, "0.1.0", "a" * 40, target, checksums[target])
        paths = release.claude_assets(output, "0.1.0", target)
        assert len(paths) == 5 and all(path.is_file() for path in paths)
        release.validate_claude_assets(output, "0.1.0", "a" * 40, target, checksums[target])
        with ZipFile(paths[0]) as zipped:
            names = zipped.namelist()
            assert names.count(".claude-plugin/plugin.json") == 1 and ".mcp.json" in names
            assert not any(name.startswith("bin/") or name.endswith((".mcpb", ".zip")) for name in names)
            manifest = json.loads(zipped.read(".claude-plugin/plugin.json"))
            assert manifest["name"] == "harmony" and "mcpServers" not in manifest
            config = json.loads(zipped.read(".mcp.json"))["mcpServers"]["harmony"]
            assert config["args"][-4:] == ["--profile", "production", "mcp", "serve"]
            assert "${CLAUDE_PLUGIN_ROOT}" in " ".join(config["args"])
            assert "runtime.tsv" not in names
            installer = "server/install-runtime.ps1" if target.startswith("windows-") else "server/install-runtime"
            assert b"releases/latest" in zipped.read(installer)
            assert paths[2].read_bytes() == zipped.read("README.md")
            if target.startswith("windows"):
                assert config["command"] == "powershell.exe"
                assert (
                    zipped.read("server/install-runtime.ps1")
                    == (release.PROJECT_ROOT / "plugins/harmony/bin/install-runtime.ps1")
                    .read_text(encoding="utf-8")
                    .encode()
                )
            else:
                assert config["command"] == "/bin/sh"
                installer = zipped.read("server/install-runtime")
                assert (
                    installer
                    == (release.PROJECT_ROOT / "plugins/harmony/bin/install-runtime")
                    .read_text(encoding="utf-8")
                    .encode()
                )
        with pytest.raises(ValueError, match="already exists"):
            release.pack_claude_plugin(assets, output, "0.1.0", "a" * 40, target, checksums[target])
    assert originals == {path.name: path.read_bytes() for path in assets.iterdir()}
    for path in output.iterdir():
        shutil.copy2(path, assets / path.name)
    selected = release.validate_asset_set(assets, "0.1.0", "a" * 40, checksums, include_claude_zip=True)
    assert len(selected) == len(targets) * 8
    baseline = release.claude_payload("0.1.0", "windows-x86_64", checksums["windows-x86_64"])
    checkout = tmp_path / "Windows line endings"
    checkout.mkdir()
    shutil.copy2(release.PROJECT_ROOT / "LICENSE", checkout / "LICENSE")
    for relative in ("packaging/claude", "plugins/harmony"):
        shutil.copytree(release.PROJECT_ROOT / relative, checkout / relative)
    for path in checkout.rglob("*"):
        if path.is_file():
            path.write_bytes(path.read_text(encoding="utf-8").replace("\n", "\r\n").encode())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(release, "PROJECT_ROOT", checkout)
        assert release.claude_payload("0.1.0", "windows-x86_64", checksums["windows-x86_64"]) == baseline


def test_claude_zip_rejects_payload_prompt_and_provenance_drift(tmp_path, monkeypatch):
    target = "macos-arm64"
    assets, checksums = mcpb_assets(tmp_path, monkeypatch, [target])
    output = tmp_path / "output"
    release.pack_claude_plugin(assets, output, "0.1.0", "a" * 40, target, checksums[target])
    archive, sidecar, prompt, prompt_sidecar, metadata = release.claude_assets(output, "0.1.0", target)
    originals = {p: p.read_bytes() for p in output.iterdir()}
    for variant in ["extra", "script", "pin", "symlink", "nested", "prompt", "metadata", "missing"]:
        for path, data in originals.items():
            path.write_bytes(data)
        if variant in {"extra", "script", "pin", "symlink", "nested"}:
            with ZipFile(archive) as zipped:
                members = [(item, zipped.read(item)) for item in zipped.infolist()]
            with ZipFile(archive, "w") as zipped:
                for item, data in members:
                    if variant == "script" and item.filename == "server/launch.sh":
                        data = b"unreviewed shell command"
                    if variant == "pin" and item.filename == "server/install-runtime":
                        data = b"unreviewed runtime"
                    if variant == "symlink" and item.filename == "server/launch.sh":
                        item.external_attr = (stat.S_IFLNK | 0o777) << 16
                    zipped.writestr(item, data)
                if variant in {"extra", "nested"}:
                    zipped.writestr("../extra" if variant == "extra" else "nested.zip", b"unreviewed")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            sidecar.write_text(f"{digest}  {archive.name}\n")
            metadata.write_text(json.dumps(json.loads(metadata.read_text()) | {"sha256": digest}))
        elif variant == "prompt":
            prompt.write_text("unreviewed instructions")
            prompt_sidecar.write_text(f"{hashlib.sha256(prompt.read_bytes()).hexdigest()}  {prompt.name}\n")
        elif variant == "metadata":
            metadata.write_text(json.dumps(json.loads(metadata.read_text()) | {"source_commit": "b" * 40}))
        else:
            prompt.unlink()
        with pytest.raises((ValueError, FileNotFoundError)):
            release.validate_claude_assets(output, "0.1.0", "a" * 40, target, checksums[target])
    with pytest.raises(ValueError, match="supported desktop"):
        release.claude_payload("0.1.0", "linux-arm64", checksums[target])
