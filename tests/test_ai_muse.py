"""Muse as a choice of the AI layer (ADR 0029 decision 8): the sign-in, one side chat, an answer
that belongs to its question, and only the questions of whoever signed in. The server in front of
Muse is a made-up one with the same tools; no test reaches the real one."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import re
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import httpx2
import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp.server.mcpserver import MCPServer
from test_ai_providers import ASKED, SYSTEM, TOOLS
from test_concierge_ai import (
    CASES,
    MVD,
    Fake,
    _agent,
    _answer,
    _ask,
    _audit,
    _case,
    _later,
    _on,
    _person,
    _said,
    _spent,
    _tasks,
    client,
    core,
    fake,
    maintainer,
)
from test_settings import strong

from mvd.ai import muse, muse_sign_in, wire
from mvd.ai.layer import Layer
from mvd.ai.muse_sign_in import ADDRESS, SIGN_IN, SignIn, address
from mvd.concierge import runner
from mvd.concierge.ai import (
    ALONE,
    FALLBACK,
    FALLBACK_MODEL,
    FALLBACK_PAID,
    MODEL,
    MONTH,
    PROVIDER,
    SIDE_CHAT,
    Ai,
)
from mvd.concierge.threads import Threads
from mvd.core.aiport import Answer, Choice, Listed, ModelError, Stopped
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Principal
from mvd.core.permissions import Mode
from mvd.core.sessions import COOKIE
from mvd.core.settings import MANAGE, SettingError

__all__ = ["client", "core", "fake", "maintainer"]

HOME = "https://muse.example.test"
WHERE = f"{HOME}/mcp"
CHAT = "Side chat of MVD"


class Vault:
    """Keeps secrets in memory, as the vault does for the settings."""

    def __init__(self) -> None:
        self.kept: dict[str, str] = {}
        self.there = True

    def available(self) -> bool:
        return self.there

    def read(self, name: str) -> str | None:
        return self.kept.get(name)

    def write(self, name: str, value: str) -> None:
        self.kept[name] = value

    def remove(self, name: str) -> None:
        self.kept.pop(name, None)


class Gate:
    """The made-up server: its sign-in and its tools. ``says`` answers a question."""

    def __init__(self) -> None:
        self.chats = [CHAT, "Another one"]
        self.asked: list[tuple[str, str]] = []
        self.calls: list[str] = []
        self.history: list[dict[str, Any]] = []
        self.unfinished: list[str] = []
        self.says: Callable[[str, str], Any] = lambda code, text: {"code": code, "answer": "Hello."}
        self.found: Callable[[str], dict[str, Any]] | None = None  # the whole answer of muse_ask
        self.access: dict[str, str] = {}  # access -> refresh
        self.codes: dict[str, dict[str, str]] = {}
        self.forms: list[dict[str, str]] = []
        self.made = 0
        self.down = False
        self.most = 30  # messages that fit in one answer
        self.faults = 0  # looks that go wrong first
        self.exists: Callable[[str], str] = lambda c: "exists" if c in self.chats else "missing"
        self.places: dict[str, Any] = {
            "authorization_endpoint": f"{HOME}/authorize",
            "token_endpoint": f"{HOME}/token",
            "registration_endpoint": f"{HOME}/register",
            "revocation_endpoint": f"{HOME}/revoke",
            "scopes_supported": ["muse"],
        }
        server = MCPServer("Muse")

        @server.tool()
        def muse_chats() -> dict[str, Any]:
            self.calls.append("muse_chats")
            return {"chats": [{"name": n, "purpose": "private words"} for n in self.chats]}

        @server.tool()
        def muse_chat_exists(chat: str) -> dict[str, Any]:
            self.calls.append("muse_chat_exists")
            return {"result": self.exists(chat)}

        @server.tool()
        def muse_ask(chat: str, text: str) -> dict[str, Any]:
            self.calls.append("muse_ask")
            self.asked.append((chat, text))
            code = code_in(text)
            if self.found is not None:
                return self.found(code)
            said = self.says(code, text)
            reply = said if isinstance(said, str) else json.dumps(said)
            return {"result": "answered", "reply_text": reply, "maybe_incomplete": False}

        @server.tool()
        def muse_history(chat: str, limit: int = 30) -> dict[str, Any]:
            self.calls.append("muse_history")
            self.faults -= 1
            if limit > self.most or self.faults >= 0:
                return {"ok": False, "error": "too large"}
            newest = self.history[-limit:]
            inside = {"ok": True, "result": {"chat_events": newest}}
            return {"response": inside, "incomplete_message_ids": self.unfinished}

        self.app = server.streamable_http_app(stateless_http=True, json_response=True)

    # -- the sign-in there --

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        path = request.url.path
        if self.down:
            return self._json(503, {})
        if path.startswith("/.well-known/"):
            return self._json(200, self.places)
        if path == "/register":
            self.made += 1
            return self._json(201, {"client_id": f"client-{self.made}"})
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.forms.append({"path": path, **form})
        if path == "/revoke":
            self.access = {a: r for a, r in self.access.items() if r != form["token"]}
            return self._json(200, {})
        if form["grant_type"] == "authorization_code":
            asked = self.codes.pop(form["code"], None)
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            good = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if asked is None or asked["code_challenge"] != good:
                return self._json(400, {"error": "invalid_grant"})
        else:
            old = [a for a, r in self.access.items() if r == form["refresh_token"]]
            if not old:
                return self._json(400, {"error": "invalid_grant"})
            del self.access[old[0]]
        return self._json(200, self.pair())

    @staticmethod
    def _json(status: int, body: Any) -> httpx.Response:
        return httpx.Response(status, stream=httpx.ByteStream(json.dumps(body).encode()))

    def pair(self) -> dict[str, Any]:
        self.made += 1
        access, refresh = f"made-up-access-{self.made}", f"made-up-refresh-{self.made}"
        self.access[access] = refresh
        return {"access_token": access, "refresh_token": refresh, "expires_in": 3600}

    def yes(self, go: str) -> dict[str, str]:
        """The person signs in there and says yes: what the browser brings back."""
        asked = {k: v[0] for k, v in parse_qs(urlsplit(go).query).items()}
        self.made += 1
        code = f"made-up-code-{self.made}"
        self.codes[code] = asked
        return {"state": asked["state"], "code": code}


class Way(httpx2.AsyncBaseTransport):
    """From the address of the made-up server to where it listens, past its door."""

    def __init__(self, gate: Gate, port: int) -> None:
        self.gate, self.port = gate, port

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = await request.aread()
        assert str(request.url) == WHERE
        if self.gate.down:
            raise httpx2.ConnectError("down")
        if request.headers["authorization"].removeprefix("Bearer ") not in self.gate.access:
            return httpx2.Response(401, json={"error": "invalid_token"}, request=request)
        headers = {k: v for k, v in request.headers.items() if k not in ("host", "authorization")}
        async with httpx2.AsyncClient(trust_env=False, timeout=30) as http:
            answer = await http.request(
                request.method, f"http://127.0.0.1:{self.port}/mcp", headers=headers, content=body
            )
        kept = {k: v for k, v in answer.headers.items() if k in ("content-type", "mcp-session-id")}
        come = httpx2.ByteStream(answer.content)
        return httpx2.Response(answer.status_code, headers=kept, stream=come)


def code_in(text: str) -> str:
    found = re.search(r"\[MVD, question ([0-9a-f]{16})\]", text)
    assert found is not None
    return found[1]


@pytest.fixture
def gate(core: Core, monkeypatch: pytest.MonkeyPatch) -> Iterator[Gate]:
    made = Gate()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(made.app, port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    end = time.monotonic() + 20
    while not server.started and time.monotonic() < end:
        time.sleep(0.02)
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(made))
    monkeypatch.setattr(muse, "TRANSPORT", Way(made, port))
    monkeypatch.setattr(muse, "LOOK_AGAIN", 0.05)
    monkeypatch.setattr(muse, "ANSWER", 1.0)
    monkeypatch.setattr(runner, "BUSY_WAIT", 0.01)
    core.settings.secrets = Vault()
    yield made
    server.should_exit = True
    thread.join(10)


def layer(core: Core) -> Layer:
    assert isinstance(core.ai.port, Layer)
    return core.ai.port


def signed_in(core: Core, gate: Gate, who: Principal) -> SignIn:
    core.settings.save(ADDRESS, WHERE, who.id)
    there = layer(core).muse
    came = gate.yes(there.begin(who.id, f"{MVD}/api/ai/muse/back"))
    there.keep(there.exchange(who.id, came["state"], came["code"]), lambda run: run())
    return there


def ask(core: Core, last: bool = False, may_go_on: Callable[[], bool] = lambda: True) -> Answer:
    source = layer(core).source(Choice("muse", CHAT))
    assert source is not None
    return layer(core).ask(
        source, system=SYSTEM, tools=TOOLS, messages=[ASKED], last=last, may_go_on=may_go_on
    )


def on_muse(core: Core, gate: Gate, who: Principal, **more: Any) -> None:
    signed_in(core, gate, who)
    _on(core, **{PROVIDER: "muse", SIDE_CHAT: CHAT, **more})


# -- a question and its answer ---------------------------------------------------------


def test_a_question_goes_to_the_one_chat_and_its_answer_comes_back(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    signed_in(core, gate, maintainer)
    got = ask(core)
    assert (got.stop_reason, got.text, got.cost, got.by) == (
        "end_turn",
        "Hello.",
        0,
        f"muse/{CHAT}",
    )
    [(chat, text)] = gate.asked
    assert chat == CHAT
    assert f'"tool":"mvd_{TOOLS[0]["name"]}"' in text
    assert gate.calls == ["muse_chat_exists", "muse_ask"]
    ask(core)
    assert code_in(gate.asked[1][1]) != code_in(text)


def test_a_tool_is_asked_in_one_form_only(core: Core, gate: Gate, maintainer: Principal) -> None:
    signed_in(core, gate, maintainer)
    gate.says = lambda code, _: {"code": code, "tool": "mvd_status", "arguments": {"a": 1}}
    got = ask(core)
    assert got.stop_reason == "tool_use"
    [(_, name, given)] = got.calls
    assert (name, given) == ("status", {"a": 1})
    said = got.message()
    after = {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": got.calls[0][0], "content": 'x"}', "is_error": 1}
        ],
    }
    text = muse.question("0" * 16, SYSTEM, TOOLS, [ASKED, said, after])
    talk = json.loads(text.split("# Conversation\n")[1].split("\n\n")[0])
    assert [t["from"] for t in talk] == ["user", "assistant", "MVD"]
    assert talk[1]["says"][0]["tool"] == "mvd_status"
    assert talk[2]["says"] == [{"result_of": got.calls[0][0], "data": 'x"}', "failed": True}]


C = "0123456789abcdef"


@pytest.mark.parametrize(
    "text",
    [
        "Hello.",
        f'Sure! {{"code": "{C}", "answer": "x"}}',
        f'{{"code": "{C}", "answer": "x"}} and more',
        '{"code": "fedcba9876543210", "answer": "x"}',
        '{"answer": "x"}',
        f'{{"code": "{C}", "answer": ""}}',
        f'{{"code": "{C}", "answer": "x", "tool": "mvd_a", "arguments": {{}}}}',
        f'{{"code": "{C}", "tool": "status", "arguments": {{}}}}',
        f'{{"code": "{C}", "tool": "mvd_status"}}',
        f'{{"code": "{C}", "tool": "mvd_status", "arguments": "all"}}',
        f'{{"code": "{C}", "tool": "mvd_a", "tool": "mvd_b", "arguments": {{}}}}',
        f'{{"code": "{C}", "tool": "mvd_a", "arguments": {{"id": 1, "id": 2}}}}',
        f'[{{"code": "{C}", "answer": "x"}}]',
        None,
    ],
)
def test_what_does_not_fit_exactly_is_no_answer(text: Any) -> None:
    assert muse.read(text, C) is None


def test_the_same_in_a_block_of_code_is_one() -> None:
    assert muse.read(f'```json\n{{"code": "{C}", "answer": "x"}}\n```', C) == {
        "code": C,
        "answer": "x",
    }


def test_the_answer_to_something_else_is_not_taken(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    signed_in(core, gate, maintainer)

    def late(code: str) -> dict[str, Any]:
        right = {"display_text": json.dumps({"code": code, "answer": "The right one."})}
        gate.history = [
            {"event_name": "message.user", "message_id": "1", "payload": right},
            {"event_name": "message.assistant", "message_id": "2", "payload": {"text": "older"}},
            {"event_name": "message.assistant", "message_id": "3", "payload": right},
        ]
        return {"result": "answered", "reply_text": "An answer to an earlier question."}

    gate.found = late
    assert ask(core).text == "The right one."
    assert gate.calls.count("muse_ask") == 1


@pytest.mark.parametrize("result", ["sent", "unknown"])
def test_an_answer_that_takes_longer_is_looked_up_and_never_asked_twice(
    core: Core, gate: Gate, maintainer: Principal, result: str
) -> None:
    signed_in(core, gate, maintainer)
    gate.unfinished = ["9"]

    def slow(code: str) -> dict[str, Any]:
        half = {"text": f'{{"code": "{code}", "ans'}
        gate.history = [{"event_name": "message.assistant", "message_id": "9", "payload": half}]
        return {"result": result}

    gate.found = slow
    with pytest.raises(ModelError) as none:
        ask(core)
    assert (none.value.code, none.value.free) == ("provider_unreachable", False)
    assert gate.calls.count("muse_ask") == 1
    assert gate.calls.count("muse_history") > 2


def test_its_own_answer_in_another_form_ends_it(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    signed_in(core, gate, maintainer)
    gate.says = lambda code, _: f"My answer to {code} is yes."
    with pytest.raises(ModelError, match="provider_failed"):
        ask(core)
    assert gate.calls.count("muse_ask") == 1


@pytest.mark.parametrize(
    ("found", "code"),
    [
        ({"result": "not_sent", "busy": True}, "provider_busy"),
        ({"result": "not_sent", "too_long": True}, "too_long"),
        ({"result": "not_sent", "error": "words"}, "provider_unreachable"),
    ],
)
def test_what_was_not_sent_is_free(
    core: Core, gate: Gate, maintainer: Principal, found: dict[str, Any], code: str
) -> None:
    signed_in(core, gate, maintainer)
    gate.found = lambda _: found
    with pytest.raises(ModelError) as refused:
        ask(core)
    assert (refused.value.code, refused.value.free) == (code, True)


def test_a_chat_that_is_gone_gets_nothing(core: Core, gate: Gate, maintainer: Principal) -> None:
    signed_in(core, gate, maintainer)
    gate.chats = ["Another one"]
    with pytest.raises(ModelError) as gone:
        ask(core)
    assert (gone.value.code, gone.value.free) == ("no_chat", True)
    assert gate.asked == []


def test_a_chat_that_mvd_may_not_use_is_gone_too(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    signed_in(core, gate, maintainer)
    gate.exists = lambda chat: "unknown"
    gate.chats = ["Another one"]
    with pytest.raises(ModelError, match="no_chat"):
        ask(core)
    gate.chats = [CHAT]  # then it is only that Muse cannot be seen now
    with pytest.raises(ModelError, match="provider_unreachable"):
        ask(core)
    assert gate.asked == []


def test_a_history_that_is_too_large_is_asked_in_less(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    signed_in(core, gate, maintainer)
    gate.most = 3

    def late(code: str) -> dict[str, Any]:
        said = {"text": json.dumps({"code": code, "answer": "There."})}
        gate.history = [{"event_name": "message.assistant", "message_id": "9", "payload": said}]
        return {"result": "sent"}

    gate.found = late
    assert ask(core).text == "There."


@pytest.mark.parametrize("faults", [1, 2, 3, 4])
def test_faults_while_looking_do_not_hide_the_answer(
    core: Core, gate: Gate, maintainer: Principal, faults: int
) -> None:
    signed_in(core, gate, maintainer)
    gate.faults = faults

    def late(code: str) -> dict[str, Any]:
        def said(name: str, text: str) -> dict[str, Any]:
            return {
                "event_name": "message.assistant",
                "message_id": name,
                "payload": {"text": text},
            }

        answer = json.dumps({"code": code, "answer": "There."})
        gate.history = [said("1", answer), said("2", "Something else.")]
        return {"result": "sent"}

    gate.found = late
    assert ask(core).text == "There."


def test_too_long_is_not_sent_at_all(core: Core, gate: Gate, maintainer: Principal) -> None:
    signed_in(core, gate, maintainer)
    source = layer(core).source(Choice("muse", CHAT))
    assert source is not None
    long = {"role": "user", "content": "é" * 50_000}
    with pytest.raises(ModelError) as refused:
        layer(core).ask(
            source, system=SYSTEM, tools=(), messages=[long], last=True, may_go_on=lambda: True
        )
    assert (refused.value.code, refused.value.free, gate.calls) == ("too_long", True, [])


def test_a_long_conversation_fits_with_less_of_it() -> None:
    def used(name: str, data: str) -> list[dict[str, Any]]:
        call = {"type": "tool_use", "id": name, "name": "status", "input": {}}
        result = {"type": "tool_result", "tool_use_id": name, "content": data}
        return [{"role": "assistant", "content": [call]}, {"role": "user", "content": [result]}]

    def talk(*messages: Any) -> list[dict[str, Any]]:
        text = muse.question(C, SYSTEM, TOOLS, list(messages))
        assert len(text.encode()) <= muse.MAX_TEXT
        found: list[dict[str, Any]] = json.loads(
            text.split("# Conversation\n")[1].split("\n\nNow your")[0]
        )
        return found

    ask_, big = {"role": "user", "content": "the question"}, "é" * 30_000
    said = talk(ask_, *used("one", "é" * 40_000), *used("two", "x" * 30_000))
    assert said[2]["says"][0]["data"] == muse.LEFT_OUT
    assert said[4]["says"][0]["data"] == "x" * 30_000
    old = [{"role": "user", "content": big}, {"role": "assistant", "content": big}]
    said = talk(*old, ask_, *used("one", "short"))
    assert [s["says"] for s in said[:3]] == [muse.EARLIER, big, "the question"]
    said = talk(ask_, *used("one", "é" * 60_000))
    assert said[0]["says"] == "the question"
    assert said[2]["says"][0]["data"].endswith(muse.CUT)
    # What was asked is not changed for a fallback that comes after.
    kept = used("one", big)
    talk(ask_, *kept, *used("two", big))
    assert kept[1]["content"][0]["content"] == big


def test_who_stops_waiting_stops(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed_in(core, gate, maintainer)
    monkeypatch.setattr("mvd.ai.patience.LOOK_AGAIN", 0.05)
    gate.found = lambda _: {"result": "sent"}
    with pytest.raises(Stopped):
        ask(core, may_go_on=lambda: "muse_ask" not in gate.calls)


def test_the_list_has_only_names(core: Core, gate: Gate, maintainer: Principal) -> None:
    signed_in(core, gate, maintainer)
    gate.chats = [CHAT, "", " ", CHAT, "two\nlines", "Another one"]
    assert layer(core).models("muse") == [Listed(CHAT, CHAT), Listed("Another one", "Another one")]


# -- the sign-in -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "http://muse.example.test/mcp",
        "https://me:pw@muse.example.test/mcp",
        "https://muse.example.test/mcp?x=1",
        "https:///mcp",
        "muse.example.test",
    ],
)
def test_the_address_is_https(text: str) -> None:
    with pytest.raises(SettingError):
        address(text)


def test_an_access_that_ends_is_renewed_once_and_kept(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    there = signed_in(core, gate, maintainer)
    first = there.pair()
    assert first is not None
    there._now = lambda: time.time() + 3550
    ask(core)
    second = there.pair()
    assert second is not None
    assert second.access != first.access
    assert [f["grant_type"] for f in gate.forms] == ["authorization_code", "refresh_token"]
    assert core.settings.secrets is not None
    assert first.refresh not in str(core.settings.secrets.read("muse-sign-in"))
    # Another process did it already: this one takes what is there.
    there._now = time.time
    assert there.fresh(maintainer.id, used=first.access) == second
    assert len(gate.forms) == 2


def test_an_access_that_is_refused_is_renewed_and_the_question_goes_once(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    there = signed_in(core, gate, maintainer)
    [(access, refresh)] = gate.access.items()
    gate.access = {"other": refresh}
    assert ask(core).text == "Hello."
    pair = there.pair()
    assert pair is not None
    assert pair.access != access
    assert len(gate.asked) == 1


def test_a_sign_in_that_ended_there_is_forgotten(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    there = signed_in(core, gate, maintainer)
    gate.access = {}
    with pytest.raises(ModelError) as ended:
        ask(core)
    assert (ended.value.code, ended.value.free) == ("signed_out", True)
    pair = there.pair()
    assert pair is not None
    assert (pair.over, pair.access, pair.refresh, pair.person) == (True, "", "", maintainer.id)
    layer(core).tend()
    asked = len(gate.forms)
    with pytest.raises(ModelError, match="signed_out"):
        ask(core)
    assert len(gate.forms) == asked  # it is not tried again


def test_a_server_that_is_away_does_not_cost_the_sign_in(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    there = signed_in(core, gate, maintainer)
    there._now = lambda: time.time() + 4000
    gate.down = True
    with pytest.raises(ModelError, match="provider_down"):
        there.fresh(maintainer.id)
    gate.down = False
    assert there.fresh(maintainer.id).access in gate.access


def test_a_new_pair_that_the_vault_does_not_take_is_not_lost(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = signed_in(core, gate, maintainer)
    vault = core.settings.secrets
    assert isinstance(vault, Vault)

    def full(_: str, __: str) -> None:
        raise OSError("no room")

    there._now = lambda: time.time() + 3550
    with monkeypatch.context() as broken:
        broken.setattr(vault, "write", full)
        for _ in range(2):
            with pytest.raises(ModelError) as refused:
                ask(core)
            assert (refused.value.code, refused.value.free) == ("provider_unreachable", True)
    there._now = time.time
    assert ask(core).text == "Hello."
    assert [f["grant_type"] for f in gate.forms] == ["authorization_code", "refresh_token"]
    [access] = gate.access
    assert access in "".join(vault.kept.values())


def test_a_sign_in_that_is_not_kept_ends_there_too(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    there = signed_in(core, gate, maintainer)
    came = gate.yes(there.begin(maintainer.id, f"{MVD}/api/ai/muse/back"))
    new = there.exchange(maintainer.id, came["state"], came["code"])
    core.settings.save(ADDRESS, "https://other.example.test/mcp", maintainer.id)
    with pytest.raises(ModelError, match="not_asked"):
        there.keep(new, lambda run: run())
    assert new.access not in gate.access


def test_an_ended_sign_in_that_the_vault_does_not_take_is_still_ended(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed_in(core, gate, maintainer)
    gate.access = {}

    def full(_: str, __: str) -> None:
        raise OSError("no room")

    monkeypatch.setattr(core.settings.secrets, "write", full)
    with pytest.raises(ModelError) as refused:
        ask(core)
    assert (refused.value.code, refused.value.free) == ("signed_out", True)


def test_a_new_sign_in_that_goes_wrong_leaves_the_old_one(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = signed_in(core, gate, maintainer)
    before = there.pair()
    assert before is not None

    def another() -> muse_sign_in.Pair:
        came = gate.yes(there.begin(maintainer.id, f"{MVD}/api/ai/muse/back"))
        return there.exchange(maintainer.id, came["state"], came["code"])

    def half(run: Callable[[], None]) -> None:
        run()
        raise OSError("the database has no room")

    new = another()
    with pytest.raises(OSError, match="no room"):
        there.keep(new, half)
    assert there.pair() == before
    assert new.access not in gate.access
    assert before.access in gate.access

    # It cannot be put back either: then the new one is what works, and the old one ends there.
    vault = core.settings.secrets
    assert isinstance(vault, Vault)

    def half_and_full(run: Callable[[], None]) -> None:
        run()
        monkeypatch.setattr(vault, "write", full)
        raise OSError("the database has no room")

    def full(_: str, __: str) -> None:
        raise OSError("no room")

    write = vault.write
    new = another()
    with pytest.raises(OSError, match="database"):
        there.keep(new, half_and_full)
    monkeypatch.setattr(vault, "write", write)
    assert there.pair() == new
    assert new.access in gate.access
    assert before.access not in gate.access

    # Somebody else holds the lock all the time: it is not kept, and not left open there.
    monkeypatch.setattr(muse_sign_in, "LOCK_WAIT", 0)
    new = another()
    with there._alone(), pytest.raises(ModelError, match="provider_unreachable"):
        there.keep(new, lambda run: run())
    assert new.access not in gate.access


def test_a_held_pair_stays_while_the_vault_cannot_be_read(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = signed_in(core, gate, maintainer)
    pair = there.pair()
    assert pair is not None
    held = there._unkept = replace(pair, access="newer", since=pair.since + 10)
    with monkeypatch.context() as broken:
        broken.setattr(core.settings, "secret", lambda _: None)
        assert there._renew(lambda _: False) is None
    assert there._unkept is held
    assert there.pair() == held


def test_a_pair_held_here_never_replaces_a_newer_one(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    there = signed_in(core, gate, maintainer)
    pair = there.pair()
    assert pair is not None
    there._unkept = replace(pair, access="older", since=pair.since - 10)
    assert there.pair() == pair
    assert there.fresh(maintainer.id) == pair
    assert there.pair() == pair
    assert there._unkept is None


def test_an_ended_sign_in_is_no_fallback(
    core: Core, gate: Gate, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    _agent(core, maintainer)
    mine = _person(core, maintainer, "person-a")
    signed_in(core, gate, mine)
    _on(core, **{FALLBACK: "muse", SIDE_CHAT: CHAT})
    assert Ai(core).fallback() is not None
    gate.access = {}
    with pytest.raises(ModelError, match="signed_out"):
        ask(core)
    assert Ai(core).fallback() is None
    assert Ai(core).status().reason == "settings.status.concierge.fallback_over"
    fake(ModelError("provider_unreachable", free=True))
    thread = _ask(core, mine)
    assert runner.run_once(core)
    assert _said(core, thread) == [translate("concierge.ai.error.provider_unreachable", "en")]


def test_it_is_renewed_once_a_day_without_use(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    there = signed_in(core, gate, maintainer)
    before = there.pair()
    layer(core).tend()
    assert there.pair() == before
    there._looked, there._now = time.monotonic() - 3601, lambda: time.time() + 90_000
    layer(core).tend()
    after = there.pair()
    assert before is not None
    assert after is not None
    assert after.refresh != before.refresh
    layer(core).tend()
    assert there.pair() == after


def test_another_address_never_gets_the_old_sign_in(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    there = signed_in(core, gate, maintainer)
    pair = there.pair()
    assert pair is not None
    core.settings.save(ADDRESS, "https://other.example.test/mcp", maintainer.id)
    assert there.pair() is None
    there._keep(pair)  # a renewal that was going on just then
    assert there.pair() is None
    assert layer(core).source(Choice("muse", CHAT)) is None
    assert layer(core).missing("muse") == (SIGN_IN,)


def test_capitals_in_the_address_are_the_same_server() -> None:
    assert address("https://Muse.Example.test/MCP") == "https://muse.example.test/MCP"


@pytest.mark.parametrize(
    "name", ["authorization_endpoint", "token_endpoint", "revocation_endpoint"]
)
@pytest.mark.parametrize(
    "place", ["https://muse.example.test.evil.test/x", "http://muse.example.test/x", 7]
)
def test_every_address_of_the_sign_in_is_on_that_server(
    core: Core, gate: Gate, maintainer: Principal, name: str, place: Any
) -> None:
    core.settings.save(ADDRESS, WHERE, maintainer.id)
    gate.places[name] = place
    with pytest.raises(ModelError, match="other_address"):
        layer(core).muse.begin(maintainer.id, f"{MVD}/api/ai/muse/back")
    assert gate.made == 0


# -- on the page ---------------------------------------------------------------------------


def _manager(core: Core, maintainer: Principal, name: str = "person-m") -> Principal:
    for action in (MANAGE, "core.settings.read"):
        core.permissions.grant(maintainer, by=maintainer, bootstrap=True, pattern=action)
    return _person(core, maintainer, name, MANAGE, "core.settings.read")


def test_signing_in_and_out_from_the_page(
    core: Core, client: TestClient, gate: Gate, maintainer: Principal
) -> None:
    who = _manager(core, maintainer)
    sessions: dict[str, str] = {}

    def as_(person: Principal) -> None:
        if person.id in sessions:
            client.cookies.set(COOKIE, sessions[person.id])
        else:
            client.cookies.clear()
            sessions[person.id] = strong(core, client, person)

    as_(who)
    headers = {"origin": MVD}

    def post(what: str, body: Any = None) -> httpx.Response:
        return client.post(f"/api/ai/muse/{what}", json=body or {}, headers=headers)  # type: ignore[return-value]

    assert post("start").json()["detail"]["code"] == "no_address"
    core.settings.save(ADDRESS, WHERE, who.id)
    go = post("start").json()["go"]
    assert go.startswith(f"{HOME}/authorize?")
    asked = parse_qs(urlsplit(go).query)
    assert asked["redirect_uri"] == [f"{MVD}/api/ai/muse/back"]
    assert (asked["code_challenge_method"], asked["scope"]) == (["S256"], ["muse"])
    came = gate.yes(go)
    back = client.get("/api/ai/muse/back", params=came, follow_redirects=False)
    assert back.status_code == 303
    assert back.headers["location"].startswith("/#/settings?card=concierge&muse=")
    # Somebody else's browser cannot finish it.
    other = _manager(core, maintainer, "person-o")
    as_(other)
    assert post("finish", came).json()["detail"]["code"] == "not_asked"
    as_(who)
    assert post("finish", came).json() == {"signed_in": True}
    assert post("finish", came).json()["detail"]["code"] == "not_asked"  # one time only
    pair = layer(core).muse.pair()
    assert pair is not None
    assert pair.person == who.id
    pages = ("/api/core/settings", "/api/core/settings/status")
    shown = "".join(client.get(page).text for page in pages)
    with core.store.reading() as conn:
        rows = conn.execute("SELECT actor, action, target FROM audit_log").fetchall()
        kept = conn.execute("SELECT * FROM setting").fetchall()
    for secret in (pair.access, pair.refresh, came["code"], came["state"]):
        assert secret not in shown + str(rows) + str(kept)
    assert f"key={SIGN_IN} sign in" in str(rows)
    # Again: the one before it ends.
    assert post("finish", gate.yes(post("start").json()["go"])).json() == {"signed_in": True}
    assert pair.access not in gate.access
    assert client.get("/api/ai/models?provider=muse").json()["models"][0]["id"] == CHAT
    as_(other)
    assert client.get("/api/ai/models?provider=muse").json() == {
        "models": [],
        "why": "only_own",
        "first": "",
    }
    as_(who)
    assert post("end").json() == {"ended_there": True}
    assert gate.access == {}
    assert layer(core).muse.pair() is None


def test_signing_in_needs_the_right_and_a_fresh_strong_session(
    core: Core, client: TestClient, gate: Gate, maintainer: Principal
) -> None:
    who = _person(core, maintainer, "person-a")
    core.settings.save(ADDRESS, WHERE, maintainer.id)
    body = {"state": "s" * 43, "code": "made-up"}
    mine = strong(core, client, who)
    for what in ("start", "finish", "end"):
        client.cookies.clear()
        assert client.post(f"/api/ai/muse/{what}", json=body).status_code == 401
        client.cookies.set(COOKIE, mine)
        headers = {"origin": MVD}
        assert client.post(f"/api/ai/muse/{what}", json=body, headers=headers).status_code == 403
        manager = _manager(core, maintainer, f"person-{what}")
        strong(core, client, manager)
        wrong = {"origin": "https://evil.example.test"}
        assert client.post(f"/api/ai/muse/{what}", json=body, headers=wrong).status_code == 403
        token = core.identities.issue_token(manager.id, "test")[1]
        client.cookies.clear()
        plain = {"authorization": f"Bearer {token}", **headers}
        assert client.post(f"/api/ai/muse/{what}", json=body, headers=plain).status_code == 403
    assert gate.made == 0


def test_a_right_that_asks_first_does_not_sign_in(
    core: Core, client: TestClient, gate: Gate, maintainer: Principal
) -> None:
    who = _manager(core, maintainer)
    core.settings.save(ADDRESS, WHERE, who.id)
    strong(core, client, who)
    headers = {"origin": MVD}
    came = gate.yes(client.post("/api/ai/muse/start", json={}, headers=headers).json()["go"])
    core.permissions.grant(who, by=maintainer, pattern=MANAGE, mode=Mode.APPROVE)
    assert client.post("/api/ai/muse/finish", json=came, headers=headers).status_code == 403
    with core.store.reading() as conn:
        assert conn.execute("SELECT * FROM approval").fetchall() == []
        rows = conn.execute("SELECT target, outcome FROM audit_log").fetchall()
    assert (f"key={SIGN_IN} sign in", "denied") in [tuple(row) for row in rows]


@pytest.mark.parametrize(
    "query", ["error=access_denied&state=x", "state=<b>&code=x", "", "state=" + "s" * 43]
)
def test_what_comes_back_wrong_is_a_no(client: TestClient, query: str) -> None:
    back = client.get(f"/api/ai/muse/back?{query}", follow_redirects=False)
    assert back.headers["location"] == "/#/settings?card=concierge&muse=no"


# -- at the Concierge ------------------------------------------------------------------------


def test_the_concierge_answers_whoever_signed_in(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    _agent(core, maintainer, "tasks.*")
    person = _person(core, maintainer, "person-a", "tasks.*")
    on_muse(core, gate, person)
    calls = iter(["tool", "answer"])

    def says(code: str, _: str) -> dict[str, Any]:
        if next(calls) == "tool":
            return {
                "code": code,
                "tool": "mvd_task_create",
                "arguments": {"title": "Water the plants"},
            }
        return {"code": code, "answer": "Done."}

    gate.says = says
    assert Ai(core).state() == "ready"
    thread = _ask(core, person, "make a task", strong=True)
    assert runner.run_once(core)
    [said] = _said(core, thread)
    assert said.startswith("Done.")
    assert "task_create" in said  # what was done stands under it, as with every provider
    assert [t["title"] for t in _tasks(core, person)] == ["Water the plants"]
    assert Ai(core).spent() == 0
    assert "Water the plants" in gate.asked[1][1]
    assert {c for c, _ in gate.asked} == {CHAT}


def test_a_tool_the_person_may_not_use_is_not_run(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    _agent(core, maintainer)
    person = _person(core, maintainer, "person-a")
    on_muse(core, gate, person)

    def says(code: str, text: str) -> dict[str, Any]:
        if '"failed":true' in text:
            return {"code": code, "answer": "I cannot."}
        return {"code": code, "tool": "mvd_task_create", "arguments": {"title": "x"}}

    gate.says = says
    thread = _ask(core, person, strong=True)
    assert runner.run_once(core)
    assert _said(core, thread) == ["I cannot."]
    assert _tasks(core, maintainer) == []


def test_somebody_else_gets_the_fallback_or_a_clear_word(
    core: Core, gate: Gate, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    _agent(core, maintainer)
    mine = _person(core, maintainer, "person-a")
    other = _person(core, maintainer, "person-b")
    on_muse(core, gate, mine)
    thread = _ask(core, other)
    assert runner.run_once(core)
    assert _said(core, thread) == [translate("concierge.ai.only_own", "en")]
    # A fallback that costs money needs its yes here too.
    core.settings.save(FALLBACK, "anthropic", maintainer.id)
    core.settings.save(FALLBACK_MODEL, "claude-sonnet-5-6", maintainer.id)
    thread = _ask(core, other)
    assert runner.run_once(core)
    assert _said(core, thread) == [translate("concierge.ai.only_own", "en")]
    core.settings.save(FALLBACK_PAID, "yes", maintainer.id)
    fake(_answer("From the other one."))
    thread = _ask(core, other)
    assert runner.run_once(core)
    assert _said(core, thread) == ["From the other one."]
    [said] = [m for m in Threads(core.store, core.audit).messages(thread) if m.concierge]
    assert (said.made_by, said.moved) == ("anthropic/claude-sonnet-5-6", "muse only_own")
    assert gate.asked == []
    assert Ai(core).state() == "ready"  # nobody is blamed


def test_as_the_fallback_it_is_only_for_that_person(
    core: Core, gate: Gate, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    _agent(core, maintainer)
    mine = _person(core, maintainer, "person-a")
    other = _person(core, maintainer, "person-b")
    signed_in(core, gate, mine)
    _on(core, **{FALLBACK: "muse", SIDE_CHAT: CHAT})
    fake(ModelError("provider_down", free=True), ModelError("provider_down", free=True))
    thread = _ask(core, other)
    assert runner.run_once(core)
    assert _said(core, thread) == [translate("concierge.ai.error.provider_down", "en")]
    assert gate.asked == []
    thread = _ask(core, mine)
    assert runner.run_once(core)
    assert _said(core, thread) == ["Hello."]


def test_what_it_does_by_itself_never_goes_to_muse(
    core: Core, gate: Gate, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    _agent(core, maintainer, CASES, "concierge.case.note")
    mine = _person(core, maintainer, "person-a")
    on_muse(core, gate, mine, **{ALONE: "asks", MONTH: 100})
    case = _case(core)
    ai = _later(core)
    assert not runner.run_once(core, ai)
    # With the fallback it is done, when today's share of what that may cost is not used up.
    core.settings.save(FALLBACK, "anthropic", maintainer.id)
    core.settings.save(FALLBACK_MODEL, "claude-sonnet-5-6", maintainer.id)
    core.settings.save(FALLBACK_PAID, "yes", maintainer.id)
    other = fake(_answer("Looked."))
    _spent(core, case, 20, ai.now())
    assert not runner.run_once(core, ai)
    assert other.sent == []
    with core.store.transaction() as conn:
        conn.execute("UPDATE concierge_ai_cost SET millionths = 0")
    assert runner.run_once(core, ai)
    assert len(other.sent) == 1
    assert gate.calls == []


def test_the_fallback_keeps_going_when_the_sign_in_has_ended(
    core: Core, gate: Gate, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    _agent(core, maintainer)
    mine = _person(core, maintainer, "person-a")
    other = _person(core, maintainer, "person-b")
    fallback = {FALLBACK: "anthropic", FALLBACK_MODEL: "claude-sonnet-5-6", FALLBACK_PAID: "yes"}
    on_muse(core, gate, mine, **fallback)
    fake(_answer("one"), _answer("two"), _answer("three"))
    gate.access = {}
    for who, answer in ((mine, "one"), (mine, "two"), (other, "three")):
        thread = _ask(core, who)
        assert runner.run_once(core)
        assert _said(core, thread) == [answer]
    assert Ai(core).state() == "signed_out"
    assert Ai(core).status().reason == "settings.status.concierge.on_fallback"
    signed_in(core, gate, mine)
    assert Ai(core).state() == "ready"


def test_the_chat_stays_when_the_provider_changes(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    on_muse(core, gate, maintainer)
    core.settings.save(PROVIDER, "anthropic", maintainer.id)
    assert Ai(core).choice().model == core.settings.text(MODEL)
    core.settings.save(PROVIDER, "muse", maintainer.id)
    assert Ai(core).choice() == Choice("muse", CHAT)
    core.settings.clear(SIDE_CHAT)
    _agent(core, maintainer)
    assert Ai(core).missing() == (SIDE_CHAT,)
    assert Ai(core).state() == "not_set_up"


def test_the_card_says_that_the_chat_is_gone_until_it_is_back(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    _agent(core, maintainer)
    on_muse(core, gate, maintainer)
    gate.chats = []
    ai = Ai(core)
    ai.check_key()
    assert ai.state() == "no_chat"
    gate.chats = [CHAT]
    ai.check_key()
    assert ai.state() == "no_chat"
    later = _later(core)
    later.check_key()
    assert later.state() == "ready"


# -- what goes wrong around a question ---------------------------------------------------


class Ends(Way):
    """A server with sessions where the access ends while the question is there: the request
    after it is refused, and that says nothing about the question. ``shut``: neither is this."""

    shut = ""

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = await request.aread()
        said = json.loads(body) if body else {}
        asked = (said.get("params") or {}).get("name") == "muse_ask"
        request.headers.pop("mcp-session-id", None)
        answer = await super().handle_async_request(request)
        if said.get("method") == self.shut:  # and the client goes on without it
            return httpx2.Response(401, json={"error": "invalid_token"}, request=request)
        if said.get("method") == "initialize":
            answer.headers["mcp-session-id"] = "made-up-session"
        if asked and len(self.gate.asked) == 1:
            self.gate.access = {"ended": next(iter(self.gate.access.values()))}
            begun = b"id: 1\nretry: 10\ndata: \n\n"  # and then it breaks off
            kind = {"content-type": "text/event-stream"}
            return httpx2.Response(200, headers=kind, content=begun, request=request)
        return answer


@pytest.mark.parametrize("shut", ["", "notifications/initialized"])
def test_a_question_that_arrived_is_not_asked_again(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch, shut: str
) -> None:
    signed_in(core, gate, maintainer)
    monkeypatch.setattr(Ends, "shut", shut)
    assert isinstance(muse.TRANSPORT, Way)
    monkeypatch.setattr(muse, "TRANSPORT", Ends(gate, muse.TRANSPORT.port))
    with pytest.raises(ModelError) as caught:
        ask(core)
    assert (caught.value.code, caught.value.free) == ("provider_unreachable", False)
    assert len(gate.asked) == 1
    assert "muse_history" in gate.calls  # it looked for the answer


def test_too_much_is_no_answer(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed_in(core, gate, maintainer)
    monkeypatch.setattr(muse, "MAX_ANSWER", 100_000)
    gate.says = lambda code, text: {"code": code, "answer": "x" * 200_000}
    begun = time.monotonic()
    with pytest.raises(ModelError) as caught:
        ask(core)
    assert (caught.value.code, caught.value.free) == ("provider_unreachable", False)
    assert time.monotonic() - begun < 20
    assert len(gate.asked) == 1


def test_a_sign_in_that_drips_does_not_hold_everything_up(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = signed_in(core, gate, maintainer)

    class Drips(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            for _ in range(100):
                time.sleep(0.1)
                yield b" "

    monkeypatch.setattr(muse_sign_in, "PATIENCE", 0.5)
    slow = httpx.MockTransport(lambda _: httpx.Response(200, stream=Drips()))
    monkeypatch.setattr(wire, "TRANSPORT", slow)
    there._now = lambda: time.time() + 90_000
    begun = time.monotonic()
    there.tend()
    assert time.monotonic() - begun < 5
    pair = there.pair()
    assert pair is not None
    assert not pair.over


def test_a_new_pair_that_comes_late_is_kept(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = signed_in(core, gate, maintainer)
    before = there.pair()
    assert before is not None

    class Slow(httpx.SyncByteStream):
        def __init__(self, content: bytes) -> None:
            self.content = content

        def __iter__(self) -> Iterator[bytes]:
            time.sleep(1.5)
            yield self.content

    def late(request: httpx.Request) -> httpx.Response:
        # Also when it says nothing at all for that long, which this stand-in does not feel.
        assert request.extensions["timeout"]["read"] == muse_sign_in.LATE
        made = gate(request)
        return httpx.Response(made.status_code, stream=Slow(made.read()))

    monkeypatch.setattr(muse_sign_in, "PATIENCE", 0.5)
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(late))
    with pytest.raises(ModelError) as caught:
        there.fresh(maintainer.id, used=before.access)
    assert (caught.value.code, caught.value.free) == ("provider_unreachable", True)
    assert muse_sign_in.LATE < muse_sign_in.LOCK_WAIT  # so signing out can wait for it
    end = time.monotonic() + 10
    while there.pair() == before and time.monotonic() < end:
        time.sleep(0.05)
    after = there.pair()
    assert after is not None
    assert not after.over
    assert ask(core).text == "Hello."


def test_a_packed_refusal_is_a_refusal(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Packs(Way):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            answer = await super().handle_async_request(request)
            if answer.status_code != 401:
                return answer
            packed = httpx2.ByteStream(gzip.compress(b"{}"))
            kind = {"content-encoding": "gzip", "content-type": "application/json"}
            return httpx2.Response(401, headers=kind, stream=packed, request=request)

    signed_in(core, gate, maintainer)
    assert isinstance(muse.TRANSPORT, Way)
    monkeypatch.setattr(muse, "TRANSPORT", Packs(gate, muse.TRANSPORT.port))
    gate.access = {"other": next(iter(gate.access.values()))}
    assert ask(core).text == "Hello."
    assert len(gate.asked) == 1


def test_what_cannot_be_read_is_not_logged(
    core: Core,
    gate: Gate,
    maintainer: Principal,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Odd(Way):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            answer = await super().handle_async_request(request)
            if b"tools/call" not in await request.aread():
                return answer
            odd = httpx2.ByteStream(json.dumps({"chats": [{"name": CHAT}]}).encode())
            kind = {"content-type": "application/json"}
            return httpx2.Response(200, headers=kind, stream=odd, request=request)

    signed_in(core, gate, maintainer)
    assert isinstance(muse.TRANSPORT, Way)
    monkeypatch.setattr(muse, "TRANSPORT", Odd(gate, muse.TRANSPORT.port))
    monkeypatch.setattr(muse, "CALL", 3.0)
    with pytest.raises(ModelError):
        ask(core)
    assert CHAT not in caplog.text


def test_another_chat_ends_the_work_that_began_with_this_one(
    core: Core, gate: Gate, maintainer: Principal
) -> None:
    _agent(core, maintainer)
    mine = _person(core, maintainer, "person-a")
    on_muse(core, gate, mine)

    def says(code: str, _: str) -> Any:
        core.settings.save(SIDE_CHAT, "Another one", maintainer.id)
        return {"code": code, "tool": "mvd_concierge_cases", "arguments": {}}

    gate.says = says
    thread = _ask(core, mine)
    assert runner.run_once(core)
    assert [chat for chat, _ in gate.asked] == [CHAT]
    assert _said(core, thread) == [translate("concierge.ai.was_stopped", "en")]


def test_the_name_of_the_chat_stays_with_whose_it_is(
    core: Core, gate: Gate, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    _agent(core, maintainer)
    mine = _person(core, maintainer, "person-a")
    more = {FALLBACK: "anthropic", FALLBACK_MODEL: "claude-sonnet-5-6", FALLBACK_PAID: "yes"}
    on_muse(core, gate, mine, **more)
    _ask(core, mine)
    assert runner.run_once(core)
    gate.chats = []  # gone: now the fallback answers
    fake(_answer("From the other one."))
    thread = _ask(core, mine)
    assert runner.run_once(core)
    assert _said(core, thread) == ["From the other one."]
    lines = [detail for _, _, detail, _ in _audit(core)]
    assert any("by=muse" in line for line in lines)
    assert any("moved='muse no_chat'" in line for line in lines)
    assert not [line for line in lines if CHAT in line]
    with core.store.reading() as conn:
        assert [r[0] for r in conn.execute("SELECT model FROM concierge_ai_job")] == ["muse"] * 2


def test_a_renewal_that_waited_too_long_for_its_turn_does_not_start(
    core: Core, gate: Gate, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = signed_in(core, gate, maintainer)
    before = there.pair()
    assert before is not None
    asked: list[httpx.Request] = []

    def count(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return gate(request)

    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(count))
    monkeypatch.setattr(muse_sign_in, "PATIENCE", 0.3)
    with there._alone(), pytest.raises(ModelError):  # another one has the lock
        there.fresh(maintainer.id, used=before.access)
    time.sleep(1)  # its thread gets the lock now, and lets go of it
    assert asked == []
    with there._alone():
        assert there.pair() == before
