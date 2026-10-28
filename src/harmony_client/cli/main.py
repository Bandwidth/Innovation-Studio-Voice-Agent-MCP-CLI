"""Minimal Harmony executable entry point."""

import argparse
from collections.abc import Sequence
from importlib.metadata import version


def main(argv: Sequence[str] | None = None) -> int:
    """Show CLI usage or the installed package version."""
    parser = argparse.ArgumentParser(
        prog="harmony",
        description="Local MCP server and CLI for Harmony voice agents.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {version('innovation-studio-voice-agent-mcp-cli')}",
    )
    parser.parse_args(argv)
    parser.print_help()
    return 0
