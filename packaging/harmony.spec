from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

root = Path(SPECPATH).parent
datas = collect_data_files("harmony_client.contracts", includes=["*.json"])
datas += collect_data_files("labs_auth")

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
    excludes=["pytest", "PyInstaller"],
    noarchive=False,
)
# Hooks can collect metadata too; omit editable-install locations after analysis.
analysis.datas = [entry for entry in analysis.datas if Path(entry[0]).name != "direct_url.json"]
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
