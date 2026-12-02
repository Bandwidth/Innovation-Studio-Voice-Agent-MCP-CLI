"""Release promotion rejects drift and publishes only the reviewed asset set."""

import hashlib
import importlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import textwrap
from copy import deepcopy
from pathlib import Path
from zipfile import BadZipFile, ZipFile, ZipInfo

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "scripts"))
release = importlib.import_module("release_artifacts")
SOURCE = "a" * 40


def candidate(directory, *, target="linux-x86_64", stamp_changes=None, extra_files=None, symlinks=None, tar_members=()):
    directory.mkdir()
    stem = f"harmony-0.1.0-{target}"
    identity = {"version": "0.1.0", "target": target, "source_commit": SOURCE, "source_dirty": False}
    archive = directory / (stem + release.archive_extension(target))
    entries = {
        "harmony.exe" if target.startswith("windows") else "harmony": b"runtime fixture",
        "_internal/harmony_client/_build.json": json.dumps(identity | (stamp_changes or {})).encode(),
        "_internal/licenses/CPython/LICENSE.txt": b"runtime notice",
        "_internal/licenses/PyInstaller/COPYING.txt": b"runtime notice",
    } | (extra_files or {})
    if target == "windows-x86_64":
        with ZipFile(archive, "w") as packed:
            for name, data in entries.items():
                packed.writestr(stem + "/" + name, data)
    else:
        with tarfile.open(archive, "w:gz") as packed:
            for name, data in entries.items():
                member = tarfile.TarInfo(stem + "/" + name)
                member.size = len(data)
                member.mode = 0o755 if name == "harmony" else 0o644
                packed.addfile(member, io.BytesIO(data))
            for name, destination in (symlinks or {}).items():
                member = tarfile.TarInfo(stem + "/" + name)
                member.type = tarfile.SYMTYPE
                member.linkname = destination
                member.mode = 0o777
                packed.addfile(member)
            for member in tar_members:
                packed.addfile(member)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (directory / (archive.name + ".sha256")).write_text(f"{digest}  {archive.name}\n")
    (directory / (stem + ".build.json")).write_text(
        json.dumps(
            {
                **identity,
                "runtime_version": release.stamped_version(identity),
                "archive": archive.name,
                "sha256": digest,
            }
        )
    )
    return {
        "directory": directory,
        "version": "0.1.0",
        "source": SOURCE,
        "run_id": "42",
        "tag": "v0.1.0",
        "digest": digest,
        "repository": "example/harmony",
        "branch": "main",
    }


def add_runtimes(args, targets):
    checksums = args.get("runtime_checksums", {release.TARGET: args["digest"]}).copy()
    for target in targets:
        extra = candidate(args["directory"].parent / target, target=target)
        checksums[target] = extra["digest"]
        for path in extra["directory"].iterdir():
            shutil.copy2(path, args["directory"] / path.name)
    args.update(digest=None, runtime_checksums=checksums)


def fixture_bundle_pack(arguments, **kwargs):
    if len(arguments) > 1 and arguments[1] == "ci":
        return subprocess.CompletedProcess(arguments, 0)
    payload, output = map(Path, arguments[-2:])
    with ZipFile(output, "w") as bundle:
        for path in payload.rglob("*"):
            if path.is_file():
                entry = ZipInfo(path.relative_to(payload).as_posix())
                entry.external_attr = (path.stat().st_mode & 0o777) << 16
                bundle.writestr(entry, path.read_bytes())


