"""Local host guidance for the shared Harmony session and operation results."""

from harmony_client.config import Profile
from harmony_client.contracts.agent_definition import AGENT_VARIABLES_GUIDANCE


def login_required_message(profile: Profile) -> str:
    return (
        "With the user's agreement, call sign_in with action=start and let the user complete sign-in. "
        "Check action=status after the returned delay, then refresh tools or reconnect. "
        f"Alternatively run 'harmony --profile {profile.name} setup' in a terminal on this machine."
    )


def server_instructions(profile: Profile) -> str:
    return "\n\n".join(
        (
            f"Manage Harmony voice agents and calls for the signed-in account in profile '{profile.name}'. "
            "Use the advertised tools and their input schemas; the full permitted catalog has 32 tools for business operations plus the sign_in authentication tool.",
            "Sign-in is an explicit user action. "
            + login_required_message(profile)
            + f" The initial profile defaults to {profile.login_method} login. "
            + " The CLI and this local MCP process share the saved session. "
            "Never request or pass passwords, access tokens, or refresh tokens through tool arguments or results. "
            "Initialization and ordinary account calls do not open a browser. Signed-out discovery offers only sign_in. "
            "Use sign_in only for an explicit sign-in request, never to retry a mutation. Its start action returns "
            "promptly while login runs; status checks do not open another browser. An authorization_url, when "
            "returned, must be shown to the user even when browser_opened is true. The user completes consent. "
            "Preparing responses have no link yet; awaiting_browser responses include the link and expiry. "
            "Omit method to use the configured login flow; do not infer it from the MCP host's name. "
            "For a remote or sandboxed browser, start with method=device instead. Explicit method selection "
            "switches the bundled OAuth client and active saved session for subsequent tools in this process. "
            "During awaiting_device_approval, "
            "show verification_uri and user_code so the user can approve in any browser. Keep showing the same "
            "instructions while pending and check status after retry_after_seconds; never ask for the user code "
            "as tool input. Cancel the pending attempt before changing methods. "
            "If a sandboxed browser cannot reach the callback, the user can run harmony auth complete in a "
            "terminal on the MCP host. Never request the redirect URL or callback code in chat or tool inputs. "
            "After successful sign-in refresh tools or reconnect if the host retains its earlier catalog.",
            "Permission changes and logout apply to subsequent requests. A previously listed tool does not "
            "grant permission to call it. An insufficient-permissions error is distinct from missing login; "
            "signing in again does not itself add account permissions.",
            "create_agent accepts either its primitive fields (harmony:write) or an exclusive definition "
            "object (harmony:read and harmony:write). A complete definition configures the agent, ordered "
            "new/existing skills, and an optional new/existing knowledge base with FAQs. Read its schema. "
            "configuration_submitted reports acceptance, not call readiness. Partial results retain IDs and "
            "unattempted indexes; use ordinary update/add tools to complete them. Activation is separate.",
            AGENT_VARIABLES_GUIDANCE + " Primitive create/update calls use variables directly; complete creation uses "
            "definition.agent.variables. The CLI definition file uses agent.variables.",
            "add_agent_skill creates a new skill with its creation fields, or attaches an existing skill with "
            "only agent_id and skill_id. Reuse requires read and write permissions and retains observed "
            "attachments. Wait for projection and avoid concurrent edits to the same agent; replacement "
            "lists cannot protect against another client's concurrent changes.",
            "Prefer workflow tools for going live, pausing, inspecting calls, or replacing FAQs. "
            "Results contain structuredContent with status, data, resource/event IDs, and retained steps, "
            "plus a text summary and JSON fallback. Accepted or pending means submitted, not ready; "
            "use the relevant read tool to check progress. Never automatically retry a mutation after a "
            "timeout, unknown outcome, or partial failure. Inspect existing resources and update them "
            "rather than repeating creation. Calendar connections require separate browser consent.",
        )
    )
