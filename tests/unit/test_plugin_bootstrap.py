"""Plugin bootstrap boundaries use isolated transport and executable fixtures."""

import hashlib
import importlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
plugin_check = importlib.import_module("check_plugin")
linux = pytest.mark.skipif(
    sys.platform != "linux" or platform.machine() != "x86_64", reason="Launcher targets GNU Linux x86_64"
)
NATIVE = r"""#!/bin/sh
set -eu
printf '%s\n' "$@" > "$HARMONY_PLUGIN_NATIVE_ARGS"
printf 'EXEC\n' >> "$HARMONY_PLUGIN_NATIVE_LOG"
if [ "${HARMONY_PLUGIN_NATIVE_MODE:-echo}" = hold ]; then exec sleep 30; fi
cat
exit "${HARMONY_PLUGIN_NATIVE_EXIT:-0}"
"""


def make_archive(path, variant="valid", *, target="linux-x86_64", version="0.1.0"):
    identity = {"version": version, "target": target, "source_commit": "a" * 40, "source_dirty": False}
    stem = f"harmony-{version}-{target}/"
    entries = {
        "harmony": NATIVE.encode(),
        "_internal/data": b"fixture",
        "_internal/harmony_client/_build.json": json.dumps(identity).encode(),
    }
    if variant == "missing-internal":
        entries = {"harmony": NATIVE.encode()}
    if variant == "marker":
        entries[".complete"] = b"untrusted marker"
    if variant == "traversal":
        entries["../escaped"] = b"must not escape"
    if variant == "wrong-root":
        stem = "another-runtime/"
    with tarfile.open(path, "w:gz") as packed:
        for name, data in entries.items():
            member = tarfile.TarInfo(stem + name)
            member.size = len(data)
            member.mode = 0o755 if name == "harmony" else 0o644
            if variant == "executable-link" and name == "harmony":
                member.type = tarfile.SYMTYPE
                member.linkname = "_internal/data"
                member.size = 0
            packed.addfile(member, io.BytesIO(data) if member.isfile() else None)
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def fixture_factory(tmp_path):
    counter = 0

    def create(variant="valid", *, target="linux-x86_64"):
        nonlocal counter
        counter += 1
        directory = tmp_path / f"case {counter} with spaces"
        directory.mkdir()
        source, command, arguments = plugin_check.plugin_configuration(ROOT)
        installed = directory / "installed plugin"
        shutil.copytree(source, installed)
        archive = directory / "runtime.tar.gz"
        digest = make_archive(archive, variant, target=target)
        _, url = plugin_check.fixture_release("0.1.0", target=target)
        archive.with_name(archive.name + ".sha256").write_text(f"{digest}  {url.rsplit('/', 1)[-1]}\n")
        tools = directory / "fixture tools"
        tools.mkdir()
        curl = tools / "curl"
        curl.write_text(plugin_check.FIXTURE_CURL)
        curl.chmod(0o755)
        if target.startswith("macos-"):
            uname = tools / "uname"
            uname.write_text(
                '#!/bin/sh\ncase "$1" in -s) echo Darwin ;; -m) echo ' + target.removeprefix("macos-") + " ;; esac\n"
            )
            uname.chmod(0o755)
        environment = plugin_check.clean_environment(directory) | {
            "PATH": str(tools) + os.pathsep + os.defpath,
            "XDG_CACHE_HOME": str(directory / "cache with spaces"),
            "HARMONY_PLUGIN_FIXTURE_ARCHIVE": str(archive),
            "HARMONY_PLUGIN_FIXTURE_URL": url,
            "HARMONY_PLUGIN_FIXTURE_LOG": str(directory / "requests"),
            "HARMONY_PLUGIN_NATIVE_LOG": str(directory / "native calls"),
            "HARMONY_PLUGIN_NATIVE_ARGS": str(directory / "native args"),
        }
        executable = Path(command.replace("${CURSOR_PLUGIN_ROOT}", str(installed)))

        def run(*args, text="message\n", changes=None):
            return subprocess.run(
                [str(executable), *(args or arguments)],
                cwd=directory,
                env=environment | (changes or {}),
                input=text,
                text=True,
                capture_output=True,
                timeout=15,
            )

        return SimpleNamespace(
            root=directory,
            plugin=installed,
            executable=executable,
            arguments=arguments,
            archive=archive,
            digest=digest,
            env=environment,
            curl=curl,
            run=run,
            cache=Path(environment["XDG_CACHE_HOME"]) / "harmony/runtimes",
        )

    return create


