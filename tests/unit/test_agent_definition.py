"""Complete-definition shape, primitive compatibility, and isolated input modes."""

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from harmony_client.contracts import load_contracts
from harmony_client.contracts.agent_definition import (
    check_agent_definition_schema,
    create_agent_input_schema,
    load_agent_definition_schema,
    parse_create_agent_input,
    public_input_schema,
    validate_agent_definition,
)
from harmony_client.results import ClientError, ErrorCode

EXAMPLES = Path(__file__).parents[2] / "examples"


def example(name="jenny.json"):
    return json.loads((EXAMPLES / name).read_text())


@pytest.mark.parametrize("name", ["jenny.json", "reuse-existing-resources.json"])
def test_shipped_examples_validate_without_changing_input(name):
    supplied = example(name)
    snapshot = deepcopy(supplied)
    validated = validate_agent_definition(supplied)
    assert validated == supplied == snapshot and validated is not supplied
    assert parse_create_agent_input({"definition": supplied}).mode == "complete"
    assert parse_create_agent_input({"definition": supplied}).required_permissions == ("harmony:read", "harmony:write")


def test_schema_contains_only_local_refs_and_preserves_primitive_constraints():
    schema = load_agent_definition_schema()
    check_agent_definition_schema(schema, load_contracts())
    Draft202012Validator.check_schema(create_agent_input_schema())
    agent = schema["properties"]["agent"]
    original = load_contracts()["operations"]["create_agent"]["input_schema"]
    expected = {
        key: value for key, value in original["properties"].items() if key not in {"skill_ids", "knowledge_base_id"}
    }
    expected["agent_type"] = {**expected["agent_type"], "enum": ["SCHEDULING", "FAQ"]}
    actual = deepcopy(agent["properties"])
    for properties in (actual, expected):
        properties["variables"].pop("description", None)
        properties["variables"].pop("examples", None)
    assert actual == expected
    assert agent["required"] == original["required"]
    primitive = example()["agent"]
    parsed = parse_create_agent_input(primitive)
    assert (
        parsed.mode == "primitive" and parsed.payload == primitive and parsed.required_permissions == ("harmony:write",)
    )
    primitive["skill_ids"] = ["00000000-0000-4000-8000-000000000001"]
    primitive["knowledge_base_id"] = "00000000-0000-4000-8000-000000000002"
    assert parse_create_agent_input(primitive).payload == primitive


@pytest.mark.parametrize("name", ["create_agent", "update_agent"])
def test_variable_guidance_and_examples_preserve_existing_validation(name):
    raw = load_contracts()["tools"][name]["input_schema"]["properties"]["variables"]
    advertised = public_input_schema(name)["properties"]["variables"]
    assert all(
        f"variables.{key}" in advertised["description"]
        for key in ("agent_role", "business_name", "business_description")
    )
    assert "short personality" in advertised["description"]
    Draft202012Validator(advertised).validate(advertised["examples"][0])
    original = Draft202012Validator(raw)
    current = Draft202012Validator(advertised)
    for value in (
        None,
        {},
        {"agent_role": "Concise."},
        {"another_variable": "Allowed"},
        {"agent_role": 42},
        [],
        "wrong",
    ):
        assert current.is_valid(value) == original.is_valid(value)
    assert "examples" not in raw


def test_complete_definition_advertises_the_same_nested_variable_guidance():
    schema = create_agent_input_schema()
    primitive = schema["properties"]["variables"]
    nested = schema["properties"]["definition"]["properties"]["agent"]["properties"]["variables"]
    assert nested == primitive
    assert "agent_role" not in schema["properties"]
    assert "business_name" not in schema["properties"]
    assert "business_description" not in schema["properties"]


def test_mixed_references_and_multiple_lead_skills_are_supported():
    supplied = example()
    supplied["skills"].append({"existing_id": "00000000-0000-4000-8000-000000000001"})
    validated = validate_agent_definition(supplied)
    skills = cast(list[dict[str, Any]], validated["skills"])
    assert len(skills) == 3
    assert [item["create"]["skill_type"] for item in skills[:2]] == [
        "LEAD_QUALIFICATION",
        "LEAD_QUALIFICATION",
    ]


