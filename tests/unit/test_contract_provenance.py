"""Public integrity records retain drift checks without publishing source maps."""

import ast
import importlib
import json
import shutil
import subprocess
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


def test_windows_checkout_preserves_contract_checksum(tmp_path):
    contracts = Path("src/harmony_client/contracts")
    paths = [contracts / name for name in ("operations.json", "provenance.json")]
    repository = tmp_path / "repository"
    (repository / contracts).mkdir(parents=True)
    for path in paths:
        shutil.copy2(ROOT / path, repository / path)
    attributes = ROOT / ".gitattributes"
    if attributes.exists():
        shutil.copy2(attributes, repository / attributes.name)
    subprocess.run(["git", "init", "--quiet", str(repository)], check=True)
    subprocess.run(["git", "-C", str(repository), "-c", "core.autocrlf=true", "add", "--all"], check=True)
    checkout = tmp_path / "checkout"
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "-c",
            "core.autocrlf=true",
            "checkout-index",
            f"--prefix={checkout.as_posix()}/",
            "--",
            *[path.as_posix() for path in paths],
        ],
        check=True,
    )
    payload = (checkout / paths[0]).read_bytes()
    provenance = json.loads((checkout / paths[1]).read_bytes())
    validate_bundle(json.loads(payload), provenance, payload)
    assert payload == (ROOT / paths[0]).read_bytes()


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
        f"operation={spec.operation!r}, workflow={spec.workflow!r})"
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
    for revision in ("", "a" * 39, "a" * 41, "a" * 63, "a" * 65, "g" * 40):
        with pytest.raises(ValueError, match="full Git object ID"):
            exporter.build_export(inputs[0], inputs[1], revision, inputs[3])
    _, _, sha256_record = exporter.build_export(inputs[0], inputs[1], "b" * 64, inputs[3])
    assert json.loads(sha256_record)["source_revision"] == "b" * 64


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


def test_export_omits_server_only_fields_from_client_bindings(reference):
    exporter, _, inputs, _, bindings, _, _ = reference
    original = bindings["activate_agent"]
    schema = deepcopy(original.input_schema)
    schema["properties"]["server_only_option"] = {"type": "string"}
    private_binding = replace(
        original, input_schema=schema, body_parameters=(*original.body_parameters, "server_only_option")
    )
    bindings["activate_agent"] = private_binding
    facade = inputs[1] / "src/mcp_server/facade.py"
    tree = ast.parse(facade.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args and ast.literal_eval(node.args[0]) == "route_calls_to_agent":
            node.args[1] = ast.Constant("Server configuration details.")
            node.keywords.append(
                ast.keyword(
                    arg="hidden_parameters", value=ast.Tuple(elts=[ast.Constant("server_only_option")], ctx=ast.Load())
                )
            )
    facade.write_text(ast.unparse(tree))
    payload, public, _ = exporter.build_export(*inputs)
    result = json.loads(payload)
    assert "server_only_option" not in payload.decode()
    assert result["operations"]["activate_agent"]["body_parameters"] == ["endpoint_id"]
    assert result["tools"]["route_calls_to_agent"]["description"] == original.operation.description
    assert "hidden_parameters" not in result["tools"]["route_calls_to_agent"]
    validate_bundle(result, json.loads(public), payload)
    required = deepcopy(schema)
    required["required"].append("server_only_option")
    bindings["activate_agent"] = replace(private_binding, input_schema=required)
    with pytest.raises(ValueError, match="required API parameter"):
        exporter.build_export(*inputs)
