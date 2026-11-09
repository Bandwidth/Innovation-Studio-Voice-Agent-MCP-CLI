"""Export public tool schemas and their REST bindings from development OpenAPI."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from _contract_reference import capture_workflows, read_calls, sha256_file, source_files_checksum

from harmony_client.contracts.agent_definition import build_agent_definition_schema
from harmony_client.contracts.schema import Operation, build_bindings
from harmony_client.contracts.validation import (
    PREFLIGHT_OPERATIONS,
    WORKFLOW_OPERATIONS,
    reachable_operations,
    tool_metadata,
    validate_bundle,
)
from harmony_client.registry import PUBLIC_TOOLS


def json_bytes(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def read_openapi(path: Path | None, url: str | None) -> bytes:
    if path is not None:
        return path.read_bytes()
    if url is None:
        raise ValueError("Supply an OpenAPI file or URL")
    parsed = urlsplit(url)
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.scheme not in {"https", "http"}
        or (parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"})
    ):
        raise ValueError("OpenAPI URLs require HTTPS or loopback HTTP, without credentials or query parameters")
    with build_opener(_NoRedirects()).open(url, timeout=30) as response:
        payload = response.read(16 * 1024 * 1024 + 1)
    if len(payload) > 16 * 1024 * 1024:
        raise ValueError("OpenAPI document exceeds 16 MiB")
    return payload


def build_export(
    openapi_bytes: bytes,
    source_dir: Path,
    source_revision: str,
    reference_python: Path,
    api_prefix: str = "/v1",
) -> tuple[bytes, bytes, bytes]:
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", source_revision):
        raise ValueError("Source revision must be a full Git object ID")
    if not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+", api_prefix):
        raise ValueError("Invalid API prefix")
    document = json.loads(openapi_bytes)
    if not isinstance(document, dict) or document.get("openapi") != "3.1.0":
        raise ValueError("Expected the provisioning API's OpenAPI 3.1.0 document")
    reference = source_dir / "src" / "mcp_server"
    operation_calls = read_calls(reference / "catalog.py", "Operation")
    operations = [Operation(*item["args"], **item["kwargs"]) for item in operation_calls]
    by_name = {operation.name: operation for operation in operations}
    if len(by_name) != len(operations):
        raise ValueError("Duplicate operation names in the reference catalog")
    names = reachable_operations()
    if names - set(by_name):
        raise ValueError("Reference catalog is missing reviewed workflow/preflight operations")
    bindings = build_bindings(document, [by_name[name] for name in sorted(names)], api_prefix)
    captured = capture_workflows(source_dir, reference_python)
    workflows = captured["workflows"]
    if set(workflows) != set(WORKFLOW_OPERATIONS):
        raise ValueError("Reference workflow inventory changed; review dependencies before export")
    facade_calls = read_calls(reference / "facade.py", "ToolSpec")
    facade = {item["args"][0]: item for item in facade_calls}
    if len(facade_calls) != 32 or set(facade) != {spec.name for spec in PUBLIC_TOOLS}:
        raise ValueError("Reference public tool inventory differs from the reviewed 32 names")
    tools = {}
    for spec in PUBLIC_TOOLS:
        declaration = facade[spec.name]
        args, kwargs = declaration["args"], declaration["kwargs"]
        hidden = tuple(kwargs.get("hidden_parameters", ()))
        if spec.operation is not None:
            operation = by_name[spec.operation]
            annotations = {
                "readOnlyHint": operation.read_only,
                "destructiveHint": operation.destructive,
                "idempotentHint": operation.idempotent,
                "openWorldHint": True,
            }
            schema = deepcopy(bindings[spec.operation].input_schema)
            for name in hidden:
                if name in schema.get("required", []):
                    raise ValueError("Cannot omit a required API parameter")
                if name not in schema["properties"]:
                    raise ValueError("An omitted API parameter is missing from the supplied OpenAPI document")
                del schema["properties"][name]
            bindings[spec.operation] = replace(
                bindings[spec.operation],
                input_schema=schema,
                query_parameters=tuple(
                    name for name in bindings[spec.operation].query_parameters if name not in hidden
                ),
                body_parameters=tuple(name for name in bindings[spec.operation].body_parameters if name not in hidden),
            )
        else:
            annotations = workflows[spec.workflow]["annotations"]
            schema = deepcopy(workflows[spec.workflow]["input_schema"])
        reference_metadata = {
            "name": args[0],
            "description": by_name[spec.operation].description if hidden and spec.operation else args[1],
            "category": args[2],
            "required_permissions": list(args[3]),
            "operation": kwargs.get("operation"),
            "workflow": kwargs.get("workflow"),
            "annotations": annotations,
        }
        if reference_metadata != tool_metadata(spec):
            raise ValueError(f"Reference metadata changed for {spec.name}; review registry before export")
        tools[spec.name] = {**reference_metadata, "input_schema": schema}
    bundle = {
        "format_version": 1,
        "api_prefix": api_prefix,
        "tools": tools,
        "operations": {name: asdict(binding) for name, binding in bindings.items()},
        "workflow_operations": {name: list(items) for name, items in WORKFLOW_OPERATIONS.items()},
        "preflight_operations": list(PREFLIGHT_OPERATIONS),
    }
    payload = json_bytes(bundle)
    source_files = captured["source_files"]
    for name in ("catalog.py", "facade.py", "schema.py", "server.py", "workflows.py"):
        relative = Path("src/mcp_server") / name
        source_files[relative.as_posix()] = sha256_file(source_dir / relative)
    provenance = {
        "format_version": 2,
        "source_files_sha256": source_files_checksum(source_files),
        "openapi_sha256": hashlib.sha256(openapi_bytes).hexdigest(),
        "workflow_schemas_sha256": hashlib.sha256(json_bytes(workflows)).hexdigest(),
        "operations_sha256": hashlib.sha256(payload).hexdigest(),
        "exported_operations": sorted(bindings),
        "public_tools": sorted(tools),
        "notes": [
            "The source fingerprint summarizes captured file paths and hashes; detailed reference inputs are maintained separately.",
            "OpenAPI bytes are supplied separately; their checksum identifies the exact document, not its deployment revision.",
            "Custom Pydantic/backend validators are not reproduced by JSON Schema; server validation remains authoritative.",
        ],
    }
    validate_bundle(json.loads(payload), provenance, payload)
    reference_record = {
        "format_version": 1,
        "source_revision": source_revision,
        "source_files": source_files,
        "provenance": provenance,
    }
    return payload, json_bytes(provenance), json_bytes(reference_record)


def add_reference_arguments(parser: argparse.ArgumentParser, *, required: bool) -> None:
    inputs = parser.add_mutually_exclusive_group(required=required)
    inputs.add_argument("--openapi-file", type=Path, help="Saved development OpenAPI JSON document")
    inputs.add_argument("--openapi-url", help="Development OpenAPI URL, e.g. http://localhost:8100/v1/openapi.json")
    parser.add_argument(
        "--source-dir", type=Path, required=required, help="Reference provisioning/provisioning_api directory"
    )
    parser.add_argument("--source-revision", required=required, help="Full revision of the reference checkout")
    parser.add_argument(
        "--reference-python", type=Path, help="Reference checkout's Python with its dependencies installed"
    )


def reference_python(source_dir: Path, supplied: Path | None) -> Path:
    return supplied or source_dir / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_reference_arguments(parser, required=True)
    parser.add_argument("--api-prefix", default="/v1")
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "src/harmony_client/contracts")
    parser.add_argument(
        "--reference-record",
        type=Path,
        default=PROJECT_ROOT / "markdown/contract-reference.json",
        help="Private maintainer record; defaults to the gitignored markdown directory, outside packaged contracts",
    )
    args = parser.parse_args()
    try:
        if args.reference_record.resolve().is_relative_to(args.output.resolve()):
            raise ValueError("Keep the private reference record outside the public contract output directory")
        source = args.source_dir.resolve()
        payload, provenance, reference_record = build_export(
            read_openapi(args.openapi_file, args.openapi_url),
            source,
            args.source_revision,
            reference_python(source, args.reference_python),
            args.api_prefix,
        )
        definition = json_bytes(build_agent_definition_schema(json.loads(payload)))
        args.reference_record.parent.mkdir(parents=True, exist_ok=True)
        args.reference_record.write_bytes(reference_record)
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "operations.json").write_bytes(payload)
        (args.output / "provenance.json").write_bytes(provenance)
        (args.output / "agent-definition.schema.json").write_bytes(definition)
    except ValueError as exc:
        parser.exit(1, f"Contract export failed: {exc}\n")
    except (OSError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"Contract export failed: {type(exc).__name__}. No valid export was completed.\n")
    print(f"Exported 32 tool contracts to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
