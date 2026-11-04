"""Safe command results, diagnostics, and process exit statuses."""

import json
import sys

from harmony_client.results import ErrorCode, JsonValue, OperationResult

_ERROR_EXITS = {
    ErrorCode.CONFIGURATION_ERROR: 2,
    ErrorCode.INVALID_ARGUMENTS: 2,
    ErrorCode.UNKNOWN_TOOL: 2,
    ErrorCode.AUTHENTICATION_REQUIRED: 3,
    ErrorCode.INSUFFICIENT_PERMISSIONS: 4,
}


def progress(message: str) -> None:
    print(message, file=sys.stderr)


def render(result: OperationResult, *, json_output: bool = False) -> int:
    if json_output:
        print(json.dumps(result.as_dict(), ensure_ascii=True, allow_nan=False))
    elif isinstance(result.data, dict):
        labels = {
            "profile": "Profile",
            "authenticated": "Signed in",
            "subject": "User",
            "expires_at": "Expires",
            "permissions": "Permissions",
            "api_verified": "API access verified",
            "session_removed": "Local session removed",
            "revocation": "Server revocation",
            "session_saved": "Session saved",
        }
        for key, label in labels.items():
            if key in result.data:
                value = result.data[key]
                print(f"{label}: {_terminal(_text(value))}")
    if isinstance(result.data, dict) and result.data.get("revocation") == "failed":
        progress("The local session was removed, but server revocation could not be confirmed.")
    if result.error is not None:
        progress(result.error.message)
        if not json_output:
            for issue in result.error.issues:
                location = ".".join(str(part) for part in issue.path) or "configuration"
                progress(f"{_terminal(location)}: {_terminal(issue.rule)}")
        return _ERROR_EXITS.get(result.error.code, 5)
    return 0 if result.ok else 5


def _terminal(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)[1:-1]


def _text(value: JsonValue) -> str:
    if value is None:
        return "not checked"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value)
