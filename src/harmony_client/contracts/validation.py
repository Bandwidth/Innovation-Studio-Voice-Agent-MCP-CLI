"""Validate contract structure, checksums, operation reachability, and local references."""

import hashlib
import re
from typing import Any

from harmony_client.registry import PUBLIC_TOOLS, ToolSpec

WORKFLOW_OPERATIONS: dict[str, tuple[str, ...]] = {
    "find_agents": ("list_agents", "search_agents"),
    "update_agent_configuration": ("update_agent",),
    "go_live_agent": ("allocate_endpoint",),
    "pause_agent": ("get_agent", "deactivate_agent"),
    "delete_agent_and_release_endpoint": ("release_endpoint", "delete_agent"),
    "find_skills": ("list_skills", "search_skills"),
    "find_knowledge_bases": ("list_knowledge_bases", "search_knowledge_bases"),
    "create_faq": ("create_knowledge_chunk",),
    "update_faq": ("delete_knowledge_chunk", "create_knowledge_chunk"),
    "connect_calendar": (),
    "inspect_call": ("get_cdr", "get_call_events", "get_lead"),
    "get_cdr_analytics": (
        "get_cdr_stats",
        "get_call_volume_stats",
        "get_peak_call_times",
        "get_sip_status_stats",
        "get_termination_reason_stats",
        "get_call_feedback_stats",
        "get_top_callers",
    ),
    "set_call_feedback": ("save_call_feedback", "clear_call_feedback"),
    "set_lead_reviewed": ("mark_lead_reviewed", "clear_lead_review"),
}
PREFLIGHT_OPERATIONS = ("validate_skill_integration_config",)


def tool_metadata(spec: ToolSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "description": spec.description,
        "category": spec.category,
        "required_permissions": list(spec.required_permissions),
        "operation": spec.operation,
        "workflow": spec.workflow,
        "hidden_parameters": list(spec.hidden_parameters),
        "annotations": spec.annotations.as_dict(),
    }


def reachable_operations() -> set[str]:
    names = {spec.operation for spec in PUBLIC_TOOLS if spec.operation is not None}
    for spec in PUBLIC_TOOLS:
        if spec.workflow is not None:
            names.update(WORKFLOW_OPERATIONS[spec.workflow])
    return names | set(PREFLIGHT_OPERATIONS)


