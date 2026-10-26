"""Harmony command-line entry point."""

import argparse
import asyncio
import math
from collections.abc import Sequence
from importlib.metadata import version

from harmony_client.cli.output import progress, render
from harmony_client.config import Profile, load_profile
from harmony_client.results import ClientError, ErrorCode, OperationResult, ResultStatus


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "Invalid command arguments. Run 'harmony --help' for usage.\n")


def _timeout(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("The login timeout must be positive and finite.")
    return seconds


def main(argv: Sequence[str] | None = None) -> int:
    common = _Parser(add_help=False)
    common.add_argument("--profile", default=argparse.SUPPRESS, help="Saved environment profile")
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Print a structured JSON result")
    parser = _Parser(
        prog="harmony",
        description="Local MCP server and CLI for Harmony voice agents.",
        parents=[common],
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {version('innovation-studio-voice-agent-mcp-cli')}",
    )
    commands = parser.add_subparsers(dest="command")
    setup = commands.add_parser("setup", parents=[common], help="Sign in, verify API access, and save the session")
    setup.add_argument(
        "--timeout", type=_timeout, default=180, help="Browser sign-in timeout in seconds (default: 180)"
    )
    auth = commands.add_parser("auth", parents=[common], help="Manage the local Harmony session")
    auth_commands = auth.add_subparsers(dest="auth_command")
    login = auth_commands.add_parser("login", parents=[common], help="Sign in and verify API access")
    login.add_argument(
        "--timeout", type=_timeout, default=180, help="Browser sign-in timeout in seconds (default: 180)"
    )
    status = auth_commands.add_parser(
        "status", parents=[common], help="Inspect the saved session without opening a browser"
    )
    status.add_argument("--verify", action="store_true", help="Also verify account-scoped API access")
    auth_commands.add_parser("logout", parents=[common], help="Remove the local session and attempt server revocation")
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "auth" and args.auth_command is None:
        auth.print_help()
        return 0
    operation = "setup" if args.command == "setup" else f"auth {args.auth_command}"
    try:
        profile = load_profile(getattr(args, "profile", None))
        result = asyncio.run(_run(args, profile))
    except KeyboardInterrupt:
        result = OperationResult(
            operation,
            ResultStatus.FAILED,
            error=ClientError(ErrorCode.AUTHENTICATION_REQUIRED, "Authentication command cancelled."),
        )
        render(result, json_output=getattr(args, "json", False))
        return 130
    except ClientError as error:
        result = OperationResult(operation, ResultStatus.FAILED, error=error)
    except Exception:
        result = OperationResult(
            operation,
            ResultStatus.FAILED,
            error=ClientError(
                ErrorCode.PROVISIONING_ERROR,
                "The authentication command could not complete. Check your configuration and try again.",
            ),
        )
    return render(result, json_output=getattr(args, "json", False))


async def _run(args: argparse.Namespace, profile: Profile) -> OperationResult:
    from harmony_client.cli.commands import AuthCommands

    command = "setup" if args.command == "setup" else args.auth_command
    return await AuthCommands(profile, progress=progress).run(
        command, timeout=getattr(args, "timeout", 180), verify=getattr(args, "verify", False)
    )
