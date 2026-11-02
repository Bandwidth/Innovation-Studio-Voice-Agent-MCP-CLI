"""Skill inspection, configuration discovery, attachment, and updates."""

from collections.abc import Mapping
from dataclasses import replace
from typing import cast

from harmony_client.api.client import Invocation
from harmony_client.contracts.skill_configuration import lead_configuration_payload
from harmony_client.operations.base import OperationContext
from harmony_client.results import JsonValue, OperationResult


async def get_skill(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("get_skill", arguments, invocation=invocation)


async def describe_skill_configuration(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    result = await context.execute_direct("describe_skill_configuration", arguments, invocation=invocation)
    if result.ok and isinstance(result.data, dict):
        guidance = lead_configuration_payload(result.data)
        return replace(result, data={**result.data, **cast(dict[str, JsonValue], guidance)})
    return result


async def add_agent_skill(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("add_agent_skill", arguments, invocation=invocation)


async def update_skill(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("update_skill", arguments, invocation=invocation)


async def find_skills(
    context: OperationContext, arguments: Mapping[str, JsonValue] | None = None, *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_workflow("find_skills", {} if arguments is None else arguments, invocation=invocation)
