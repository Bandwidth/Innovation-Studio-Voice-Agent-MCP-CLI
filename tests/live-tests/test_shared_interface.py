"""Run Air Experts creation through shared Python operations using a saved login."""

import asyncio
import json
import sys
from typing import Any

from _agent_creation import CreationRun, Predicate, arguments

from harmony_client.api.client import ProvisioningClient
from harmony_client.api.polling import PollPolicy, wait_for_projection
from harmony_client.auth.manager import SessionManager
from harmony_client.config import load_profile
from harmony_client.operations import OperationContext, agents, knowledge, skills

_OPERATIONS = {
    function.__name__: function
    for function in (
        agents.find_agents,
        agents.describe_agent_types,
        agents.create_agent,
        agents.go_live_agent,
        skills.describe_skill_configuration,
        skills.add_agent_skill,
        knowledge.create_knowledge_base,
        knowledge.add_faq,
    )
}


async def run(args, journal: CreationRun) -> dict[str, Any]:
    profile = load_profile(args.profile)
    journal.data["profile"] = profile.name
    journal.data["api_url"] = profile.api_url
    journal.save()
    async with ProvisioningClient(profile, SessionManager(profile)) as client:
        context = OperationContext(client)

        async def invoke(operation: str, supplied: dict[str, Any]) -> dict[str, Any]:
            return (await _OPERATIONS[operation](context, supplied)).as_dict()

        async def poll(operation: str, supplied: dict[str, Any], expected: Predicate) -> dict[str, Any]:
            binding = "list_knowledge_base_faqs" if operation == "list_faqs" else operation
            observed = await wait_for_projection(
                client,
                binding,
                supplied,
                expected=lambda data: expected(dict(data)),
                policy=PollPolicy(
                    timeout_seconds=args.timeout, max_attempts=1000, initial_interval=0.5, max_interval=1
                ),
            )
            journal.data["steps"].append({"operation": operation, "projection": observed.as_dict()})
            journal.save()
            if not observed.ready or observed.last_result is None or not isinstance(observed.last_result.data, dict):
                raise RuntimeError("Projection did not become ready; accepted writes must not be repeated.")
            return observed.last_result.data

        return await journal.create(invoke, poll)


def main() -> int:
    args = arguments("shared Python operations")
    journal = CreationRun(args, "shared")
    try:
        print(json.dumps(asyncio.run(run(args, journal)), indent=2))
        return 0
    except (Exception, KeyboardInterrupt) as error:
        journal.stopped(error)
        return 130 if isinstance(error, KeyboardInterrupt) else 1


if __name__ == "__main__":
    sys.exit(main())
