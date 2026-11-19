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
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
build = importlib.import_module("build_artifacts")
plugin_check = importlib.import_module("check_plugin")

PYTHON_STARTUP_PROBE = """import atexit, json, os, sys
def record(stage):
    data = {"stage": stage, "pid": os.getpid(), "parent_pid": os.getppid(),
            "executable": sys.executable, "argv": sys.argv}
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name)
        try:
            data[name] = {"fileno": stream.fileno(), "isatty": stream.isatty()}
            if sys.platform == "win32":
                import ctypes, msvcrt
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.GetFileType.argtypes = [ctypes.c_void_p]
                handle = msvcrt.get_osfhandle(stream.fileno())
                data[name].update(os_handle=handle, file_type=kernel.GetFileType(handle))
        except Exception as error:
            data[name] = {"error": type(error).__name__}
    with open(os.environ["HARMONY_PYTHON_TRACE"], "a", encoding="utf-8") as output:
        output.write(json.dumps(data) + "\\n")
record("python-start")
atexit.register(record, "python-exit")
"""


def diagnostic_environment(tmp_path, name):
    directory = Path(os.environ.get("HARMONY_LAUNCH_DIAGNOSTICS_DIR", str(tmp_path / "diagnostics")))
    directory.mkdir(parents=True, exist_ok=True)
    probe = directory / "python-probe"
    probe.mkdir(exist_ok=True)
    (probe / "sitecustomize.py").write_text(PYTHON_STARTUP_PROBE, encoding="utf-8")
    for suffix in ("launcher", "python"):
        (directory / f"{name}-{suffix}.jsonl").unlink(missing_ok=True)
    return {
        "HARMONY_LAUNCH_TRACE": str(directory / f"{name}-launcher.jsonl"),
        "HARMONY_PYTHON_TRACE": str(directory / f"{name}-python.jsonl"),
        "PYTHONPATH": str(probe),
    }


def diagnostic_notes(environment):
    notes = {}
    for key in ("HARMONY_LAUNCH_TRACE", "HARMONY_PYTHON_TRACE"):
        path = Path(environment[key])
        notes[key] = path.read_text(encoding="utf-8")[-12000:] if path.exists() else "No events recorded"
    return json.dumps(notes, indent=2)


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
    environment = (
        build.clean_environment(tmp_path)
        | {
            "HARMONY_TEST_EXECUTABLE": sys.executable,
            "HARMONY_PLUGIN_FIXTURE_INSTALLER": str(server / "launch.ps1"),
        }
        | diagnostic_environment(tmp_path, "mcp-regression")
    )
    try:
        await build.check_stdio(
            Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe",
            tmp_path,
            environment,
            arguments=["-NoProfile", "-NonInteractive", "-File", str(fixture), "-m", "harmony_client", "mcp", "serve"],
        )
    except Exception as error:
        error.add_note(diagnostic_notes(environment))
        raise


