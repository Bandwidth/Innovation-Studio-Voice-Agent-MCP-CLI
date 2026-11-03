"""Preflight and sequential submission of complete agent configuration."""

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import replace
from typing import cast
from uuid import UUID

from harmony_client.api.client import Invocation, ProvisioningClient
from harmony_client.api.errors import client_error_result
from harmony_client.api.polling import (
    PollPolicy,
    PollStatus,
    ProjectionPredicate,
    has_skill_ids,
    resource_ready,
    wait_for_projection,
)
from harmony_client.auth.policy import require_tool_permissions
from harmony_client.auth.session import Principal
from harmony_client.contracts import load_contracts
from harmony_client.contracts.agent_definition import effective_agent_type_metadata, validate_agent_definition
from harmony_client.operations.base import _from_api, _Workflow
from harmony_client.operations.workflows import _faq_body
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


def _authorize_definition(principal: Principal) -> None:
    require_tool_permissions(principal, "get_agent")
    require_tool_permissions(principal, "create_agent")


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


def _configuration_error(data: JsonValue, index: int) -> ClientError:
    prefix = ("skills", index, "create", "integration_config")
    body = data if isinstance(data, dict) else {}
    detail = body.get("detail", body)
    errors = detail.get("errors", []) if isinstance(detail, dict) else detail
    issues: list[ValidationIssue] = []
    for item in errors if isinstance(errors, list) else []:
        if not isinstance(item, dict):
            continue
        path = item.get("path", item.get("loc"))
        code = item.get("code", item.get("type"))
        if not isinstance(code, str) or not code:
            continue
        parts: list[str | int]
        if isinstance(path, str):
            parts = [
                int(part) if part.isascii() and part.isdecimal() and len(part) <= 9 else part
                for part in path.split(".")
                if part
            ]
        elif isinstance(path, list) and all(type(part) in (str, int) for part in path):
            parts = cast(list[str | int], path)
        else:
            continue
        if parts and parts[0] == "body":
            parts = parts[1:]
        if parts and parts[0] == "integration_config":
            parts = parts[1:]
        issues.append(ValidationIssue((*prefix, *parts), code))
    return ClientError(
        ErrorCode.INVALID_ARGUMENTS,
        "Agent definition failed online preflight. Correct the reported skill configuration fields.",
        issues=tuple(issues) or (ValidationIssue(prefix, "server_configuration"),),
    )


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
        _authorize_definition(principal)

    async def read(name: str, arguments: Mapping[str, JsonValue], *, index: int | None = None):
        if name not in _READ_OPERATIONS or bindings[name]["operation"]["read_only"] is not True:
            raise ClientError(ErrorCode.UNKNOWN_TOOL, "Operation is outside onboarding preflight.")
        response = await client.execute(name, arguments, invocation, authorize=authorize)
        operation = _from_api(name, response)
        if name == "validate_skill_integration_config" and response.status_code == 422 and index is not None:
            operation = replace(operation, error=_configuration_error(response.data, index))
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
        types = effective_agent_type_metadata(await read("list_agent_types", {}))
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
                error = _configuration_error(validation, index)
                steps[-1] = replace(steps[-1], status=ResultStatus.FAILED, error=error)
                raise error
            if validation.get("valid") is not True:
                raise ClientError(ErrorCode.INVALID_RESPONSE, "Skill validation returned an unusable response.")
        return result(ResultStatus.COMPLETE)
    except ClientError as error:
        response = client_error_result(error, event_id=str(invocation.event_id), request_id=invocation.request_id)
        status_code = (
            steps[-1].status_code
            if steps and steps[-1].error is not None and (steps[-1].status_code or 0) >= 400
            else response.status_code
        )
        return result(ResultStatus.FAILED, error=error, status_code=status_code or response.status_code)


_WRITE_OPERATIONS = frozenset(
    {"create_agent", "update_agent", "create_knowledge_base", "create_knowledge_chunk", "create_and_attach_skill"}
)


