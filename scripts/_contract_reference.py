"""Developer-only reference extraction; never imported by the runtime client."""

import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any


def source_files_checksum(source_files: dict[str, str]) -> str:
    if not source_files or any(
        not isinstance(path, str) or not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum)
        for path, checksum in source_files.items()
    ):
        raise ValueError("Reference capture must include source-file checksums")
    payload = json.dumps(source_files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def read_calls(path: Path, constructor: str) -> list[dict[str, Any]]:
    """Read literal catalog/facade declarations without executing their modules."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    constants = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                constants[node.targets[0].id] = ast.literal_eval(node.value)
            except (ValueError, TypeError):
                pass
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == constructor:
            args = [
                constants[value.id] if isinstance(value, ast.Name) else ast.literal_eval(value) for value in node.args
            ]
            calls.append({"args": args, "kwargs": {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords}})
    return calls


def capture_workflows(source_dir: Path, interpreter: Path) -> dict[str, Any]:
    """Capture workflow schemas in a subprocess that isolates provisioning dependencies."""
    code = r"""
import hashlib
import json
import sys
from pathlib import Path
source = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(source / "src"))
from mcp_server.workflows import WORKFLOWS
hashes = {}
for module in tuple(sys.modules.values()):
    filename = getattr(module, "__file__", None)
    if filename:
        path = Path(filename).resolve()
        if path.suffix == ".py" and path.is_relative_to(source / "src"):
            hashes[str(path.relative_to(source))] = hashlib.sha256(path.read_bytes()).hexdigest()
print(json.dumps({
    "workflows": {item.name: {"input_schema": item.input_schema, "annotations": item.annotations} for item in WORKFLOWS},
    "source_files": hashes,
}))
"""
    response = subprocess.run(
        [str(interpreter), "-I", "-B", "-c", code, str(source_dir)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if response.returncode:
        raise ValueError(
            "Could not capture workflow schemas; supply the reference checkout's installed Python environment"
        )
    try:
        return json.loads(response.stdout)
    except json.JSONDecodeError:
        raise ValueError("Reference workflow capture did not produce a JSON document") from None


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
