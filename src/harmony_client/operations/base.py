"""Public-schema validation, permission enforcement, and direct-operation results."""

from collections.abc import Mapping
from copy import deepcopy

from jsonschema import Draft202012Validator, FormatChecker
from labs_auth import Principal

from harmony_client.api.client import Invocation, ProvisioningClient
from harmony_client.api.errors import client_error_result
from harmony_client.auth.policy import require_tool_permissions
from harmony_client.contracts import load_contracts
from harmony_client.registry import PUBLIC_TOOLS_BY_NAME
from harmony_client.results import (
    ApiResult,
    ClientError,
    ErrorCode,
    JsonValue,
    OperationResult,
    ResultStatus,
    ValidationIssue,
)


class OperationContext:
    """Reuse one provisioning client across validated, permission-checked operations."""

    def __init__(self, client: ProvisioningClient[Principal]) -> None:
        self._client = client
        tools = load_contracts()["tools"]
        self._validators = {
            name: Draft202012Validator(tool["input_schema"], format_checker=FormatChecker())
            for name, tool in tools.items()
        }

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
            if not isinstance(arguments, Mapping):
                raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Operation arguments must be an object.")
            supplied = deepcopy(dict(arguments))
            issues = tuple(
                ValidationIssue(tuple(error.absolute_path), str(error.validator))
                for error in self._validators[name].iter_errors(supplied)
            )
            if issues:
                raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Invalid Harmony operation arguments.", issues=issues)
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


def _from_api(name: str, response: ApiResult, *, error: ClientError | None = None) -> OperationResult:
    body = response.data if isinstance(response.data, dict) else {}
    resource_id: str | None = None
    for key in ("resource_id", "skill_id", "agent_id", "knowledge_base_id", "chunk_id", "endpoint_id", "id"):
        value = body.get(key)
        if isinstance(value, str):
            resource_id = value
            break
    resources: dict[str, JsonValue] = {}
    for key in ("agent_id", "skill_id", "knowledge_base_id", "chunk_id", "endpoint_id"):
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
