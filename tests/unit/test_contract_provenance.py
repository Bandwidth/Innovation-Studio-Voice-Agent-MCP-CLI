"""Public integrity records retain drift checks without publishing source maps."""

import importlib
import json
import sys
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from harmony_client.api.catalog import load_catalog
from harmony_client.contracts import load_contracts
from harmony_client.contracts.validation import validate_bundle
from harmony_client.registry import PUBLIC_TOOLS

ROOT = Path(__file__).parents[2]


@pytest.fixture
def reference(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    exporter = importlib.import_module("export_contract")
    checker = importlib.import_module("check_contract")
    source = tmp_path / "reference"
    modules = source / "src/mcp_server"
    modules.mkdir(parents=True)
    bindings = dict(load_catalog())
    bundle = load_contracts()
    (modules / "__init__.py").write_text("")
    (modules / "dependency.py").write_text("VALUE = 1\n")
    declarations = [
        "Operation(" + ", ".join(f"{key}={value!r}" for key, value in asdict(item.operation).items()) + ")"
        for item in bindings.values()
    ]
    (modules / "catalog.py").write_text("\n".join(declarations))
    facade = [
        f"ToolSpec({spec.name!r}, {spec.description!r}, {spec.category!r}, {spec.required_permissions!r}, "
        f"operation={spec.operation!r}, workflow={spec.workflow!r}, hidden_parameters={spec.hidden_parameters!r})"
        for spec in PUBLIC_TOOLS
    ]
    (modules / "facade.py").write_text("\n".join(facade))
    for name in ("schema.py", "server.py"):
        (modules / name).write_text("# Synthetic reference input.\n")
    workflows = [
        {
            "name": spec.workflow,
            "input_schema": bundle["tools"][spec.name]["input_schema"],
            "annotations": bundle["tools"][spec.name]["annotations"],
        }
        for spec in PUBLIC_TOOLS
        if spec.workflow is not None
    ]
    (modules / "workflows.py").write_text(
        "from types import SimpleNamespace\nfrom . import dependency\n"
        f"WORKFLOWS = [SimpleNamespace(**item) for item in {workflows!r}]\n"
    )
    monkeypatch.setattr(exporter, "build_bindings", lambda *_: bindings)
    openapi = tmp_path / "openapi.json"
    openapi.write_text('{"openapi": "3.1.0"}')
    inputs = (openapi.read_bytes(), source, "a" * 40, Path(sys.executable))
    output = tmp_path / "contracts"
    output.mkdir()
    payload, provenance, record = exporter.build_export(*inputs)
    (output / "operations.json").write_bytes(payload)
    (output / "provenance.json").write_bytes(provenance)
    (output / "agent-definition.schema.json").write_bytes(
        exporter.json_bytes(exporter.build_agent_definition_schema(json.loads(payload)))
    )
    return exporter, checker, inputs, output, bindings, json.loads(record), openapi


def test_export_separates_private_inputs_and_captures_imported_dependency(reference):
    exporter, _, inputs, output, _, record, _ = reference
    public = json.loads((output / "provenance.json").read_bytes())
    assert record["source_revision"] == inputs[2]
    assert "src/mcp_server/dependency.py" in record["source_files"]
    assert record["provenance"] == public
    assert public["source_files_sha256"] == exporter.source_files_checksum(record["source_files"])
    assert "source_files" not in public and "source_revision" not in public
    assert not any(path in json.dumps(public) for path in record["source_files"])
    assert len(public["public_tools"]) == 32 and len(public["exported_operations"]) == 45
    assert exporter.build_export(*inputs)[1:] == (
        (output / "provenance.json").read_bytes(),
        exporter.json_bytes(record),
    )
    with pytest.raises(ValueError, match="source-file checksums"):
        exporter.source_files_checksum({"source.py": "invalid"})


def test_packaged_public_record_rejects_private_fields_bad_shapes_and_checksum_drift():
    payload = (ROOT / "src/harmony_client/contracts/operations.json").read_bytes()
    bundle = json.loads(payload)
    public = json.loads((ROOT / "src/harmony_client/contracts/provenance.json").read_bytes())
    validate_bundle(bundle, public, payload)
    changes = [
        {"source_revision": "a" * 40},
        {"source_files": {}},
        {"unexpected": "private"},
        {"format_version": 1},
        {"notes": "wrong"},
        {"notes": [42]},
        {"public_tools": []},
        {"exported_operations": []},
        *(
            {key: "invalid"}
            for key in ("operations_sha256", "openapi_sha256", "workflow_schemas_sha256", "source_files_sha256")
        ),
    ]
    for change in changes:
        with pytest.raises(ValueError):
            validate_bundle(bundle, public | change, payload)
    missing = deepcopy(public)
    del missing["source_files_sha256"]
    with pytest.raises(ValueError, match="reviewed integrity fields"):
        validate_bundle(bundle, missing, payload)
    with pytest.raises(ValueError, match="checksum does not match"):
        validate_bundle(bundle, public, payload + b"\n")


def test_reference_comparison_detects_source_only_and_selected_contract_drift(reference, monkeypatch, capsys):
    _, checker, inputs, output, bindings, _, openapi = reference
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "check_contract.py",
            "--directory",
            str(output),
            "--openapi-file",
            str(openapi),
            "--source-dir",
            str(inputs[1]),
            "--source-revision",
            inputs[2],
            "--reference-python",
            str(inputs[3]),
        ],
    )
    assert checker.main() == 0
    assert "match the supplied reference inputs" in capsys.readouterr().out
    dependency = inputs[1] / "src/mcp_server/dependency.py"
    dependency.write_text("VALUE = 2\n")
    with pytest.raises(SystemExit) as failure:
        checker.main()
    assert failure.value.code == 1
    assert "Reference source fingerprints changed" in capsys.readouterr().err
    dependency.write_text("VALUE = 1\n")
    original = bindings["get_agent"]
    bindings["get_agent"] = replace(original, input_schema=original.input_schema | {"description": "Changed schema"})
    with pytest.raises(SystemExit):
        checker.main()
    assert "Contract drift detected" in capsys.readouterr().err


def test_export_command_keeps_maintainer_record_outside_public_output(reference, monkeypatch):
    exporter, _, inputs, output, _, _, openapi = reference
    record = output.parent / "private/contract-reference.json"
    arguments = [
        "export_contract.py",
        "--output",
        str(output),
        "--openapi-file",
        str(openapi),
        "--source-dir",
        str(inputs[1]),
        "--source-revision",
        inputs[2],
        "--reference-python",
        str(inputs[3]),
        "--reference-record",
    ]
    monkeypatch.setattr(sys, "argv", [*arguments, str(record)])
    assert exporter.main() == 0
    assert json.loads(record.read_bytes())["provenance"] == json.loads((output / "provenance.json").read_bytes())
    assert sorted(path.name for path in output.iterdir()) == [
        "agent-definition.schema.json",
        "operations.json",
        "provenance.json",
    ]
    before = {path.name: path.read_bytes() for path in output.iterdir()}
    monkeypatch.setattr(sys, "argv", [*arguments, str(output / "reference.json")])
    with pytest.raises(SystemExit):
        exporter.main()
    assert {path.name: path.read_bytes() for path in output.iterdir()} == before
