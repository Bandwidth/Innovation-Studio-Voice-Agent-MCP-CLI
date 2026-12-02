"""Harmony command-line entry point."""

import argparse
import asyncio
import getpass
import math
import sys
import warnings
from collections.abc import Sequence
from typing import Any

from harmony_client.build_info import runtime_version
from harmony_client.cli.output import exit_status, progress, render
from harmony_client.config import Profile, load_profile, login_profile
from harmony_client.contracts import load_contracts
from harmony_client.contracts.agent_definition import public_input_schema, public_tool_description
from harmony_client.registry import PUBLIC_TOOLS_BY_NAME
from harmony_client.results import ClientError, ErrorCode, JsonValue, OperationResult, ResultStatus


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "Invalid command arguments. Run 'harmony --help' for usage.\n")


def _timeout(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("The login timeout must be positive and finite.")
    return seconds


def _callback_input() -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass("Paste the full callback URL (input hidden): ")
        except (getpass.GetPassWarning, EOFError):
            raise ClientError(
                ErrorCode.INVALID_ARGUMENTS, "A terminal with hidden input is required for auth complete."
            ) from None


def _build_parser() -> _Parser:
    profiles = _Parser(add_help=False)
    profiles.add_argument("--profile", default=argparse.SUPPRESS, help="Saved environment profile")
    common = _Parser(add_help=False, parents=[profiles])
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Print a structured JSON result")
    parser = _Parser(
        prog="harmony",
        description="Local MCP server and CLI for Harmony voice agents.",
        parents=[common],
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {runtime_version()}",
    )
    commands = parser.add_subparsers(dest="command")
    setup = commands.add_parser("setup", parents=[common], help="Sign in, verify API access, and save the session")
    setup.add_argument(
        "--timeout",
        type=_timeout,
        default=None,
        help="Sign-in timeout in seconds (default: 600 for browser, 900 for device)",
    )
    setup.add_argument(
        "--device-code", action="store_true", help="Sign in using a code in any browser; no localhost callback"
    )
    auth = commands.add_parser("auth", parents=[common], help="Manage the local Harmony session")
    auth.set_defaults(help_parser=auth)
    auth_commands = auth.add_subparsers(dest="auth_command")
    login = auth_commands.add_parser("login", parents=[common], help="Sign in and verify API access")
    login.add_argument(
        "--timeout",
        type=_timeout,
        default=None,
        help="Sign-in timeout in seconds (default: 600 for browser, 900 for device)",
    )
    login.add_argument(
        "--device-code", action="store_true", help="Sign in using a code in any browser; no localhost callback"
    )
    status = auth_commands.add_parser(
        "status", parents=[common], help="Inspect the saved session without opening a browser"
    )
    status.add_argument("--verify", action="store_true", help="Also verify account-scoped API access")
    auth_commands.add_parser("logout", parents=[common], help="Remove the local session and attempt server revocation")
    auth_commands.add_parser(
        "complete", parents=[common], help="Privately paste a browser redirect URL into an existing login on this host"
    )
    tools = commands.add_parser("tools", parents=[common], help="Inspect the offline public tool catalog")
    tools.set_defaults(help_parser=tools)
    tool_commands = tools.add_subparsers(dest="tool_command")
    tool_list = tool_commands.add_parser(
        "list", parents=[common], help="List all 32 tools, commands, and required permissions"
    )
    tool_list.set_defaults(discovery="tools list")
    schema = commands.add_parser(
        "schema", parents=[common], help="Print a bundled public input JSON Schema without signing in"
    )
    schema.add_argument("tool", metavar="TOOL", help="Public operation name or agent-definition")
    schema.set_defaults(discovery="schema")
    mcp = commands.add_parser("mcp", parents=[profiles], help="Run the local MCP server")
    mcp.set_defaults(help_parser=mcp)
    mcp_commands = mcp.add_subparsers(dest="mcp_command")
    serve = mcp_commands.add_parser(
        "serve", parents=[profiles], help="Serve MCP on stdin/stdout until the host disconnects"
    )
    serve.set_defaults(mcp_serve=True)
    from harmony_client.cli.commands import CLI_COMMANDS

    schemas = load_contracts()["tools"]
    branches: dict[tuple[str, ...], Any] = {(): commands}
    for spec in CLI_COMMANDS:
        for index, name in enumerate(spec.path):
            prefix = spec.path[: index + 1]
            if prefix in branches:
                continue
            leaf = index == len(spec.path) - 1
            description = public_tool_description(spec.operation) if leaf else f"Harmony {' '.join(prefix)} commands"
            child = branches[prefix[:-1]].add_parser(name, parents=[common], help=description, description=description)
            child.set_defaults(help_parser=child)
            if leaf:
                add_operation_arguments(
                    child,
                    spec.operation,
                    positional=spec.positional,
                    schema=public_input_schema(spec.operation)
                    if spec.operation == "add_agent_skill"
                    else schemas[spec.operation]["input_schema"],
                )
            else:
                branches[prefix] = child.add_subparsers(dest=f"subcommand_{len(prefix)}")
    validate = branches[("agents",)].add_parser(
        "validate", parents=[common], help="Validate a complete agent definition without creating resources"
    )
    validate.add_argument("--file", required=True, metavar="PATH", help="Definition JSON; use '-' to read stdin")
    validate.add_argument(
        "--online",
        action="store_true",
        help="Also check references and skill configs through read-only APIs",
    )
    validate.set_defaults(definition_validation=True)
    create = branches[("agents",)].add_parser(
        "create",
        parents=[common],
        help="Create a complete configuration from an agent definition",
        description=public_tool_description("create_agent"),
    )
    create.add_argument("--file", required=True, metavar="PATH", help="Definition JSON; use '-' to read stdin")
    create.set_defaults(operation="create_agent", definition_creation=True)
    return parser


def add_operation_arguments(
    parser: argparse.ArgumentParser,
    operation: str,
    *,
    positional: str | None = None,
    schema: dict[str, Any] | None = None,
) -> None:
    if operation not in PUBLIC_TOOLS_BY_NAME:
        raise ValueError("Only public Harmony operations can be registered.")
    parser.set_defaults(operation=operation)
    parser.add_argument("--file", metavar="PATH", help="JSON operation arguments; use '-' to read stdin")
    input_schema: dict[str, Any] = (
        schema if schema is not None else load_contracts()["tools"][operation]["input_schema"]
    )
    properties = input_schema.get("properties", {})
    parser.set_defaults(operation_fields=tuple(properties), positional_field=positional)
    if positional is not None:
        parser.add_argument(
            f"positional_{positional}",
            metavar=positional.upper(),
            nargs="?",
            default=argparse.SUPPRESS,
            help=f"Optional {positional.replace('_', ' ')}; may instead be supplied by flag or JSON",
        )
    for name, field in properties.items():
        field = _field_schema(field, input_schema)
        flag = "--" + name.replace("_", "-")
        options: dict[str, Any] = {
            "dest": f"argument_{name}",
            "default": argparse.SUPPRESS,
            "help": field.get("description", name.replace("_", " ")),
        }
        kind = field.get("type", "string")
        if kind != "boolean":
            options["metavar"] = name.upper()
        if kind == "boolean":
            options["action"] = argparse.BooleanOptionalAction
        elif kind == "integer":
            options["type"] = int
        elif kind in {"array", "object"}:
            options.update(type=_json_argument, metavar="JSON")
            options["help"] += f" (JSON {kind})"
        elif "enum" in field and any(branch.get("type") == "null" for branch in properties[name].get("anyOf", [])):
            options.update(type=_nullable_choice, metavar="VALUE|null")
        parser.add_argument(flag, **options)


def _field_schema(field: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    if "anyOf" in field:
        field = next(branch for branch in field["anyOf"] if branch.get("type") != "null")
    if "$ref" in field:
        field = schema["$defs"][field["$ref"].rsplit("/", 1)[-1]]
    return field


def _json_argument(document: str) -> JsonValue:
    from harmony_client.cli.input import parse_json

    try:
        return parse_json(document)
    except ClientError:
        raise argparse.ArgumentTypeError("Use a valid JSON value.") from None


def _nullable_choice(value: str) -> str | None:
    return None if value == "null" else value


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if (
        not hasattr(args, "operation")
        and not hasattr(args, "discovery")
        and not hasattr(args, "mcp_serve")
        and not hasattr(args, "definition_validation")
        and args.command != "setup"
        and (args.command != "auth" or args.auth_command is None)
    ):
        args.help_parser.print_help()
        return 0
    mcp_mode = getattr(args, "mcp_serve", False)
    if mcp_mode and getattr(args, "json", False):
        parser.error("MCP stdio cannot use CLI JSON output.")
    operation = getattr(args, "operation", None) or getattr(args, "discovery", None)
    if operation is None and mcp_mode:
        operation = "mcp serve"
    elif operation is None and getattr(args, "definition_validation", False):
        operation = "agents validate"
    if operation is None:
        operation = "setup" if args.command == "setup" else f"auth {args.auth_command}"
    spec = PUBLIC_TOOLS_BY_NAME.get(operation)
    may_write = spec is not None and not spec.annotations.read_only_hint
    try:
        if mcp_mode:
            from harmony_client.mcp.server import serve

            profile = load_profile(getattr(args, "profile", None))
            asyncio.run(serve(profile))
            return 0
        elif hasattr(args, "definition_validation"):
            from harmony_client.cli.commands import DefinitionCommands
            from harmony_client.cli.input import load_arguments

            document = load_arguments(args.file)
            result = DefinitionCommands.validate(document)
            if args.online:
                profile = load_profile(getattr(args, "profile", None))
                result = asyncio.run(DefinitionCommands(profile).preflight(document))
        elif hasattr(args, "discovery"):
            from harmony_client.cli.commands import DiscoveryCommands

            result = DiscoveryCommands().run(args.discovery, tool=getattr(args, "tool", None))
        else:
            profile = load_profile(getattr(args, "profile", None))
            result = asyncio.run(_run(args, profile))
    except KeyboardInterrupt:
        if mcp_mode:
            progress("Harmony MCP server stopped.")
            return 130
        result = OperationResult(
            operation,
            ResultStatus.OUTCOME_UNKNOWN if may_write else ResultStatus.FAILED,
            outcome_unknown=may_write,
            error=ClientError(
                ErrorCode.PROVISIONING_ERROR, "Command interrupted. Inspect current state before repeating a write."
            ),
        )
        render(result, json_output=getattr(args, "json", False))
        return 130
    except ClientError as error:
        result = OperationResult(operation, ResultStatus.FAILED, error=error)
    except Exception:
        result = OperationResult(
            operation,
            ResultStatus.OUTCOME_UNKNOWN if may_write else ResultStatus.FAILED,
            outcome_unknown=may_write,
            error=ClientError(
                ErrorCode.PROVISIONING_ERROR,
                "Harmony MCP server stopped unexpectedly. Check the configuration and restart it."
                if mcp_mode
                else "The command could not complete. Inspect current state before repeating a write.",
            ),
        )
    if mcp_mode:
        if result.error is not None:
            progress(result.error.message)
        return exit_status(result)
    return render(result, json_output=getattr(args, "json", False))


async def _run(args: argparse.Namespace, profile: Profile) -> OperationResult:
    from harmony_client.cli.commands import AuthCommands, OperationCommands

    if hasattr(args, "operation"):
        from harmony_client.cli.input import load_arguments, merge_arguments

        arguments = load_arguments(getattr(args, "file", None))
        if getattr(args, "definition_creation", False):
            return await OperationCommands(profile, progress=progress).run("create_agent", {"definition": arguments})
        supplied = [
            (name, getattr(args, f"argument_{name}"))
            for name in args.operation_fields
            if hasattr(args, f"argument_{name}")
        ]
        positional = getattr(args, "positional_field", None)
        if positional is not None and hasattr(args, f"positional_{positional}"):
            supplied.append((positional, getattr(args, f"positional_{positional}")))
        arguments = merge_arguments(arguments, supplied)
        if args.operation == "create_agent" and "definition" in arguments:
            raise ClientError(
                ErrorCode.INVALID_ARGUMENTS, "Use 'harmony agents create --file PATH' for complete definitions."
            )
        return await OperationCommands(profile, progress=progress).run(args.operation, arguments)

    command = "setup" if args.command == "setup" else args.auth_command
    method = "device" if getattr(args, "device_code", False) else profile.login_method
    if command in {"setup", "login"}:
        profile = login_profile(profile, method)
    if command == "complete":
        if not sys.stdin.isatty():
            raise ClientError(
                ErrorCode.INVALID_ARGUMENTS, "Run auth complete in an interactive terminal on the MCP host."
            )
        redirect_url = await asyncio.to_thread(_callback_input)
        return await AuthCommands(profile, progress=progress).complete_login(redirect_url)
    return await AuthCommands(profile, progress=progress).run(
        command,
        timeout=getattr(args, "timeout", None),
        verify=getattr(args, "verify", False),
        method=method,
    )
