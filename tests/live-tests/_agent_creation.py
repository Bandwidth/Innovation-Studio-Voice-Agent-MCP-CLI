"""Air Experts creation scenario and result journal for manual acceptance runs."""

import argparse
import json
import math
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

type Invoke = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
type Predicate = Callable[[dict[str, Any]], bool]
type Poll = Callable[[str, dict[str, Any], Predicate], Awaitable[dict[str, Any]]]


def arguments(interface: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"Create and activate an Air Experts agent through {interface}.")
    parser.add_argument("--name", required=True, help="New agent name; an existing matching name stops the run")
    parser.add_argument("--profile", help="Saved Harmony profile; otherwise use normal profile selection")
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).parent / "runs")
    parser.add_argument("--timeout", type=float, default=90, help="Projection deadline in seconds")
    args = parser.parse_args()
    if not args.name.strip() or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("Use a nonempty name and a positive finite timeout.")
    return args


def field(kind: str, label: str, question: str, required: bool = True) -> dict[str, Any]:
    return {"key": str(uuid4()), "type": kind, "label": label, "question": question, "required": required}


def definition(name: str) -> dict[str, Any]:
    fixture = json.loads((Path(__file__).parent / "fixtures/air-experts.json").read_text(encoding="utf-8"))
    if len(fixture["faqs"]) < 20:
        raise RuntimeError("The acceptance fixture must contain at least 20 FAQs.")
    fixture["agent"] = {
        "name": name,
        "agent_type": "SCHEDULING",
        "voice": "bw/jane.wav",
        "greeting": f"Hello, you've reached Air Experts. I'm {name}, the virtual receptionist. How can I help you today?",
        "goodbye": "Thank you for contacting Air Experts. Have a great day!",
        "timezone": "America/New_York",
        "variables": {
            "business_name": "Air Experts",
            "business_type": "Residential heating, air conditioning, and plumbing",
            "business_description": "Air Experts provides heating, cooling, plumbing, and indoor air quality services in Raleigh and the surrounding North Carolina Triangle. Company website: https://yourairexperts.com.",
            "agent_role": f"You are {name}, a helpful virtual receptionist for Air Experts. Answer company questions using the attached knowledge base. Use the General Intake lead qualification skill for service requests and the Comfort Club Discount Program lead qualification skill for membership or discount inquiries. Collect the relevant information and explain that the Air Experts team will follow up. Do not claim appointments are booked, invent prices, promise discount eligibility, or guarantee availability. Ask the team to confirm current offers and membership terms.",
        },
    }
    specs = [
        (
            "General Intake",
            "Collect Air Experts service requests and contact details for team follow-up.",
            [
                field("full_name", "Caller name", "May I have your full name?"),
                field("phone_number", "Callback number", "What is the best phone number for the team to reach you?"),
                field("free_text", "Service address", "What is the service address, including city and ZIP code?"),
                field("free_text", "Requested service", "What type of service do you need?"),
                field(
                    "free_text", "Issue description", "Could you describe the issue or work you would like help with?"
                ),
                field(
                    "free_text",
                    "Urgency and follow-up",
                    "How urgent is the issue, and when is a good time for the team to follow up?",
                    False,
                ),
            ],
        ),
        (
            "Comfort Club Discount Program",
            "Collect Comfort Club membership, enrollment, and discount inquiries for team follow-up. Do not promise eligibility or automatically enroll callers.",
            [
                field("full_name", "Caller name", "May I have your full name?"),
                field("phone_number", "Callback number", "What is the best phone number for a membership follow-up?"),
                field("boolean", "Existing member", "Are you currently a Comfort Club member?"),
                field(
                    "free_text",
                    "Program interest",
                    "Are you interested in joining, understanding member benefits, or asking about a discount?",
                ),
                field("free_text", "System or service", "Which home system or service is your inquiry about?"),
                field("free_text", "Follow-up preference", "When would you prefer the team to follow up?", False),
            ],
        ),
    ]
    fixture["skills"] = [
        {
            "skill_name": f"{name} {label}",
            "description": description,
            "skill_type": "LEAD_QUALIFICATION",
            "integration_config": {"schema_version": 1, "information_gathering": {"items": items}},
        }
        for label, description, items in specs
    ]
    return fixture


