"""Bounded projection reads, separate from the mutations they follow."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Collection, Mapping
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum

from harmony_client.api.client import Invocation, ProvisioningClient
from harmony_client.results import ApiResult, JsonValue

type ProjectionPredicate = Callable[[Mapping[str, JsonValue]], bool]

_sleep = asyncio.sleep
_RETRYABLE = frozenset({404, 408, 425, 429, 500, 502, 503, 504})
_FAILED = frozenset({"failed", "failure", "error", "rejected", "denied", "cancelled", "canceled"})


@dataclass(frozen=True, slots=True)
class PollPolicy:
    timeout_seconds: float = 30.0
    max_attempts: int = 30
    initial_interval: float = 0.2
    max_interval: float = 1.0
    backoff_multiplier: float = 1.5

    def __post_init__(self) -> None:
        for value in (self.timeout_seconds, self.initial_interval, self.max_interval, self.backoff_multiplier):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError("Polling timing values must be positive finite numbers.")
        if self.initial_interval > self.max_interval or self.backoff_multiplier < 1:
            raise ValueError("Polling intervals must be ordered and backoff must not decrease.")
        if isinstance(self.max_attempts, bool) or not isinstance(self.max_attempts, int) or self.max_attempts < 1:
            raise ValueError("Polling attempts must be a positive integer.")


class PollStatus(StrEnum):
    READY = "ready"
    PENDING = "pending"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class PollResult:
    """Read observation only; never reclassifies the preceding write's outcome."""

    status: PollStatus
    reason: str
    attempts: int
    elapsed_seconds: float
    last_result: ApiResult | None = None

    @property
    def ready(self) -> bool:
        return self.status == PollStatus.READY

    def as_dict(self) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {
            "status": self.status.value,
            "reason": self.reason,
            "attempts": self.attempts,
            "elapsed_seconds": self.elapsed_seconds,
        }
        if self.last_result is not None:
            result["last_result"] = self.last_result.envelope()
        return result


def resource_ready(resource: Mapping[str, JsonValue]) -> bool:
    """Provisioning resource readiness, independent of phone/call readiness."""
    return resource.get("status") == "ready"


def has_skill_ids(skill_ids: Collection[str]) -> ProjectionPredicate:
    """Observe expected attachments even if last_event_id has since advanced."""
    expected = frozenset(skill_ids)

    def matches(resource: Mapping[str, JsonValue]) -> bool:
        actual = resource.get("skill_ids")
        return isinstance(actual, list) and all(isinstance(value, str) for value in actual) and expected <= set(actual)

    return matches


async def wait_for_projection[PrincipalT](
    client: ProvisioningClient[PrincipalT],
    operation: str,
    arguments: Mapping[str, JsonValue],
    expected: ProjectionPredicate = resource_ready,
    *,
    invocation: Invocation | None = None,
    policy: PollPolicy | None = None,
) -> PollResult:
    """Poll only safe GET reads; a deadline means pending, never write failure.

    Retry-After cannot extend the deadline or cause an early retry. An
    excessive requested delay returns pending immediately. Caller cancellation
    propagates. Predicates inspect state rather than equality of event IDs.
    """
    selected = policy if policy is not None else PollPolicy()
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + selected.timeout_seconds
    attempts = 0
    last: ApiResult | None = None

    def result(status: PollStatus, reason: str) -> PollResult:
        return PollResult(status, reason, attempts, loop.time() - started, last)

    if not client.can_poll(operation):
        return result(PollStatus.FAILED, "operation_not_read_only_get")
    supplied = deepcopy(dict(arguments))
    context = invocation if invocation is not None else Invocation()
    interval = selected.initial_interval
    while attempts < selected.max_attempts:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return result(PollStatus.PENDING, "projection_deadline")
        attempts += 1
        try:
            async with asyncio.timeout(remaining):
                last = await client.execute(operation, supplied, context)
        except TimeoutError:
            return result(PollStatus.PENDING, "projection_deadline")
        if loop.time() >= deadline:
            return result(PollStatus.PENDING, "projection_deadline")
        if 200 <= last.status_code < 300:
            resource = last.data
            if not isinstance(resource, dict):
                return result(PollStatus.FAILED, "invalid_resource_response")
            if any(
                isinstance(value, str) and value.lower() in _FAILED
                for value in (resource.get("status"), resource.get("provisioning_status"))
            ):
                return result(PollStatus.FAILED, "projection_failed")
            if (
                resource.get("ok") is False
                or resource.get("success") is False
                or resource.get("error")
                or resource.get("error_code")
            ):
                return result(PollStatus.FAILED, "read_failed")
            # An existing resource can stay ready while a PUT is still projecting.
            # Update predicates must check the requested fields or attachments.
            try:
                if expected(resource):
                    return result(PollStatus.READY, "condition_met")
            except Exception:
                return result(PollStatus.FAILED, "predicate_failed")
        elif last.status_code not in _RETRYABLE:
            return result(PollStatus.FAILED, "read_failed")
        if attempts >= selected.max_attempts:
            return result(PollStatus.PENDING, "attempt_limit")
        delay = max(interval, last.retry_after_seconds or 0.0)
        remaining = deadline - loop.time()
        if last.retry_after_seconds is not None and last.retry_after_seconds >= remaining:
            return result(PollStatus.PENDING, "retry_after_exceeds_deadline")
        if delay >= remaining:
            await _sleep(max(0.0, remaining))
            return result(PollStatus.PENDING, "projection_deadline")
        await _sleep(delay)
        interval = min(selected.max_interval, interval * selected.backoff_multiplier)
    return result(PollStatus.PENDING, "attempt_limit")