def validate_schema(schema: object) -> None:
    """Require a closed flat object and resolve every reference locally."""
    if (
        not isinstance(schema, dict)
        or schema.get("type") != "object"
        or schema.get("additionalProperties") is not False
    ):
        raise ValueError("Tool and operation inputs must be closed JSON objects")
    properties = schema.get("properties")
    required = schema.get("required", [])
    if (
        not isinstance(properties, dict)
        or not isinstance(required, list)
        or not all(isinstance(v, str) for v in required)
    ):
        raise ValueError("Invalid input properties or required list")
    if len(set(required)) != len(required) or not set(required) <= set(properties):
        raise ValueError("Required inputs must name unique declared properties")

    def walk(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            reference = value.get("$ref")
            if reference is not None:
                if not isinstance(reference, str) or not reference.startswith("#/"):
                    raise ValueError("Contract references must be local JSON pointers")
                resolved: Any = schema
                for token in reference[2:].split("/"):
                    token = token.replace("~1", "/").replace("~0", "~")
                    if not isinstance(resolved, dict) or token not in resolved:
                        raise ValueError("Contract contains an unresolved schema reference")
                    resolved = resolved[token]
            for item in value.values():
                walk(item)

    walk(schema)


def validate_bundle(bundle: Any, provenance: Any, payload: bytes) -> None:
    if not isinstance(bundle, dict) or bundle.get("format_version") != 1:
        raise ValueError("Unsupported contract bundle version")
    if not isinstance(provenance, dict) or provenance.get("format_version") != 2:
        raise ValueError("Unsupported provenance version")
    if set(provenance) != {
        "format_version",
        "operations_sha256",
        "openapi_sha256",
        "workflow_schemas_sha256",
        "source_files_sha256",
        "exported_operations",
        "public_tools",
        "notes",
    }:
        raise ValueError("Public provenance must contain only the reviewed integrity fields")
    for key in ("operations_sha256", "openapi_sha256", "workflow_schemas_sha256", "source_files_sha256"):
        checksum = provenance[key]
        if not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum):
            raise ValueError(f"Invalid provenance checksum: {key}")
    if not isinstance(provenance["notes"], list) or not all(isinstance(note, str) for note in provenance["notes"]):
        raise ValueError("Provenance notes must be a list of strings")
    if hashlib.sha256(payload).hexdigest() != provenance.get("operations_sha256"):
        raise ValueError("Contract checksum does not match provenance")
    prefix = bundle.get("api_prefix")
    if not isinstance(prefix, str) or not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+", prefix):
        raise ValueError("Invalid bundled API prefix")
    tools = bundle.get("tools")
    operations = bundle.get("operations")
    if not isinstance(tools, dict) or set(tools) != {spec.name for spec in PUBLIC_TOOLS}:
        raise ValueError("Contract must contain exactly the reviewed 32 public tool names")
    if not isinstance(operations, dict) or set(operations) != reachable_operations():
        raise ValueError("Private bindings differ from the reviewed reachable operation set")
    expected_workflows = {name: list(items) for name, items in WORKFLOW_OPERATIONS.items()}
    if bundle.get("workflow_operations") != expected_workflows or bundle.get("preflight_operations") != list(
        PREFLIGHT_OPERATIONS
    ):
        raise ValueError("Workflow or preflight dependencies differ from the reviewed inventory")
    if provenance.get("exported_operations") != sorted(operations) or provenance.get("public_tools") != sorted(tools):
        raise ValueError("Provenance inventory does not match the bundle")
    for spec in PUBLIC_TOOLS:
        tool = tools[spec.name]
        if not isinstance(tool, dict) or {
            key: value for key, value in tool.items() if key != "input_schema"
        } != tool_metadata(spec):
            raise ValueError(f"Public metadata differs from registry for {spec.name}")
        validate_schema(tool.get("input_schema"))
        if set(spec.hidden_parameters) & set(tool["input_schema"]["properties"]):
            raise ValueError(f"Hidden parameters leaked into {spec.name}")
    for name, binding in operations.items():
        if not isinstance(binding, dict) or not isinstance(binding.get("operation"), dict):
            raise ValueError("Malformed operation binding")
        operation = binding["operation"]
        if operation.get("name") != name or operation.get("method") not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError(f"Invalid operation metadata for {name}")
        route = operation.get("path")
        if (
            not isinstance(route, str)
            or not route.startswith("/v1/")
            or any(char in route for char in ("?", "#", "\\"))
            or any(ord(char) < 33 or ord(char) == 127 for char in route)
            or any(segment in {".", ".."} for segment in route.split("/"))
        ):
            raise ValueError(f"Invalid canonical route for {name}")
        expected_path = re.sub(r"\{([^{}:]+):[^{}]+\}", r"{\1}", prefix + route[len("/v1") :])
        if binding.get("path") != expected_path:
            raise ValueError(f"Binding path differs from the canonical route for {name}")
        if any(not isinstance(operation.get(flag), bool) for flag in ("read_only", "destructive", "idempotent")):
            raise ValueError(f"Invalid operation annotations for {name}")
        validate_schema(binding.get("input_schema"))
        groups = [binding.get(key) for key in ("path_parameters", "query_parameters", "body_parameters")]
        parameters: list[str] = []
        for group in groups:
            if not isinstance(group, list) or not all(isinstance(v, str) for v in group):
                raise ValueError(f"Invalid parameter groups for {name}")
            parameters.extend(group)
        if len(set(parameters)) != len(parameters) or set(parameters) != set(binding["input_schema"]["properties"]):
            raise ValueError(f"Overlapping or missing parameter bindings for {name}")
        if not isinstance(binding.get("body_required"), bool):
            raise ValueError(f"Invalid request-body requirement for {name}")
        if re.findall(r"\{([^{}]+)\}", binding.get("path", "")) != binding["path_parameters"]:
            raise ValueError(f"Path bindings differ from route placeholders for {name}")
    for name in PREFLIGHT_OPERATIONS:
        if operations[name]["operation"].get("read_only") is not True:
            raise ValueError("Preflight bindings must be read-only")
