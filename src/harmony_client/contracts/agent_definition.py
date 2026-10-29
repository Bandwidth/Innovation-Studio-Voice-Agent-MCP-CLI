"""Versioned complete-agent inputs derived from reviewed REST field constraints."""

import json
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, Literal, cast
from uuid import UUID

from jsonschema import Draft202012Validator, FormatChecker

from harmony_client.contracts import load_contracts
from harmony_client.contracts.validation import validate_schema
from harmony_client.registry import READ_WRITE, WRITE
from harmony_client.results import ClientError, ErrorCode, JsonValue, ValidationIssue


def build_agent_definition_schema(bundle: Mapping[str, Any]) -> dict[str, Any]:
    definitions: dict[str, Any] = {}

    def body(name: str, excluded: set[str]) -> dict[str, Any]:
        schema = deepcopy(bundle["operations"][name]["input_schema"])
        for key, value in schema.pop("$defs", {}).items():
            if key in definitions and definitions[key] != value:
                raise ValueError("Definition schemas have conflicting component names.")
            definitions[key] = value
        for key in excluded:
            schema["properties"].pop(key, None)
        schema["required"] = [key for key in schema.get("required", []) if key not in excluded]
        return schema

    agent = body("create_agent", {"skill_ids", "knowledge_base_id"})
    # Onboarding exposes the supported product types from the wider REST contract.
    agent["properties"]["agent_type"]["enum"] = [
        kind for kind in agent["properties"]["agent_type"]["enum"] if kind in {"SCHEDULING", "FAQ"}
    ]
    skill = body("create_and_attach_skill", {"agent_id"})
    knowledge = body("create_knowledge_base", set())
    faq = deepcopy(bundle["tools"]["add_faq"]["input_schema"])
    faq["properties"].pop("knowledge_base_id")
    faq["required"] = [key for key in faq["required"] if key != "knowledge_base_id"]
    knowledge["properties"]["faqs"] = {"type": "array", "items": faq, "default": []}

    def reference_or_create(create: dict[str, Any]) -> dict[str, Any]:
        return {
            "oneOf": [
                {
                    "type": "object",
                    "properties": {"create": create},
                    "required": ["create"],
                    "additionalProperties": False,
                },
                {
                    "type": "object",
                    "properties": {"existing_id": {"type": "string", "format": "uuid"}},
                    "required": ["existing_id"],
                    "additionalProperties": False,
                },
            ]
        }

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Harmony agent definition",
        "description": "Configuration submission only; phone allocation and activation are separate actions.",
        "type": "object",
        "properties": {
            "schema_version": {"type": "integer", "const": 1},
            "agent": agent,
            "skills": {"type": "array", "items": reference_or_create(skill), "default": []},
            "knowledge_base": reference_or_create(knowledge),
        },
        "required": ["schema_version", "agent"],
        "additionalProperties": False,
        "$defs": definitions,
    }


def check_agent_definition_schema(schema: dict[str, Any], bundle: Mapping[str, Any]) -> None:
    validate_schema(schema)
    Draft202012Validator.check_schema(schema)
    if schema != build_agent_definition_schema(bundle):
        raise ValueError("Agent definition schema differs from reviewed field constraints; regenerate contracts.")


def load_agent_definition_schema() -> dict[str, Any]:
    schema = json.loads(
        files("harmony_client.contracts").joinpath("agent-definition.schema.json").read_text(encoding="utf-8")
    )
    check_agent_definition_schema(schema, load_contracts())
    return schema


def _validate(schema: dict[str, Any], value: object) -> dict[str, JsonValue]:
    if not isinstance(value, Mapping):
        raise ClientError(
            ErrorCode.INVALID_ARGUMENTS, "Creation input must be an object.", issues=(ValidationIssue((), "type"),)
        )
    supplied = deepcopy(cast(dict[str, JsonValue], dict(value)))
    issues = tuple(
        ValidationIssue(tuple(error.absolute_path), str(error.validator))
        for error in Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(supplied)
    )
    if issues:
        raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Invalid Harmony creation input.", issues=issues)
    return cast(dict[str, JsonValue], supplied)


def validate_agent_definition(value: object) -> dict[str, JsonValue]:
    supplied = _validate(load_agent_definition_schema(), value)
    agent = cast(dict[str, JsonValue], supplied["agent"])
    before = cast(str, agent["greeting"])
    after = cast(str, agent.get("greeting_after_disclosure", ""))
    issues = []
    if not (before.strip() or after.strip()) or len(before) + len(after) > 500:
        issues.append(ValidationIssue(("agent", "greeting"), "combined_greeting"))
    seen = set()
    for index, item in enumerate(cast(list[dict[str, JsonValue]], supplied.get("skills", []))):
        if "existing_id" in item:
            identifier = UUID(cast(str, item["existing_id"]))
            if identifier in seen:
                issues.append(ValidationIssue(("skills", index, "existing_id"), "duplicate_reference"))
            seen.add(identifier)
    if issues:
        raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Invalid Harmony agent definition.", issues=tuple(issues))
    return supplied


def create_agent_input_schema() -> dict[str, Any]:
    primitive = deepcopy(load_contracts()["tools"]["create_agent"]["input_schema"])
    definition = load_agent_definition_schema()
    definition["description"] = (
        "Create complete configuration; requires harmony:read and harmony:write. "
        "Use this property alone. Activation and phone allocation are separate."
    )
    components = primitive.setdefault("$defs", {})
    for key, value in definition.pop("$defs").items():
        if key in components and components[key] != value:
            raise ValueError("Creation schemas have conflicting component names.")
        components[key] = value
    primitive_required = primitive.pop("required", [])
    primitive["properties"]["definition"] = definition
    primitive["oneOf"] = [
        {"required": primitive_required, "not": {"required": ["definition"]}},
        {"required": ["definition"], "maxProperties": 1},
    ]
    return primitive


@dataclass(frozen=True, slots=True)
class CreateAgentInput:
    mode: Literal["primitive", "complete"]
    payload: dict[str, JsonValue]

    @property
    def required_permissions(self) -> tuple[str, ...]:
        return READ_WRITE if self.mode == "complete" else WRITE


def parse_create_agent_input(arguments: object) -> CreateAgentInput:
    supplied = _validate(create_agent_input_schema(), arguments)
    if "definition" in supplied:
        return CreateAgentInput("complete", validate_agent_definition(supplied["definition"]))
    return CreateAgentInput("primitive", supplied)


def public_input_schema(name: str) -> dict[str, Any]:
    """Overlay local creation modes without changing the exported REST snapshot."""
    return create_agent_input_schema() if name == "create_agent" else load_contracts()["tools"][name]["input_schema"]
