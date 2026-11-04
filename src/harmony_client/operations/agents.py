"""Agent metadata, creation, inspection, and routing through existing REST bindings."""

from collections.abc import Mapping

from harmony_client.api.client import Invocation
from harmony_client.operations.base import OperationContext
from harmony_client.results import JsonValue, OperationResult


async def describe_agent_types(
    context: OperationContext, arguments: Mapping[str, JsonValue] | None = None, *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct(
        "describe_agent_types", {} if arguments is None else arguments, invocation=invocation
    )


async def get_agent(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("get_agent", arguments, invocation=invocation)


async def create_agent(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("create_agent", arguments, invocation=invocation)


async def route_calls_to_agent(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("route_calls_to_agent", arguments, invocation=invocation)


async def find_agents(
    context: OperationContext, arguments: Mapping[str, JsonValue] | None = None, *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_workflow("find_agents", {} if arguments is None else arguments, invocation=invocation)


async def update_agent(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_workflow("update_agent", arguments, invocation=invocation)


async def go_live_agent(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_workflow("go_live_agent", arguments, invocation=invocation)


async def pause_agent(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_workflow("pause_agent", arguments, invocation=invocation)


async def retire_agent(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_workflow("retire_agent", arguments, invocation=invocation)
