"""Call records, temporary recording links, and completed lead results."""

from collections.abc import Mapping

from harmony_client.api.client import Invocation
from harmony_client.operations.base import OperationContext
from harmony_client.results import JsonValue, OperationResult


async def find_calls(
    context: OperationContext, arguments: Mapping[str, JsonValue] | None = None, *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("find_calls", {} if arguments is None else arguments, invocation=invocation)


async def get_call_recordings(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("get_call_recordings", arguments, invocation=invocation)


async def find_leads(
    context: OperationContext, arguments: Mapping[str, JsonValue] | None = None, *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("find_leads", {} if arguments is None else arguments, invocation=invocation)
