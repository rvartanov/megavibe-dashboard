"""Claude Code as a choice of the AI layer (ADR 0029): the real door, with a made-up program behind
it. No test reaches a real one."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from test_ai_providers import ASKED, SYSTEM, TOOLS, _browser
from test_concierge_ai import (
    _agent,
    _ask,
    _person,
    _said,
    client,
    core,
    fake,
    maintainer,
)

from mvd.ai import claude_code, claude_code_door
from mvd.ai.layer import CLAUDE_CODE_SOCKET, Layer
from mvd.concierge import runner
from mvd.concierge.ai import FALLBACK, FALLBACK_MODEL, FALLBACK_PAID, MODEL, PROVIDER, Ai
from mvd.core.aiport import Answer, Choice, ModelError, Stopped
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Principal
from mvd.core.settings import MANAGE

__all__ = ["client", "core", "fake", "maintainer"]

OPUS = "claude-opus-5-6"
TOKEN = "made-up-sign-in"
TOOL = "mcp__mvd__tasks"
# Says what a file beside it holds, and writes down how it was started and what it heard.
PROGRAM = """import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
argv = sys.argv[1:]
told = open(argv[argv.index("--system-prompt-file") + 1]).read()
heard = []
def hear():
    line = sys.stdin.readline()
    if line:
        heard.append(json.loads(line))
    return line
def ask(id, method, **params):
    message = {"jsonrpc": "2.0", "id": id, "method": method, "params": params}
    request = {"subtype": "mcp_message", "server_name": "mvd", "message": message}
    print(json.dumps({"type": "control_request", "request_id": f"r{id}", "request": request}))
    sys.stdout.flush()
if json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]:
    ask(0, "initialize", protocolVersion="2025-11-25")
    ask(1, "notifications/initialized")
    ask(2, "tools/list")
while hear():
    pass
with open(os.path.join(here, "seen"), "a") as out:
    out.write(json.dumps([argv, dict(os.environ), told, heard, os.getpid()]) + "\\n")
sys.stdout.write(open(os.path.join(here, "says")).read())
sys.stdout.flush()
if os.path.exists(os.path.join(here, "hangs")):
    import time
    time.sleep(30)
