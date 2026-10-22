"""The 32 reference tool declarations, without handlers or MCP registration.

Ported from provisioning_api/src/mcp_server/facade.py. Annotation values follow
catalog.py and workflows.py through server.py's annotation construction. These
are metadata only; implementation and authenticated dispatch arrive later.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

ToolCategory = Literal["primitive", "workflow"]


@dataclass(frozen=True, slots=True)
class ToolAnnotations:
    """SDK-independent representation of the reference MCP annotations."""

    read_only_hint: bool
    destructive_hint: bool
    idempotent_hint: bool
    open_world_hint: bool

    def as_dict(self) -> dict[str, bool]:
        return {
            "readOnlyHint": self.read_only_hint,
            "destructiveHint": self.destructive_hint,
            "idempotentHint": self.idempotent_hint,
            "openWorldHint": self.open_world_hint,
        }


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One public MCP capability and its private dispatch target."""

    name: str
    description: str
    category: ToolCategory
    required_permissions: tuple[str, ...]
    annotations: ToolAnnotations
    operation: str | None = None
    workflow: str | None = None
    hidden_parameters: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (self.operation is None) == (self.workflow is None):
            raise ValueError("A public tool must target exactly one operation or workflow")
        if not (self.operation or self.workflow):
            raise ValueError("A public tool dispatch target must not be empty")
        if self.category not in {"primitive", "workflow"}:
            raise ValueError(f"Unsupported public tool category: {self.category}")
        allowed_permissions = {"harmony:read", "harmony:write"}
        if (
            not isinstance(self.required_permissions, tuple)
            or not self.required_permissions
            or len(set(self.required_permissions)) != len(self.required_permissions)
            or not set(self.required_permissions) <= allowed_permissions
        ):
            raise ValueError("Public tools require a nonempty tuple of unique harmony permissions")


READ = ("harmony:read",)
WRITE = ("harmony:write",)
READ_WRITE = ("harmony:read", "harmony:write")

