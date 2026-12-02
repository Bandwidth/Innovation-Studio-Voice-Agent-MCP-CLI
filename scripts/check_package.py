"""Check the built wheel, bundled resources, CLI entry point, and source archive."""

import argparse
import configparser
import json
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import tomllib
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from build_artifacts import check_public_paths

from harmony_client.contracts.agent_definition import check_agent_definition_schema, validate_agent_definition
from harmony_client.contracts.validation import validate_bundle

_WHEEL_CONTRACTS = "harmony_client/contracts/"


def check_package(directory: Path) -> None:
    project = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    normalized_name = project["name"].replace("-", "_")
    version = project["version"]
    wheel = directory / f"{normalized_name}-{version}-py3-none-any.whl"
    source = directory / f"{normalized_name}-{version}.tar.gz"
    metadata_root = f"{normalized_name}-{version}.dist-info/"
    with ZipFile(wheel) as archive:
        metadata = BytesParser().parsebytes(archive.read(metadata_root + "METADATA"))
        if metadata["Name"] != project["name"] or metadata["Version"] != version:
            raise ValueError("Wheel metadata does not match the project name/version")
        if (
            metadata["License-Expression"] != project["license"]
            or archive.read(metadata_root + "licenses/LICENSE") != (PROJECT_ROOT / "LICENSE").read_bytes()
        ):
            raise ValueError("Wheel license does not match the project metadata and notice")
        entries = configparser.ConfigParser()
        entries.read_string(archive.read(metadata_root + "entry_points.txt").decode("utf-8"))
        if entries.get("console_scripts", "harmony") != "harmony_client.cli.main:main":
            raise ValueError("Wheel is missing the expected harmony console entry point")
        payload = archive.read(_WHEEL_CONTRACTS + "operations.json")
        provenance_payload = archive.read(_WHEEL_CONTRACTS + "provenance.json")
        provenance = json.loads(provenance_payload)
        validate_bundle(json.loads(payload), provenance, payload)
        check_agent_definition_schema(
            json.loads(archive.read(_WHEEL_CONTRACTS + "agent-definition.schema.json")), json.loads(payload)
        )
        if (
            archive.read(_WHEEL_CONTRACTS + "__init__.py")
            != (PROJECT_ROOT / "src/harmony_client/contracts/__init__.py").read_bytes()
        ):
            raise ValueError("Wheel contract loader differs from the current source")
        check_public_paths(archive.namelist())

    prefix = f"{normalized_name}-{version}/"
    with tarfile.open(source, "r:gz") as archive:
        members = set(archive.getnames())
        required = {
            "LICENSE",
            "README.md",
            "docs/cli.md",
            "docs/mcp.md",
            "docs/agent-definition.md",
            "src/harmony_client/build_info.py",
            "src/harmony_client/mcp/__init__.py",
            "src/harmony_client/mcp/server.py",
            "src/harmony_client/mcp/tools.py",
            "src/harmony_client/mcp/auth.py",
            "src/harmony_client/auth/service.py",
            "tests/unit/test_mcp_auth.py",
            "src/harmony_client/mcp/instructions.py",
            "tests/live-tests/test_shared_interface.py",
            "tests/live-tests/test_cli_interface.py",
            "tests/live-tests/_agent_creation.py",
            "tests/live-tests/fixtures/complete-agent.json",
            "tests/live-tests/README.md",
            "tests/live-tests/agent-creation-acceptance.md",
            "pyproject.toml",
            "uv.lock",
            "packaging/mcpb/package.json",
            "packaging/mcpb/package-lock.json",
            "scripts/check_contract.py",
            "scripts/check_plugin.py",
            "scripts/plugin-acceptance.md",
            "tests/unit/test_plugin_bootstrap.py",
            "scripts/check_package.py",
            "scripts/build_artifacts.py",
            "scripts/release_artifacts.py",
            "tests/unit/test_release_delivery.py",
            "tests/unit/test_runtime_archives.py",
            ".github/workflows/quality.yml",
            ".github/workflows/release.yml",
            "packaging/harmony.spec",
            "packaging/claude/launch.sh",
            "packaging/claude/launch.ps1",
            "packaging/claude/SETUP.md",
            "packaging/mcpb/manifest.json",
            "packaging/mcpb/SETUP.md",
            "packaging/mcpb/bin/harmony",
            ".cursor-plugin/marketplace.json",
            ".claude-plugin/marketplace.json",
            "plugins/harmony/.claude-plugin/plugin.json",
            "plugins/harmony/.cursor-plugin/plugin.json",
            "plugins/harmony/mcp.json",
            "plugins/harmony/README.md",
            "plugins/harmony/bin/harmony",
            "plugins/harmony/runtime.tsv",
            "plugins/harmony/.codex-plugin/plugin.json",
            "plugins/harmony/codex-skills/harmony-setup/SKILL.md",
            "plugins/harmony/bin/install-runtime",
            "plugins/harmony/bin/install-runtime.ps1",
            "src/harmony_client/contracts/operations.json",
            "src/harmony_client/contracts/provenance.json",
            "src/harmony_client/contracts/agent-definition.schema.json",
            "src/harmony_client/contracts/agent_definition.py",
            "src/harmony_client/operations/onboarding.py",
            "examples/jenny.json",
            "examples/reuse-existing-resources.json",
            "src/harmony_client/cli/commands.py",
            "src/harmony_client/cli/output.py",
        }
        if not {prefix + name for name in required} <= members:
            raise ValueError("Source archive is missing package/development inputs")
        license_file = archive.extractfile(prefix + "LICENSE")
        if license_file is None or license_file.read() != (PROJECT_ROOT / "LICENSE").read_bytes():
            raise ValueError("Source archive license differs from the project notice")
        for name, expected in (("operations.json", payload), ("provenance.json", provenance_payload)):
            member = archive.extractfile(prefix + "src/" + _WHEEL_CONTRACTS + name)
            if member is None or member.read() != expected:
                raise ValueError("Source archive contracts differ from the validated wheel")
        for example in ("examples/jenny.json", "examples/reuse-existing-resources.json"):
            member = archive.extractfile(prefix + example)
            if member is None:
                raise ValueError("Source archive is missing a definition example")
            validate_agent_definition(json.loads(member.read()))
        check_public_paths(members)

    # -I -S prevents imports from the checkout or editable-install startup hooks.
    dependencies = sorted({sysconfig.get_path("purelib"), sysconfig.get_path("platlib")})
    code = r"""
import json
import runpy
import sys
wheel, dependency_paths, mode = sys.argv[1:]
sys.path[:0] = [wheel, *json.loads(dependency_paths)]
import harmony_client
if not harmony_client.__file__.startswith(wheel + "/"):
    raise SystemExit("Package check imported the source checkout instead of the wheel")
if mode == "contracts":
    from harmony_client.contracts import load_contracts
    from harmony_client.contracts.agent_definition import load_agent_definition_schema, parse_create_agent_input
    bundle = load_contracts()
    if len(bundle["tools"]) != 32:
        raise SystemExit("Packaged catalog must have 32 tools")
    if load_agent_definition_schema()["properties"]["schema_version"]["const"] != 1:
        raise SystemExit("Packaged agent definition version differs")
    if parse_create_agent_input({"name": "Sample", "voice": "bw/jane.wav", "greeting": "Hello."}).mode != "primitive":
        raise SystemExit("Packaged primitive creation is incompatible")
    if any(name in sys.modules for name in ("fastapi", "mcp_server", "api.main")):
        raise SystemExit("Loading client contracts imported provisioning runtime modules")
    print("Wheel contracts load independently of the provisioning application.")
elif mode == "operations":
    from inspect import iscoroutinefunction
    from harmony_client.operations import OperationContext, agents, calls, connections, knowledge, skills
    from harmony_client.operations.workflows import _RUNNERS
    from harmony_client.registry import PUBLIC_TOOLS_BY_NAME
    functions = (
        agents.describe_agent_types, agents.get_agent, agents.create_agent, agents.route_calls_to_agent,
        skills.get_skill, skills.describe_skill_configuration, skills.add_agent_skill, skills.update_skill,
        knowledge.create_knowledge_base, knowledge.get_knowledge_base, knowledge.list_faqs, knowledge.remove_faq,
        connections.list_connections, connections.list_calendars, connections.list_call_routes,
        calls.find_calls, calls.get_call_recordings, calls.find_leads,
        agents.find_agents, skills.find_skills, knowledge.find_knowledge_bases, agents.update_agent,
        agents.go_live_agent, agents.pause_agent, agents.retire_agent,
        knowledge.add_faq, knowledge.replace_faq, connections.connect_calendar,
        calls.inspect_call, calls.get_call_analytics, calls.set_call_feedback, calls.set_lead_reviewed,
    )
    if len(functions) != 32 or {function.__name__ for function in functions} != set(PUBLIC_TOOLS_BY_NAME):
        raise SystemExit("Packaged named operations must match the 32-tool public inventory")
    if not all(iscoroutinefunction(function) for function in functions):
        raise SystemExit("Packaged operation functions are missing")
    workflows = {PUBLIC_TOOLS_BY_NAME[function.__name__].workflow for function in functions}
    if workflows - {None} != set(_RUNNERS):
        raise SystemExit("Packaged workflow runners differ from the named operations")
    if any(name in sys.modules for name in ("fastapi", "mcp_server", "api.main")):
        raise SystemExit("Loading client operations imported provisioning runtime modules")
    print("Wheel direct operations and workflow runners load independently of provisioning.")
elif mode == "mcp-tools":
    from harmony_client.contracts import load_contracts
    from harmony_client.mcp.tools import MCPTools
    from harmony_client.operations import OPERATION_HANDLERS
    from harmony_client.contracts.agent_definition import public_input_schema
    from harmony_client.registry import PUBLIC_TOOLS_BY_NAME
    from harmony_client.cli.commands import _HANDLERS
    from harmony_client.config import Profile
    from harmony_client.mcp.server import create_server
    tools = MCPTools()._tools
    if len(tools) != 32 or set(tools) != set(PUBLIC_TOOLS_BY_NAME) or set(tools) != set(OPERATION_HANDLERS):
        raise SystemExit("Packaged MCP catalog and shared handlers must match the 32 public names")
    if _HANDLERS is not OPERATION_HANDLERS:
        raise SystemExit("Packaged CLI and MCP must share the operation dispatch table")
    instructions = create_server(Profile(name="production")).instructions
    if not instructions or "harmony --profile production setup" not in instructions:
        raise SystemExit("Packaged MCP server is missing selected-profile setup instructions")
    for name, tool in tools.items():
        expected = public_input_schema(name)
        if name in {"create_agent", "add_agent_skill"}:
            if "oneOf" not in expected or {"oneOf", "anyOf", "allOf"} & tool.input_schema.keys():
                raise SystemExit("Packaged MCP creation schemas must keep strict validation separate from presentation")
            expected.pop("oneOf")
            expected["description"] = tool.input_schema.get("description")
            if not expected["description"]:
                raise SystemExit("Packaged MCP creation modes need explicit guidance")
            if name == "add_agent_skill":
                expected["required"] = ["agent_id"]
        if tool.input_schema != expected:
            raise SystemExit("Packaged MCP schema differs from its reviewed contract presentation")
        if tool.output_schema is None or tool.annotations is None:
            raise SystemExit("Packaged MCP tools must declare result schemas and annotations")
    print("Wheel MCP schemas and dispatch load without credentials or API access.")
elif mode == "mcp-stdio":
    from pathlib import Path
    import harmony_client.config as configuration
    configuration.config_path = lambda: Path("absent-harmony-config.json")
    sys.argv = ["harmony", "--profile", "production", "mcp", "serve"]
    runpy.run_module("harmony_client", run_name="__main__")
else:
    sys.argv = ["harmony", *mode.split()]
    runpy.run_module("harmony_client", run_name="__main__")
"""
    with tempfile.TemporaryDirectory(prefix="harmony-package-") as workdir:
        for mode in (
            "contracts",
            "operations",
            "--help",
            "--version",
            "setup --help",
            "auth --help",
            "auth status --help",
            "tools list --json",
            "schema create_agent --json",
            "schema agent-definition --json",
            "agents validate --help",
            "agents create-basic --help",
            "agents create --help",
            "calls feedback set --help",
            "mcp serve --help",
            "mcp-tools",
            "mcp-stdio",
        ):
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-c", code, str(wheel.resolve()), json.dumps(dependencies), mode],
                cwd=workdir,
                capture_output=True,
                input="",
                text=True,
                timeout=30,
                check=False,
            )
            if result.returncode:
                raise ValueError(
                    f"Wheel invocation failed for {mode}: {result.stderr.strip() or result.stdout.strip()}"
                )
            if mode == "--version" and result.stdout.strip() != f"harmony {version}":
                raise ValueError("Packaged CLI version does not match project metadata")
            if mode.endswith("--help") and "usage: harmony" not in result.stdout:
                raise ValueError("Packaged CLI help is missing")
            if mode == "auth status --help" and "--verify" not in result.stdout:
                raise ValueError("Packaged auth status help is missing API verification")
            if mode == "mcp-stdio" and result.stdout:
                raise ValueError("Packaged MCP EOF shutdown wrote non-protocol output to stdout")
    print("Wheel metadata, 32-tool contracts, operation modules, CLI/MCP entry points, and source archive are valid.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=PROJECT_ROOT / "dist")
    args = parser.parse_args()
    try:
        check_package(args.directory)
    except (OSError, ValueError, KeyError, configparser.Error, tarfile.TarError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"Package check failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
