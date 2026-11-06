"""Local host guidance for the shared Harmony session and operation results."""

from harmony_client.config import Profile


def login_required_message(profile: Profile) -> str:
    return (
        f"Run 'harmony --profile {profile.name} setup' in a terminal on this machine, "
        "complete browser sign-in, then refresh tools or reconnect."
    )


def server_instructions(profile: Profile) -> str:
    return "\n\n".join(
        (
            f"Manage Harmony voice agents and calls for the signed-in account in profile '{profile.name}'. "
            "Use the advertised tools and their input schemas; the full permitted catalog has 32 tools.",
            "Sign-in is an explicit user action. "
            + login_required_message(profile)
            + " The CLI and this local MCP process share the saved session. "
            "Never request or pass passwords, access tokens, or refresh tokens through tool arguments or results. "
            "Initialization does not open a browser. Each tools/list request reads the current session; "
            "if the host caches tools or stops after a login error, refresh its tools or reconnect after setup.",
            "Permission changes and logout apply to subsequent requests. A previously listed tool does not "
            "grant permission to call it. An insufficient-permissions error is distinct from missing login; "
            "signing in again does not itself add account permissions.",
            "Prefer workflow tools for going live, pausing, inspecting calls, or replacing FAQs. "
            "Results contain structuredContent with status, data, resource/event IDs, and retained steps, "
            "plus a text summary and JSON fallback. Accepted or pending means submitted, not ready; "
            "use the relevant read tool to check progress. Never automatically retry a mutation after a "
            "timeout, unknown outcome, or partial failure. Inspect existing resources and update them "
            "rather than repeating creation. Calendar connections require separate browser consent.",
        )
    )
