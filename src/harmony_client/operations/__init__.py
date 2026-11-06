"""Named shared operations and their fixed public dispatch table."""

from collections.abc import Awaitable, Mapping
from types import MappingProxyType
from typing import Protocol

from harmony_client.api.client import Invocation
from harmony_client.operations import agents, calls, connections, knowledge, skills
from harmony_client.operations.base import OperationContext
from harmony_client.results import JsonValue, OperationResult


class OperationHandler(Protocol):
    def __call__(
        self, context: OperationContext, arguments: Mapping[str, JsonValue], *, invocation: Invocation | None = None
    ) -> Awaitable[OperationResult]: ...


OPERATION_HANDLERS: Mapping[str, OperationHandler] = MappingProxyType(
    {
        handler.__name__: handler
        for handler in (
            agents.describe_agent_types,
            agents.get_agent,
            agents.create_agent,
            agents.route_calls_to_agent,
            agents.find_agents,
            agents.update_agent,
            agents.go_live_agent,
            agents.pause_agent,
            agents.retire_agent,
            skills.get_skill,
            skills.describe_skill_configuration,
            skills.add_agent_skill,
            skills.update_skill,
            skills.find_skills,
            knowledge.create_knowledge_base,
            knowledge.get_knowledge_base,
            knowledge.list_faqs,
            knowledge.remove_faq,
            knowledge.find_knowledge_bases,
            knowledge.add_faq,
            knowledge.replace_faq,
            connections.list_connections,
            connections.list_calendars,
            connections.list_call_routes,
            connections.connect_calendar,
            calls.find_calls,
            calls.get_call_recordings,
            calls.find_leads,
            calls.inspect_call,
            calls.get_call_analytics,
            calls.set_call_feedback,
            calls.set_lead_reviewed,
        )
    }
)

__all__ = ["OPERATION_HANDLERS", "OperationContext", "OperationHandler"]