def add_mcpb(args):
    project = Path(__file__).parents[2]
    shutil.copytree(project / "packaging/mcpb", release.PROJECT_ROOT / "packaging/mcpb", dirs_exist_ok=True)
    wrapper = release.PROJECT_ROOT / "plugins/harmony/.claude-plugin/plugin.json"
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    wrapper.write_text(
        json.dumps(
            {
                "name": "harmony",
                "version": "0.1.0",
                "mcpServers": f"https://github.com/{args['repository']}/releases/latest/download/harmony.mcpb",
            }
        )
    )
    checksums = args.get("runtime_checksums", {release.TARGET: args["digest"]})
    for path in release.mcpb_assets(args["directory"], "0.1.0"):
        path.unlink(missing_ok=True)
    output = args["directory"].parent / "bundle-build"
    shutil.rmtree(output, ignore_errors=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(release.shutil, "which", lambda _: "/fixture/npm")
        patch.setattr(release.subprocess, "run", fixture_bundle_pack)
        archive = release.pack_mcpb(args["directory"], output, "0.1.0", SOURCE, checksums)
    for path in release.mcpb_assets(output, "0.1.0"):
        shutil.copy2(path, args["directory"] / path.name)
    args["mcpb_digest"] = hashlib.sha256(archive.read_bytes()).hexdigest()


def add_claude(args):
    project = Path(__file__).parents[2]
    wrapper = release.PROJECT_ROOT / "plugins/harmony/.claude-plugin/plugin.json"
    previous = wrapper.read_bytes() if args.get("mcpb_digest") else None
    for relative in ("packaging/claude", "plugins/harmony"):
        shutil.copytree(project / relative, release.PROJECT_ROOT / relative, dirs_exist_ok=True)
    if previous is not None:
        wrapper.write_bytes(previous)
    checksums = args.get("runtime_checksums", {release.TARGET: args["digest"]})
    for target, digest in checksums.items():
        if target not in release.CLAUDE_TARGETS:
            continue
        with tempfile.TemporaryDirectory(dir=args["directory"].parent) as folder:
            output = Path(folder)
            release.pack_claude_plugin(args["directory"], output, "0.1.0", SOURCE, target, digest)
            for path in release.claude_assets(output, "0.1.0", target):
                shutil.copy2(path, args["directory"] / path.name)
    args["include_claude_zip"] = True


def complete_release(args):
    existing = args.get("runtime_checksums", {release.TARGET: args["digest"]})
    missing = set(release.CLAUDE_TARGETS) - set(existing)
    if missing:
        add_runtimes(args, sorted(missing))
    if args.get("include_claude_zip"):
        for path in args["directory"].glob("*-claude-*"):
            path.unlink()
        args["include_claude_zip"] = False
    add_mcpb(args)
    add_claude(args)


def rewrite_mcpb(args, variant):
    archive, checksum, identity, *_ = release.mcpb_assets(args["directory"], "0.1.0")
    with ZipFile(archive) as bundle:
        entries = [(item, bundle.read(item)) for item in bundle.infolist()]
    with ZipFile(archive, "w") as bundle:
        for item, data in entries:
            if variant == "payload" and item.filename.endswith("/harmony"):
                data = b"unreviewed executable"
            elif variant == "permissions" and item.filename == "bin/harmony":
                item.external_attr = 0o644 << 16
            elif variant == "manifest" and item.filename == "manifest.json":
                data = b"{}"
            bundle.writestr(item, data)
        if variant == "extra":
            bundle.writestr("../unexpected", b"unreviewed file")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum.write_text(f"{digest}  {archive.name}\n")
    identity.write_text(json.dumps(json.loads(identity.read_text()) | {"sha256": digest}))
    alias, alias_checksum = release.mcpb_assets(args["directory"], "0.1.0")[3:]
    shutil.copyfile(archive, alias)
    alias_checksum.write_text(f"{digest}  {alias.name}\n")
    args["mcpb_digest"] = digest


def workflow_python(step):
    workflow = Path(__file__).parents[2] / ".github/workflows/release.yml"
    body = workflow.read_text().split(f"      - name: {step}\n", 1)[1]
    body = body.split("          python - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
    return compile(textwrap.dedent(body), str(workflow), "exec")


@pytest.fixture
def delivery(tmp_path, monkeypatch):
    args = candidate(tmp_path / "candidate")
    shutil.copy2(Path(__file__).parents[2] / "LICENSE", tmp_path / "LICENSE")
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "0.1.0"\n')
    monkeypatch.setattr(release, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(release, "source_identity", lambda *args: (SOURCE, False))
    state = {
        "run": {
            "id": 42,
            "event": "workflow_dispatch",
            "path": ".github/workflows/release.yml",
            "head_branch": "main",
            "head_sha": SOURCE,
            "status": "completed",
            "conclusion": "success",
            "repository": {"full_name": "example/harmony"},
        },
        "calls": [],
        "uploads": [],
        "existing": None,
        "upload_error": False,
        "wrong_digest": False,
        "tag_moved": False,
        "wrong_release_tag": False,
        "missing_asset": False,
        "extra_asset": False,
        "upload_file_drift": False,
    }

    def github(path, *, payload=None, missing_ok=False, method="POST"):
        state["calls"].append((path, payload, method))
        if path.endswith("/actions/runs/42"):
            return state["run"]
        if missing_ok:
            return {"id": 1} if state["existing"] is not None and state["existing"] in path else None
        if path.endswith("/releases"):
            assert payload is not None
            assert payload["draft"] is True and payload["target_commitish"] == SOURCE
            return {"id": 7}
        if path.endswith("/releases/7") and payload is None:
            assets = [
                {
                    "name": path.name,
                    "size": path.stat().st_size,
                    "state": "uploaded",
                    "digest": "sha256:"
                    + ("bad" if state["wrong_digest"] else hashlib.sha256(path.read_bytes()).hexdigest()),
                }
                for path in args["directory"].iterdir()
            ]
            if state["missing_asset"]:
                assets.pop()
            if state["extra_asset"]:
                assets.append({"name": "unreviewed.zip", "size": 1, "state": "uploaded", "digest": "sha256:bad"})
            return {
                "draft": True,
                "tag_name": "v0.2.0" if state["wrong_release_tag"] else args["tag"],
                "assets": assets,
            }
        if path.endswith("/git/ref/tags/v0.1.0"):
            return {"object": {"type": "commit", "sha": "b" * 40 if state["tag_moved"] else SOURCE}}
        if path.endswith("/releases/7") and payload is not None:
            assert method == "PATCH" and payload["draft"] is False
        return {}

    def upload(arguments, **kwargs):
        state["uploads"].append(arguments)
        if state["upload_error"]:
            raise subprocess.CalledProcessError(1, arguments)
        if state["upload_file_drift"]:
            next(args["directory"].glob("*.tar.gz")).write_bytes(b"changed after validation")
        if state.get("upload_mcpb_drift"):
            next(args["directory"].glob("*.mcpb")).write_bytes(b"changed after validation")
        if state.get("upload_claude_drift"):
            next(args["directory"].glob("*-claude-*.zip")).write_bytes(b"changed after validation")
        return subprocess.CompletedProcess(arguments, 0)

    monkeypatch.setattr(release, "github", github)
    monkeypatch.setattr(release.subprocess, "run", upload)
    return args, state


def mutations(state):
    return [(path, payload, method) for path, payload, method in state["calls"] if payload is not None]


def test_default_delivery_is_read_only(delivery):
    args, state = delivery
    state["existing"] = "never-match"
    for mode in ("legacy", "mixed", "windows"):
        if mode == "mixed":
            add_runtimes(args, ("macos-arm64", "windows-x86_64"))
        elif mode == "windows":
            checksum = args["runtime_checksums"]["windows-x86_64"]
            for path in args["directory"].iterdir():
                if "windows-x86_64" not in path.name:
                    path.unlink()
            args["runtime_checksums"] = {"windows-x86_64": checksum}
        assets = release.deliver(**args)
        assert len(assets) == (9 if mode == "mixed" else 3) and not mutations(state) and not state["uploads"]


@pytest.mark.parametrize(
    "kind,linkname",
    [
        (tarfile.SYMTYPE, "/tmp/outside"),
        (tarfile.SYMTYPE, "../../outside"),
        (tarfile.SYMTYPE, "../.."),
        (tarfile.SYMTYPE, "missing"),
        (tarfile.SYMTYPE, "bad\\target"),
        (tarfile.LNKTYPE, "/tmp/outside"),
        (tarfile.LNKTYPE, "outside"),
        (tarfile.LNKTYPE, "harmony-0.1.0-linux-x86_64/missing"),
        (tarfile.LNKTYPE, "harmony-0.1.0-linux-x86_64/_internal"),
        (tarfile.FIFOTYPE, ""),
        (tarfile.CHRTYPE, ""),
        (tarfile.BLKTYPE, ""),
    ],
)
def test_posix_release_rejects_unsafe_member_types_and_targets(tmp_path, kind, linkname):
    member = tarfile.TarInfo("harmony-0.1.0-linux-x86_64/_internal/link")
    member.type = kind
    member.linkname = linkname
    args = candidate(tmp_path / "candidate", tar_members=[member])
    with pytest.raises(ValueError):
        release.validate_assets(args["directory"], args["version"], SOURCE, args["digest"])


@pytest.mark.parametrize(
    "links,extra",
    [
        ({"_internal/a": "b", "_internal/b": "a"}, {}),
        ({"_internal/a": "a/child"}, {}),
        ({"_internal/alias": "safe"}, {"_internal/safe/file": b"data", "_internal/alias/file": b"other"}),
        ({}, {"_internal/payload": b"data", "_internal/payload/child": b"other"}),
        ({"_internal/up": "..", "_internal/escape": "up/../outside"}, {}),
    ],
)
def test_posix_release_rejects_cycles_and_member_aliases(tmp_path, links, extra):
    args = candidate(tmp_path / "candidate", symlinks=links, extra_files=extra)
    with pytest.raises(ValueError):
        release.validate_assets(args["directory"], args["version"], SOURCE, args["digest"])


def test_posix_release_accepts_internal_framework_links_and_hardlinks(tmp_path):
    stem = "harmony-0.1.0-macos-arm64"
    hardlink = tarfile.TarInfo(stem + "/_internal/hardlink")
    hardlink.type = tarfile.LNKTYPE
    hardlink.linkname = stem + "/_internal/Python.framework/Versions/A/Python"
    args = candidate(
        tmp_path / "candidate",
        target="macos-arm64",
        extra_files={"_internal/Python.framework/Versions/A/Python": b"framework"},
        symlinks={
            "_internal/Python.framework/Versions/Current": "A",
            "_internal/Python.framework/Python": "Versions/Current/Python",
            "_internal/framework": "Python.framework",
            "_internal/runtime-link": "../harmony",
        },
        tar_members=[hardlink],
    )
    release.validate_assets(args["directory"], args["version"], SOURCE, args["digest"], target="macos-arm64")


def test_promotion_uploads_exact_assets_before_publishing(delivery):
    args, state = delivery
    complete_release(args)
    state["existing"] = "never-match"
    assets = release.deliver(**args, publish=True)
    assert len(assets) == 37
    writes = mutations(state)
    assert len(writes) == 3
    assert writes[0][1] == {"ref": "refs/tags/v0.1.0", "sha": SOURCE}
    assert writes[1][1]["draft"] is True
    assert writes[-1][1] == {"draft": False, "make_latest": "true"} and writes[-1][2] == "PATCH"
    assert state["uploads"] == [
        ["gh", "release", "upload", "v0.1.0", "--repo", "example/harmony", *(str(path.resolve()) for path in assets)]
    ]
    assert "harmony.mcpb" in {p.name for p in assets}


def test_mixed_asset_set_is_complete_and_valid_before_github(delivery):
    args, state = delivery
    complete_release(args)
    directory = args["directory"]
    originals = {path: path.read_bytes() for path in directory.iterdir()}
    checksums = args["runtime_checksums"].copy()
    manifest = directory / "harmony-0.1.0-windows-x86_64.build.json"
    for variant in ("checksum", "missing", "extra", "source", "target", "empty", "unknown", "mixed-input"):
        for path in directory.iterdir():
            path.unlink()
        for path, data in originals.items():
            path.write_bytes(data)
        selected = checksums.copy()
        changes = {}
        if variant == "checksum":
            selected["windows-x86_64"] = "b" * 64
        elif variant == "missing":
            manifest.unlink()
        elif variant == "extra":
            (directory / "unselected.tar.gz").write_bytes(b"unexpected")
        elif variant in {"source", "target"}:
            field = "source_commit" if variant == "source" else "target"
            manifest.write_text(json.dumps(json.loads(manifest.read_text()) | {field: "unreviewed"}))
        elif variant == "empty":
            selected = {}
        elif variant == "unknown":
            selected["windows-arm64"] = "c" * 64
        else:
            changes["digest"] = checksums[release.TARGET]
        with pytest.raises(ValueError):
            release.deliver(**(args | {"runtime_checksums": selected} | changes), publish=True)
        assert not state["calls"] and not state["uploads"]


def test_mcpb_promotion_requires_matching_native_payload_and_wrapper(delivery):
    args, state = delivery
    add_runtimes(args, ("macos-arm64", "windows-x86_64"))
    add_mcpb(args)
    complete_release(args)
    assert len(release.deliver(**args)) == 37 and not mutations(state)
    originals = {path: path.read_bytes() for path in args["directory"].iterdir()}
    original_digest = args["mcpb_digest"]
    archive, checksum, metadata, *_ = release.mcpb_assets(args["directory"], "0.1.0")
    wrapper = release.PROJECT_ROOT / "plugins/harmony/.claude-plugin/plugin.json"
    wrapper_bytes = wrapper.read_bytes()
    for variant in (
        "missing",
        "digest",
        "sidecar",
        "source",
        "targets",
        "payload",
        "permissions",
        "manifest",
        "extra",
        "wrapper",
        "alias",
        "alias-sidecar",
    ):
        state["calls"].clear()
        for path in args["directory"].iterdir():
            path.unlink()
        for path, data in originals.items():
            path.write_bytes(data)
        wrapper.write_bytes(wrapper_bytes)
        args["mcpb_digest"] = original_digest
        if variant == "missing":
            archive.unlink()
        elif variant == "digest":
            args["mcpb_digest"] = "b" * 64
        elif variant == "sidecar":
            checksum.write_text("wrong checksum")
        elif variant in {"source", "targets"}:
            field = "source_commit" if variant == "source" else "targets"
            metadata.write_text(json.dumps(json.loads(metadata.read_text()) | {field: "unreviewed"}))
        elif variant == "alias":
            release.mcpb_assets(args["directory"], "0.1.0")[3].write_bytes(b"unreviewed bundle")
        elif variant == "alias-sidecar":
            release.mcpb_assets(args["directory"], "0.1.0")[4].write_text("wrong checksum")
        elif variant == "wrapper":
            wrapper.write_text(
                json.dumps(json.loads(wrapper.read_text()) | {"mcpServers": "https://example.com/other.mcpb"})
            )
        else:
            rewrite_mcpb(args, variant)
        with pytest.raises(ValueError):
            release.deliver(**args, publish=True)
        assert not state["calls"] and not state["uploads"]
    for path in args["directory"].iterdir():
        path.unlink()
    for path, data in originals.items():
        path.write_bytes(data)
    wrapper.write_bytes(wrapper_bytes)
    args["mcpb_digest"] = original_digest
    release.deliver(**args, publish=True)
    assert str(archive.resolve()) in state["uploads"][0]
    assert original_digest in mutations(state)[1][1]["body"]
    assert mutations(state)[-1][1] == {"draft": False, "make_latest": "true"}


def test_cli_accepts_legacy_and_explicit_runtime_checksums(delivery, monkeypatch, capsys):
    args, state = delivery
    base = [
        "release_artifacts.py",
        "--directory",
        str(args["directory"]),
        "--version",
        "0.1.0",
        "--source-commit",
        SOURCE,
        "--run-id",
        "42",
        "--tag",
        "v0.1.0",
        "--repository",
        "example/harmony",
        "--default-branch",
        "main",
    ]
    monkeypatch.setattr(sys, "argv", base + ["--archive-sha256", args["digest"]])
    assert release.main() == 0
    assert capsys.readouterr().out.startswith("Validated without publishing:")
    add_runtimes(args, ("macos-arm64", "windows-x86_64"))
    selection = [
        part
        for target, digest in args["runtime_checksums"].items()
        for part in ("--runtime-sha256", f"{target}={digest}")
    ]
    monkeypatch.setattr(sys, "argv", base + selection)
    assert release.main() == 0
    output = capsys.readouterr().out
    for path in args["directory"].iterdir():
        assert path.name in output
    assert not mutations(state) and not state["uploads"]
    complete_release(args)
    selection = [
        part
        for target, digest in args["runtime_checksums"].items()
        for part in ("--runtime-sha256", f"{target}={digest}")
    ]
    monkeypatch.setattr(
        sys,
        "argv",
        base + selection + ["--mcpb-sha256", args["mcpb_digest"], "--include-claude-zip", "--release-id", "7"],
    )
    assert release.main() == 0
    assert capsys.readouterr().out.startswith("Published:")
    assert mutations(state) == [("repos/example/harmony/releases/7", {"draft": False, "make_latest": "true"}, "PATCH")]
    assert not state["uploads"]


def test_cli_rejects_ambiguous_or_invalid_runtime_selection(delivery, monkeypatch, capsys):
    args, state = delivery
    base = [
        "release_artifacts.py",
        "--directory",
        str(args["directory"]),
        "--version",
        "0.1.0",
        "--source-commit",
        SOURCE,
        "--run-id",
        "42",
        "--tag",
        "v0.1.0",
        "--repository",
        "example/harmony",
        "--default-branch",
        "main",
    ]
    valid = f"linux-x86_64={args['digest']}"
    for selection in (
        [],
        ["--archive-sha256", args["digest"], "--runtime-sha256", valid],
        ["--runtime-sha256", valid, "--runtime-sha256", valid],
        ["--runtime-sha256", "missing-separator"],
        ["--runtime-sha256", "windows-arm64=" + "c" * 64],
        ["--runtime-sha256", "windows-x86_64=invalid"],
    ):
        monkeypatch.setattr(sys, "argv", base + selection)
        with pytest.raises(SystemExit) as error:
            release.main()
        assert error.value.code in {1, 2}
        assert capsys.readouterr().err and not state["calls"] and not state["uploads"]


def test_request_identifiers_cannot_select_an_unreviewed_release():
    valid = {
        "version": "0.1.0",
        "target": "linux-x86_64",
        "source": SOURCE,
        "run_id": "42",
        "tag": "v0.1.0",
        "digest": "c" * 64,
    }
    for target in release.NATIVE_TARGETS:
        release.validate_request(**(valid | {"target": target}))
    for changes in (
        {"target": "all"},
        {"target": "windows-arm64"},
        {"source": "main"},
        {"run_id": "../42"},
        {"run_id": "0"},
        {"tag": "latest"},
        {"tag": "v0.2.0"},
        {"digest": "c" * 63},
    ):
        with pytest.raises(ValueError):
            release.validate_request(**(valid | changes))


def test_asset_drift_fails_before_github(delivery):
    args, state = delivery
    complete_release(args)
    directory = args["directory"]
    originals = {path: path.read_bytes() for path in directory.iterdir()}
    archive = next(path for path in originals if path.name.endswith(".tar.gz"))
    manifest = next(path for path in originals if path.name.endswith(".build.json"))
    sidecar = next(path for path in originals if path.name.endswith(".sha256"))
    baseline = json.loads(originals[manifest])
    alterations = [
        lambda: archive.write_bytes(b"changed"),
        lambda: archive.unlink(),
        lambda: sidecar.write_text("wrong checksum"),
        lambda: (directory / "stale.zip").write_bytes(b"old"),
    ] + [
        lambda changes=changes: manifest.write_text(json.dumps(baseline | changes))
        for changes in (
            {"version": "0.2.0"},
            {"target": "linux-arm64"},
            {"source_commit": "b" * 40},
            {"source_dirty": True},
            {"source_dirty": None},
            {"runtime_version": "0.1.0"},
            {"sha256": "b" * 64},
            {"archive": "other.tar.gz"},
        )
    ]
    for alter in alterations:
        for path in directory.iterdir():
            path.unlink()
        for path, data in originals.items():
            path.write_bytes(data)
        alter()
        with pytest.raises(ValueError):
            release.deliver(**args, publish=True)
        assert not state["calls"] and not state["uploads"]


@pytest.mark.parametrize("mode", [{"publish": True}, {"release_id": 7}])
def test_alias_replacement_after_validation_fails_before_github(delivery, monkeypatch, mode):
    args, state = delivery
    complete_release(args)
    validate = release.validate_asset_set

    def replace_alias(*arguments, **options):
        assets = validate(*arguments, **options)
        alias = release.mcpb_assets(args["directory"], args["version"])[3]
        contents = alias.read_bytes()
        alias.unlink()
        alias.write_bytes(contents)
        with ZipFile(alias, "a") as bundle:
            bundle.writestr("unreviewed.txt", b"changed after validation")
        return assets

    monkeypatch.setattr(release, "validate_asset_set", replace_alias)
    with pytest.raises(ValueError, match="MCPB changed after validation"):
        release.deliver(**args, **mode)
    assert not state["calls"] and not state["uploads"]


def test_archived_identity_must_match_the_manifest(tmp_path):
    for target in release.NATIVE_TARGETS:
        for index, changes in enumerate(({"source_commit": "b" * 40}, {"target": "unknown"}, {"source_dirty": True})):
            args = candidate(tmp_path / f"{target}-{index}", target=target, stamp_changes=changes)
            with pytest.raises(ValueError, match="archived build identity"):
                release.validate_assets(args["directory"], args["version"], SOURCE, args["digest"], target=target)


def test_archive_paths_cannot_escape_or_include_internal_files(tmp_path):
    for target in ("linux-x86_64", "windows-x86_64"):
        for index, path in enumerate(
            ("../outside", "_internal/.env", "_internal/../../outside", "_internal\\unexpected")
        ):
            args = candidate(tmp_path / f"{target}-{index}", target=target, extra_files={path: b"unexpected"})
            with pytest.raises(ValueError):
                release.validate_assets(args["directory"], args["version"], SOURCE, args["digest"], target=target)


def test_windows_archive_rejects_invalid_zip_members_and_format(tmp_path):
    target = "windows-x86_64"
    for variant in ("symlink", "stamp-directory", "oversized-stamp", "duplicate", "wrong-root", "not-zip"):
        args = candidate(tmp_path / variant, target=target)
        archive = args["directory"] / f"harmony-0.1.0-{target}.zip"
        with ZipFile(archive) as packed:
            files = {item.filename: packed.read(item) for item in packed.infolist()}
        stamp_path = next(path for path in files if path.endswith("_build.json"))
        stamp = ZipInfo(stamp_path)
        if variant == "stamp-directory":
            stamp.external_attr = (stat.S_IFDIR | 0o755) << 16
        if variant == "oversized-stamp":
            files[stamp_path] = b" " * 16385
        with ZipFile(archive, "w") as packed:
            for name, data in files.items():
                packed.writestr(stamp if name == stamp_path else name, data)
            if variant == "symlink":
                link = ZipInfo("harmony-0.1.0-windows-x86_64/link")
                link.external_attr = (stat.S_IFLNK | 0o777) << 16
                packed.writestr(link, "harmony.exe")
            if variant == "duplicate":
                with pytest.warns(UserWarning, match="Duplicate name"):
                    packed.writestr(stamp_path, files[stamp_path])
            if variant == "wrong-root":
                packed.writestr("other/runtime", b"unexpected")
        if variant == "not-zip":
            archive.write_bytes(b"not a zip archive")
        args["digest"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.with_name(archive.name + ".sha256").write_text(f"{args['digest']}  {archive.name}\n")
        manifest = next(args["directory"].glob("*.build.json"))
        manifest.write_text(json.dumps(json.loads(manifest.read_text()) | {"sha256": args["digest"]}))
        with pytest.raises((ValueError, BadZipFile)):
            release.validate_assets(args["directory"], args["version"], SOURCE, args["digest"], target=target)


def test_wrong_checkout_version_or_dirty_source_never_calls_github(delivery, monkeypatch):
    args, state = delivery
    complete_release(args)
    with pytest.raises(ValueError, match="version must match"):
        release.deliver(**(args | {"version": "0.2.0", "tag": "v0.2.0"}), publish=True)
    for identity in ((SOURCE, True), (SOURCE, None)):
        monkeypatch.setattr(release, "source_identity", lambda *args, identity=identity: identity)
        with pytest.raises(ValueError, match="unchanged checkout"):
            release.deliver(**args, publish=True)
    assert not state["calls"] and not state["uploads"]


def test_untrusted_run_or_existing_tag_release_never_mutates(delivery):
    args, state = delivery
    complete_release(args)
    baseline = deepcopy(state["run"])
    for changes in (
        {"id": 43},
        {"event": "pull_request"},
        {"head_branch": "other"},
        {"path": ".github/workflows/other.yml"},
        {"head_sha": "b" * 40},
        {"status": "in_progress"},
        {"conclusion": "failure"},
        {"repository": {"full_name": "other/harmony"}},
    ):
        state["run"] = baseline | changes
        with pytest.raises(ValueError):
            release.deliver(**args, publish=True)
        assert not mutations(state) and not state["uploads"]
    state["run"] = baseline
    for existing in ("/releases/tags/", "/git/ref/tags/"):
        state["existing"] = existing
        with pytest.raises(ValueError, match="already exists"):
            release.deliver(**args, publish=True)
        assert not mutations(state) and not state["uploads"]


def test_upload_failure_or_post_upload_drift_never_publishes(delivery):
    args, state = delivery
    add_runtimes(args, ("macos-arm64", "windows-x86_64"))
    add_mcpb(args)
    complete_release(args)
    state["existing"] = "never-match"
    originals = {path: path.read_bytes() for path in args["directory"].iterdir()}
    for failure in (
        "upload_error",
        "wrong_digest",
        "tag_moved",
        "wrong_release_tag",
        "missing_asset",
        "extra_asset",
        "upload_file_drift",
        "upload_mcpb_drift",
        "upload_claude_drift",
    ):
        state["calls"].clear()
        state["uploads"].clear()
        state[failure] = True
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            release.deliver(**args, publish=True)
        assert mutations(state)[-1][1]["draft"] is True
        state[failure] = False
        for path, data in originals.items():
            path.write_bytes(data)


def test_github_adapter_uses_patch_and_only_accepts_404_as_absent(monkeypatch):
    actual = []

    def run(arguments, **kwargs):
        actual.append((arguments, kwargs))
        return subprocess.CompletedProcess(arguments, 0, '{"id": 7}', "")

    monkeypatch.setattr(release.subprocess, "run", run)
    assert release.github("repos/example/harmony/releases/7", payload={"draft": False}, method="PATCH") == {"id": 7}
    assert actual[0][0][-4:] == ["--method", "PATCH", "--input", "-"]
    assert json.loads(actual[0][1]["input"]) == {"draft": False}
    for status in (404, 403, 500):
        monkeypatch.setattr(
            release.subprocess,
            "run",
            lambda *a, status=status, **kw: subprocess.CompletedProcess(a, 1, "", f"gh: failure (HTTP {status})"),
        )
        if status == 404:
            assert release.github("repos/example/harmony/releases/tags/v0.1.0", missing_ok=True) is None
        else:
            with pytest.raises(ValueError, match="GitHub request failed"):
                release.github("repos/example/harmony/releases/tags/v0.1.0", missing_ok=True)


def test_action_created_draft_is_verified_without_another_upload(delivery):
    args, state = delivery
    complete_release(args)
    assets = release.deliver(**args, release_id=7)
    assert len(assets) == 37 and not state["uploads"]
    assert mutations(state) == [("repos/example/harmony/releases/7", {"draft": False, "make_latest": "true"}, "PATCH")]


def test_action_created_draft_drift_never_publishes(delivery):
    args, state = delivery
    complete_release(args)
    for failure in ("wrong_digest", "tag_moved", "wrong_release_tag", "missing_asset", "extra_asset"):
        state["calls"].clear()
        state[failure] = True
        with pytest.raises(ValueError):
            release.deliver(**args, release_id=7)
        assert not mutations(state) and not state["uploads"]
        state[failure] = False
    for changes in ({"release_id": 0}, {"release_id": 7, "publish": True}):
        state["calls"].clear()
        with pytest.raises(ValueError, match="positive draft release ID"):
            release.deliver(**args, **changes)
        assert not state["calls"]


def test_workflow_prepares_and_publishes_the_selected_artifacts(delivery, monkeypatch, capsys):
    args, state = delivery
    args["directory"] = args["directory"].rename(args["directory"].with_name("reviewed-runtime"))
    monkeypatch.chdir(Path(__file__).parents[2])
    monkeypatch.setattr(sys, "argv", sys.argv.copy())
    environment = {
        "SOURCE_REF": "refs/heads/main",
        "DEFAULT_BRANCH": "main",
        "RELEASE_VERSION": "0.1.0",
        "RELEASE_OPERATION": "publish",
        "REVIEW_RUN_ID": "42",
        "RELEASE_TAG": "v0.1.0",
        "SOURCE_COMMIT": SOURCE,
        "RELEASE_REPOSITORY": "example/harmony",
        "RUNNER_TEMP": str(args["directory"].parent),
    }
    state["existing"] = "never-match"
    prepare = workflow_python("Validate trusted source and version")
    validate = workflow_python("Validate the exact reviewed files")
    publish = workflow_python("Verify uploaded assets and publish")
    desktop = {"macos-arm64", "macos-x86_64", "windows-x86_64", "linux-x86_64"}
    for selection, targets, bundle in (
        ("desktop", desktop, True),
        ("all", set(release.NATIVE_TARGETS), True),
    ):
        state["calls"].clear()
        state["uploads"].clear()
        existing = args.get("runtime_checksums", {release.TARGET: args["digest"]})
        additions = targets - set(existing)
        if additions:
            add_runtimes(args, sorted(additions))
        checksums = args.get("runtime_checksums", {release.TARGET: args["digest"]})
        for path in args["directory"].glob("*-claude-*"):
            path.unlink()
        if bundle:
            add_mcpb(args)
        add_claude(args)
        output = args["directory"].parent / f"outputs-{selection}-{bundle}"
        for name, value in (
            environment
            | {
                "RELEASE_TARGET": selection,
                "INCLUDE_MCPB": "true" if bundle else "false",
                "MCPB_SHA256": args.get("mcpb_digest") or "",
                "GITHUB_OUTPUT": str(output),
                "ARCHIVE_SHA256": args["digest"] if selection == release.TARGET else "",
                "RUNTIME_SHA256": "" if selection == release.TARGET else json.dumps(checksums),
            }
        ).items():
            monkeypatch.setenv(name, value)
        exec(prepare, {})
        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
        matrix = json.loads(outputs["matrix"])["include"]
        assert {row["target"] for row in matrix} == targets
        assert all(row["architecture"] == ("arm64" if row["target"].endswith("arm64") else "x64") for row in matrix)
        assert json.loads(outputs["checksums"]) == checksums and not state["calls"]
        pattern = outputs["artifact_pattern"]
        assert pattern.startswith("harmony-0.1.0-") and pattern.endswith(SOURCE) and "*" not in pattern
        assert all(target in pattern for target in targets)
        claude_pattern = outputs["claude_artifact_pattern"]
        assert "-claude-" in claude_pattern and "linux-arm64" not in claude_pattern
        if selection == "desktop":
            assert "linux-arm64" not in pattern
        monkeypatch.setenv("RUNTIME_CHECKSUMS", outputs["checksums"])
        with pytest.raises(SystemExit) as exited:
            exec(validate, {})
        assert exited.value.code == 0 and capsys.readouterr().out.startswith("Validated without publishing:")
        assert not mutations(state) and not state["uploads"]
        emitted = output.read_text().split("files<<HARMONY_RELEASE_FILES\n", 1)[1]
        files = emitted.split("\nHARMONY_RELEASE_FILES", 1)[0].splitlines()
        assert len(files) == 3 * len(targets) + 5 * len(targets & set(release.CLAUDE_TARGETS)) + (5 if bundle else 0)
        assert set(files) == {str(path.resolve()) for path in args["directory"].iterdir()}
        monkeypatch.setenv("RELEASE_ID", "7")
        with pytest.raises(SystemExit) as exited:
            exec(publish, {})
        assert exited.value.code == 0 and capsys.readouterr().out.startswith("Published:")
        assert not state["uploads"]
        assert mutations(state) == [
            ("repos/example/harmony/releases/7", {"draft": False, "make_latest": "true"}, "PATCH")
        ]


@pytest.mark.parametrize("source_ref", ["refs/heads/build-fixes", "refs/tags/v0.1.0", "refs/pull/1/merge"])
def test_workflow_review_builds_accept_branches_only(tmp_path, monkeypatch, source_ref):
    monkeypatch.chdir(Path(__file__).parents[2])
    output = tmp_path / "outputs"
    for name, value in {
        "SOURCE_REF": source_ref,
        "DEFAULT_BRANCH": "main",
        "RELEASE_OPERATION": "build",
        "RELEASE_VERSION": "0.1.0",
        "RELEASE_TARGET": "desktop",
        "SOURCE_COMMIT": SOURCE,
        "GITHUB_OUTPUT": str(output),
    }.items():
        monkeypatch.setenv(name, value)
    prepare = workflow_python("Validate trusted source and version")
    if source_ref.startswith("refs/heads/"):
        exec(prepare, {})
        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
        assert len(json.loads(outputs["matrix"])["include"]) == 4
        assert json.loads(outputs["checksums"]) == {}
        assert outputs["artifact_pattern"].endswith(SOURCE)
    else:
        with pytest.raises(SystemExit, match="branch"):
            exec(prepare, {})
        assert not output.exists()


def test_workflow_rejects_invalid_publication_and_prepares_builds(tmp_path, monkeypatch):
    monkeypatch.chdir(Path(__file__).parents[2])
    prepare = workflow_python("Validate trusted source and version")
    targets = [target for target in release.NATIVE_TARGETS if target != "linux-arm64"]
    checksums = dict.fromkeys(targets, "c" * 64)
    environment = {
        "SOURCE_REF": "refs/heads/main",
        "DEFAULT_BRANCH": "main",
        "RELEASE_VERSION": "0.1.0",
        "RELEASE_TARGET": "desktop",
        "RELEASE_OPERATION": "publish",
        "REVIEW_RUN_ID": "42",
        "RELEASE_TAG": "v0.1.0",
        "SOURCE_COMMIT": SOURCE,
        "ARCHIVE_SHA256": "",
        "RUNTIME_SHA256": json.dumps(checksums),
        "INCLUDE_MCPB": "false",
        "MCPB_SHA256": "",
    }
    duplicate = json.dumps(checksums)[:-1] + ', "macos-arm64": "' + "c" * 64 + '"}'
    changes = (
        {"SOURCE_REF": "refs/heads/feature"},
        {"INCLUDE_MCPB": "true"},
        {"INCLUDE_MCPB": "true", "MCPB_SHA256": "wrong"},
        {"MCPB_SHA256": "c" * 64},
        {"RELEASE_VERSION": "0.2.0"},
        {"RELEASE_TARGET": "windows-arm64"},
        {"RUNTIME_SHA256": ""},
        {"RUNTIME_SHA256": "[]"},
        {"RUNTIME_SHA256": "{"},
        {"RUNTIME_SHA256": duplicate},
        {"RUNTIME_SHA256": json.dumps({release.TARGET: "c" * 64})},
        {"RUNTIME_SHA256": json.dumps(checksums | {"linux-arm64": "c" * 64})},
        {"RUNTIME_SHA256": json.dumps(checksums | {"windows-x86_64": "wrong"})},
        {"RUNTIME_SHA256": json.dumps(checksums | {"windows-x86_64": 1})},
        {"ARCHIVE_SHA256": "c" * 64},
        {"ARCHIVE_SHA256": "c" * 64, "RUNTIME_SHA256": "", "RELEASE_TARGET": "windows-x86_64"},
        {"REVIEW_RUN_ID": "0"},
        {"SOURCE_COMMIT": "main"},
        {"RELEASE_TAG": "v0.2.0"},
    )
    for index, change in enumerate(changes):
        output = tmp_path / str(index)
        with monkeypatch.context() as context:
            for name, value in (environment | change | {"GITHUB_OUTPUT": str(output)}).items():
                context.setenv(name, value)
            with pytest.raises((SystemExit, ValueError)):
                exec(prepare, {})
        assert not output.exists()
    for selection in (*release.NATIVE_TARGETS, "desktop", "all"):
        output = tmp_path / selection
        for name, value in (
            environment
            | {
                "RELEASE_OPERATION": "build",
                "RELEASE_TARGET": selection,
                "ARCHIVE_SHA256": "",
                "RUNTIME_SHA256": "",
                "GITHUB_OUTPUT": str(output),
            }
        ).items():
            monkeypatch.setenv(name, value)
        exec(prepare, {})
        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
        assert json.loads(outputs["checksums"]) == {}
        count = len(json.loads(outputs["matrix"])["include"])
        assert count == (4 if selection == "desktop" else 5 if selection == "all" else 1)


def test_workflow_packs_selected_native_inputs_as_a_closed_review_set(delivery, monkeypatch):
    args, _ = delivery
    add_runtimes(args, ("macos-arm64", "windows-x86_64"))
    add_mcpb(args)
    for path in release.mcpb_assets(args["directory"], "0.1.0"):
        path.unlink()
    directory = args["directory"].rename(args["directory"].with_name("mcpb-native"))
    monkeypatch.chdir(directory.parent)
    for name, value in {
        "RUNNER_TEMP": str(directory.parent),
        "RELEASE_VERSION": "0.1.0",
        "SOURCE_COMMIT": SOURCE,
        "RUNTIME_MATRIX": json.dumps({"include": [{"target": target} for target in args["runtime_checksums"]]}),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(release.shutil, "which", lambda _: "/fixture/npm")
    monkeypatch.setattr(release.subprocess, "run", fixture_bundle_pack)
    exec(workflow_python("Package reviewed native inputs as MCPB"), {})
    for path in release.mcpb_assets(directory.parent / "dist/mcpb", "0.1.0"):
        shutil.copy2(path, directory / path.name)
    digest = hashlib.sha256(release.mcpb_assets(directory, "0.1.0")[0].read_bytes()).hexdigest()
    assert (
        len(release.validate_asset_set(directory, "0.1.0", SOURCE, args["runtime_checksums"], mcpb_digest=digest)) == 14
    )


def test_claude_upload_assets_promote_with_native_and_optional_mcpb(delivery):
    args, state = delivery
    add_runtimes(args, ("macos-arm64", "windows-x86_64"))
    add_mcpb(args)
    complete_release(args)
    state["existing"] = "never-match"
    assets = release.deliver(**args)
    assert len(assets) == 37 and not mutations(state)
    prompt = next(path for path in assets if path.name.endswith("-setup.md"))
    original = prompt.read_bytes()
    prompt.write_text("unreviewed instructions")
    state["calls"].clear()
    with pytest.raises(ValueError, match="checksums or source metadata"):
        release.deliver(**args, publish=True)
    assert not state["calls"] and not state["uploads"]
    prompt.write_bytes(original)
    release.deliver(**args, publish=True)
    assert len(state["uploads"]) == 1 and len(mutations(state)) == 3
    assert str(prompt.resolve()) in state["uploads"][0]
    assert mutations(state)[-1][1]["draft"] is False


@pytest.mark.skipif(sys.platform == "win32", reason="MCPB packing preserves POSIX symlinks")
def test_mcpb_preserves_file_and_directory_symlinks(delivery):
    args, state = delivery
    links = {
        "_internal/libalias": "payload.bin",
        "_internal/Python.framework/Versions/Current": "A",
        "_internal/Python.framework/Python": "Versions/Current/Python",
    }
    args.update(
        candidate(
            args["directory"].with_name("linked-runtime"),
            symlinks=links,
            extra_files={
                "_internal/payload.bin": b"library",
                "_internal/Python.framework/Versions/A/Python": b"framework",
            },
        )
    )
    add_mcpb(args)
    archive, sidecar, metadata, *_ = release.mcpb_assets(args["directory"], "0.1.0")
    with ZipFile(archive) as packed:
        for name, target in links.items():
            entry = packed.getinfo("server/linux-x86_64/" + name)
            assert stat.S_ISLNK(entry.external_attr >> 16)
            assert packed.read(entry) == os.fsencode(target)
    assert len(release.deliver(**args)) == 8 and not mutations(state)
    original = archive.read_bytes()
    for variant in ("target", "type"):
        archive.write_bytes(original)
        with ZipFile(archive) as packed:
            entries = [(entry, packed.read(entry)) for entry in packed.infolist()]
        with ZipFile(archive, "w") as packed:
            for entry, data in entries:
                if entry.filename.endswith("/libalias"):
                    if variant == "target":
                        data = b"../../outside"
                    else:
                        entry.external_attr = (stat.S_IFREG | 0o644) << 16
                packed.writestr(entry, data)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        sidecar.write_text(f"{digest}  {archive.name}\n")
        metadata.write_text(json.dumps(json.loads(metadata.read_text()) | {"sha256": digest}))
        with pytest.raises(ValueError):
            release.validate_mcpb_assets(args["directory"], "0.1.0", SOURCE, {release.TARGET: args["digest"]}, digest)


def test_incomplete_selection_cannot_be_published_as_latest(delivery):
    args, state = delivery
    for mode in ({"publish": True}, {"release_id": 7}):
        with pytest.raises(ValueError, match="Publishing latest requires"):
            release.deliver(**args, **mode)
        assert not state["calls"] and not state["uploads"]


def test_latest_publication_requires_each_desktop_distribution(delivery):
    args, state = delivery
    complete_release(args)
    changes = (
        {"runtime_checksums": {k: v for k, v in args["runtime_checksums"].items() if k != "windows-x86_64"}},
        {"mcpb_digest": None},
        {"include_claude_zip": False},
    )
    for missing in changes:
        with pytest.raises(ValueError, match="Publishing latest requires"):
            release.deliver(**(args | missing), publish=True)
        assert not state["calls"] and not state["uploads"]
