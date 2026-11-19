"""Wrapped native stdio keeps protocol pipes, owned children, and failure diagnostics."""

import asyncio
import base64
import ctypes
import importlib
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
build = importlib.import_module("build_artifacts")
plugin_check = importlib.import_module("check_plugin")


def stop_windows_process(process):
    if process.poll() is None:
        subprocess.run(
            [str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"), "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    if process.poll() is None:
        process.kill()
    process.wait(timeout=5)


def running(pid):
    if sys.platform == "win32":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(handle, 0) == 258
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_stdio_failure_stops_wrapper_children(tmp_path, monkeypatch):
    wrapper = tmp_path / "wrapper.py"
    pidfile = tmp_path / "child.pid"
    wrapper.write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "Path(sys.argv[1]).write_text(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    original_wait = asyncio.wait_for

    async def short_response(awaitable, timeout):
        return await original_wait(awaitable, 3 if timeout == 30 else timeout)

    monkeypatch.setattr(build.asyncio, "wait_for", short_response)
    child_pid = None
    try:
        with pytest.raises((TimeoutError, ValueError)):
            await build.check_stdio(
                Path(sys.executable),
                tmp_path,
                build.clean_environment(tmp_path),
                arguments=[str(wrapper), str(pidfile)],
            )
        child_pid = int(pidfile.read_text())
        async with asyncio.timeout(3):
            while running(child_pid):
                await asyncio.sleep(0.02)
    finally:
        if child_pid is not None and running(child_pid):
            os.kill(child_pid, signal.SIGTERM)


async def test_stdio_failure_identifies_stage_and_native_stderr(tmp_path):
    with pytest.raises(ValueError, match="initialize.*native failure detail"):
        await build.check_stdio(
            Path(sys.executable),
            tmp_path,
            build.clean_environment(tmp_path),
            arguments=["-c", "import sys; print('native failure detail', file=sys.stderr); sys.exit(7)"],
        )


async def test_stdio_drains_large_stderr_without_unbounded_diagnostics(tmp_path):
    with pytest.raises(ValueError, match="native tail") as error:
        async with asyncio.timeout(10):
            await build.check_stdio(
                Path(sys.executable),
                tmp_path,
                build.clean_environment(tmp_path),
                arguments=["-c", "import sys; sys.stderr.write('x' * 2000000 + 'native tail'); sys.exit(7)"],
            )
    assert len(str(error.value)) < 9000


async def test_stdio_eof_failure_releases_child_inheriting_output_pipes(tmp_path, monkeypatch):
    wrapper = tmp_path / "eof-wrapper.py"
    pidfile = tmp_path / "child.pid"
    wrapper.write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        "child = subprocess.Popen([sys.executable, '-m', 'harmony_client', 'mcp', 'serve'], stdin=subprocess.PIPE)\n"
        "Path(sys.argv[1]).write_text(str(child.pid))\n"
        "for line in sys.stdin.buffer:\n"
        "    child.stdin.write(line)\n"
        "    child.stdin.flush()\n"
        "child.wait()\n"
    )
    original_wait = asyncio.wait_for

    async def short_shutdown(awaitable, timeout):
        return await original_wait(awaitable, 0.2 if timeout == 10 else timeout)

    monkeypatch.setattr(build.asyncio, "wait_for", short_shutdown)
    child_pid = None
    try:
        with pytest.raises(ValueError, match="EOF shutdown"):
            async with asyncio.timeout(15):
                await build.check_stdio(
                    Path(sys.executable),
                    tmp_path,
                    build.clean_environment(tmp_path),
                    arguments=[str(wrapper), str(pidfile)],
                )
        child_pid = int(pidfile.read_text())
        async with asyncio.timeout(3):
            while running(child_pid):
                await asyncio.sleep(0.02)
    finally:
        if child_pid is not None and running(child_pid):
            os.kill(child_pid, signal.SIGTERM)


async def test_source_mcp_preserves_protocol_and_eof(tmp_path):
    await build.check_stdio(
        Path(sys.executable),
        tmp_path,
        build.clean_environment(tmp_path),
        arguments=["-m", "harmony_client", "--profile", "production", "mcp", "serve"],
    )


def test_plugin_failure_reports_original_exception_and_subprocess_stderr(tmp_path, monkeypatch, capsys):
    def fail(*args, **kwargs):
        try:
            raise subprocess.CalledProcessError(7, ["fixture-launcher"], stderr="native failure detail")
        except subprocess.CalledProcessError:
            raise PermissionError("locked runtime") from None

    monkeypatch.setattr(plugin_check, "check_installer", fail)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "check_plugin.py",
            "--installer",
            "--archive",
            str(tmp_path / "runtime.zip"),
            "--sha256",
            "a" * 64,
            "--output-dir",
            str(tmp_path / "output"),
        ],
    )
    with pytest.raises(SystemExit):
        plugin_check.main()
    error = capsys.readouterr().err
    assert "locked runtime" in error
    assert "native failure detail" in error