@pytest.mark.parametrize(
    "case",
    [
        "version",
        "agent_links",
        "skill_agent",
        "both_skill",
        "neither_skill",
        "bad_reference",
        "both_knowledge",
        "reuse_faqs",
        "long_answer",
        "unknown_type",
        "unsupported_agent_type",
        "activation",
        "wrong_voice",
        "missing_greeting",
    ],
)
def test_invalid_definition_shapes_fail_with_safe_field_diagnostics(case):
    supplied = example()
    if case == "version":
        supplied["schema_version"] = 2
    elif case == "agent_links":
        supplied["agent"]["skill_ids"] = []
    elif case == "skill_agent":
        supplied["skills"][0]["create"]["agent_id"] = "private-input"
    elif case == "both_skill":
        supplied["skills"][0]["existing_id"] = "00000000-0000-4000-8000-000000000001"
    elif case == "neither_skill":
        supplied["skills"][0] = {}
    elif case == "bad_reference":
        supplied["skills"][0] = {"existing_id": "private-input"}
    elif case == "both_knowledge":
        supplied["knowledge_base"]["existing_id"] = "00000000-0000-4000-8000-000000000002"
    elif case == "reuse_faqs":
        supplied["knowledge_base"] = {"existing_id": "00000000-0000-4000-8000-000000000002", "faqs": []}
    elif case == "long_answer":
        supplied["knowledge_base"]["create"]["faqs"][0]["answer"] = "x" * 8001
    elif case == "unknown_type":
        supplied["skills"][0]["create"]["skill_type"] = "private-input"
    elif case == "unsupported_agent_type":
        supplied["agent"]["agent_type"] = "FRAUD_DETECTION"
    elif case == "activation":
        supplied["activate"] = True
    elif case == "wrong_voice":
        supplied["agent"]["voice"] = "private-input"
    else:
        supplied["agent"].pop("greeting")
    with pytest.raises(ClientError) as caught:
        validate_agent_definition(supplied)
    assert caught.value.code == ErrorCode.INVALID_ARGUMENTS and caught.value.issues
    assert "private-input" not in json.dumps(caught.value.as_dict())


@pytest.mark.parametrize("extra", ["name", "skills", "knowledge_base_id"])
def test_complete_and_primitive_arguments_cannot_be_combined(extra):
    with pytest.raises(ClientError):
        parse_create_agent_input({"definition": example(), extra: "private-input"})


@pytest.mark.parametrize("case", ["combined_greeting", "blank_greeting", "duplicate_reference"])
def test_cross_field_errors_fail_before_online_checks(case):
    supplied = example()
    if case == "combined_greeting":
        supplied["agent"].update(greeting="a" * 300, greeting_after_disclosure="b" * 300)
    elif case == "blank_greeting":
        supplied["agent"]["greeting"] = "   "
    else:
        supplied["skills"] = [
            {"existing_id": "A0000000-0000-4000-8000-000000000001"},
            {"existing_id": "a0000000-0000-4000-8000-000000000001"},
        ]
    with pytest.raises(ClientError) as caught:
        validate_agent_definition(supplied)
    assert caught.value.issues[0].rule == ("combined_greeting" if case == "blank_greeting" else case)


def test_creation_snapshot_is_detached_from_caller_mutation():
    supplied = example()
    parsed = parse_create_agent_input({"definition": supplied})
    supplied["skills"][0]["create"]["skill_name"] = "Changed"
    assert cast(list[dict[str, Any]], parsed.payload["skills"])[0]["create"]["skill_name"] == "Service callback"


def test_invalid_primitive_arguments_and_schema_drift_are_rejected():
    with pytest.raises(ClientError):
        parse_create_agent_input({"name": "Missing fields"})
    schema = load_agent_definition_schema()
    schema["properties"]["agent"]["properties"]["name"]["maxLength"] = 999
    with pytest.raises(ValueError, match="differs"):
        check_agent_definition_schema(schema, load_contracts())
    schema = create_agent_input_schema()
    assert not list(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors({"definition": example()}))
