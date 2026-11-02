"""Check bundle integrity locally, or compare the selected contracts to source."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from export_contract import add_reference_arguments, build_export, read_openapi, reference_python

from harmony_client.contracts.agent_definition import check_agent_definition_schema
from harmony_client.contracts.validation import validate_bundle


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=PROJECT_ROOT / "src/harmony_client/contracts")
    add_reference_arguments(parser, required=False)
    args = parser.parse_args()
    compare = args.openapi_file is not None or args.openapi_url is not None
    if compare != (args.source_dir is not None and args.source_revision is not None):
        parser.error("Source comparison requires OpenAPI input, --source-dir, and --source-revision together")
    if not compare and any(
        value is not None for value in (args.source_dir, args.source_revision, args.reference_python)
    ):
        parser.error("Reference options require an OpenAPI input")
    try:
        payload = (args.directory / "operations.json").read_bytes()
        bundle = json.loads(payload)
        provenance = json.loads((args.directory / "provenance.json").read_bytes())
        validate_bundle(bundle, provenance, payload)
        check_agent_definition_schema(
            json.loads((args.directory / "agent-definition.schema.json").read_bytes()), bundle
        )
        if compare:
            if args.source_dir is None or args.source_revision is None:
                parser.error("Source comparison requires --source-dir and --source-revision")
            source = args.source_dir.resolve()
            expected, expected_provenance_bytes, _ = build_export(
                read_openapi(args.openapi_file, args.openapi_url),
                source,
                args.source_revision,
                reference_python(source, args.reference_python),
                bundle["api_prefix"],
            )
            if json.loads(expected) != bundle:
                parser.exit(1, "Contract drift detected. Review changes and regenerate the bundle.\n")
            expected_provenance = json.loads(expected_provenance_bytes)
            if any(
                provenance.get(key) != expected_provenance[key]
                for key in ("source_files_sha256", "workflow_schemas_sha256")
            ):
                parser.exit(
                    1,
                    "Reference source fingerprints changed. Review source behavior/dependencies and regenerate provenance.\n",
                )
    except ValueError as exc:
        parser.exit(1, f"Contract check failed: {exc}\n")
    except (OSError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"Contract check failed: {type(exc).__name__}. Inspect the bundle or reference inputs.\n")
    print(
        f"Contract integrity valid: {len(bundle['tools'])} tools, {len(bundle['operations'])} reachable REST bindings."
    )
    if compare:
        print("Selected API/workflow contracts match the supplied reference inputs.")
    else:
        print("Source drift was not checked; supply OpenAPI and reference options to compare.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
