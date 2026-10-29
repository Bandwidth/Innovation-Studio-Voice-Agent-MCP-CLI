"""Shared HTTP envelopes, operation progress, and safe client errors."""

from dataclasses import dataclass, field
from enum import StrEnum

type JsonValue = str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]


class ErrorCode(StrEnum):
    CONFIGURATION_ERROR = "configuration_error"
    INVALID_ARGUMENTS = "invalid_arguments"
    AUTHENTICATION_REQUIRED = "authentication_required"
    AUTHENTICATION_UNAVAILABLE = "authentication_unavailable"
    INSUFFICIENT_PERMISSIONS = "insufficient_permissions"
    UNKNOWN_TOOL = "unknown_tool"
    PROVISIONING_ERROR = "provisioning_operation_failed"
    PROVISIONING_TIMEOUT = "provisioning_timeout"
    INVALID_RESPONSE = "invalid_provisioning_response"
    OUTCOME_UNKNOWN = "operation_outcome_unknown"


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """Report a field path and rule without reflecting the rejected input."""

    path: tuple[str | int, ...]
    rule: str

    def as_dict(self) -> dict[str, JsonValue]:
        return {"path": list(self.path), "rule": self.rule}


class ClientError(Exception):
    """An error safe for CLI/MCP output; messages must not contain raw inputs."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        issues: tuple[ValidationIssue, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.issues = issues

    def as_dict(self) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {"code": self.code.value, "message": self.message}
        if self.issues:
            result["details"] = [issue.as_dict() for issue in self.issues]
        return result


class ConfigurationError(ClientError):
    def __init__(self, message: str, *, issues: tuple[ValidationIssue, ...] = ()) -> None:
        super().__init__(ErrorCode.CONFIGURATION_ERROR, message, issues=issues)


@dataclass(frozen=True, slots=True)
class ApiResult:
    """API data with request correlation and mutation-outcome metadata.

    request_event_id is outbound correlation, separate from the backend's event_id.
    """

    status_code: int
    data: JsonValue
    request_event_id: str | None = None
    request_id: str | None = None
    outcome_unknown: bool = False
    retry_after_seconds: float | None = None

    def envelope(self) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {
            "status_code": self.status_code,
            "data": self.data,
            "outcome_unknown": self.outcome_unknown,
        }
        if self.request_event_id is not None:
            result["request_event_id"] = self.request_event_id
        if self.request_id is not None:
            result["request_id"] = self.request_id
        if self.retry_after_seconds is not None:
            result["retry_after_seconds"] = self.retry_after_seconds
        return result


class ResultStatus(StrEnum):
    COMPLETE = "complete"
    ACCEPTED = "accepted"
    PENDING = "pending"
    PARTIAL_FAILURE = "partial_failure"
    FAILED = "failed"
    INCOMPLETE = "incomplete"
    OUTCOME_UNKNOWN = "outcome_unknown"
    UNATTEMPTED = "unattempted"
    REQUIRES_BROWSER_AUTHORIZATION = "requires_browser_authorization"


_SUCCESS_STATUSES = frozenset(
    {ResultStatus.COMPLETE, ResultStatus.ACCEPTED, ResultStatus.PENDING, ResultStatus.REQUIRES_BROWSER_AUTHORIZATION}
)


@dataclass(frozen=True, slots=True)
class OperationStep:
    """Progress for one attempted or unattempted step of an invocation."""

    name: str
    status: ResultStatus
    status_code: int | None = None
    resource_id: str | None = None
    event_ids: tuple[str, ...] = ()
    input_index: int | None = None
    outcome_unknown: bool = False
    error: ClientError | None = None
    expected_absence: bool = False
    request_event_id: str | None = None
    request_id: str | None = None

    def as_dict(self) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {"name": self.name, "status": self.status.value}
        for key in ("status_code", "resource_id", "input_index", "request_event_id", "request_id"):
            value = getattr(self, key)
            if value is not None:
                result[key] = value
        if self.event_ids:
            result["event_ids"] = list(self.event_ids)
        if self.outcome_unknown or self.status == ResultStatus.OUTCOME_UNKNOWN:
            result["outcome_unknown"] = True
        if self.error is not None:
            result["error"] = self.error.as_dict()
        if self.expected_absence:
            result["expected_absence"] = True
        return result


@dataclass(frozen=True, slots=True)
class OperationResult:
    """Aggregate progress, resource IDs, and errors across an operation's steps.

    Pending is independent of status: a partial failure can include accepted writes.
    """

    operation: str
    status: ResultStatus
    data: JsonValue = None
    status_code: int | None = None
    resource_id: str | None = None
    event_ids: tuple[str, ...] = ()
    request_id: str | None = None
    request_event_id: str | None = None
    steps: tuple[OperationStep, ...] = ()
    resources: dict[str, JsonValue] = field(default_factory=dict)
    unattempted: dict[str, tuple[int, ...]] = field(default_factory=dict)
    pending: bool | None = None
    outcome_unknown: bool = False
    configuration_submitted: bool | None = None
    error: ClientError | None = None

    def __post_init__(self) -> None:
        if self.pending is None and self.status in {ResultStatus.ACCEPTED, ResultStatus.PENDING}:
            object.__setattr__(self, "pending", True)
        elif self.pending is None and self.status == ResultStatus.COMPLETE:
            object.__setattr__(self, "pending", False)

    @property
    def has_unknown_outcome(self) -> bool:
        return (
            self.outcome_unknown
            or self.status == ResultStatus.OUTCOME_UNKNOWN
            or any(step.outcome_unknown or step.status == ResultStatus.OUTCOME_UNKNOWN for step in self.steps)
        )

    @property
    def ok(self) -> bool:
        return self.status in _SUCCESS_STATUSES and self.error is None and not self.has_unknown_outcome

    def as_dict(self) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {
            "operation": self.operation,
            "ok": self.ok,
            "status": self.status.value,
            "data": self.data,
            "pending": self.pending,
            "outcome_unknown": self.has_unknown_outcome,
        }
        for key in ("status_code", "resource_id", "request_id", "request_event_id", "configuration_submitted"):
            value = getattr(self, key)
            if value is not None:
                result[key] = value
        if self.event_ids:
            result["event_ids"] = list(self.event_ids)
        if self.steps:
            result["steps"] = [step.as_dict() for step in self.steps]
        if self.resources:
            result["resources"] = dict(self.resources)
        if self.unattempted:
            result["unattempted"] = {key: list(indexes) for key, indexes in self.unattempted.items()}
        if self.error is not None:
            result["error"] = self.error.as_dict()
        return result
