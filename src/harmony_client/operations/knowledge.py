"""Knowledge-base metadata and FAQ operations through existing REST bindings."""

from collections.abc import Mapping

from harmony_client.api.client import Invocation
from harmony_client.operations.base import OperationContext
from harmony_client.results import JsonValue, OperationResult


async def create_knowledge_base(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("create_knowledge_base", arguments, invocation=invocation)


async def get_knowledge_base(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("get_knowledge_base", arguments, invocation=invocation)


async def list_faqs(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("list_faqs", arguments, invocation=invocation)


async def remove_faq(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_direct("remove_faq", arguments, invocation=invocation)


async def find_knowledge_bases(
    context: OperationContext, arguments: Mapping[str, JsonValue] | None = None, *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_workflow(
        "find_knowledge_bases", {} if arguments is None else arguments, invocation=invocation
    )


async def add_faq(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_workflow("add_faq", arguments, invocation=invocation)


async def replace_faq(
    context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
) -> OperationResult:
    return await context.execute_workflow("replace_faq", arguments, invocation=invocation)
