"""Composed Harmony operations through reviewed REST bindings and browser consent."""

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import cast
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from harmony_client.api.client import Invocation, ProvisioningClient
from harmony_client.api.polling import PollPolicy, PollStatus, has_skill_ids, resource_ready, wait_for_projection
from harmony_client.auth.policy import require_tool_permissions
from harmony_client.auth.session import Principal
from harmony_client.contracts import load_contracts
from harmony_client.operations.base import _from_api, _Workflow, _WorkflowStep
from harmony_client.results import (
    ClientError,
    ConfigurationError,
    ErrorCode,
    JsonValue,
    OperationResult,
    ResultStatus,
    ValidationIssue,
)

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


def _data(step: _WorkflowStep) -> dict[str, JsonValue]:
    return step.result.data if step.result.ok and isinstance(step.result.data, dict) else {}


def _faq_body(arguments: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return {
        "knowledge_base_id": str(UUID(str(arguments["knowledge_base_id"]))),
        "question": arguments["question"],
        "answer": arguments["answer"],
        "chunk_tags": [],
        "chunking_strategy": "human_entered",
    }


async def _create_faq(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    body = _faq_body(arguments)
    step = await flow.step("create_faq", "create_knowledge_chunk", body)
    extra: dict[str, JsonValue] = {"knowledge_base_id": body["knowledge_base_id"]}
    response = _data(step)
    if "resource_id" in response:
        extra["chunk_id"] = response["resource_id"]
    if "event_id" in response:
        extra["event_id"] = response["event_id"]
    return flow.finish(extra=extra)


async def _replace_faq(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    body = _faq_body(arguments)
    chunk_id = str(arguments["chunk_id"]).strip()
    extra: dict[str, JsonValue] = {"knowledge_base_id": body["knowledge_base_id"], "previous_chunk_id": chunk_id}
    deleted = await flow.step(
        "delete_faq", "delete_knowledge_chunk", {"knowledge_base_id": body["knowledge_base_id"], "chunk_id": chunk_id}
    )
    if deleted.result.ok:
        created = await flow.step("create_faq", "create_knowledge_chunk", body)
        if "resource_id" in _data(created):
            extra["chunk_id"] = _data(created)["resource_id"]
    return flow.finish(extra=extra)


def _calendar_origin(web_url: str) -> str | None:
    if re.search(r"[\x00-\x20\x7f\\]", web_url):
        return None
    try:
        parsed = urlsplit(web_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            return None
        _ = parsed.port
        return f"{parsed.scheme}://{parsed.netloc}"
    except ValueError:
        return None


async def _connect_calendar(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    origin = _calendar_origin(flow.web_url)
    if origin is None:
        message = "Configure the profile web_url with the Harmony web application's HTTP(S) origin."
        return flow.finish(
            error=ConfigurationError(message),
            status_code=409,
            extra={"error": {"code": "web_app_url_not_configured", "message": message}},
        )
    await flow.authorize()
    result = flow.finish(
        extra={
            "status": "requires_browser_authorization",
            "provider": arguments["provider"],
            "authorization_url": f"{origin}/integrations/calendars/{arguments['provider']}/oauth/start?{urlencode({'return_to': '/skills/create'})}",
            "instructions": (
                "Open authorization_url in a browser signed in to the same Harmony account used for this connection. "
                "Complete the provider's consent flow. Harmony creates the browser transaction cookie and returns to "
                "the scheduling capability form with the credential ID; then use list_calendars for that credential. "
                "No calendar credential has been created by this tool."
            ),
        }
    )
    return replace(result, status=ResultStatus.REQUIRES_BROWSER_AUTHORIZATION, pending=False)


async def _inspect_call(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    call_sid = str(arguments["call_sid"]).strip()
    cdr = await flow.step("get_cdr", "get_cdr", {"call_sid": call_sid})
    if not cdr.result.ok:
        return flow.finish(extra={"call_sid": call_sid})
    if not isinstance(cdr.result.data, dict):
        message = "The call details response is incomplete. Read the call again before requesting related data."
        return flow.finish(
            error=ClientError(ErrorCode.INVALID_RESPONSE, message),
            status_code=409,
            extra={"call_sid": call_sid, "error": {"code": "call_details_unavailable", "message": message}},
        )
    requests: list[tuple[str, str, dict[str, JsonValue]]] = []
    if arguments.get("include_events", True):
        requests.append(("get_call_events", "get_call_events", {"object_id": call_sid}))
    if arguments.get("include_lead", True):
        requests.append(("get_lead", "get_lead", {"call_sid": call_sid}))
    related = await flow.read_steps(requests)
    data: dict[str, JsonValue] = {"cdr": cdr.result.data}
    for step in related:
        if step.operation == "get_lead" and step.result.status_code == 404:
            step.expected_absence = True
        data["events" if step.operation == "get_call_events" else "lead"] = step.result.data if step.result.ok else None
    return flow.finish(extra={"call_sid": call_sid, "data": data})


async def _call_analytics(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    for key in ("start_date", "end_date"):
        value = arguments.get(key)
        if value is not None and (
            not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None
        ):
            raise _invalid(key, "date")
    start, end = arguments.get("start_date"), arguments.get("end_date")
    if isinstance(start, str) and isinstance(end, str) and start > end:
        raise _invalid("end_date", "date_range")
    limit = arguments.get("top_callers_limit", 10)
    if type(limit) is not int:
        raise _invalid("top_callers_limit", "integer")
    filters = {key: arguments[key] for key in ("start_date", "end_date", "from_number") if key in arguments}
    caller = filters.get("from_number")
    if isinstance(caller, str):
        caller = caller.strip()
        if not caller:
            raise _invalid("from_number", "minLength")
        filters["from_number"] = caller
    include_top = arguments.get("include_top_callers")
    if include_top is None:
        include_top = caller is None
    requests: list[tuple[str, str, dict[str, JsonValue]]] = [
        ("stats", "get_cdr_stats", dict(filters)),
        ("volume", "get_call_volume_stats", {**filters, "granularity": arguments.get("granularity", "day")}),
        ("peak_times", "get_peak_call_times", dict(filters)),
        ("sip_status", "get_sip_status_stats", dict(filters)),
        ("terminations", "get_termination_reason_stats", dict(filters)),
        ("feedback_stats", "get_call_feedback_stats", dict(filters)),
    ]
    if include_top:
        requests.append(("top_callers", "get_top_callers", {**filters, "limit": limit}))
    steps = {step.name: step for step in await flow.read_steps(requests)}
    data: dict[str, JsonValue] = {
        "stats": _data(steps["stats"]).get("items"),
        "volume": _data(steps["volume"]).get("items"),
        "peakHours": _data(steps["peak_times"]).get("peak_hours"),
        "peakDays": _data(steps["peak_times"]).get("peak_days"),
        "sipStatus": _data(steps["sip_status"]).get("items"),
        "terminations": _data(steps["terminations"]).get("items"),
        "topCallers": _data(steps["top_callers"]).get("items") if include_top else [],
        "feedbackStats": _data(steps["feedback_stats"]) if steps["feedback_stats"].result.ok else None,
    }
    extra: dict[str, JsonValue] = {"data": data}
    if not include_top:
        extra["skipped_sections"] = ["topCallers"]
    return flow.finish(extra=extra)


async def _set_lead_reviewed(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    operation = "mark_lead_reviewed" if arguments["reviewed"] else "clear_lead_review"
    call_sid = str(arguments["call_sid"]).strip()
    step = await flow.step(operation, operation, {"call_sid": call_sid})
    return flow.finish(extra={"call_sid": call_sid, "reviewed": arguments["reviewed"], "data": step.result.data})


async def _set_call_feedback(flow: _Workflow, arguments: dict[str, JsonValue]) -> OperationResult:
    call_sid = str(arguments["call_sid"]).strip()
    params = {**arguments, "call_sid": call_sid}
    categories = params.get("categories", [])
    if isinstance(categories, list):
        categories = list(dict.fromkeys(str(value) for value in categories))
        if "categories" in params:
            params["categories"] = categories
    comment = params.get("comment")
    if isinstance(comment, str):
        comment = comment.strip() or None
        params["comment"] = comment
    rating = params["rating"]
    if rating is None and (categories or comment):
        raise _invalid("rating", "clear_with_feedback")
    if rating == "up" and categories:
        raise _invalid("categories", "negative_feedback_only")
    operation = "clear_call_feedback" if rating is None else "save_call_feedback"
    step = await flow.step(operation, operation, {"call_sid": call_sid} if rating is None else params)
    return flow.finish(extra={"call_sid": call_sid, "rating": rating, "data": step.result.data})


async def _attach_existing_skill(
    client: ProvisioningClient[Principal],
    arguments: Mapping[str, JsonValue],
    invocation: Invocation,
    *,
    policy: PollPolicy | None = None,
) -> OperationResult:
    agent_id = str(UUID(cast(str, arguments["agent_id"])))
    skill_id = str(UUID(cast(str, arguments["skill_id"])))
    bindings = load_contracts()["operations"]

    def authorize(principal: Principal) -> None:
        require_tool_permissions(principal, "get_agent")
        require_tool_permissions(principal, "add_agent_skill")

    flow = _Workflow(
        client,
        "add_agent_skill",
        invocation,
        {name: binding["operation"]["read_only"] for name, binding in bindings.items()},
        allowed_operations={"get_agent", "get_skill", "update_agent"},
        authorize=authorize,
    )
    extra: dict[str, JsonValue] = {
        "agent_id": agent_id,
        "skill_id": skill_id,
        "created": False,
        "follow_up": "Read the agent before another write. Avoid concurrent edits; attachment retains IDs observed before its replacement-list update.",
    }

    def finish(*, error: ClientError | None = None) -> OperationResult:
        result = flow.finish(extra=extra, error=error)
        return replace(
            result, resource_id=skill_id, resources={**result.resources, "agent_id": agent_id, "skill_id": skill_id}
        )

    def resource(result: OperationResult, expected_id: str) -> dict[str, JsonValue]:
        body = result.data
        if not isinstance(body, dict):
            raise ClientError(ErrorCode.INVALID_RESPONSE, "Attachment read returned an unusable resource.")
        try:
            matches = UUID(str(body.get("id"))) == UUID(expected_id)
        except ValueError:
            matches = False
        if not matches:
            raise ClientError(ErrorCode.INVALID_RESPONSE, "Attachment read returned an unexpected resource ID.")
        if not resource_ready(body):
            raise ClientError(
                ErrorCode.INVALID_ARGUMENTS,
                "The agent and skill must be ready before attachment. Inspect them before retrying.",
            )
        return body

    try:
        await flow.authorize()
        skill = await flow.step("get_skill", "get_skill", {"skill_id": skill_id})
        if not skill.result.ok:
            return finish()
        skill_body = resource(skill.result, skill_id)
        if (
            skill_body.get("skill_type")
            not in bindings["create_and_attach_skill"]["input_schema"]["properties"]["skill_type"]["enum"]
        ):
            raise ClientError(ErrorCode.INVALID_ARGUMENTS, "This skill type is not supported for attachment.")
        agent = await flow.step("get_agent", "get_agent", {"agent_id": agent_id})
        if not agent.result.ok:
            return finish()
        agent_body = resource(agent.result, agent_id)
        existing = agent_body.get("skill_ids")
        if not isinstance(existing, list) or any(not isinstance(value, str) for value in existing):
            raise ClientError(ErrorCode.INVALID_RESPONSE, "The agent's existing attachments could not be read safely.")
        try:
            retained = list(dict.fromkeys(str(UUID(cast(str, value))) for value in existing))
        except ValueError:
            raise ClientError(
                ErrorCode.INVALID_RESPONSE, "The agent's existing attachments could not be read safely."
            ) from None
        if skill_id in retained:
            extra.update(no_op=True, attachment_observed=True)
            return finish()
        retained.append(skill_id)
        update = await flow.step(
            "attach_skill", "update_agent", {"agent_id": agent_id, "skill_ids": cast(list[JsonValue], retained)}
        )
        if not update.result.ok:
            return finish()

        def attached(body: Mapping[str, JsonValue]) -> bool:
            return (
                str(body.get("id", "")).lower() == agent_id and resource_ready(body) and has_skill_ids(retained)(body)
            )

        observation = await wait_for_projection(
            client,
            "get_agent",
            {"agent_id": agent_id},
            attached,
            invocation=invocation,
            policy=policy,
            authorize=authorize,
        )
        extra["attachment_observed"] = observation.ready
        extra["projection"] = observation.as_dict()
        if observation.status == PollStatus.FAILED:
            last = _from_api("get_agent", observation.last_result) if observation.last_result is not None else None
            return finish(
                error=(last.error if last is not None else None)
                or ClientError(
                    ErrorCode.PROVISIONING_ERROR,
                    "The accepted attachment could not be confirmed. Inspect the agent before another write.",
                )
            )
        result = finish()
        if observation.ready:
            return replace(
                result,
                status=ResultStatus.COMPLETE,
                pending=False,
                data={**cast(dict[str, JsonValue], result.data), "status": "complete", "pending": False},
            )
        return result
    except ClientError as error:
        return finish(error=error)


_RUNNERS: dict[str, Callable[[_Workflow, dict[str, JsonValue]], Awaitable[OperationResult]]] = {
    "find_agents": _find_resources,
    "find_skills": _find_resources,
    "find_knowledge_bases": _find_resources,
    "update_agent_configuration": _update_agent,
    "go_live_agent": _go_live,
    "pause_agent": _pause_agent,
    "delete_agent_and_release_endpoint": _retire_agent,
    "create_faq": _create_faq,
    "update_faq": _replace_faq,
    "connect_calendar": _connect_calendar,
    "inspect_call": _inspect_call,
    "get_cdr_analytics": _call_analytics,
    "set_lead_reviewed": _set_lead_reviewed,
    "set_call_feedback": _set_call_feedback,
}
