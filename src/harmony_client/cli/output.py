"""Safe command results, diagnostics, and process exit statuses."""

import json
import sys

from harmony_client.results import ErrorCode, JsonValue, OperationResult, ResultStatus

_ERROR_EXITS = {
    ErrorCode.CONFIGURATION_ERROR: 2,
    ErrorCode.INVALID_ARGUMENTS: 2,
    ErrorCode.UNKNOWN_TOOL: 2,
    ErrorCode.AUTHENTICATION_REQUIRED: 3,
    ErrorCode.INSUFFICIENT_PERMISSIONS: 4,
}


def progress(message: str) -> None:
    print(_terminal(message), file=sys.stderr)


def render(result: OperationResult, *, json_output: bool = False) -> int:
    if json_output:
        print(json.dumps(result.as_dict(), ensure_ascii=True, allow_nan=False))
    elif result.operation == "tools list" and isinstance(result.data, dict) and result.ok:
        print(f"{'Tool':<30} {'CLI command':<36} Permissions")
        tools = result.data.get("tools")
        for tool in tools if isinstance(tools, list) else []:
            if isinstance(tool, dict):
                name = _terminal(str(tool["name"]))
                path = tool.get("cli_command")
                grants = tool.get("required_permissions")
                command = _terminal(" ".join(str(part) for part in path)) if isinstance(path, list) else ""
                permissions = _terminal(", ".join(str(part) for part in grants)) if isinstance(grants, list) else ""
                print(f"{name:<30} {command:<36} {permissions}")
    elif result.operation == "schema" and isinstance(result.data, dict) and result.ok:
        print(json.dumps(result.data["input_schema"], ensure_ascii=True, allow_nan=False, indent=2))
    elif result.operation == "setup" or result.operation.startswith("auth "):
        labels = {
            "profile": "Profile",
            "authenticated": "Signed in",
            "subject": "User",
            "expires_at": "Expires",
            "api_verified": "API access verified",
            "session_removed": "Local session removed",
            "revocation": "Server revocation",
            "session_saved": "Session saved",
            "callback_received": "Callback received",
            "message": "Details",
        }
        for key, label in labels.items():
            if isinstance(result.data, dict) and key in result.data:
                value = result.data[key]
                print(f"{label}: {_terminal(_text(value))}")
    else:
        for key, value in result.as_dict().items():
            label = key.replace("_", " ").capitalize()
            if isinstance(value, (dict, list)):
                print(f"{label}:\n{json.dumps(value, ensure_ascii=True, allow_nan=False, indent=2)}")
            else:
                print(f"{label}: {_terminal(_text(value))}")
    if result.has_unknown_outcome:
        progress("Mutation outcome is unknown. Inspect resource/event IDs and current state before another write.")
    elif result.status == ResultStatus.PARTIAL_FAILURE:
        progress("Operation partially completed. Inspect retained results before continuing.")
    elif result.status in {ResultStatus.INCOMPLETE, ResultStatus.UNATTEMPTED}:
        progress("Operation did not finish. Inspect retained progress before continuing.")
    elif result.pending:
        progress("Backend processing is pending. Read the resource to confirm readiness.")
    elif result.status == ResultStatus.REQUIRES_BROWSER_AUTHORIZATION:
        progress("Complete the browser authorization using the URL in the result.")
    if isinstance(result.data, dict) and result.data.get("revocation") == "failed":
        progress("The local session was removed, but server revocation could not be confirmed.")
    if result.error is not None:
        progress(result.error.message)
        if not json_output:
            for issue in result.error.issues:
                location = ".".join(str(part) for part in issue.path) or "configuration"
                progress(f"{_terminal(location)}: {_terminal(issue.rule)}")
    return exit_status(result)


def exit_status(result: OperationResult) -> int:
    if result.has_unknown_outcome or result.status in {ResultStatus.INCOMPLETE, ResultStatus.UNATTEMPTED}:
        return 7
    if result.status == ResultStatus.PARTIAL_FAILURE:
        return 6
    if result.error is not None:
        if result.error.code in {ErrorCode.OUTCOME_UNKNOWN, ErrorCode.PROVISIONING_TIMEOUT}:
            return 7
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