@pytest.mark.skipif(sys.platform != "win32", reason="Exercises Windows native argument quoting")
def test_windows_claude_launcher_preserves_arguments_and_exit_code(tmp_path):
    (tmp_path / "launch.ps1").write_bytes((ROOT / "packaging/claude/launch.ps1").read_bytes())
    (tmp_path / "install-runtime.ps1").write_text(
        "$global:LASTEXITCODE = 0\nWrite-Output $env:HARMONY_TEST_EXECUTABLE\n"
    )
    values = ["two words", 'say "hello"', "trailing\\", "", 'a\\"b']
    arguments = ["-c", "import json,sys; print(json.dumps(sys.argv[1:])); sys.exit(37)", *values]
    quoted = ",".join("'" + value.replace("'", "''") + "'" for value in arguments)
    script = "& '" + str(tmp_path / "launch.ps1").replace("'", "''") + "' @(" + quoted + "); exit $LASTEXITCODE"
    environment = (
        build.clean_environment(tmp_path)
        | {"HARMONY_TEST_EXECUTABLE": sys.executable}
        | diagnostic_environment(tmp_path, "argv-regression")
    )
    process = subprocess.Popen(
        [
            str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            base64.b64encode(script.encode("utf-16le")).decode("ascii"),
        ],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        stdout, stderr = process.communicate(timeout=15)
    except subprocess.TimeoutExpired as error:
        error.add_note(diagnostic_notes(environment))
        stop_windows_process(process)
        stdout, stderr = process.communicate(timeout=5)
        error.add_note(f"Captured stdout: {stdout!r}; stderr: {stderr!r}")
        raise
    assert process.returncode == 37, stderr + diagnostic_notes(environment)
    assert json.loads(stdout) == values, diagnostic_notes(environment)


def test_python_startup_probe_records_arguments_without_environment_secrets(tmp_path):
    environment = (
        build.clean_environment(tmp_path)
        | diagnostic_environment(tmp_path, "probe-self-test")
        | {"PRIVATE_CANARY": "do-not-record"}
    )
    result = subprocess.run(
        [sys.executable, "-c", "print('probe ready')", "two words"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    events = [json.loads(line) for line in Path(environment["HARMONY_PYTHON_TRACE"]).read_text().splitlines()]
    assert [event["stage"] for event in events] == ["python-start", "python-exit"]
    assert events[0]["argv"] == ["-c", "two words"]
    assert result.stdout.strip() == "probe ready"
    assert "do-not-record" not in json.dumps(events)


@pytest.mark.skipif(sys.platform != "win32", reason="Differential Windows launch and handle diagnostics")
def test_windows_launcher_diagnostic_matrix(tmp_path):
    launcher = tmp_path / "launch.ps1"
    launcher.write_bytes((ROOT / "packaging/claude/launch.ps1").read_bytes())
    (tmp_path / "install-runtime.ps1").write_text(
        "$global:LASTEXITCODE = 0\nWrite-Output $env:HARMONY_TEST_EXECUTABLE\n"
    )
    minimal = tmp_path / "minimal-dotnet.ps1"
    minimal.write_text(
        "$start = New-Object Diagnostics.ProcessStartInfo\n"
        "$start.FileName = $env:HARMONY_TEST_EXECUTABLE\n"
        "$start.Arguments = $env:HARMONY_TEST_ARGUMENTS\n"
        "$start.UseShellExecute = $false\n"
        "$start.CreateNoWindow = $true\n"
        "$process = [Diagnostics.Process]::Start($start)\n"
        "$process.WaitForExit()\n"
        "exit $process.ExitCode\n"
    )
    shell = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")
    code = "import json,sys; print(json.dumps({'argv':sys.argv[1:],'input':sys.stdin.readline().strip()}),flush=True); sys.exit(37)"
    values = ["two words", 'embedded "quote"', "trailing\\", ""]
    arguments = ["-c", code, *values]
    reports = []
    for kind, executable in (("venv", sys.executable), ("base", vars(sys)["_base_executable"])):
        for route in ("direct", "dotnet", "claude"):
            for close_input in (False, True) if route == "claude" else (False,):
                name = f"{kind}-{route}-{'eof' if close_input else 'open'}"
                environment = (
                    build.clean_environment(tmp_path)
                    | diagnostic_environment(tmp_path, name)
                    | {
                        "HARMONY_TEST_EXECUTABLE": executable,
                        "HARMONY_TEST_ARGUMENTS": subprocess.list2cmdline(arguments),
                    }
                )
                command = [executable, *arguments]
                if route == "dotnet":
                    command = [shell, "-NoProfile", "-NonInteractive", "-File", str(minimal)]
                elif route == "claude":
                    literals = ",".join("'" + value.replace("'", "''") + "'" for value in arguments)
                    script = "& '" + str(launcher).replace("'", "''") + "' @(" + literals + "); exit $LASTEXITCODE"
                    command = [
                        shell,
                        "-NoProfile",
                        "-NonInteractive",
                        "-EncodedCommand",
                        base64.b64encode(script.encode("utf-16le")).decode("ascii"),
                    ]
                report = {"case": name, "executable": executable}
                started = time.monotonic()
                process = None
                try:
                    process = subprocess.Popen(
                        command,
                        env=environment,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                    )
                    assert process.stdin is not None
                    process.stdin.write("diagnostic-handshake\n")
                    process.stdin.flush()
                    if close_input:
                        process.stdin.close()
                        process.stdin = None
                    try:
                        process.wait(timeout=5)
                        report["timed_out"] = False
                    except subprocess.TimeoutExpired:
                        report["timed_out"] = True
                        report["events_before_eof"] = diagnostic_notes(environment)
                        if process.stdin is not None:
                            process.stdin.close()
                            process.stdin = None
                        try:
                            process.wait(timeout=2)
                            report["unblocked_by_eof"] = True
                        except subprocess.TimeoutExpired:
                            report["unblocked_by_eof"] = False
                            stop_windows_process(process)
                    stdout, stderr = process.communicate(timeout=5)
                    report.update(exit_code=process.returncode, stdout=stdout[-4000:], stderr=stderr[-4000:])
                    report["ok"] = (
                        not report["timed_out"]
                        and process.returncode == 37
                        and json.loads(stdout) == {"argv": values, "input": "diagnostic-handshake"}
                    )
                except Exception as error:
                    report.update(ok=False, error=f"{type(error).__name__}: {error}")
                finally:
                    if process is not None:
                        try:
                            stop_windows_process(process)
                        except Exception as error:
                            report.update(ok=False, cleanup_error=f"{type(error).__name__}: {error}")
                report.update(seconds=round(time.monotonic() - started, 2), events=diagnostic_notes(environment))
                reports.append(report)
                directory = Path(environment["HARMONY_LAUNCH_TRACE"]).parent
                (directory / "matrix.json").write_text(json.dumps(reports, indent=2), encoding="utf-8")
    assert all(report["ok"] for report in reports), json.dumps(reports, indent=2)
