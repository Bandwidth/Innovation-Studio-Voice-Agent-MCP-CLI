"""Resource searches, agent configuration, and lifecycle request ordering."""

import re
from collections.abc import Awaitable, Callable
from uuid import UUID

from harmony_client.operations.base import _Workflow
from harmony_client.results import ClientError, ErrorCode, JsonValue, OperationResult, ValidationIssue

_FIND_OPERATIONS = {
    "find_agents": ("list_agents", "search_agents"),
    "find_skills": ("list_skills", "search_skills"),
    "find_knowledge_bases": ("list_knowledge_bases", "search_knowledge_bases"),
}


def _invalid(path: str, rule: str) -> ClientError:
    return ClientError(
        ErrorCode.INVALID_ARGUMENTS, "Invalid Harmony workflow arguments.", issues=(ValidationIssue((path,), rule),)
    )


def _agent_id(arguments: dict[str, JsonValue]) -> str:
    return str(UUID(str(arguments["agent_id"])))


async def _find_resources(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    limit = arguments.get("limit")
    if limit is not None and type(limit) is not int:
        raise _invalid("limit", "integer")
    params = {key: value for key, value in arguments.items() if value is not None}
    cursor = params.get("cursor")
    if isinstance(cursor, str):
        cursor = cursor.strip()
        if not cursor:
            raise _invalid("cursor", "minLength")
        params["cursor"] = cursor
    list_operation, search_operation = _FIND_OPERATIONS[flow.name]
    operation = search_operation if params.get("tags") else list_operation
    if operation == list_operation:
        params.pop("tags", None)
    step = await flow.step(operation, operation, params)
    return flow.finish(extra={"data": step.result.data})


async def _update_agent(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    if not set(arguments).difference({"agent_id"}):
        raise _invalid("agent_id", "configuration_change_required")
    agent_id = _agent_id(arguments)
    step = await flow.step("update_agent", "update_agent", {**arguments, "agent_id": agent_id})
    return flow.finish(extra={"agent_id": agent_id, "data": step.result.data})


async def _go_live(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    agent_id = _agent_id(arguments)
    step = await flow.step(
        "allocate_endpoint",
        "allocate_endpoint",
        {
            **arguments,
            "agent_id": agent_id,
            "endpoint_channel": "VOICE",
            "is_test_mode": False,
            "passthrough": False,
            "passthrough_destination": None,
        },
    )
    extra: dict[str, JsonValue] = {"agent_id": agent_id}
    if step.result.ok and isinstance(step.result.data, dict):
        extra.update({key: step.result.data[key] for key in ("phone_number", "event_id") if key in step.result.data})
    return flow.finish(extra=extra)


async def _retire_agent(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    agent_id = _agent_id(arguments)
    phone_number = arguments.get("phone_number")
    extra: dict[str, JsonValue] = {"agent_id": agent_id}
    if isinstance(phone_number, str):
        phone_number = phone_number.strip()
        extra["phone_number"] = phone_number
        step = await flow.step(
            "release_endpoint", "release_endpoint", {"agent_id": agent_id, "phone_number": phone_number}
        )
        if not step.result.ok:
            return flow.finish(extra=extra)
    await flow.step("delete_agent", "delete_agent", {"agent_id": agent_id})
    return flow.finish(extra=extra)


async def _pause_agent(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    agent_id = _agent_id(arguments)
    verification: dict[str, JsonValue] = {
        "agent_id": agent_id,
        "verification_required": True,
        "follow_up": (
            "Read get_agent after any returned pending events finish projecting. Repeat pause_agent if endpoints "
            "remain or additional endpoints appear. Recent activations may not yet be present in the projected snapshot."
        ),
    }
    read = await flow.step("get_agent", "get_agent", {"agent_id": agent_id})
    if not read.result.ok:
        return flow.finish(extra=verification)
    body = read.result.data if isinstance(read.result.data, dict) else {}
    snapshot = body.get("endpoint_ids")
    if not isinstance(snapshot, list) or any(
        not isinstance(value, str) or not 1 <= len(value) <= 512 or re.fullmatch(r"\S+", value) is None
        for value in snapshot
    ):
        message = (
            "The agent does not yet have a usable projected endpoint list. Read it again after projection completes."
        )
        return flow.finish(
            error=ClientError(ErrorCode.INVALID_RESPONSE, message),
            status_code=409,
            extra={
                **verification,
                "error": {"code": "agent_endpoints_unavailable", "message": message},
            },
        )
    endpoint_ids = list(dict.fromkeys(str(value) for value in snapshot))
    requested: list[JsonValue] = []
    attempted = 0
    for index, endpoint_id in enumerate(endpoint_ids, start=1):
        step = await flow.step(
            f"deactivate_endpoint_{index}", "deactivate_agent", {"agent_id": agent_id, "endpoint_id": endpoint_id}
        )
        step.details["endpoint_id"] = endpoint_id
        attempted += 1
        if not step.result.ok:
            break
        requested.append(endpoint_id)
    extra: dict[str, JsonValue] = {
        **verification,
        "endpoint_ids": list(endpoint_ids),
        "deactivation_requested_for": requested,
        "not_attempted_endpoint_ids": list(endpoint_ids[attempted:]),
        "message": "Deactivation results cover only endpoints in the retrieved projected agent. Verify the state after projection.",
    }
    if not endpoint_ids:
        extra.update(
            no_op=True,
            message="No deactivations were requested: the current projected agent has no endpoints. Confirm the state again after projection.",
        )
    return flow.finish(extra=extra)


_RUNNERS: dict[str, Callable[[_Workflow, dict[str, JsonValue]], Awaitable[OperationResult]]] = {
    "find_agents": _find_resources,
    "find_skills": _find_resources,
    "find_knowledge_bases": _find_resources,
    "update_agent_configuration": _update_agent,
    "go_live_agent": _go_live,
    "pause_agent": _pause_agent,
    "delete_agent_and_release_endpoint": _retire_agent,
}