def requests(case):
    path = Path(case.env["HARMONY_PLUGIN_FIXTURE_LOG"])
    return path.read_text().count("REQUEST\n") if path.exists() else 0


def assert_no_install(case):
    assert not Path(case.env["HARMONY_PLUGIN_NATIVE_LOG"]).exists()
    if case.cache.exists():
        assert not any(path.is_dir() for path in case.cache.iterdir())
    assert not (case.root / "escaped").exists()


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)


def test_marketplace_resolves_one_installed_plugin_with_spaces(tmp_path):
    source, command, arguments = plugin_check.plugin_configuration(ROOT)
    installed = tmp_path / "copied plugin with spaces"
    shutil.copytree(source, installed)
    executable = Path(command.replace("${CURSOR_PLUGIN_ROOT}", str(installed)))
    assert executable.is_relative_to(installed) and os.access(executable, os.X_OK)
    assert not (executable.parent.parent / "runtime.tsv").exists()
    assert arguments == ["--profile", "production", "mcp", "serve"]
    claude_catalog = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    cursor_catalog = json.loads((ROOT / ".cursor-plugin/marketplace.json").read_text())
    assert claude_catalog["name"] == cursor_catalog["name"]
    assert claude_catalog["owner"] == cursor_catalog["owner"]
    assert claude_catalog["plugins"] == [{"name": "harmony", "source": "./plugins/harmony"}]
    claude_manifest = json.loads((installed / ".claude-plugin/plugin.json").read_text())
    cursor_manifest = json.loads((installed / ".cursor-plugin/plugin.json").read_text())
    assert {key: value for key, value in claude_manifest.items() if key != "mcpServers"} == {
        key: value for key, value in cursor_manifest.items() if key != "mcpServers"
    }
    codex_manifest = json.loads((installed / ".codex-plugin/plugin.json").read_text())
    assert codex_manifest["name"] == cursor_manifest["name"]
    assert codex_manifest["version"] == cursor_manifest["version"]
    assert codex_manifest["author"] == cursor_manifest["author"]
    assert "mcpServers" not in codex_manifest
    skills = installed / codex_manifest["skills"]
    assert skills.is_relative_to(installed) and (skills / "harmony-setup/SKILL.md").is_file()
    assert claude_manifest["mcpServers"] == (
        "https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/latest/download/harmony.mcpb"
    )
    assert claude_manifest["mcpServers"].endswith(".mcpb")
    copied = tmp_path / "metadata fixture"
    (copied / ".cursor-plugin").mkdir(parents=True)
    shutil.copy2(ROOT / ".cursor-plugin/marketplace.json", copied / ".cursor-plugin/marketplace.json")
    shutil.copytree(source, copied / "plugins/harmony")
    config_file = copied / "plugins/harmony/mcp.json"
    config = json.loads(config_file.read_text())
    config["mcpServers"]["harmony"]["args"] = ["setup"]
    config_file.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="never a login"):
        plugin_check.plugin_configuration(copied)


