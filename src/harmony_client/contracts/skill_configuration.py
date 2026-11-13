"""Make the lead-question editor metadata usable as a configuration payload."""

from collections.abc import Mapping
from copy import deepcopy
from typing import Any, cast

from jsonschema import Draft202012Validator, FormatChecker, SchemaError

from harmony_client.contracts import load_contracts
from harmony_client.results import ClientError, ErrorCode, JsonValue, ValidationIssue

_TEXT = {"type": "string", "minLength": 1, "pattern": r"^\S(?:[\s\S]*\S)?$"}


def add_agent_skill_input_schema() -> dict[str, Any]:
    schema = deepcopy(load_contracts()["tools"]["add_agent_skill"]["input_schema"])
    required = schema.pop("required", [])
    schema["properties"]["skill_id"] = {
        "type": "string",
        "format": "uuid",
        "description": "Attach an existing ready skill. Supply only agent_id and skill_id; requires harmony:read and harmony:write.",
    }
    schema["oneOf"] = [
        {"required": required, "not": {"required": ["skill_id"]}},
        {"required": ["agent_id", "skill_id"], "maxProperties": 2},
    ]
    return schema


def parse_add_agent_skill_input(arguments: object) -> dict[str, JsonValue]:
    if not isinstance(arguments, Mapping):
        raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Skill arguments must be an object.")
    supplied = deepcopy(dict(arguments))
    issues = tuple(
        ValidationIssue(tuple(error.absolute_path), str(error.validator))
        for error in Draft202012Validator(add_agent_skill_input_schema(), format_checker=FormatChecker()).iter_errors(
            supplied
        )
    )
    if issues:
        raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Invalid skill creation or attachment arguments.", issues=issues)
    return cast(dict[str, JsonValue], supplied)


def _field_schema(field: dict[str, Any]) -> dict[str, Any] | None:
    kind = field.get("input")
    if not isinstance(kind, str):
        return None
    if kind in {"text", "textarea", "tel"}:
        schema: dict[str, Any] = dict(_TEXT)
        if isinstance(field.get("max_length"), int):
            schema["maxLength"] = field["max_length"]
        return schema
    if kind == "boolean":
        return {"type": "boolean"}
    if kind == "list":
        item = dict(_TEXT)
        if isinstance(field.get("item_max_length"), int):
            item["maxLength"] = field["item_max_length"]
        schema = {"type": "array", "items": item, "uniqueItems": True}
        for source, target in (("min_items", "minItems"), ("max_items", "maxItems")):
            if isinstance(field.get(source), int):
                schema[target] = field[source]
        return schema
    return None


def lead_configuration_payload(metadata: dict[str, Any]) -> dict[str, Any]:
    """Add v1 payload guidance while keeping live server metadata authoritative."""
    if (
        metadata.get("skill_type") != "LEAD_QUALIFICATION"
        or type(metadata.get("version")) is not int
        or metadata["version"] != 1
    ):
        return {}
    gathering = metadata.get("information_gathering")
    if not isinstance(gathering, dict):
        return {}
    supported = gathering.get("supported_types")
    if not isinstance(supported, list) or not supported:
        return {}
    branches = []
    for item in supported:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("type"), str)
            or not isinstance(item.get("fields"), list)
        ):
            return {}
        properties = {
            "key": {"type": "string", "format": "uuid", "pattern": "^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"},
            "type": {"const": item["type"]},
        }
        required = ["key", "type"]
        for field in item["fields"]:
            if not isinstance(field, dict) or not isinstance(field.get("key"), str):
                return {}
            schema = _field_schema(field)
            if schema is None:
                return {}
            properties[field["key"]] = schema
            if field.get("required") is True:
                required.append(field["key"])
        branches.append(
            {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
        )
    items: dict[str, Any] = {"type": "array", "items": {"oneOf": branches}}
    for source, target in (("min_items", "minItems"), ("max_items", "maxItems")):
        if isinstance(gathering.get(source), int):
            items[target] = gathering[source]
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "description": "Payload for integration_config. Generate a unique canonical UUID for each question; backend validation remains authoritative.",
        "type": "object",
        "properties": {
            "schema_version": {"type": "integer", "const": 1},
            "information_gathering": {
                "type": "object",
                "properties": {"items": items},
                "required": ["items"],
                "additionalProperties": False,
            },
        },
        "required": ["schema_version", "information_gathering"],
        "additionalProperties": False,
    }
    example = {
        "schema_version": 1,
        "information_gathering": {
            "items": [
                {
                    "key": "73785469-902a-4492-a1c8-df04e5ab4c09",
                    "type": "full_name",
                    "label": "Caller name",
                    "question": "May I have your name?",
                    "required": True,
                },
                {
                    "key": "90525717-08a9-42cd-8a25-b36bd7351aa7",
                    "type": "single_choice",
                    "label": "Requested service",
                    "question": "Would you like to arrange repair or maintenance?",
                    "required": False,
                    "choices": ["Repair", "Maintenance"],
                },
            ]
        },
    }
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        return {}
    payload = {"integration_config_schema": schema}
    if Draft202012Validator(schema, format_checker=FormatChecker()).is_valid(example):
        payload["integration_config_example"] = example
    return payload