# Tool descriptions state user-facing outcomes. Dispatch targets stay internal,
# so additions to the REST API never appear automatically in the MCP surface.
PUBLIC_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        "describe_agent_types",
        "List supported agent types and the configuration fields available for each type.",
        "primitive",
        READ,
        operation="list_agent_types",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "get_agent",
        "Get an agent's configuration, assigned call routes, and readiness state, including blockers to activation. A pending status means the event has not finished projecting yet.",
        "primitive",
        READ,
        operation="get_agent",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "create_agent",
        "Create a voice agent and return its resource ID and pending event. Read the agent afterward to confirm its projected status.",
        "primitive",
        WRITE,
        operation="create_agent",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "route_calls_to_agent",
        "Activate an agent on an existing call route. The change is asynchronous; the server supplies the internal processing configuration.",
        "primitive",
        WRITE,
        operation="activate_agent",
        hidden_parameters=("processing_config_id",),
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "get_skill",
        "Get a skill's configuration and projected status for the current account.",
        "primitive",
        READ,
        operation="get_skill",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "describe_skill_configuration",
        "Get the supported configuration fields for a skill type without creating or changing a skill.",
        "primitive",
        READ,
        operation="get_skill_integration_config_schema",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "add_agent_skill",
        "Create a skill and attach it to an agent in one operation. Both updates are asynchronous and return event IDs. "
        "When adding several skills to one agent, wait for each skill and agent update to project before the next "
        "call; do not issue parallel additions.",
        "workflow",
        WRITE,
        operation="create_and_attach_skill",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "update_skill",
        "Update a skill's name, description, tags, or integration settings. Integration settings merge by key; a supplied nonempty tags list replaces existing tags. The update remains pending until projected.",
        "primitive",
        WRITE,
        operation="update_skill",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "create_knowledge_base",
        "Create a knowledge base for an agent and return its ID and pending event.",
        "primitive",
        WRITE,
        operation="create_knowledge_base",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "get_knowledge_base",
        "Get a knowledge base's metadata and projected readiness status.",
        "primitive",
        READ,
        operation="get_knowledge_base",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "list_faqs",
        "List the question-and-answer entries in a knowledge base with cursor pagination.",
        "primitive",
        READ,
        operation="list_knowledge_base_faqs",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "remove_faq",
        "Remove a FAQ entry from a knowledge base. The deletion is asynchronous and may take time to disappear from projected results.",
        "primitive",
        WRITE,
        operation="delete_knowledge_chunk",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "list_connections",
        "List integration connection metadata for the current account. Secret values are write-only and are not returned.",
        "primitive",
        READ,
        operation="list_credentials",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "list_calendars",
        "List calendars available through a connected calendar account. The provider credential may be refreshed and persisted during this read.",
        "primitive",
        READ,
        operation="list_connected_calendars",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "list_call_routes",
        "List phone numbers and SIP routes registered to the current account.",
        "primitive",
        READ,
        operation="list_endpoints",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "find_calls",
        "Find calls by caller number or call direction and return a cursor for the next page.",
        "primitive",
        READ,
        operation="list_cdrs",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "get_call_recordings",
        "Get temporary download links for recordings of calls owned by the current account. Links may expire.",
        "primitive",
        READ,
        operation="get_call_recording_urls",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "find_leads",
        "List completed lead qualification results, optionally filtered by date range or agent, with cursor pagination.",
        "primitive",
        READ,
        operation="list_leads",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "find_agents",
        "Find agents matching supplied tags, or list tenant agents when tags are omitted. Results use cursor pagination.",
        "workflow",
        READ,
        workflow="find_agents",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    ToolSpec(
        "update_agent",
        "Update an agent's configuration. Omitted fields stay unchanged. Greeting text may use greeting "
        "(before the fixed disclosure) and greeting_after_disclosure (after it); the API validates the combined "
        "text and requires at least one nonblank segment. Skill and tag lists are complete replacements, variables "
        "merge by key, and the change remains pending until projected.",
        "workflow",
        READ_WRITE,
        workflow="update_agent_configuration",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    ),
    ToolSpec(
        "go_live_agent",
        "Allocate a live phone number and activate the selected agent with test mode and passthrough disabled. Allocation is consequential, asynchronous, and never retried automatically.",
        "workflow",
        WRITE,
        workflow="go_live_agent",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "pause_agent",
        "Request deactivation on the agent's projected routes while preserving phone numbers and configuration. Recent activations may still be projecting; read the agent afterward and repeat if additional routes appear. An empty snapshot does not prove a live pause.",
        "workflow",
        READ_WRITE,
        workflow="pause_agent",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    ),
    ToolSpec(
        "retire_agent",
        "Retire an agent and, when its phone number is supplied, release that route first. Stops if release fails and reports accepted changes as pending.",
        "workflow",
        WRITE,
        workflow="delete_agent_and_release_endpoint",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "find_skills",
        "Find skills matching supplied tags, or list tenant skills when tags are omitted. Results use cursor pagination.",
        "workflow",
        READ,
        workflow="find_skills",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    ToolSpec(
        "find_knowledge_bases",
        "Find knowledge bases matching supplied tags, or list tenant knowledge bases when tags are omitted. Results use cursor pagination.",
        "workflow",
        READ,
        workflow="find_knowledge_bases",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    ToolSpec(
        "add_faq",
        "Add a question and answer to a knowledge base as a human-entered FAQ. The new entry is indexed asynchronously.",
        "workflow",
        WRITE,
        workflow="create_faq",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=False,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    ),
    ToolSpec(
        "replace_faq",
        "Replace a FAQ by deleting the old entry and creating a new one. This is not atomic; if creation fails after deletion is accepted, the original may be gone.",
        "workflow",
        WRITE,
        workflow="update_faq",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    ),
    ToolSpec(
        "connect_calendar",
        "Start Google or Outlook calendar consent in a browser signed in to the same Harmony account. This returns a browser link; provider tokens are not returned to the MCP client.",
        "workflow",
        WRITE,
        workflow="connect_calendar",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=True,
        ),
    ),
    ToolSpec(
        "inspect_call",
        "Inspect a tenant-owned call's details, lead result, feedback, and recording availability.",
        "workflow",
        READ,
        workflow="inspect_call",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    ToolSpec(
        "get_call_analytics",
        "Get the call analytics dashboard data together: summary, volume, peak times, SIP status, termination reasons, top callers, and feedback. Individual sections may fail independently.",
        "workflow",
        READ,
        workflow="get_cdr_analytics",
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    ),
    ToolSpec(
        "set_call_feedback",
        "Set a call rating to up or down, or explicitly clear feedback with a null rating. Issue categories apply only to down ratings. Changes are asynchronous and return an event ID.",
        "workflow",
        WRITE,
        workflow="set_call_feedback",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    ),
    ToolSpec(
        "set_lead_reviewed",
        "Set or clear a lead result's reviewed flag with an explicit boolean. The change is asynchronous and returns an event ID.",
        "workflow",
        WRITE,
        workflow="set_lead_reviewed",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=False,
            open_world_hint=False,
        ),
    ),
)

PUBLIC_TOOLS_BY_NAME: Mapping[str, ToolSpec] = MappingProxyType({tool.name: tool for tool in PUBLIC_TOOLS})

if len(PUBLIC_TOOLS) != 32 or len(PUBLIC_TOOLS_BY_NAME) != len(PUBLIC_TOOLS):
    raise ValueError("The curated inventory must contain exactly 32 uniquely named tools")