class _Creation:
    def __init__(
        self,
        client: ProvisioningClient[Principal],
        definition: dict[str, JsonValue],
        invocation: Invocation,
        policy: PollPolicy | None,
    ) -> None:
        self.client = client
        self.definition = definition
        self.invocation = invocation
        self.policy = policy
        self.skills = cast(list[dict[str, JsonValue]], definition.get("skills", []))
        self.knowledge = cast(dict[str, JsonValue], definition.get("knowledge_base", {}))
        self.new_knowledge = cast(dict[str, JsonValue], self.knowledge.get("create", {}))
        self.faqs = cast(list[dict[str, JsonValue]], self.new_knowledge.get("faqs", []))
        bindings = load_contracts()["operations"]
        self.flow = _Workflow(
            client,
            "create_agent",
            invocation,
            {name: item["operation"]["read_only"] for name, item in bindings.items()},
            allowed_operations=_WRITE_OPERATIONS,
            authorize=_authorize_definition,
        )
        self.steps: dict[str, OperationStep] = {}
        self.writes: set[str] = set()
        self.resources: dict[str, JsonValue] = {"skills": [], "faqs": []}
        self.current: str | None = None
        self.request_start = invocation.request_count
        self.in_flight_write = False
        self.agent_id: str | None = None
        self.knowledge_id: str | None = None
        self.skill_ids: list[str] = []
        self.final_state: dict[str, JsonValue] | None = None
        self.preflight: OperationResult | None = None
        self._plan("preflight")
        self._plan("create_agent", write=True)
        self._plan("wait_agent")
        if self.knowledge:
            if self.new_knowledge:
                self._plan("create_knowledge_base", write=True)
                self._plan("wait_knowledge_base")
            self._plan("attach_knowledge_base", write=True)
            self._plan("wait_knowledge_attachment")
            for index in range(len(self.faqs)):
                self._plan(f"faq_{index}", index=index, write=True)
        for index, item in enumerate(self.skills):
            self._plan(f"skill_{index}", index=index, write=True)
            if "create" in item:
                self._plan(f"wait_skill_{index}", index=index)
            self._plan(f"wait_skill_attachment_{index}", index=index)
        self._plan("read_final_agent")

    def _plan(self, name: str, *, index: int | None = None, write=False) -> None:
        self.steps[name] = OperationStep(name, ResultStatus.UNATTEMPTED, input_index=index)
        if write:
            self.writes.add(name)

    async def start(self, name: str) -> None:
        self.current = name
        self.request_start = self.invocation.request_count
        if self.invocation.progress is not None:
            # A disconnected progress listener must not alter accepted writes.
            with suppress(Exception):
                await self.invocation.progress(name)

    async def write(self, name: str, operation: str, arguments: Mapping[str, JsonValue]) -> OperationResult:
        await self.start(name)
        self.in_flight_write = True
        step = await self.flow.step(name, operation, arguments)
        self.in_flight_write = False
        result = step.result
        self.steps[name] = OperationStep(
            name,
            result.status,
            result.status_code,
            result.resource_id,
            result.event_ids,
            self.steps[name].input_index,
            result.has_unknown_outcome,
            result.error,
            request_event_id=result.request_event_id,
            request_id=result.request_id,
        )
        if not result.ok:
            # Even a failed/uncertain response can identify resources already created.
            with suppress(ClientError):
                if operation == "create_agent":
                    self.agent_id = self.identifier(result, "agent_id", "resource_id", "id")
                    self.resources["agent_id"] = self.agent_id
                elif operation == "create_knowledge_base":
                    self.knowledge_id = self.identifier(result, "knowledge_base_id", "resource_id", "id")
                    self.resources["knowledge_base_id"] = self.knowledge_id
                elif operation in {"create_knowledge_chunk", "create_and_attach_skill"}:
                    field = "chunk_id" if operation == "create_knowledge_chunk" else "skill_id"
                    extract = self.chunk_identifier if field == "chunk_id" else self.identifier
                    identifier = extract(result, field, "resource_id", "id")
                    resource: dict[str, JsonValue] = {"input_index": self.steps[name].input_index, field: identifier}
                    if field == "skill_id":
                        resource["created"] = True
                    cast(list[JsonValue], self.resources["faqs" if field == "chunk_id" else "skills"]).append(resource)
        return result

    async def observe(
        self, name: str, operation: str, identifier: str, expected: ProjectionPredicate = resource_ready
    ) -> bool:
        await self.start(name)
        field = {"get_agent": "agent_id", "get_skill": "skill_id", "get_knowledge_base": "knowledge_base_id"}[operation]

        def matches(resource: Mapping[str, JsonValue]) -> bool:
            return str(resource.get("id", "")).lower() == identifier.lower() and expected(resource)

        observation = await wait_for_projection(
            self.client,
            operation,
            {field: identifier},
            matches,
            invocation=self.invocation,
            policy=self.policy,
            authorize=_authorize_definition,
        )
        status = {
            PollStatus.READY: ResultStatus.COMPLETE,
            PollStatus.PENDING: ResultStatus.PENDING,
            PollStatus.FAILED: ResultStatus.FAILED,
        }[observation.status]
        error = None
        if status == ResultStatus.FAILED:
            api = _from_api(operation, observation.last_result) if observation.last_result is not None else None
            error = (api.error if api is not None else None) or ClientError(
                ErrorCode.PROVISIONING_ERROR, "A prerequisite projection could not be confirmed. Inspect the resource."
            )
        self.steps[name] = replace(
            self.steps[name],
            status=status,
            resource_id=identifier,
            status_code=observation.last_result.status_code if observation.last_result is not None else None,
            error=error,
            request_event_id=observation.last_result.request_event_id if observation.last_result is not None else None,
            request_id=observation.last_result.request_id if observation.last_result is not None else None,
        )
        if observation.ready and operation == "get_agent" and observation.last_result is not None:
            resource = cast(dict[str, JsonValue], observation.last_result.data)
            self.final_state = {
                key: resource[key]
                for key in ("id", "status", "skill_ids", "knowledge_base_id", "last_event_id")
                if key in resource
            }
        return observation.ready

    @staticmethod
    def chunk_identifier(result: OperationResult, *fields: str) -> str:
        body = result.data if isinstance(result.data, dict) else {}
        for field in fields:
            value = body.get(field)
            if isinstance(value, str) and value.strip():
                return value
        raise ClientError(
            ErrorCode.OUTCOME_UNKNOWN,
            "Creation did not return a usable FAQ ID. Inspect current state before another write.",
        )

    @staticmethod
    def identifier(result: OperationResult, *fields: str) -> str:
        body = result.data if isinstance(result.data, dict) else {}
        for field in fields:
            value = body.get(field)
            if isinstance(value, str):
                try:
                    return str(UUID(value))
                except ValueError:
                    break
        raise ClientError(
            ErrorCode.OUTCOME_UNKNOWN,
            "Creation did not return a usable resource ID. Inspect current state before another write.",
        )

    def agent_matches(self, resource: Mapping[str, JsonValue]) -> bool:
        return (
            resource_ready(resource)
            and has_skill_ids(self.skill_ids)(resource)
            and (self.knowledge_id is None or resource.get("knowledge_base_id") == self.knowledge_id)
        )

    async def run(self) -> OperationResult:
        await self.start("preflight")
        self.preflight = await preflight_definition(self.client, self.definition, invocation=self.invocation)
        self.steps["preflight"] = OperationStep(
            "preflight", self.preflight.status, self.preflight.status_code, error=self.preflight.error
        )
        if not self.preflight.ok:
            return self.finish()

        created = await self.write("create_agent", "create_agent", cast(dict[str, JsonValue], self.definition["agent"]))
        if not created.ok:
            return self.finish()
        self.agent_id = self.identifier(created, "agent_id", "resource_id", "id")
        self.resources["agent_id"] = self.agent_id
        if not await self.observe("wait_agent", "get_agent", self.agent_id):
            return self.finish()

        if self.knowledge:
            if self.new_knowledge:
                created = await self.write(
                    "create_knowledge_base",
                    "create_knowledge_base",
                    {key: value for key, value in self.new_knowledge.items() if key != "faqs"},
                )
                if not created.ok:
                    return self.finish()
                self.knowledge_id = self.identifier(created, "knowledge_base_id", "resource_id", "id")
                self.resources["knowledge_base_id"] = self.knowledge_id
                if not await self.observe("wait_knowledge_base", "get_knowledge_base", self.knowledge_id):
                    return self.finish()
            else:
                self.knowledge_id = str(UUID(cast(str, self.knowledge["existing_id"])))
                self.resources["knowledge_base_id"] = self.knowledge_id
            attached = await self.write(
                "attach_knowledge_base",
                "update_agent",
                {"agent_id": self.agent_id, "knowledge_base_id": self.knowledge_id},
            )
            if not attached.ok or not await self.observe(
                "wait_knowledge_attachment", "get_agent", self.agent_id, self.agent_matches
            ):
                return self.finish()
            for index, faq in enumerate(self.faqs):
                created = await self.write(
                    f"faq_{index}",
                    "create_knowledge_chunk",
                    _faq_body({"knowledge_base_id": self.knowledge_id, **faq}),
                )
                if not created.ok:
                    return self.finish()
                chunk_id = self.chunk_identifier(created, "chunk_id", "resource_id", "id")
                cast(list[JsonValue], self.resources["faqs"]).append({"input_index": index, "chunk_id": chunk_id})

        for index, item in enumerate(self.skills):
            if "create" in item:
                created = await self.write(
                    f"skill_{index}",
                    "create_and_attach_skill",
                    {"agent_id": self.agent_id, **cast(dict[str, JsonValue], item["create"])},
                )
                if not created.ok:
                    return self.finish()
                skill_id = self.identifier(created, "skill_id", "resource_id", "id")
            else:
                skill_id = str(UUID(cast(str, item["existing_id"])))
                # Replacement lists retain every attachment already observed in this invocation.
                current_ids = cast(list[str], (self.final_state or {}).get("skill_ids", []))
                attached = await self.write(
                    f"skill_{index}",
                    "update_agent",
                    {
                        "agent_id": self.agent_id,
                        "skill_ids": list(dict.fromkeys([*current_ids, *self.skill_ids, skill_id])),
                    },
                )
                if not attached.ok:
                    return self.finish()
            self.skill_ids.append(skill_id)
            cast(list[JsonValue], self.resources["skills"]).append(
                {"input_index": index, "skill_id": skill_id, "created": "create" in item}
            )
            if "create" in item and not await self.observe(f"wait_skill_{index}", "get_skill", skill_id):
                return self.finish()
            if not await self.observe(f"wait_skill_attachment_{index}", "get_agent", self.agent_id, self.agent_matches):
                return self.finish()
        await self.observe("read_final_agent", "get_agent", self.agent_id, self.agent_matches)
        return self.finish()

    def finish(self, error: ClientError | None = None) -> OperationResult:
        steps = tuple(self.steps.values())
        accepted = [
            step
            for step in steps
            if step.name in self.writes and step.status in {ResultStatus.COMPLETE, ResultStatus.ACCEPTED}
        ]
        unknown = any(step.outcome_unknown for step in steps)
        failed = any(step.status == ResultStatus.FAILED for step in steps) or error is not None
        submitted = all(
            self.steps[name].status in {ResultStatus.COMPLETE, ResultStatus.ACCEPTED} for name in self.writes
        )
        if failed or unknown:
            status = (
                ResultStatus.PARTIAL_FAILURE
                if accepted
                else ResultStatus.OUTCOME_UNKNOWN
                if unknown
                else ResultStatus.FAILED
            )
        else:
            status = ResultStatus.PENDING if submitted else ResultStatus.INCOMPLETE
        failure = error or next((step.error for step in steps if step.error is not None), None)
        unattempted: dict[str, tuple[int, ...]] = {}
        for category, prefix in (("faqs", "faq_"), ("skills", "skill_")):
            indexes = tuple(
                cast(int, step.input_index)
                for step in steps
                if step.name.startswith(prefix) and step.status == ResultStatus.UNATTEMPTED
            )
            if indexes:
                unattempted[category] = indexes
        follow_up: list[JsonValue] = (
            [
                "get_agent",
                "update_agent",
                "add_agent_skill",
                "find_skills",
                "get_skill",
                "get_knowledge_base",
                "list_faqs",
                "add_faq",
            ]
            if self.agent_id
            else ["find_agents"]
        )
        data: dict[str, JsonValue] = {
            "summary": definition_summary(self.definition),
            "accepted_steps": [step.name for step in accepted],
            "pending_steps": [step.name for step in steps if step.status == ResultStatus.PENDING],
            "failed_steps": [
                step.name
                for step in steps
                if step.status in {ResultStatus.FAILED, ResultStatus.OUTCOME_UNKNOWN} or step.error is not None
            ],
            "unattempted_steps": [step.name for step in steps if step.status == ResultStatus.UNATTEMPTED],
            "follow_up_tools": follow_up,
            "instructions": "Inspect retained IDs before another write. Complete missing configuration with existing update/add tools; do not repeat complete creation. Phone allocation uses go_live_agent separately.",
            "activation_requested": False,
        }
        if self.final_state is not None:
            data["agent"] = self.final_state
        code = next(
            (
                step.status_code
                for step in steps
                if step.status == ResultStatus.FAILED and step.status_code is not None and step.status_code >= 400
            ),
            None,
        )
        if code is None and failure is not None:
            code = client_error_result(
                failure, event_id=str(self.invocation.event_id), request_id=self.invocation.request_id
            ).status_code
        return OperationResult(
            "create_agent",
            status,
            data=data,
            status_code=code or (202 if accepted else 409),
            resource_id=self.agent_id,
            event_ids=tuple(dict.fromkeys(event for step in self.flow.steps for event in step.result.event_ids)),
            request_event_id=str(self.invocation.event_id),
            request_id=self.invocation.request_id,
            steps=steps,
            resources=self.resources,
            unattempted=unattempted,
            pending=True
            if accepted
            or any(step.status == ResultStatus.PENDING for step in steps)
            or (self.preflight is not None and self.preflight.pending)
            else None
            if unknown
            else False,
            outcome_unknown=unknown,
            configuration_submitted=submitted,
            error=failure,
        )


