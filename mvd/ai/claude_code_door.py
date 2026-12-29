"""The door to Claude Code on the machine of MVD (ADR 0029 decision 8). systemd starts this file
once per connection to its socket, as a system user of its own and closed in
(``examples/systemd/mvd-claude@.service``).

The first line says what to run; everything after it is between MVD and the program. This file only
stays to end the program when MVD goes away: by itself it would go on, and use the plan. It uses
nothing but Python's own library, so it can stand apart from MVD. The sign-in stays here: MVD never
has it.
"""

from __future__ import annotations

import json
import os
import re
import select
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SERVER = "mvd"  # under which name the program knows the tools of MVD
MOST = 1_000_000  # of the first line
LEVELS = ("low", "medium", "high", "xhigh", "max")
MODEL = re.compile(r"claude-[a-z0-9-]{1,64}")
ON = (
    # Else "@/path" in a question makes the program read that file by itself.
    "CLAUDE_CODE_DISABLE_ATTACHMENTS",
    "CLAUDE_CODE_DISABLE_FILE_MENTIONS",
    "CLAUDE_CODE_DISABLE_ENVIRONMENT_INFO",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    "DISABLE_AUTOUPDATER",
    # A conversation that is too long is refused, never shortened without a word.
    "DISABLE_COMPACT",
    "DISABLE_AUTO_COMPACT",
)


def command(asked: Mapping[str, Any], instructions: Path, program: str) -> list[str]:
    """What is run. Nothing that MVD sends can add an option."""
    argv = [program, "-p", "--verbose", "--no-session-persistence"]
    argv += ["--output-format", "stream-json", "--input-format", "stream-json"]
    argv += ["--include-partial-messages"]
    # No tools of its own, and no settings, memory, hooks or servers of anybody.
    argv += ["--tools", "", "--strict-mcp-config", "--mcp-config", _servers(bool(asked["tools"]))]
    argv += ["--safe-mode", "--setting-sources", "", "--disable-slash-commands"]
    argv += ["--system-prompt-file", str(instructions)]
    # One answer: by itself it asks again when an answer breaks off, is full or is refused.
    argv += ["--max-turns", "1", "--max-budget-usd", "0.000001"]
    if asked["model"]:
        argv += ["--model", asked["model"]]
    if asked["level"]:
        argv += ["--effort", asked["level"]]
    return argv


def _servers(tools: bool) -> str:
    offered = {SERVER: {"type": "sdk", "name": SERVER}} if tools else {}
    return json.dumps({"mcpServers": offered})


def environment(token: str, home: str, most: int) -> dict[str, str]:
    """Only this, so no key from anywhere else is used: that would cost money."""
    return {
        **dict.fromkeys(ON, "1"),
        "HOME": home,
        "TMPDIR": home,
        "PATH": "/usr/bin:/bin",
        "CLAUDE_CONFIG_DIR": f"{home}/.claude",
        "CLAUDE_CODE_MAX_RETRIES": "0",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(most),
        "CLAUDE_CODE_OAUTH_TOKEN": token,
    }


def read(line: bytes) -> dict[str, Any]:
    """The first line, checked: :class:`ValueError` for anything else."""
    asked = json.loads(line)
    if not isinstance(asked, dict) or set(asked) != {
        "model",
        "level",
        "instructions",
        "tools",
        "most",
    }:
        raise ValueError("not a question")
    good = (
        isinstance(asked["model"], str)
        and (not asked["model"] or MODEL.fullmatch(asked["model"]))
        and asked["level"] in ("", *LEVELS)
        and isinstance(asked["instructions"], str)
        and isinstance(asked["tools"], bool)
        and type(asked["most"]) is int
        and 0 < asked["most"] <= 128_000
    )
    if not good:
        raise ValueError("not a question")
    return asked


def first_line() -> bytes:
    """Byte by byte: what comes after it is for the program."""
    line = bytearray()
    while len(line) < MOST:
        byte = os.read(0, 1)
        if byte in (b"", b"\n"):
            break
        line += byte
    return bytes(line)


def main(program: str) -> int:
    try:
        asked = read(first_line())
        token = Path(os.environ["CREDENTIALS_DIRECTORY"], "token").read_text().strip()
        if not token:
            raise ValueError("no sign-in")
    except (ValueError, KeyError, OSError, RecursionError):
        # No words of either: both can hold something private.
        print("no question, or no sign-in on this machine", file=sys.stderr)
        return 2
    # The unit has a /tmp of its own that goes away with it.
    home = tempfile.mkdtemp()
    instructions = Path(home, "instructions")
    instructions.write_text(asked["instructions"], encoding="utf-8")
    # The program that the unit names, with fixed options.
    with subprocess.Popen(  # noqa: S603
        command(asked, instructions, program),
        cwd=home,
        env=environment(token, home, asked["most"]),
    ) as running:
        wait(running)
    return running.returncode


def wait(running: subprocess.Popen[bytes]) -> None:
    """Until the program ends, or MVD closes the connection: then it is ended."""
    ended = os.pidfd_open(running.pid)
    look = select.poll()
    look.register(ended, select.POLLIN)
    look.register(0, 0)  # only that it is closed; what MVD says is for the program
    if ended not in {which for which, _ in look.poll()}:
        running.kill()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
