"""Run fictional agent creation exclusively through Harmony CLI subprocesses."""

import asyncio
import json
import sys
from typing import Any

from _agent_creation import CreationRun, Predicate, arguments

_COMMANDS = {
    "find_agents": ("agents", "find"),
    "describe_agent_types": ("agents", "types"),
    "describe_skill_configuration": ("skills", "schema"),
    "create_knowledge_base": ("knowledge", "create"),
    "get_knowledge_base": ("knowledge", "get"),
    "create_agent": ("agents", "create-basic"),
    "get_agent": ("agents", "get"),
    "add_agent_skill": ("agents", "skills", "add"),
    "get_skill": ("skills", "get"),
    "add_faq": ("faqs", "add"),
    "list_faqs": ("faqs", "list"),
    "go_live_agent": ("agents", "go-live"),
}


async def run(args, journal: CreationRun) -> dict[str, Any]:
    profile_options = ["--profile", args.profile] if args.profile is not None else []

    async def command(path: tuple[str, ...], supplied: dict[str, Any] | None, timeout: float = 120) -> dict[str, Any]:
        argv = [sys.executable, "-m", "harmony_client", *profile_options, "--json", *path]
        if supplied is not None:
            argv.extend(["--file", "-"])
        process = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, _ = await asyncio.wait_for(
                process.communicate(json.dumps(supplied).encode() if supplied is not None else None), timeout=timeout
            )
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise
        try:
            result = json.loads(stdout)
            if not isinstance(result, dict) or "ok" not in result:
                raise ValueError()
        except (ValueError, UnicodeError):
            raise RuntimeError("CLI returned no usable result; inspect state before another write.") from None
        if process.returncode and result.get("ok"):
            raise RuntimeError("CLI exit status disagrees with its result.")
        return result

    login = await command(("auth", "status", "--verify"), None)
    journal.data["login_verification"] = login
    journal.save()
    if not login.get("ok"):
        raise RuntimeError("Run harmony setup for the selected profile before this script.")
    journal.data["profile"] = login["data"]["profile"]
    profile_options[:] = ["--profile", login["data"]["profile"]]
    journal.save()

    async def invoke(operation: str, supplied: dict[str, Any]) -> dict[str, Any]:
        if operation == "create_agent" and "definition" in supplied:
            return await command(("agents", "create"), supplied["definition"], timeout=360)
        return await command(_COMMANDS[operation], supplied)

    async def poll(operation: str, supplied: dict[str, Any], expected: Predicate) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + args.timeout
        while loop.time() < deadline:
            result = await command(_COMMANDS[operation], supplied, timeout=max(0.01, deadline - loop.time()))
            journal.data["steps"].append({"operation": operation, "observation": result})
            journal.save()
            data = result.get("data")
            if isinstance(data, dict) and data.get("status") in {"failed", "error", "rejected"}:
                raise RuntimeError("Backend provisioning failed; resources have been retained.")
            if result.get("ok") and isinstance(data, dict) and expected(data):
                return data
            if not result.get("ok") and result.get("status_code") not in {404, 408, 425, 429, 500, 502, 503, 504}:
                raise RuntimeError("Read failed while observing accepted work.")
            await asyncio.sleep(min(1, max(0, deadline - loop.time())))
        raise RuntimeError("Projection deadline reached; accepted writes must not be repeated.")

    return await journal.create(invoke, poll)


def main() -> int:
    args = arguments("CLI commands")
    journal = CreationRun(args, "cli")
    try:
        print(json.dumps(asyncio.run(run(args, journal)), indent=2))
        return 0
    except (Exception, KeyboardInterrupt) as error:
        journal.stopped(error)
        return 130 if isinstance(error, KeyboardInterrupt) else 1


if __name__ == "__main__":
    sys.exit(main())