async def create_definition(
    client: ProvisioningClient[Principal],
    document: object,
    *,
    invocation: Invocation | None = None,
    policy: PollPolicy | None = None,
    timeout_seconds: float = 300,
) -> OperationResult:
    invocation = invocation if invocation is not None else Invocation()
    try:
        definition = validate_agent_definition(document)
    except ClientError as error:
        return replace(
            _from_api(
                "create_agent",
                client_error_result(error, event_id=str(invocation.event_id), request_id=invocation.request_id),
                error=error,
            ),
            configuration_submitted=False,
        )
    flow = _Creation(client, definition, invocation, policy)
    try:
        async with asyncio.timeout(timeout_seconds):
            return await flow.run()
    except TimeoutError:
        if flow.current is not None:
            flow.steps[flow.current] = replace(
                flow.steps[flow.current],
                status=ResultStatus.OUTCOME_UNKNOWN if flow.in_flight_write else ResultStatus.PENDING,
                outcome_unknown=flow.in_flight_write,
                request_event_id=invocation.last_request_event_id
                if invocation.request_count > flow.request_start
                else None,
                request_id=invocation.request_id,
                error=ClientError(
                    ErrorCode.OUTCOME_UNKNOWN,
                    "The deadline expired during a write. Inspect current state before another write.",
                )
                if flow.in_flight_write
                else None,
            )
        return flow.finish()
    except ClientError as error:
        if flow.current is not None:
            step = flow.steps[flow.current]
            flow.steps[flow.current] = replace(
                step,
                error=error,
                status=ResultStatus.OUTCOME_UNKNOWN if error.code == ErrorCode.OUTCOME_UNKNOWN else step.status,
                outcome_unknown=error.code == ErrorCode.OUTCOME_UNKNOWN or step.outcome_unknown,
            )
        return flow.finish(error)
    except Exception:
        if flow.current is not None:
            flow.steps[flow.current] = replace(
                flow.steps[flow.current],
                status=ResultStatus.OUTCOME_UNKNOWN if flow.in_flight_write else ResultStatus.FAILED,
                outcome_unknown=flow.in_flight_write,
                request_event_id=invocation.last_request_event_id
                if invocation.request_count > flow.request_start
                else None,
                request_id=invocation.request_id,
            )
        return flow.finish(
            ClientError(
                ErrorCode.PROVISIONING_ERROR, "Configuration stopped. Inspect retained progress before another write."
            )
        )
