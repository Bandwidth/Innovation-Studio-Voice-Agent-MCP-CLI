"""Integration metadata, provider calendars, and existing call routes."""

from collections.abc import Mapping

from harmony_client.api.client import Invocation
from harmony_client.operations.base import OperationContext
from harmony_client.results import JsonValue, OperationResult


async def list_connections(
    context: OperationContext, arguments: Mapping[str, JsonValue] | None = None, *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct(
        "list_connections", {} if arguments is None else arguments, invocation=invocation
    )


async def list_calendars(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("list_calendars", arguments, invocation=invocation)


async def list_call_routes(
    context: OperationContext, arguments: Mapping[str, JsonValue] | None = None, *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct(
        "list_call_routes", {} if arguments is None else arguments, invocation=invocation
    )


async def connect_calendar(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_workflow("connect_calendar", arguments, invocation=invocation)