@pytest.mark.skipif(os.name == "nt", reason="Private fixture preparation generates POSIX shell commands")
def test_fixture_preparation_preserves_source_and_existing_output(tmp_path):
    source, _, _ = plugin_check.plugin_configuration(ROOT)
    before = (source / "bin/install-runtime").read_bytes()
    archive = tmp_path / "runtime.tar.gz"
    digest = make_archive(archive)
    with pytest.raises(ValueError, match="SHA-256"):
        plugin_check.prepare_fixture(ROOT, archive, "b" * 64, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()
    output = tmp_path / "private handoff with spaces"
    executable, _, identity, _ = plugin_check.prepare_fixture(ROOT, archive, digest, output)
    assert executable.is_file() and plugin_check.stamped_version(identity).startswith("0.1.0+")
    assert (source / "bin/install-runtime").read_bytes() == before
    assert (output / "prepare.sh").stat().st_mode & 0o111
    result = subprocess.run(["sh", "-n", str(output / "prepare.sh")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    with pytest.raises(FileExistsError):
        plugin_check.prepare_fixture(ROOT, archive, digest, output)
    assert (source / "bin/install-runtime").read_bytes() == before


@linux
def test_cold_and_cached_launch_preserve_stdio_arguments_and_exit(fixture_factory):
    case = fixture_factory()
    result = case.run(changes={"HARMONY_PLUGIN_NATIVE_EXIT": "17"})
    assert result.returncode == 17 and result.stdout == "message\n", result.stderr
    assert Path(case.env["HARMONY_PLUGIN_NATIVE_ARGS"]).read_text().splitlines() == case.arguments
    assert requests(case) == 3
    flags = Path(case.env["HARMONY_PLUGIN_FIXTURE_LOG"]).read_text().splitlines()
    assert flags[1] == "--disable" and flags[flags.index("--proto") + 1] == "=https"
    assert flags[flags.index("--proto-redir") + 1] == "=https"
    result = case.run(
        "--profile", "production", "validate", "relative file.json", changes={"HARMONY_PLUGIN_FIXTURE_MODE": "http"}
    )
    assert result.returncode == 0 and result.stdout == "message\n" and requests(case) == 3
    assert Path(case.env["HARMONY_PLUGIN_NATIVE_ARGS"]).read_text().splitlines()[-1] == "relative file.json"
    assert not list(case.cache.glob(".install-*"))


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="Uses POSIX setup")
@pytest.mark.parametrize(
    "latest",
    [
        "https://example.invalid/releases/tag/v0.1.0",
        "https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/tag/v../escape",
        "https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/tag/v0.1.0?override=1",
        "https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/tag/v",
    ],
)
def test_invalid_latest_never_downloads_an_archive(fixture_factory, latest):
    target = "macos-arm64" if sys.platform == "darwin" else "linux-x86_64"
    case = fixture_factory(target=target)
    result = subprocess.run(
        [str(case.plugin / "bin/install-runtime")],
        env=case.env | {"HARMONY_PLUGIN_FIXTURE_LATEST_URL": latest},
        input="",
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 1 and not result.stdout and requests(case) == 1
    assert_no_install(case)


@linux
@pytest.mark.parametrize("utility,value", [("uname", "Darwin"), ("getconf", "glibc 2.34")])
def test_unsupported_linux_host_never_downloads(fixture_factory, utility, value):
    case = fixture_factory()
    tool = case.curl.parent / utility
    tool.write_text("#!/bin/sh\nprintf '%s\\n' '" + value + "'\n")
    tool.chmod(0o755)
    result = case.run()
    assert result.returncode == 1 and not result.stdout and requests(case) == 0


@linux
def test_download_or_archive_failure_never_executes_partial_runtime(fixture_factory):
    for variant in (
        "http",
        "partial",
        "corrupt",
        "gzip",
        "wrong-root",
        "traversal",
        "missing-internal",
        "marker",
        "executable-link",
    ):
        case = fixture_factory(variant)
        changes = {}
        if variant in {"http", "partial", "corrupt"}:
            changes["HARMONY_PLUGIN_FIXTURE_MODE"] = variant
        if variant == "gzip":
            case.archive.write_bytes(b"not gzip")
            digest = hashlib.sha256(case.archive.read_bytes()).hexdigest()
            case.archive.with_name(case.archive.name + ".sha256").write_text(
                f"{digest}  harmony-0.1.0-linux-x86_64.tar.gz\n"
            )
        result = case.run(changes=changes)
        assert result.returncode == 1 and not result.stdout, (variant, result.stderr)
        assert_no_install(case)


@linux
def test_concurrent_starts_install_once(fixture_factory):
    case = fixture_factory()
    processes = [
        subprocess.Popen(
            [str(case.executable), *case.arguments],
            cwd=case.root,
            env=case.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    try:
        for index, process in enumerate(processes):
            output, errors = process.communicate(input=f"message {index}\n", timeout=20)
            assert process.returncode == 0 and output == f"message {index}\n", errors
    finally:
        for process in processes:
            stop(process)
    assert requests(case) == 3 and not list(case.cache.glob(".install-*"))


@linux
def test_interrupted_download_cleans_and_can_retry(fixture_factory):
    case = fixture_factory()
    process = subprocess.Popen(
        [str(case.executable), *case.arguments],
        cwd=case.root,
        env=case.env | {"HARMONY_PLUGIN_FIXTURE_MODE": "wait"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 5
        while not requests(case):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        process.terminate()
        output, errors = process.communicate(timeout=5)
        assert process.returncode == 143 and not output, errors
    finally:
        stop(process)
    assert_no_install(case)
    result = case.run()
    assert result.returncode == 0 and result.stdout == "message\n" and requests(case) == 4


@linux
def test_running_native_process_releases_lock_and_receives_signals(fixture_factory):
    case = fixture_factory()
    process = subprocess.Popen(
        [str(case.executable), *case.arguments],
        cwd=case.root,
        env=case.env | {"HARMONY_PLUGIN_NATIVE_MODE": "hold"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 8
        while not Path(case.env["HARMONY_PLUGIN_NATIVE_LOG"]).exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        second = case.run()
        assert second.returncode == 0 and second.stdout == "message\n" and requests(case) == 3
        assert str(case.executable).encode() not in Path(f"/proc/{process.pid}/cmdline").read_bytes()
        process.terminate()
        process.communicate(timeout=5)
        assert process.returncode == -15
    finally:
        stop(process)


@linux
def test_incomplete_cached_installation_is_repaired(fixture_factory):
    case = fixture_factory()
    assert case.run().returncode == 0
    entry = next(path for path in case.cache.iterdir() if path.is_dir())
    shutil.rmtree(entry / "_internal")
    result = case.run()
    assert result.returncode == 0 and result.stdout == "message\n" and requests(case) == 6
    assert (entry / "_internal/data").read_bytes() == b"fixture"


@pytest.mark.skipif(
    sys.platform not in {"darwin", "linux"}, reason="POSIX setup adapters require the host's native utilities"
)
def test_native_setup_returns_cached_executable_and_rejects_bad_downloads(fixture_factory):
    targets = ("macos-arm64", "macos-x86_64") if sys.platform == "darwin" else ("linux-x86_64",)
    for target in targets:
        case = fixture_factory(target=target)
        installer = case.plugin / "bin/install-runtime"

        def run(changes=None, *, installer=installer, case=case):
            return subprocess.run(
                [str(installer), "--cached"],
                env=case.env | (changes or {}),
                input="",
                text=True,
                capture_output=True,
                timeout=15,
            )

        first = run()
        assert first.returncode == 0, first.stderr
        executable = Path(first.stdout.strip())
        assert executable.is_relative_to(case.cache) and executable.is_file()
        assert executable.read_text() == NATIVE and executable.stat().st_mode & 0o111
        assert (executable.parent / ".complete").read_text().strip() == case.digest
        later = run({"HARMONY_PLUGIN_FIXTURE_MODE": "http"})
        assert later.returncode == 0 and later.stdout == first.stdout and requests(case) == 3
        assert not list(case.cache.glob(".install-*"))
        if target.startswith("macos-"):
            denied = fixture_factory(target=target)
            tools = denied.curl.parent
            (tools / "shlock").write_text('#!/bin/sh\nprintf "shlock: open: Operation not permitted\\n" >&2\nexit 1\n')
            (tools / "shlock").chmod(0o755)
            (tools / "sleep").write_text('#!/bin/sh\nprintf "unexpected retry\\n" >&2\nexit 99\n')
            (tools / "sleep").chmod(0o755)
            denied_result = subprocess.run(
                [str(denied.plugin / "bin/install-runtime")],
                env=denied.env,
                input="",
                text=True,
                capture_output=True,
                timeout=5,
            )
            assert denied_result.returncode == 1 and not denied_result.stdout
            assert "approval" in denied_result.stderr and "unexpected retry" not in denied_result.stderr
            assert requests(denied) == 0
            assert_no_install(denied)
        for variant in ("http", "corrupt", "traversal", "missing-internal", "marker", "executable-link"):
            bad = fixture_factory(variant, target=target)
            result = subprocess.run(
                [str(bad.plugin / "bin/install-runtime")],
                env=bad.env | ({"HARMONY_PLUGIN_FIXTURE_MODE": variant} if variant in {"http", "corrupt"} else {}),
                input="",
                text=True,
                capture_output=True,
                timeout=15,
            )
            assert result.returncode and not result.stdout, (target, variant, result.stderr)
            assert_no_install(bad)


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="Uses native POSIX setup utilities")
def test_release_sidecar_installation_reuses_verified_cache_without_network(fixture_factory):
    target = "macos-arm64" if sys.platform == "darwin" else "linux-x86_64"
    case = fixture_factory(target=target)
    installer = case.plugin / "bin/install-runtime"

    def run(changes=None):
        return subprocess.run(
            [str(installer), "--cached"],
            env=case.env | (changes or {}),
            input="",
            text=True,
            capture_output=True,
            timeout=15,
        )

    first = run()
    assert first.returncode == 0, first.stderr
    executable = Path(first.stdout.strip())
    assert executable == case.cache / f"0.1.0-{target}-{case.digest}/harmony" and executable.read_text() == NATIVE
    assert (executable.parent / ".complete").read_text().strip() == case.digest
    assert requests(case) == 3
    log = Path(case.env["HARMONY_PLUGIN_FIXTURE_LOG"]).read_text()
    assert case.env["HARMONY_PLUGIN_FIXTURE_URL"] + ".sha256\n" in log
    assert "--max-filesize\n4096\n" in log
    sidecar = case.archive.with_name(case.archive.name + ".sha256")
    original = sidecar.read_text()
    sidecar.unlink()
    cached = run({"HARMONY_PLUGIN_FIXTURE_MODE": "http"})
    assert cached.returncode == 0 and cached.stdout == first.stdout and requests(case) == 3
    sidecar.write_text(original)
    (executable.parent / ".complete").write_text("invalid checksum")
    repaired = run()
    assert repaired.returncode == 0 and repaired.stdout == first.stdout and requests(case) == 6
    assert not list(case.cache.glob(".install-*"))


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="Uses native POSIX setup utilities")
@pytest.mark.parametrize("variant", ["missing", "malformed", "wrong-name", "multiple", "oversized", "mismatch"])
def test_release_sidecar_errors_never_install_or_execute(fixture_factory, variant):
    target = "macos-arm64" if sys.platform == "darwin" else "linux-x86_64"
    case = fixture_factory(target=target)
    sidecar = case.archive.with_name(case.archive.name + ".sha256")
    if variant == "missing":
        sidecar.unlink()
    else:
        value = {
            "malformed": "not a checksum\n",
            "wrong-name": case.digest + "  another-archive.tar.gz\n",
            "multiple": sidecar.read_text() * 2,
            "oversized": "a" * 4097,
            "mismatch": sidecar.read_text().replace(case.digest, "a" * 64),
        }[variant]
        sidecar.write_text(value)
    result = subprocess.run(
        [str(case.plugin / "bin/install-runtime")],
        env=case.env,
        input="",
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 1 and not result.stdout and "checksum" in result.stderr.lower()
    assert requests(case) == (3 if variant == "mismatch" else 2)
    assert_no_install(case)


@pytest.mark.skipif(
    sys.platform not in {"darwin", "linux"}, reason="POSIX setup adapters require the host's native utilities"
)
def test_native_setup_concurrent_starts_download_once(fixture_factory):
    case = fixture_factory(target="macos-arm64" if sys.platform == "darwin" else "linux-x86_64")
    processes = []
    try:
        for _ in range(4):
            processes.append(
                subprocess.Popen(
                    [str(case.plugin / "bin/install-runtime")],
                    env=case.env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
        paths = []
        for process in processes:
            out, err = process.communicate(timeout=15)
            assert process.returncode == 0, err
            paths.append(out)
        assert len(set(paths)) == 1 and Path(paths[0].strip()).is_file() and requests(case) == 6
    finally:
        for process in processes:
            stop(process)


@pytest.mark.skipif(sys.platform != "win32", reason="Uses native Windows PowerShell and executable")
@pytest.mark.parametrize("variant", ["valid", "missing", "wrong-name", "multiple", "oversized", "mismatch"])
def test_windows_release_sidecar_cold_install_and_failure_boundaries(tmp_path, variant):
    plugin = tmp_path / "plugin"
    (plugin / "bin").mkdir(parents=True)
    installer = plugin / "bin/install-runtime.ps1"
    shutil.copy2(ROOT / "plugins/harmony/bin/install-runtime.ps1", installer)
    stem = "harmony-0.1.0-windows-x86_64"
    archive = tmp_path / "runtime.zip"
    with ZipFile(archive, "w") as packed:
        packed.write(Path(os.environ["SystemRoot"]) / "System32/cmd.exe", stem + "/harmony.exe")
        packed.writestr(stem + "/_internal/data", b"fixture")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    url = f"https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/download/v0.1.0/{stem}.zip"
    sidecar = tmp_path / "runtime.sha256"
    text = f"{digest}  {stem}.zip\r\n"
    if variant == "wrong-name":
        text = f"{digest}  another.zip\n"
    elif variant == "multiple":
        text *= 2
    elif variant == "oversized":
        text = "a" * 4097
    elif variant == "mismatch":
        text = text.replace(digest, "a" * 64)
    if variant != "missing":
        sidecar.write_bytes(text.encode())
    wrapper = tmp_path / "fixture.ps1"
    wrapper.write_text(plugin_check.FIXTURE_POWERSHELL)
    log = tmp_path / "requests"
    local = tmp_path / "local-app-data"
    environment = os.environ | {
        "LOCALAPPDATA": str(local),
        "PROCESSOR_ARCHITECTURE": "AMD64",
        "HARMONY_PLUGIN_FIXTURE_ARCHIVE": str(archive),
        "HARMONY_PLUGIN_FIXTURE_SIDECAR": str(sidecar),
        "HARMONY_PLUGIN_FIXTURE_URL": url,
        "HARMONY_PLUGIN_FIXTURE_LOG": str(log),
        "HARMONY_PLUGIN_FIXTURE_INSTALLER": str(installer),
    }
    command = [
        shutil.which("powershell.exe") or "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-File",
        str(wrapper),
    ]
    first = subprocess.run(command, env=environment, text=True, capture_output=True, timeout=30)
    entry = local / f"Harmony/runtimes/0.1.0-windows-x86_64-{digest}"
    if variant != "valid":
        assert first.returncode == 1 and not first.stdout
        assert not entry.exists()
    else:
        assert first.returncode == 0, first.stderr
        assert first.stdout.strip() == str(entry / "harmony.exe")
        assert (entry / ".complete").read_text() == digest
        sidecar.unlink()
        later = subprocess.run(
            command + ["-Cached"],
            env=environment | {"HARMONY_PLUGIN_FIXTURE_MODE": "http"},
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert later.returncode == 0 and later.stdout == first.stdout
    assert log.read_text().count("REQUEST\n") == (3 if variant in {"valid", "mismatch"} else 2)
    assert not list((local / "Harmony/runtimes").glob(".install-*"))


@pytest.mark.skipif(sys.platform != "win32", reason="Uses native Windows PowerShell and executable")
def test_windows_warm_cache_succeeds_in_a_fresh_process(tmp_path):
    plugin = tmp_path / "plugin with spaces"
    server = plugin / "server"
    server.mkdir(parents=True)
    shutil.copy2(ROOT / "packaging/claude/launch.ps1", server / "launch.ps1")
    shutil.copy2(ROOT / "plugins/harmony/bin/install-runtime.ps1", server / "install-runtime.ps1")
    digest = "a" * 64
    local = tmp_path / "local-app-data"
    key = f"0.1.0-windows-x86_64-{digest}"
    entry = local / "Harmony/runtimes" / key
    (entry / "_internal").mkdir(parents=True)
    shutil.copy2(Path(os.environ["SystemRoot"]) / "System32/cmd.exe", entry / "harmony.exe")
    (entry / ".complete").write_text(digest)
    (entry.parent / "current-windows-x86_64").write_text(f"0.1.0\t{digest}\n")
    environment = os.environ | {"LOCALAPPDATA": str(local), "PROCESSOR_ARCHITECTURE": "AMD64"}
    shell = shutil.which("powershell.exe") or "powershell.exe"
    command = [shell, "-NoProfile", "-NonInteractive"]
    installed = subprocess.run(
        command + ["-File", str(server / "install-runtime.ps1"), "-Cached"],
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert installed.returncode == 0, installed.stderr
    assert installed.stdout.strip() == str(entry / "harmony.exe")
    for stale in (False, True):
        launcher = str(server / "launch.ps1").replace("'", "''")
        script = ("$global:LASTEXITCODE = 91; " if stale else "") + f"& '{launcher}' /c exit 37; exit $LASTEXITCODE"
        result = subprocess.run(
            command + ["-Command", script], cwd=tmp_path, env=environment, text=True, capture_output=True, timeout=60
        )
        assert result.returncode == 37, result.stderr
        assert "downloading" not in result.stderr.lower()


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="Uses POSIX setup")
@pytest.mark.parametrize("version", ["2.7.0", "2.7.0+build.1"])
def test_explicit_update_resolves_new_release_and_preserves_working_cache_on_failure(fixture_factory, version):
    target = "macos-arm64" if sys.platform == "darwin" else "linux-x86_64"
    case = fixture_factory(target=target)
    command = [str(case.plugin / "bin/install-runtime")]

    def run(*args, changes=None):
        return subprocess.run(
            command + list(args), env=case.env | (changes or {}), input="", text=True, capture_output=True, timeout=15
        )

    first = run()
    assert first.returncode == 0, first.stderr
    old = Path(first.stdout.strip())
    new_archive = case.root / "new-runtime.tar.gz"
    digest = make_archive(new_archive, target=target, version=version)
    _, url = plugin_check.fixture_release(version, target=target)
    new_archive.with_name(new_archive.name + ".sha256").write_text(f"{digest}  {url.rsplit('/', 1)[-1]}\n")
    changes = {"HARMONY_PLUGIN_FIXTURE_ARCHIVE": str(new_archive), "HARMONY_PLUGIN_FIXTURE_URL": url}
    changes["HARMONY_PLUGIN_FIXTURE_LATEST_URL"] = (
        "https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/tag/v"
        + version.replace("+", "%2B")
    )
    assert run("--cached", changes=changes).stdout == first.stdout and requests(case) == 3
    updated = run(changes=changes)
    assert updated.returncode == 0, updated.stderr
    latest = Path(updated.stdout.strip())
    assert latest != old and old.is_file() and latest.is_file() and requests(case) == 6
    same = run(changes=changes)
    assert same.returncode == 0 and same.stdout == updated.stdout and requests(case) == 7
    failed = run(changes={"HARMONY_PLUGIN_FIXTURE_MODE": "http"})
    assert failed.returncode == 1 and not failed.stdout
    assert run("--cached", changes={"HARMONY_PLUGIN_FIXTURE_MODE": "http"}).stdout == updated.stdout
    selection = case.cache / f"current-{target}"
    assert selection.read_text() == f"{version}\t{digest}\n"
    new_archive.with_name(new_archive.name + ".sha256").write_text("bad checksum")
    _, bad_url = plugin_check.fixture_release("3.0.0", target=target)
    bad = run(
        changes=changes
        | {
            "HARMONY_PLUGIN_FIXTURE_URL": bad_url,
            "HARMONY_PLUGIN_FIXTURE_LATEST_URL": "https://github.com/Bandwidth/Innovation-Studio-Voice-Agent-MCP-CLI/releases/tag/v3.0.0",
        }
    )
    assert bad.returncode == 1 and selection.read_text() == f"{version}\t{digest}\n"
    assert latest.is_file() and old.is_file()


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="Uses POSIX setup")
def test_explicit_cache_does_not_require_home(fixture_factory):
    target = "macos-arm64" if sys.platform == "darwin" else "linux-x86_64"
    case = fixture_factory(target=target)
    result = subprocess.run(
        [str(case.plugin / "bin/install-runtime")],
        env=case.env | {"HOME": ""},
        input="",
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).is_relative_to(case.cache)
