"""Exact Harmony grants for the reviewed tool inventory, using Labs policy."""

from labs_auth import AuthenticationError, AuthorizationError, Principal
from labs_auth.resource_server import policy as labs_policy

from harmony_client.registry import PUBLIC_TOOLS, PUBLIC_TOOLS_BY_NAME, ToolSpec
from harmony_client.results import ClientError, ErrorCode

_TOOL_PERMISSIONS = frozenset({"harmony:read", "harmony:write"})


def has_tool_permission(principal: Principal | None, required_permission: str) -> bool:
    """Match the reference MCP policy; scopes, roles, and wildcards grant nothing.

    The principal must already have been verified. This check neither decodes
    tokens nor treats a client/service identity as an implicit permission.
    """
    if principal is None or required_permission not in _TOOL_PERMISSIONS:
        return False
    try:
        labs_policy.require_permission(principal, required_permission)
    except (AuthenticationError, AuthorizationError):
        return False
    return True


def permitted_tools(principal: Principal | None) -> tuple[ToolSpec, ...]:
    """Filter only the 32 declarations; this does not register or dispatch tools."""
    return tuple(
        spec
        for spec in PUBLIC_TOOLS
        if all(has_tool_permission(principal, permission) for permission in spec.required_permissions)
    )


def require_tool_permissions(principal: Principal | None, tool_name: str) -> Principal:
    """Check every required grant before dispatch, using canonical metadata."""
    spec = PUBLIC_TOOLS_BY_NAME.get(tool_name)
    if spec is None:
        raise ClientError(ErrorCode.UNKNOWN_TOOL, "Unknown Harmony tool.")
    if principal is None:
        raise ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Sign in to Harmony before using this tool.")
    if not all(has_tool_permission(principal, permission) for permission in spec.required_permissions):
        raise ClientError(ErrorCode.INSUFFICIENT_PERMISSIONS, "The current account cannot perform this operation.")
    return principal
