"""Read-only preparation for complete agent configuration."""

from collections.abc import Mapping
from typing import cast
from uuid import UUID

from labs_auth import Principal

from harmony_client.api.client import Invocation, ProvisioningClient
from harmony_client.api.errors import client_error_result
from harmony_client.auth.policy import require_tool_permissions
from harmony_client.contracts import load_contracts
from harmony_client.contracts.agent_definition import validate_agent_definition
from harmony_client.operations.base import _from_api
from harmony_client.results import (
    ClientError,
    ErrorCode,
    JsonValue,
    OperationResult,
    OperationStep,
    ResultStatus,
    ValidationIssue,
)

_READ_OPERATIONS = frozenset(
    {"list_agent_types", "get_skill", "get_knowledge_base", "validate_skill_integration_config"}
)
_LIMITATIONS = [
    "Backend capability limits and compatibility remain authoritative.",
    "Preflight does not reserve resources or prove calendar/provider access.",
    "Agent domain validation and provisioning readiness are checked during submission.",
]


def definition_summary(definition: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    skills = cast(list[dict[str, JsonValue]], definition.get("skills", []))
    knowledge = cast(dict[str, JsonValue], definition.get("knowledge_base", {}))
    created_knowledge = cast(dict[str, JsonValue], knowledge.get("create", {}))
    return {
        "new_skills": sum("create" in item for item in skills),
        "existing_skills": sum("existing_id" in item for item in skills),
        "knowledge_base": "create" if "create" in knowledge else "existing" if "existing_id" in knowledge else "none",
        "new_faqs": len(cast(list[JsonValue], created_knowledge.get("faqs", []))),
    }


async def preflight_definition(
    client: ProvisioningClient[Principal], document: object, *, invocation: Invocation | None = None
) -> OperationResult:
    invocation = invocation if invocation is not None else Invocation()
    steps: list[OperationStep] = []
    summary: dict[str, JsonValue] = {}
    bindings = load_contracts()["operations"]

    def result(status: ResultStatus, *, error: ClientError | None = None, status_code: int = 200, pending=False):
        return OperationResult(
            "agents validate",
            status,
            data={
                "valid": status == ResultStatus.COMPLETE,
                "online": True,
                "summary": summary,
                "limitations": list(_LIMITATIONS),
            },
            status_code=status_code,
            request_event_id=str(invocation.event_id),
            request_id=invocation.request_id,
            steps=tuple(steps),
            configuration_submitted=False,
            pending=pending,
            error=error,
        )

    def authorize(principal: Principal) -> None:
        require_tool_permissions(principal, "get_agent")
        require_tool_permissions(principal, "create_agent")

    async def read(name: str, arguments: Mapping[str, JsonValue], *, index: int | None = None):
        if name not in _READ_OPERATIONS or bindings[name]["operation"]["read_only"] is not True:
            raise ClientError(ErrorCode.UNKNOWN_TOOL, "Operation is outside onboarding preflight.")
        response = await client.execute(name, arguments, invocation, authorize=authorize)
        operation = _from_api(name, response)
        identifier = arguments.get("skill_id", arguments.get("knowledge_base_id"))
        steps.append(
            OperationStep(
                name,
                operation.status,
                status_code=operation.status_code,
                resource_id=identifier if isinstance(identifier, str) else None,
                input_index=index,
                error=operation.error,
            )
        )
        if not operation.ok:
            raise operation.error or ClientError(ErrorCode.PROVISIONING_ERROR, "Preflight request failed.")
        if response.status_code != 200 or not isinstance(response.data, dict):
            raise ClientError(ErrorCode.INVALID_RESPONSE, "Preflight returned an unusable response.")
        return response.data

    def invalid(path: tuple[str | int, ...], rule: str):
        return ClientError(
            ErrorCode.INVALID_ARGUMENTS,
            "Agent definition failed online preflight.",
            issues=(ValidationIssue(path, rule),),
        )

    try:
        definition = validate_agent_definition(document)
        summary = definition_summary(definition)
        await client.check_session(authorize)
        agent = cast(dict[str, JsonValue], definition["agent"])
        types = await read("list_agent_types", {})
        available = types.get("agent_types")
        if not isinstance(available, list):
            raise ClientError(ErrorCode.INVALID_RESPONSE, "Agent type metadata is unavailable.")
        selected = next(
            (
                item
                for item in available
                if isinstance(item, dict) and item.get("agent_type") == agent.get("agent_type", "SCHEDULING")
            ),
            None,
        )
        if selected is None:
            raise invalid(("agent", "agent_type"), "supported_agent_type")
        required = selected.get("required_variables")
        if not isinstance(required, list) or not all(isinstance(key, str) for key in required):
            raise ClientError(ErrorCode.INVALID_RESPONSE, "Agent variable metadata is unavailable.")
        required = cast(list[str], required)
        variables = cast(dict[str, str], agent.get("variables", {}))
        if any(not variables.get(key, "").strip() for key in required):
            raise invalid(("agent", "variables"), "required_variables")

        skills = cast(list[dict[str, JsonValue]], definition.get("skills", []))
        knowledge = cast(dict[str, JsonValue], definition.get("knowledge_base", {}))
        references: list[tuple[str, str, str, tuple[str | int, ...], int | None]] = [
            ("get_skill", "skill_id", cast(str, item["existing_id"]), ("skills", index, "existing_id"), index)
            for index, item in enumerate(skills)
            if "existing_id" in item
        ]
        if "existing_id" in knowledge:
            references.append(
                (
                    "get_knowledge_base",
                    "knowledge_base_id",
                    cast(str, knowledge["existing_id"]),
                    ("knowledge_base", "existing_id"),
                    None,
                )
            )
        for name, field, identifier, path, index in references:
            resource = await read(name, {field: identifier}, index=index)
            try:
                matches = UUID(str(resource.get("id"))) == UUID(identifier)
            except ValueError:
                matches = False
            if not matches:
                raise ClientError(ErrorCode.INVALID_RESPONSE, "A reference read returned an unexpected resource.")
            state = resource.get("status")
            if isinstance(state, str) and state in {"pending", "provisioning", "creating", "updating"}:
                return result(ResultStatus.INCOMPLETE, pending=True)
            if state != "ready":
                raise invalid(path, "resource_ready")
            if (
                name == "get_skill"
                and resource.get("skill_type")
                not in bindings["create_and_attach_skill"]["input_schema"]["properties"]["skill_type"]["enum"]
            ):
                raise invalid(path, "supported_skill_type")

        for index, item in enumerate(skills):
            if "create" not in item:
                continue
            skill = cast(dict[str, JsonValue], item["create"])
            validation = await read(
                "validate_skill_integration_config",
                {"skill_type": skill["skill_type"], "integration_config": skill.get("integration_config", {})},
                index=index,
            )
            if validation.get("valid") is False:
                raise invalid(("skills", index, "create", "integration_config"), "server_configuration")
            if validation.get("valid") is not True:
                raise ClientError(ErrorCode.INVALID_RESPONSE, "Skill validation returned an unusable response.")
        return result(ResultStatus.COMPLETE)
    except ClientError as error:
        response = client_error_result(error, event_id=str(invocation.event_id), request_id=invocation.request_id)
        status_code = steps[-1].status_code if steps and steps[-1].error is not None else response.status_code
        return result(ResultStatus.FAILED, error=error, status_code=status_code or response.status_code)