@pytest.mark.skipif(sys.platform != "win32", reason="Exercises Windows PowerShell's native process streams")
async def test_windows_claude_launcher_preserves_mcp_stdio_and_eof(tmp_path):
    server = tmp_path / "plugin with spaces" / "server"
    server.mkdir(parents=True)
    (server / "launch.ps1").write_bytes((ROOT / "packaging/claude/launch.ps1").read_bytes())
    (server / "install-runtime.ps1").write_text("$global:LASTEXITCODE = 0\nWrite-Output $env:HARMONY_TEST_EXECUTABLE\n")
    fixture = tmp_path / "fixture.ps1"
    fixture.write_text(plugin_check.FIXTURE_POWERSHELL)
    environment = build.clean_environment(tmp_path) | {
        "HARMONY_TEST_EXECUTABLE": sys.executable,
        "HARMONY_PLUGIN_FIXTURE_INSTALLER": str(server / "launch.ps1"),
    }
    await build.check_stdio(
        Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe",
        tmp_path,
        environment,
        arguments=["-NoProfile", "-NonInteractive", "-File", str(fixture), "-m", "harmony_client", "mcp", "serve"],
        startup_timeout=60,
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Exercises Windows native argument quoting")
def test_windows_claude_launcher_preserves_arguments_stderr_and_exit_code(tmp_path):
    (tmp_path / "launch.ps1").write_bytes((ROOT / "packaging/claude/launch.ps1").read_bytes())
    (tmp_path / "install-runtime.ps1").write_text(
        "$global:LASTEXITCODE = 0\nWrite-Output $env:HARMONY_TEST_EXECUTABLE\n"
    )
    values = ["two words", 'say "hello"', "trailing\\", "", 'a\\"b']
    stderr_bytes = bytes(range(256)) * 8192
    code = "import json,sys; sys.stderr.buffer.write(bytes(range(256))*8192); print(json.dumps(sys.argv[1:])); sys.exit(37)"
    arguments = ["-c", code, *values]
    quoted = ",".join("'" + value.replace("'", "''") + "'" for value in arguments)
    script = (
        "$childArguments = @("
        + quoted
        + "); & '"
        + str(tmp_path / "launch.ps1").replace("'", "''")
        + "' @childArguments; exit $LASTEXITCODE"
    )
    environment = build.clean_environment(tmp_path) | {"HARMONY_TEST_EXECUTABLE": sys.executable}
    process = subprocess.Popen(
        [
            str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            base64.b64encode(script.encode("utf-16le")).decode("ascii"),
        ],
        env=environment,
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        stdout, stderr = process.communicate(timeout=60)
    except subprocess.TimeoutExpired as error:
        stop_windows_process(process)
        stdout, stderr = process.communicate(timeout=5)
        error.add_note(f"Captured stdout: {stdout[-8192:]!r}; stderr: {stderr[-8192:]!r}")
        raise
    assert process.returncode == 37, stderr[-8192:]
    assert json.loads(stdout) == values
    assert stderr == stderr_bytes
