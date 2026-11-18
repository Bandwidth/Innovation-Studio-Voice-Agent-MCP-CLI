from pathlib import Path
import sys
import os

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

root = Path(SPECPATH).parent
sys.path.insert(0, str(root / "scripts"))
from build_artifacts import runtime_notices
datas = collect_data_files("harmony_client.contracts", includes=["*.json"])
stamp = os.environ.get("HARMONY_BUILD_METADATA")
if not stamp:
    raise SystemExit("Build through scripts/build_artifacts.py to supply native build identity.")
datas.append((stamp, "harmony_client"))

datas += copy_metadata("innovation-studio-voice-agent-mcp-cli", recursive=True)

backend = {
    "darwin": "keyring.backends.macOS",
    "win32": "keyring.backends.Windows",
    "linux": "keyring.backends.SecretService",
}.get(sys.platform)
if backend is None:
    raise SystemExit("Build on macOS, Windows, or Linux; other runtime targets are not enabled.")

analysis = Analysis(
    [str(root / "src/harmony_client/__main__.py")],
    pathex=[str(root / "src")],
    datas=datas,
    hiddenimports=[backend, "anyio._backends._asyncio", "uuid_utils._uuid_utils"],
    # Exclude test/build helpers and the HTTP libraries' unused CLI entry points.
    excludes=["pytest", "_pytest", "PyInstaller", "setuptools", "httpx._main", "httpx2._main"],
    noarchive=False,
)
# Hooks can collect metadata too; omit editable-install locations after analysis.
analysis.datas = [entry for entry in analysis.datas if Path(entry[0]).name != "direct_url.json"]
analysis.datas += runtime_notices(analysis.binaries)
pyz = PYZ(analysis.pure)
executable = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="harmony",
    console=True,
    strip=False,
    upx=False,
    codesign_identity=None,
)
bundle = COLLECT(executable, analysis.binaries, analysis.datas, name="harmony", strip=False, upx=False)
