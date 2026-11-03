"""Public validation, permission-checked execution, and operation results."""

import asyncio
from collections.abc import Callable, Collection, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace

from jsonschema import Draft202012Validator, FormatChecker

from harmony_client.api.client import Invocation, ProvisioningClient
from harmony_client.api.errors import client_error_result
from harmony_client.auth.policy import require_tool_permissions
from harmony_client.auth.session import Principal
from harmony_client.contracts import load_contracts
from harmony_client.contracts.validation import WORKFLOW_OPERATIONS
from harmony_client.registry import PUBLIC_TOOLS_BY_NAME
from harmony_client.results import (
    ApiResult,
    ClientError,
    ErrorCode,
    JsonValue,
    OperationResult,
    OperationStep,
    ResultStatus,
    ValidationIssue,
)


class OperationContext:
    """Reuse one provisioning client across validated, permission-checked operations."""

    def __init__(self, client: ProvisioningClient[Principal]) -> None:
        self._client = client
        bundle = load_contracts()
        self._validators = {
            name: Draft202012Validator(tool["input_schema"], format_checker=FormatChecker())
            for name, tool in bundle["tools"].items()
        }
        self._read_only = {name: binding["operation"]["read_only"] for name, binding in bundle["operations"].items()}

    def _arguments(self, name: str, arguments: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        if not isinstance(arguments, Mapping):
            raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Operation arguments must be an object.")
        supplied = deepcopy(dict(arguments))
        issues = tuple(
            ValidationIssue(tuple(error.absolute_path), str(error.validator))
            for error in self._validators[name].iter_errors(supplied)
        )
        if issues:
            raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Invalid Harmony operation arguments.", issues=issues)
        return supplied

    async def preflight_agent_definition(
        self, document: object, *, invocation: Invocation | None = None
    ) -> OperationResult:
        from harmony_client.operations.onboarding import preflight_definition

        return await preflight_definition(self._client, document, invocation=invocation)

    async def create_agent(
        self, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
    ) -> OperationResult:
        from harmony_client.contracts.agent_definition import parse_create_agent_input
        from harmony_client.operations.onboarding import create_definition

        context = invocation if invocation is not None else Invocation()
        try:
            supplied = parse_create_agent_input(arguments)
        except ClientError as error:
            return _from_api(
                "create_agent",
                client_error_result(error, event_id=str(context.event_id), request_id=context.request_id),
                error=error,
            )
        if supplied.mode == "primitive":
            return await self.execute_direct("create_agent", supplied.payload, invocation=context)
        return await create_definition(self._client, supplied.payload, invocation=context)

    async def add_agent_skill(
        self, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
    ) -> OperationResult:
        from harmony_client.contracts.skill_configuration import parse_add_agent_skill_input
        from harmony_client.operations.workflows import _attach_existing_skill

        context = invocation if invocation is not None else Invocation()
        try:
            supplied = parse_add_agent_skill_input(arguments)
        except ClientError as error:
            return _from_api(
                "add_agent_skill",
                client_error_result(error, event_id=str(context.event_id), request_id=context.request_id),
                error=error,
            )
        if "skill_id" not in supplied:
            return await self.execute_direct("add_agent_skill", supplied, invocation=context)
        return await _attach_existing_skill(self._client, supplied, context)

    async def execute_direct(
        self,
        name: str,
        arguments: Mapping[str, JsonValue],
        *,
        invocation: Invocation | None = None,
    ) -> OperationResult:
        context = invocation if invocation is not None else Invocation()
        spec = PUBLIC_TOOLS_BY_NAME.get(name)
        try:
            if spec is None or spec.operation is None:
                raise ClientError(ErrorCode.UNKNOWN_TOOL, "Unknown direct Harmony operation.")
            supplied = self._arguments(name, arguments)
        except ClientError as error:
            return _from_api(
                name,
                client_error_result(error, event_id=str(context.event_id), request_id=context.request_id),
                error=error,
            )

        def authorize(principal: Principal) -> None:
            require_tool_permissions(principal, name)

        response = await self._client.execute(spec.operation, supplied, context, authorize=authorize)
        return _from_api(name, response)

    async def execute_workflow(
        self, name: str, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
    ) -> OperationResult:
        from harmony_client.operations.workflows import _RUNNERS

        context = invocation if invocation is not None else Invocation()
        spec = PUBLIC_TOOLS_BY_NAME.get(name)
        try:
            if spec is None or spec.workflow is None or spec.workflow not in _RUNNERS:
                raise ClientError(ErrorCode.UNKNOWN_TOOL, "Unknown composed Harmony operation.")
            supplied = self._arguments(name, arguments)
        except ClientError as error:
            return _from_api(
                name,
                client_error_result(error, event_id=str(context.event_id), request_id=context.request_id),
                error=error,
            )
        flow = _Workflow(self._client, name, context, self._read_only)
        try:
            return await _RUNNERS[spec.workflow](flow, supplied)
        except ClientError as error:
            if not flow.steps:
                return _from_api(
                    name,
                    client_error_result(error, event_id=str(context.event_id), request_id=context.request_id),
                    error=error,
                )
            return flow.finish(error=error)


@dataclass(slots=True)
class _WorkflowStep:
    name: str
    operation: str
    mutation: bool
    result: OperationResult
    details: dict[str, JsonValue] = field(default_factory=dict)
    expected_absence: bool = False

    def envelope(self) -> dict[str, JsonValue]:
        return {
            "step": self.name,
            "operation": self.operation,
            "status_code": self.result.status_code,
            "data": self.result.data,
            "ok": self.result.ok,
            "outcome_unknown": self.result.has_unknown_outcome,
            "request_event_id": self.result.request_event_id,
            "request_id": self.result.request_id,
            **self.details,
            **({"expected_absence": True} if self.expected_absence else {}),
        }


class _Workflow:
    def __init__(
        self,
        client: ProvisioningClient[Principal],
        name: str,
        invocation: Invocation,
        read_only: Mapping[str, bool],
        *,
        allowed_operations: Collection[str] | None = None,
        authorize: Callable[[Principal], None] | None = None,
    ) -> None:
        self._client = client
        self.name = name
        self.invocation = invocation
        spec = PUBLIC_TOOLS_BY_NAME[name]
        self._allowed = frozenset(WORKFLOW_OPERATIONS[spec.workflow]) if spec.workflow is not None else frozenset()
        if allowed_operations is not None:
            self._allowed = frozenset(allowed_operations)
        self._authorize = authorize
        self._mutation = not spec.annotations.read_only_hint
        self._read_only = read_only
        self.steps: list[_WorkflowStep] = []

    @property
    def web_url(self) -> str:
        return self._client.profile.web_url

    async def authorize(self) -> None:
        def check(principal: Principal) -> None:
            require_tool_permissions(principal, self.name)
            if self._authorize is not None:
                self._authorize(principal)

        await self._client.check_session(check)

    async def read_steps(self, requests: Sequence[tuple[str, str, Mapping[str, JsonValue]]]) -> list[_WorkflowStep]:
        if any(operation not in self._allowed or not self._read_only[operation] for _, operation, _ in requests):
            raise ClientError(
                ErrorCode.UNKNOWN_TOOL, "Parallel steps must use this workflow's reviewed read operations."
            )
        start = len(self.steps)
        steps = list(
            await asyncio.gather(*(self.step(name, operation, arguments) for name, operation, arguments in requests))
        )
        # Completion order varies; reporting retains the requested section order.
        self.steps[start:] = steps
        return steps

    async def step(self, name: str, operation: str, arguments: Mapping[str, JsonValue]) -> _WorkflowStep:
        if operation not in self._allowed:
            raise ClientError(ErrorCode.UNKNOWN_TOOL, "Operation is outside this workflow's reviewed bindings.")

        def authorize(principal: Principal) -> None:
            require_tool_permissions(principal, self.name)
            if self._authorize is not None:
                self._authorize(principal)

        response = await self._client.execute(operation, arguments, self.invocation, authorize=authorize)
        result = _from_api(operation, response)
        body = result.data if isinstance(result.data, dict) else {}
        failed = body.get("ok") is False or body.get("success") is False or body.get("error") or body.get("error_code")
        failed = failed or any(
            isinstance(body.get(key), str)
            and str(body[key]).lower()
            in {"failed", "failure", "error", "partial_failure", "rejected", "denied", "cancelled", "canceled"}
            for key in ("status", "provisioning_status")
        )
        if result.ok and failed:
            result = replace(
                result,
                status=ResultStatus.FAILED,
                pending=None,
                error=ClientError(ErrorCode.PROVISIONING_ERROR, "The provisioning operation reported a failure."),
            )
        step = _WorkflowStep(name, operation, not self._read_only[operation], result)
        self.steps.append(step)
        return step

    def finish(
        self,
        *,
        extra: Mapping[str, JsonValue] | None = None,
        error: ClientError | None = None,
        status_code: int | None = None,
    ) -> OperationResult:
        failed = [step for step in self.steps if not step.result.ok and not step.expected_absence]
        accepted = [step for step in self.steps if step.result.ok and (step.mutation or not self._mutation)]
        unknown = any(step.result.has_unknown_outcome for step in self.steps)
        if error is not None and not self._mutation:
            status = ResultStatus.FAILED
        elif failed or error is not None:
            status = (
                ResultStatus.PARTIAL_FAILURE
                if accepted
                else (ResultStatus.OUTCOME_UNKNOWN if unknown else ResultStatus.FAILED)
            )
        else:
            status = ResultStatus.PENDING if self._mutation and accepted else ResultStatus.COMPLETE
        pending = bool(accepted) if self._mutation else False
        if self._mutation and not accepted and unknown:
            pending = None
        body: dict[str, JsonValue] = {
            "workflow": self.name,
            "ok": not failed and error is None,
            "status": "failed" if status == ResultStatus.OUTCOME_UNKNOWN else status.value,
            "steps": [step.envelope() for step in self.steps],
        }
        if self._mutation:
            body.update(accepted_steps=[step.name for step in accepted], pending=pending)
        if failed:
            body["failed_steps"] = [step.name for step in failed]
        if unknown:
            body["outcome_unknown"] = True
        if error is not None:
            body["error"] = error.as_dict()
        if extra is not None:
            body.update(extra)
        failure = (
            error
            if error is not None
            else next((step.result.error for step in failed if step.result.error is not None), None)
        )
        if status_code is None:
            status_code = next(
                (
                    step.result.status_code
                    for step in failed
                    if step.result.status_code is not None and step.result.status_code >= 400
                ),
                None,
            )
        if status_code is None:
            status_code = (
                client_error_result(
                    error, event_id=str(self.invocation.event_id), request_id=self.invocation.request_id
                ).status_code
                if error is not None
                else (409 if failed else (202 if self._mutation and accepted else 200))
            )
        resources: dict[str, JsonValue] = {}
        for step in self.steps:
            resources.update(step.result.resources)
        event_ids = tuple(dict.fromkeys(event_id for step in self.steps for event_id in step.result.event_ids))
        return OperationResult(
            operation=self.name,
            status=status,
            data=body,
            status_code=status_code,
            resource_id=next(
                (step.result.resource_id for step in reversed(self.steps) if step.result.resource_id is not None), None
            ),
            event_ids=event_ids,
            request_id=self.invocation.request_id,
            request_event_id=self.steps[-1].result.request_event_id if self.steps else str(self.invocation.event_id),
            steps=tuple(
                OperationStep(
                    step.name,
                    step.result.status,
                    step.result.status_code,
                    step.result.resource_id,
                    step.result.event_ids,
                    outcome_unknown=step.result.has_unknown_outcome,
                    error=step.result.error,
                    expected_absence=step.expected_absence,
                    request_event_id=step.result.request_event_id,
                    request_id=step.result.request_id,
                )
                for step in self.steps
            ),
            resources=resources,
            pending=pending,
            outcome_unknown=unknown,
            error=failure,
        )


def _from_api(name: str, response: ApiResult, *, error: ClientError | None = None) -> OperationResult:
    body = response.data if isinstance(response.data, dict) else {}
    resource_id: str | None = None
    for key in (
        "resource_id",
        "id",
        "skill_id",
        "agent_id",
        "knowledge_base_id",
        "chunk_id",
        "endpoint_id",
        "phone_number",
    ):
        value = body.get(key)
        if isinstance(value, str):
            resource_id = value
            break
    resources: dict[str, JsonValue] = {}
    for key in ("agent_id", "skill_id", "knowledge_base_id", "chunk_id", "endpoint_id", "phone_number"):
        value = body.get(key)
        if isinstance(value, str):
            resources[key] = value
    event_ids: list[str] = []
    for key in ("event_id", "skill_event_id", "agent_event_id"):
        value = body.get(key)
        if isinstance(value, str) and value not in event_ids:
            event_ids.append(value)
    pending: bool | None = None
    if response.outcome_unknown:
        status = ResultStatus.OUTCOME_UNKNOWN
        error = ClientError(
            ErrorCode.OUTCOME_UNKNOWN, "The request may have been accepted. Inspect the resource before another write."
        )
    elif 200 <= response.status_code < 300:
        status = ResultStatus.ACCEPTED if response.status_code == 202 else ResultStatus.COMPLETE
        pending = response.status_code == 202 or body.get("status") == "pending"
    else:
        status = ResultStatus.FAILED
        error = error if error is not None else _api_error(response)
    return OperationResult(
        operation=name,
        status=status,
        data=response.data,
        status_code=response.status_code,
        resource_id=resource_id,
        event_ids=tuple(event_ids),
        request_id=response.request_id,
        request_event_id=response.request_event_id,
        resources=resources,
        pending=pending,
        outcome_unknown=response.outcome_unknown,
        error=error,
    )


def _api_error(response: ApiResult) -> ClientError:
    code = {
        401: ErrorCode.AUTHENTICATION_REQUIRED,
        403: ErrorCode.INSUFFICIENT_PERMISSIONS,
        422: ErrorCode.INVALID_ARGUMENTS,
    }.get(response.status_code, ErrorCode.PROVISIONING_ERROR)
    if isinstance(response.data, dict):
        value = response.data.get("error")
        if isinstance(value, str):
            try:
                code = ErrorCode(value)
            except ValueError:
                pass
    messages = {
        ErrorCode.CONFIGURATION_ERROR: "Check the Harmony configuration.",
        ErrorCode.INVALID_ARGUMENTS: "Invalid Harmony operation arguments.",
        ErrorCode.AUTHENTICATION_REQUIRED: "Run 'harmony setup' to sign in again.",
        ErrorCode.AUTHENTICATION_UNAVAILABLE: "Harmony session verification is unavailable. Try again later.",
        ErrorCode.INSUFFICIENT_PERMISSIONS: "The current account cannot perform this operation.",
        ErrorCode.UNKNOWN_TOOL: "Unknown Harmony operation.",
        ErrorCode.PROVISIONING_TIMEOUT: "The provisioning request timed out.",
        ErrorCode.INVALID_RESPONSE: "The provisioning response could not be used.",
    }
    return ClientError(code, messages.get(code, "The provisioning API could not complete this operation."))