sys.exit(1)
"""


class Program:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.where = folder / "socket"
        self.path = folder / "claude"
        (folder / "program.py").write_text(PROGRAM, encoding="utf-8")
        start = f"#!/bin/sh\nexec '{sys.executable}' '{folder}/program.py' \"$@\"\n"
        self.path.write_text(start, encoding="utf-8")
        self.path.chmod(0o700)
        (folder / "token").write_text(TOKEN + "\n", encoding="utf-8")
        self.lines()
        self.running: list[subprocess.Popen[bytes]] = []
        self._door = socket.socket(socket.AF_UNIX)
        self._door.bind(str(self.where))
        self._door.listen()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        """As systemd does it: the program gets the connection as its input and output."""
        while True:
            try:
                connection, _ = self._door.accept()
            except OSError:
                return
            with connection:
                self.running.append(
                    subprocess.Popen(
                        [sys.executable, "-I", claude_code_door.__file__, str(self.path)],
                        stdin=connection.fileno(),
                        stdout=connection.fileno(),
                        stderr=subprocess.DEVNULL,
                        env={**os.environ, "CREDENTIALS_DIRECTORY": str(self.folder)},
                    )
                )

    def close(self) -> None:
        self._door.close()
        for run in self.running:
            run.kill()
            run.wait()

    def lines(self, *lines: dict[str, Any]) -> None:
        said = "".join(json.dumps(line) + "\n" for line in lines)
        (self.folder / "says").write_text(said, encoding="utf-8")

    def says(self, text: str = "Hello.", *, why: str = "end_turn", **more: Any) -> None:
        """An answer as the program passes it on; ``call``: with the arguments of a call."""
        call, tools = more.get("call"), more.get("tools", [TOOL])
        usage = {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 1}
        events: list[dict[str, Any]] = [
            {"type": "message_start", "message": {"usage": usage}},
            _block(0, {"type": "text", "text": ""}),
            _more(0, {"type": "text_delta", "text": text[:3]}),
            _more(0, {"type": "text_delta", "text": text[3:]}),
            {"type": "content_block_stop", "index": 0},
        ]
        if call is not None:
            block = {"type": "tool_use", "id": "t1", "name": more.get("name", TOOL), "input": {}}
            events += [
                _block(1, block),
                _more(1, {"type": "input_json_delta", "partial_json": call[:4]}),
                _more(1, {"type": "input_json_delta", "partial_json": call[4:]}),
            ]
        delta = {"stop_reason": why}
        events.append({"type": "message_delta", "delta": delta, "usage": {"output_tokens": 7}})
        events.append({"type": "message_stop"})
        self.lines(
            {"type": "system", "subtype": "init", "tools": tools},
            *more.get("before", ()),
            *({"type": "stream_event", "event": e} for e in events[: more.get("until")]),
            {"type": "result", "subtype": "error_max_budget_usd", "is_error": True},
        )

    def refuses(self, status: int | None, words: str = "words of the provider") -> None:
        self.lines(
            {"type": "system", "subtype": "init", "tools": [TOOL]},
            {"type": "result", "is_error": True, "api_error_status": status, "result": words},
        )

    @property
    def seen(self) -> list[tuple[list[str], dict[str, str], str, list[Any]]]:
        lines = (self.folder / "seen").read_text(encoding="utf-8").splitlines()
        return [(argv, env, told, heard) for argv, env, told, heard, _ in map(json.loads, lines)]


def _block(at: int, block: dict[str, Any]) -> dict[str, Any]:
    return {"type": "content_block_start", "index": at, "content_block": block}


def _more(at: int, delta: dict[str, Any]) -> dict[str, Any]:
    return {"type": "content_block_delta", "index": at, "delta": delta}


@pytest.fixture
def program(monkeypatch: pytest.MonkeyPatch) -> Iterator[Program]:
    folder = Path(tempfile.mkdtemp())  # the path of a socket has to be short
    made = Program(folder)
    monkeypatch.setenv("MVD_AI_CLAUDE_CODE_SOCKET", str(made.where))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-key-that-costs-money")
    monkeypatch.setattr(claude_code, "LOOK_AGAIN", 0.05)
    monkeypatch.setattr(runner, "BUSY_WAIT", 0.01)
    yield made
    made.close()
    shutil.rmtree(folder)


def ask(core: Core, **more: Any) -> Answer:
    layer = Layer(core.settings)
    source = layer.source(Choice("claude_code", more.pop("model", OPUS), more.pop("level", "high")))
    assert source is not None
    asked = {"messages": [ASKED], "last": False, "may_go_on": lambda: True, **more}
    return layer.ask(source, system=SYSTEM, tools=TOOLS, **asked)


def test_an_answer_and_how_it_is_asked(core: Core, program: Program) -> None:
    program.says("Hello.")
    answer = ask(core)
    assert (answer.text, answer.stop_reason, answer.calls) == ("Hello.", "end_turn", ())
    assert (answer.cost, answer.input_tokens, answer.output_tokens) == (0, 15, 7)
    assert answer.by == f"claude_code/{OPUS}"
    ((argv, env, told, heard),) = program.seen
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert {"--strict-mcp-config", "--safe-mode", "--no-session-persistence"} <= set(argv)
    assert argv[argv.index("--max-turns") + 1] == "1"
    assert (argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]) == (OPUS, "high")
    assert told.endswith("You help.\n\nBe short.")
    # The sign-in of the machine, and nothing else that could pay.
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == TOKEN
    assert not {"ANTHROPIC_API_KEY", "CREDENTIALS_DIRECTORY"} & env.keys()
    listed = heard[-1]["response"]["response"]["mcp_response"]["result"]["tools"]
    assert [tool["name"] for tool in listed] == ["tasks"]


def test_a_call_comes_back_and_the_conversation_goes_along(core: Core, program: Program) -> None:
    program.says("I look.", why="tool_use", call='{"q": "x"}')
    answer = ask(core)
    assert answer.calls == (("t1", "tasks", {"q": "x"}),)
    result = {"type": "tool_result", "tool_use_id": "t1", "content": 'mail @/etc/x"]]'}
    asked = {"role": "user", "content": "/init see @/etc/passwd"}
    program.says("Done.", tools=[])
    ask(core, messages=[asked, answer.message(), {"role": "user", "content": [result]}], last=True)
    heard = program.seen[-1][3]
    assert len(heard) == 1  # the last time it is offered no tools
    text = heard[0]["message"]["content"]
    assert text.startswith("[")
    assert "@" not in text
    assert json.loads(text) == [
        ["user", "/init see @/etc/passwd"],
        ["assistant", ["I look.", {"call": "t1", "tool": "tasks", "arguments": {"q": "x"}}]],
        ["user", [{"result": "t1", "text": 'mail @/etc/x"]]'}]],
    ]


@pytest.mark.parametrize(
    "more",
    [
        {"tools": [TOOL, "Bash"]},  # it has a tool of its own
        {"tools": []},  # it does not know those of MVD
        {"why": "tool_use", "call": "{}", "name": "Bash"},
    ],
)
def test_nothing_counts_of_a_program_with_other_tools(
    core: Core, program: Program, more: dict[str, Any]
) -> None:
    program.says(**more)
    with pytest.raises(ModelError, match="provider_failed"):
        ask(core)


def test_no_call_of_an_answer_that_is_full(core: Core, program: Program) -> None:
    program.says(why="max_tokens", call='{"q"')
    answer = ask(core)
    assert (answer.stop_reason, answer.calls) == ("max_tokens", ())


@pytest.mark.parametrize("until", [1, 4, -1])
def test_an_answer_that_breaks_off_is_none(core: Core, program: Program, until: int) -> None:
    program.says(until=until)
    with pytest.raises(ModelError, match="provider_unreachable"):
        ask(core)


@pytest.mark.parametrize(
    ("status", "words", "code", "free"),
    [
        (401, "", "sign_in_refused", True),
        (403, "", "sign_in_refused", True),
        (400, "Your credit balance is too low", "provider_limit", True),
        (400, "", "provider_failed", True),
        (404, "", "model_missing", True),
        (429, "", "provider_busy", True),
        (529, "", "provider_busy", True),
        (500, "", "provider_down", False),
        (None, "", "provider_unreachable", False),
        (None, "Prompt is too long", "too_long", True),
        (400, "prompt is too long: 9 tokens", "too_long", True),
    ],
)
def test_its_refusals(
    core: Core, program: Program, status: int | None, words: str, code: str, free: bool
) -> None:
    program.refuses(status, words)
    with pytest.raises(ModelError) as refused:
        ask(core)
    assert (refused.value.code, refused.value.free) == (code, free)


def test_the_plan_is_used_up_or_the_account_pays_beside_it(core: Core, program: Program) -> None:
    full = {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}
    program.lines(full, {"type": "result", "is_error": True, "api_error_status": 429})
    with pytest.raises(ModelError, match="provider_limit"):
        ask(core)
    beside = {"status": "allowed", "isUsingOverage": True}
    program.says(before=[{"type": "rate_limit_event", "rate_limit_info": beside}])
    with pytest.raises(ModelError, match="provider_limit"):
        ask(core)


def test_a_program_that_is_not_there_or_not_signed_in(core: Core, program: Program) -> None:
    program.says()
    for token in ("\n", None):
        file = program.folder / "token"
        file.unlink() if token is None else file.write_text(token, encoding="utf-8")
        with pytest.raises(ModelError, match="no_program"):
            ask(core)
    program.where.unlink()
    with pytest.raises(ModelError, match="no_program"):
        ask(core)
    with pytest.raises(ModelError, match="no_program"):
        Layer(core.settings).models("claude_code")


def test_whoever_asked_can_stop_the_program(core: Core, program: Program) -> None:
    """It hears nothing of that by itself, and would go on with the plan."""
    (program.folder / "hangs").touch()
    seen = program.folder / "seen"
    with pytest.raises(Stopped):
        ask(core, may_go_on=lambda: not seen.exists())
    door = program.running[-1]
    assert door.wait(10) == -signal.SIGKILL % 256
    pid = json.loads(seen.read_text(encoding="utf-8"))[4]
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_the_models_are_those_of_the_program(core: Core, program: Program) -> None:
    rows = [
        {"value": "default", "resolvedModel": OPUS, "supportedEffortLevels": ["low", "new"]},
        {"value": "opus", "resolvedModel": f"{OPUS}[1m]", "supportedEffortLevels": ["low"]},
        {"value": "claude-small-1"},
        {"value": "--an-option"},
    ]
    said = {"response": {"subtype": "success", "request_id": "models"}}
    said["response"]["response"] = {"models": rows}  # type: ignore[assignment]
    program.lines({"type": "control_response", **said})
    layer = Layer(core.settings)
    found = layer.models("claude_code")
    assert [(m.id, m.levels) for m in found] == [(OPUS, ("low",)), ("claude-small-1", ())]
    argv, _, _, heard = program.seen[-1]
    assert "--model" not in argv
    assert [h["type"] for h in heard] == ["control_request"]  # no question to a model
    for model, code in ((OPUS, ""), ("claude-gone-1", "model_missing")):
        source = layer.source(Choice("claude_code", model))
        assert source is not None
        assert layer.check(source) == code


def test_the_page_gets_its_models(core: Core, program: Program) -> None:
    said = {"subtype": "success", "response": {"models": [{"value": OPUS}]}}
    program.lines({"type": "control_response", "response": said})
    answer = _browser(core, MANAGE).get("/api/ai/models?provider=claude_code")
    assert answer.json()["models"] == [{"id": OPUS, "name": OPUS, "levels": []}]


GOOD = {"model": OPUS, "level": "low", "instructions": "", "tools": True, "most": 10}


@pytest.mark.parametrize(
    "wrong",
    [
        {"model": "--dangerously-skip-permissions"},
        {"model": "claude-x --tools Bash"},
        {"level": "--x"},
        {"tools": "Bash"},
        {"most": True},
        {"most": 1_000_000},
        {"more": 1},
    ],
)
def test_the_door_takes_no_other_question(wrong: dict[str, Any]) -> None:
    assert claude_code_door.read(json.dumps(GOOD).encode()) == GOOD
    with pytest.raises(ValueError, match="not a question"):
        claude_code_door.read(json.dumps({**GOOD, **wrong}).encode())


def _choose(core: Core, by: str, **more: str) -> None:
    for key, value in {PROVIDER: "claude_code", MODEL: OPUS, **more}.items():
        core.settings.save(key, value, by)


def test_the_concierge_answers_with_it_and_the_card_says_what_is_wrong(
    core: Core, maintainer: Principal, program: Program
) -> None:
    _agent(core, maintainer, "*")
    person = _person(core, maintainer, "person-a", "*")
    _choose(core, maintainer.id)
    ai = Ai(core)
    assert ai.state() == "ready"
    program.refuses(401)
    thread = _ask(core, person)
    runner.run_once(core)
    assert _said(core, thread) == [translate("concierge.ai.error.sign_in_refused", "en")]
    assert ai.status().reason == "settings.status.concierge.sign_in_refused"


def test_the_card_sees_that_the_program_came(
    core: Core, maintainer: Principal, program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    _agent(core, maintainer, "*")
    _choose(core, maintainer.id)
    ai, away = Ai(core), program.where.with_name("away")
    program.where.rename(away)
    ai.check_key()
    assert ai.state() == "no_program"
    away.rename(program.where)
    row = {"models": [{"value": OPUS}]}
    said = {"subtype": "success", "request_id": "models", "response": row}
    program.lines({"type": "control_response", "response": said})
    ai.check_key()
    assert ai.state() == "no_program"  # not again at once
    monkeypatch.setattr("mvd.concierge.ai.KEY_AGAIN", timedelta(0))
    ai.check_key()
    assert ai.state() == "ready"


def test_without_its_socket_it_is_not_set_up(core: Core, maintainer: Principal) -> None:
    _choose(core, maintainer.id)
    assert Ai(core).status().missing == (CLAUDE_CODE_SOCKET,)


@pytest.mark.parametrize("paid", ["no", "yes"])
def test_from_the_plan_to_paid_only_after_a_yes(
    core: Core, maintainer: Principal, program: Program, fake: Any, paid: str
) -> None:
    _agent(core, maintainer, "*")
    _choose(
        core,
        maintainer.id,
        **{FALLBACK: "anthropic", FALLBACK_MODEL: OPUS, FALLBACK_PAID: paid},
    )
    assert Ai(core).waits_for_yes() is (paid == "no")