class CreationRun:
    def __init__(self, args: argparse.Namespace, interface: str) -> None:
        run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
        self.directory = args.output_dir / run_id
        self.directory.mkdir(parents=True, exist_ok=False)
        self.path = self.directory / "result.json"
        self.definition = definition(args.name)
        self.data: dict[str, Any] = {
            "interface": interface,
            "name": args.name,
            "profile": args.profile,
            "started_at": datetime.now(UTC).isoformat(),
            "resources": {},
            "steps": [],
            "faq_sources": self.definition["faqs"],
        }
        self.save()
        print(f"Acceptance journal: {self.path}", file=sys.stderr, flush=True)

    def save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
        temporary.replace(self.path)

    async def call(self, invoke: Invoke, operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
        step: dict[str, Any] = {"operation": operation, "state": "dispatching"}
        self.data["steps"].append(step)
        self.save()
        try:
            result = await invoke(operation, arguments)
        except BaseException:
            step.update(
                state="interrupted",
                outcome_unknown=operation
                in {"create_knowledge_base", "create_agent", "add_agent_skill", "add_faq", "go_live_agent"},
            )
            self.save()
            raise
        if operation == "find_agents" and result.get("ok"):
            page = result["data"]["data"]
            step["result"] = {"ok": True, "item_count": len(page["items"]), "next_cursor": page.get("next_cursor")}
        else:
            step["result"] = result
        step["state"] = "returned"
        self.save()
        print(f"{operation}: {result.get('status')}", file=sys.stderr, flush=True)
        if not result.get("ok") or result.get("outcome_unknown"):
            raise RuntimeError("Operation stopped; inspect the retained result before another write.")
        return result

    async def wait(self, poll: Poll, operation: str, arguments: dict[str, Any], expected: Predicate) -> dict[str, Any]:
        resource = await poll(operation, arguments, expected)
        self.data["steps"].append({"operation": operation, "state": "observed", "data": resource})
        self.save()
        return resource

    async def create(self, invoke: Invoke, poll: Poll) -> dict[str, Any]:
        cursor = None
        seen = set()
        while True:
            result = await self.call(invoke, "find_agents", {"limit": 100, **({"cursor": cursor} if cursor else {})})
            page = result["data"]["data"]
            if any(agent.get("name") == self.data["name"] for agent in page["items"]):
                raise RuntimeError("An agent with this name exists; choose a new name instead of repeating creation.")
            cursor = page.get("next_cursor")
            if not cursor:
                break
            if cursor in seen:
                raise RuntimeError("Repeated pagination cursor; no resources were created.")
            seen.add(cursor)
        await self.call(invoke, "describe_agent_types", {})
        await self.call(invoke, "describe_skill_configuration", {"skill_type": "LEAD_QUALIFICATION"})
        tags = [
            {"key": "acceptance_run", "value": self.directory.name},
            {"key": "company_website", "value": self.definition["website"]},
        ]
        result = await self.call(
            invoke, "create_knowledge_base", {"name": self.data["name"] + " - Air Experts FAQs", "tags": tags}
        )
        kb_id = result["resource_id"]
        self.data["resources"]["knowledge_base_id"] = kb_id
        self.save()
        await self.wait(poll, "get_knowledge_base", {"knowledge_base_id": kb_id}, ready)
        result = await self.call(
            invoke, "create_agent", {**self.definition["agent"], "knowledge_base_id": kb_id, "tags": tags}
        )
        agent_id = result["resource_id"]
        self.data["resources"]["agent_id"] = agent_id
        self.save()
        await self.wait(poll, "get_agent", {"agent_id": agent_id}, ready)
        skill_ids = self.data["resources"]["skill_ids"] = []
        for skill in self.definition["skills"]:
            result = await self.call(invoke, "add_agent_skill", {**skill, "agent_id": agent_id, "tags": tags})
            skill_id = result["resource_id"]
            skill_ids.append(skill_id)
            self.save()
            await self.wait(poll, "get_skill", {"skill_id": skill_id}, ready)
            await self.wait(
                poll,
                "get_agent",
                {"agent_id": agent_id},
                lambda data: ready(data) and set(skill_ids) <= set(data.get("skill_ids", [])),
            )
        chunk_ids = self.data["resources"]["chunk_ids"] = []
        for faq in self.definition["faqs"]:
            result = await self.call(
                invoke, "add_faq", {"knowledge_base_id": kb_id, "question": faq["question"], "answer": faq["answer"]}
            )
            chunk_ids.append(result["resource_id"])
            self.save()
        faq_data = await self.wait(
            poll,
            "list_faqs",
            {"knowledge_base_id": kb_id, "limit": 100},
            lambda data: set(chunk_ids) <= {item.get("chunk_id") for item in data.get("items", [])},
        )
        self.data["faq_count"] = len(faq_data["items"])
        self.save()
        await self.call(invoke, "go_live_agent", {"agent_id": agent_id})
        final = await self.wait(
            poll,
            "get_agent",
            {"agent_id": agent_id},
            lambda data: (
                ready(data)
                and data.get("fully_configured") is True
                and data.get("ready_for_calls") is True
                and not data.get("readiness_blockers")
                and bool(data.get("endpoint_ids"))
                and set(data.get("skill_ids", [])) == set(skill_ids)
                and data.get("knowledge_base_id") == kb_id
            ),
        )
        self.data.update(final_agent=final, completed_at=datetime.now(UTC).isoformat())
        self.save()
        return {
            "agent_id": agent_id,
            "knowledge_base_id": kb_id,
            "skill_ids": skill_ids,
            "faq_count": self.data["faq_count"],
            "phone_numbers": final["endpoint_ids"],
            "ready_for_calls": final["ready_for_calls"],
            "journal": str(self.path),
        }

    def stopped(self, error: BaseException) -> None:
        self.data["stopped_with"] = type(error).__name__
        self.save()
        print(
            f"Run stopped. Inspect {self.path} before repeating any write. Resources have been retained.",
            file=sys.stderr,
        )


def ready(data: dict[str, Any]) -> bool:
    return data.get("status") == "ready"
