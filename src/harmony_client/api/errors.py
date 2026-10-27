"""Safe request/result mapping; never retry a rejected or uncertain mutation."""

import math
import re
import sys
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from harmony_client.results import ApiResult, ClientError, ErrorCode, JsonValue

_CLIENT_STATUS = {
    ErrorCode.CONFIGURATION_ERROR: 400,
    ErrorCode.INVALID_ARGUMENTS: 422,
    ErrorCode.AUTHENTICATION_REQUIRED: 401,
    ErrorCode.AUTHENTICATION_UNAVAILABLE: 503,
    ErrorCode.INSUFFICIENT_PERMISSIONS: 403,
    ErrorCode.UNKNOWN_TOOL: 404,
    ErrorCode.PROVISIONING_ERROR: 502,
    ErrorCode.PROVISIONING_TIMEOUT: 504,
    ErrorCode.INVALID_RESPONSE: 502,
    ErrorCode.OUTCOME_UNKNOWN: 502,
}


def retry_after_seconds(value: str | None) -> float | None:
    """Read Retry-After delta seconds or HTTP date without exposing headers."""
    if value is None:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]+", value):
        seconds = float(value)
        return seconds if math.isfinite(seconds) else sys.float_info.max
    try:
        target = parsedate_to_datetime(value)
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        return max(0.0, (target - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return None


def client_error_result(error: ClientError, *, event_id: str, request_id: str | None) -> ApiResult:
    data: dict[str, JsonValue] = {"error": error.code.value, "message": error.message}
    if error.issues:
        data["details"] = [issue.as_dict() for issue in error.issues]
    return ApiResult(_CLIENT_STATUS[error.code], data, event_id, request_id)


def failed_request(
    *,
    event_id: str,
    request_id: str | None,
    outcome_unknown: bool,
    timeout: bool = False,
    invalid_response: bool = False,
) -> ApiResult:
    if invalid_response:
        code, status = ErrorCode.INVALID_RESPONSE, 502
    elif timeout:
        code, status = ErrorCode.PROVISIONING_TIMEOUT, 504
    else:
        code, status = ErrorCode.PROVISIONING_ERROR, 502
    message = (
        "The mutation may have been accepted. Inspect the resource before another write."
        if outcome_unknown
        else "The request did not return a usable response."
    )
    return ApiResult(status, {"error": code.value, "message": message}, event_id, request_id, outcome_unknown)


def _validation_response(data: Any) -> JsonValue:
    # Retain field/rule identifiers only; messages and values can echo input.
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, dict) and isinstance(detail.get("errors"), list):
        errors: list[JsonValue] = []
        for item in detail["errors"]:
            issue: dict[str, JsonValue] = {"code": "validation_error"}
            if isinstance(item, dict):
                for key in ("path", "code"):
                    if isinstance(item.get(key), str):
                        issue[key] = item[key]
            errors.append(issue)
        return {"error": ErrorCode.INVALID_ARGUMENTS.value, "detail": {"errors": errors}}
    details: list[JsonValue] = []
    if isinstance(detail, list):
        for item in detail:
            issue: dict[str, JsonValue] = {"type": "validation_error"}
            if isinstance(item, dict):
                location = item.get("loc")
                if isinstance(location, list) and all(isinstance(part, (str, int)) for part in location):
                    issue["loc"] = location
                if isinstance(item.get("type"), str):
                    issue["type"] = item["type"]
            details.append(issue)
    return {"error": ErrorCode.INVALID_ARGUMENTS.value, "detail": details}


def _reject_constant(value: str) -> None:
    raise ValueError("A JSON response contains a nonfinite number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("A JSON response contains a nonfinite number")
    return number


def response_result(
    response: httpx.Response,
    *,
    read_only: bool,
    event_id: str,
    request_id: str | None,
) -> ApiResult:
    """Preserve successful JSON and backend IDs; classify unusable responses."""
    status = response.status_code
    uncertain = not read_only and status >= 500
    if status in (401, 403):
        code = ErrorCode.AUTHENTICATION_REQUIRED if status == 401 else ErrorCode.INSUFFICIENT_PERMISSIONS
        message = (
            "Sign in again to continue." if status == 401 else "The current account cannot perform this operation."
        )
        return ApiResult(status, {"error": code.value, "message": message}, event_id, request_id)
    if status == 204:
        return ApiResult(status, None, event_id, request_id)
    if 300 <= status < 400:
        return failed_request(
            event_id=event_id,
            request_id=request_id,
            outcome_unknown=not read_only,
            invalid_response=True,
        )
    media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json" and not media_type.endswith("+json"):
        if status >= 400:
            return ApiResult(
                status,
                {"error": "unexpected_provisioning_response"},
                event_id,
                request_id,
                uncertain,
            )
        return failed_request(
            event_id=event_id,
            request_id=request_id,
            outcome_unknown=not read_only,
            invalid_response=True,
        )
    try:
        data = response.json(parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        return failed_request(
            event_id=event_id,
            request_id=request_id,
            outcome_unknown=not read_only and (200 <= status < 300 or status >= 500),
            invalid_response=True,
        )
    if status == 422:
        data = _validation_response(data)
    elif status >= 500:
        # Error bodies can echo input or stack traces; retain only known identifiers.
        identifiers = {}
        if isinstance(data, dict):
            for key in (
                "resource_id",
                "event_id",
                "agent_id",
                "knowledge_base_id",
                "skill_id",
                "skill_event_id",
                "agent_event_id",
                "chunk_id",
                "call_sid",
                "endpoint_id",
                "phone_number",
            ):
                if isinstance(data.get(key), str):
                    identifiers[key] = data[key]
        data = {
            "error": ErrorCode.PROVISIONING_ERROR.value,
            "message": "The backend could not complete the response.",
            **identifiers,
        }
    if isinstance(data, dict) and data.get("outcome_unknown") is True and not read_only:
        uncertain = True
    return ApiResult(status, data, event_id, request_id, uncertain)
