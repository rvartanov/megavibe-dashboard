"""The providers behind the AI layer (ADR 0029): the same cases for each, with a made-up provider.
No test reaches a real one."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from starlette.testclient import TestClient

from mvd.ai import claude, compatible, openai_models, patience, wire
from mvd.ai.layer import ADDRESS, ADDRESS_KEY, CENTS_IN, CENTS_OUT, Layer
from mvd.app import build_core, create_app
from mvd.core.aiport import Answer, Choice, ModelError, Source, Stopped
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.sessions import COOKIE
from mvd.core.settings import MANAGE, Locked, SettingError, Settings

KEY = "made-up-key"
WHERE = "https://ai.example.test/v1"
SYSTEM = [{"type": "text", "text": "You help."}, {"type": "text", "text": "Be short."}]
TOOLS = [{"name": "tasks", "description": "The tasks", "input_schema": {"type": "object"}}]
ASKED = {"role": "user", "content": "what is open?"}
CALL = {"type": "function_call", "call_id": "c1", "name": "tasks", "arguments": '{"q": "x"}'}
THOUGHT = {"type": "reasoning", "id": "r1", "encrypted_content": "made-up"}


def said(text: str) -> dict[str, Any]:
    return {"type": "message", "content": [{"type": "output_text", "text": text}]}


def stream(*events: dict[str, Any], end: str = "data: [DONE]\n\n") -> bytes:
    return ("".join(f"event: x\ndata: {json.dumps(e)}\n\n" for e in events) + end).encode()


class Fake:
    """Stands in for both APIs: what the model says goes in one form, and comes out in the form
    of the API that is asked."""

    def __init__(self, provider: str) -> None:
        self.provider = provider
        self.sent: list[httpx.Request] = []
        self.answer: Callable[[], httpx.Response] = lambda: httpx.Response(500)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.sent.append(request)
        made = self.answer()
        # As a stream, the way it comes from the network.
        return httpx.Response(made.status_code, stream=httpx.ByteStream(made.content))

    @property
    def body(self) -> dict[str, Any]:
        found: dict[str, Any] = json.loads(self.sent[-1].content)
        return found

    def says(
        self, text: str = "", *, call: bool = False, why: str = "", usage: bool = True
    ) -> None:
        if self.provider == "openai":
            output = [THOUGHT, *([said(text)] if text else []), *([CALL] if call else [])]
            if why == "refusal":
                output = [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]
            response: dict[str, Any] = {"output": output}
            if usage:
                response["usage"] = {
                    "input_tokens": 1000,
                    "input_tokens_details": {"cached_tokens": 400},
                    "output_tokens": 100,
                }
            kind = "response.completed"
            if why == "length":
                kind = "response.incomplete"
                response["incomplete_details"] = {"reason": "max_output_tokens"}
            raw = stream({"type": "response.created"}, {"type": kind, "response": response})
        else:
            parts: list[dict[str, Any]] = [
                {"choices": [{"delta": {"content": piece}}]} for piece in (text[:3], text[3:])
            ]
            if call:
                first: dict[str, Any] = {
                    "index": 0,
                    "id": "c1",
                    "function": {"name": "tasks", "arguments": '{"q"'},
                }
                rest = {"index": 0, "function": {"arguments": ': "x"}'}}
                parts += [{"choices": [{"delta": {"tool_calls": [p]}}]} for p in (first, rest)]
            finish = {"length": "length", "refusal": "content_filter"}.get(
                why, "tool_calls" if call else "stop"
            )
            parts.append({"choices": [{"delta": {}, "finish_reason": finish}]})
            if usage:
                parts.append(
                    {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 100}}
                )
            raw = stream(*parts)
        self.answer = lambda: httpx.Response(200, content=raw)

    def refuses(self, status: int, code: str = "", param: str = "") -> None:
        error = {"message": "words of the provider", "type": "made_up", "code": code}
        self.answer = lambda: httpx.Response(status, json={"error": {**error, "param": param}})


@pytest.fixture
def core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Core]:
    for name in ("MVD_AI_OPENAI_KEY_FILE", "MVD_AI_COMPATIBLE_KEY_FILE"):
        file = tmp_path / name
        file.write_text(KEY, encoding="utf-8")
        file.chmod(0o600)
        monkeypatch.setenv(name, str(file))
    built = build_core(tmp_path / "data")
    monkeypatch.setattr(patience, "LOOK_AGAIN", 0.01)
    yield built
    built.store.close()


@pytest.fixture(params=["openai", "compatible"])
def fake(request: pytest.FixtureRequest, core: Core, monkeypatch: pytest.MonkeyPatch) -> Fake:
    made = Fake(request.param)
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(made))
    if made.provider == "compatible":
        monkeypatch.delenv("MVD_AI_COMPATIBLE_KEY_FILE")
        core.settings.save(ADDRESS, WHERE, "person:maintainer")
        monkeypatch.setattr(
            "mvd.core.settings.Settings.secret", lambda self, key: KEY if key == ADDRESS_KEY else ""
        )
    core.settings.save(CENTS_IN, 200, "person:maintainer")
    core.settings.save(CENTS_OUT, 1000, "person:maintainer")
    return made


def ask(core: Core, fake: Fake, *messages: Any, level: str = "", **more: Any) -> Answer:
    layer = Layer(core.settings)
    source = layer.source(Choice(fake.provider, "gpt-6.2-sol", level))
    assert source is not None
    rest = {"last": False, "may_go_on": lambda: True, **more}
    return layer.ask(source, system=SYSTEM, tools=TOOLS, messages=list(messages) or [ASKED], **rest)


def test_an_answer_and_what_it_cost(core: Core, fake: Fake) -> None:
    fake.says("Nothing is open.")
    got = ask(core, fake)
    assert (got.stop_reason, got.text, got.calls) == ("end_turn", "Nothing is open.", ())
    # 600 new and 400 from the cache, or 1000 new, at 2 dollars a million; 100 out at 10.
    assert got.cost == (2241 if fake.provider == "openai" else 3001)
    assert (got.input_tokens, got.output_tokens) == (1000, 100)
    [request] = fake.sent
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in str(request.url)
    if fake.provider == "openai":
        assert str(request.url) == "https://api.openai.com/v1/responses"
        assert fake.body["store"] is False
        assert fake.body["service_tier"] == "default"
        assert fake.body["instructions"] == "You help.\n\nBe short."
    else:
        assert str(request.url) == f"{WHERE}/chat/completions"
        assert fake.body["messages"][0] == {"role": "system", "content": "You help.\n\nBe short."}
    assert got.cost <= Layer(core.settings).most(Choice(fake.provider, "gpt-6.2-sol"), 2000)


def test_a_tool_and_its_result(core: Core, fake: Fake) -> None:
    fake.says("I look.", call=True)
    got = ask(core, fake)
    assert (got.stop_reason, got.calls) == ("tool_use", (("c1", "tasks", {"q": "x"}),))
    result = {"type": "tool_result", "tool_use_id": "c1", "content": "none", "is_error": False}
    fake.says("Nothing.")
    ask(core, fake, ASKED, got.message(), {"role": "user", "content": [result]})
    if fake.provider == "openai":
        # What it said comes back as it was, its thinking included.
        assert fake.body["input"][1:] == [
            THOUGHT,
            said("I look."),
            CALL,
            {"type": "function_call_output", "call_id": "c1", "output": "none"},
        ]
    else:
        assert [m["role"] for m in fake.body["messages"]] == ["system", "user", "assistant", "tool"]
        assert fake.body["messages"][2]["tool_calls"][0]["function"]["name"] == "tasks"
        assert fake.body["messages"][3] == {
            "role": "tool",
            "tool_call_id": "c1",
            "content": "none",
        }


def test_what_another_model_said_goes_as_plain_words(core: Core, fake: Fake) -> None:
    calls = (("a1", "tasks", {"q": "é"}),)
    other = Answer("tool_use", [{"secret": "signed"}], "I look.", calls, 1, 1, 1, "anthropic/one")
    result = {"type": "tool_result", "tool_use_id": "a1", "content": "none", "is_error": False}
    fake.says("Nothing.")
    ask(core, fake, ASKED, other.message(), {"role": "user", "content": [result]})
    sent = json.dumps(fake.body)
    assert "signed" not in sent
    assert "a1" in sent
    assert "I look." in sent


def test_no_tool_at_the_last_request(core: Core, fake: Fake) -> None:
    fake.says("Done.")
    ask(core, fake, last=True)
    assert fake.body.get("tool_choice") == ("none" if fake.provider == "openai" else None)
    assert ("tools" in fake.body) is (fake.provider == "openai")


@pytest.mark.parametrize(("why", "stop"), [("length", "max_tokens"), ("refusal", "refusal")])
def test_an_answer_that_is_not_whole_runs_no_tool(
    core: Core, fake: Fake, why: str, stop: str
) -> None:
    fake.says("Half", call=True, why=why)
    got = ask(core, fake)
    assert got.stop_reason == stop
    if why == "length":
        assert got.calls == ()


def test_what_it_cost_is_not_zero_when_nobody_says(core: Core, fake: Fake) -> None:
    fake.says("Nothing.", usage=False)
    assert ask(core, fake).cost is None


@pytest.mark.parametrize(
    ("status", "code", "word"),
    [
        (401, "invalid_api_key", "key_refused"),
        (403, "", "key_refused"),
        (404, "model_not_found", "model_missing"),
        (400, "context_length_exceeded", "too_long"),
        (429, "insufficient_quota", "provider_limit"),
        (429, "rate_limit_exceeded", "provider_busy"),
        (503, "server_is_overloaded", "provider_busy"),
        (500, "", "provider_down"),
        (302, "", "provider_failed"),
    ],
)
def test_a_refusal_is_a_word_of_mvd(
    core: Core,
    fake: Fake,
    status: int,
    code: str,
    word: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake.refuses(status, code)
    with caplog.at_level(logging.DEBUG), pytest.raises(ModelError) as caught:
        ask(core, fake)
    assert (caught.value.code, caught.value.free) == (word, True)
    assert "words of the provider" not in str(caught.value) + caplog.text
    assert KEY not in caplog.text
    assert "what is open" not in caplog.text
    assert len(fake.sent) == 1


def test_a_level_the_model_refuses_is_left_out(core: Core, fake: Fake) -> None:
    fake.says("Hello.")
    good = fake.answer
    fake.refuses(400, "unsupported_value", "reasoning.effort")
    bad = fake.answer
    fake.answer = lambda: bad() if len(fake.sent) == 1 else good()
    assert ask(core, fake, level="high").text == "Hello."
    first, second = (json.loads(r.content) for r in fake.sent)
    assert first.get("reasoning", {}).get("effort", first.get("reasoning_effort")) == "high"
    assert not {"reasoning", "reasoning_effort"} & set(second)


@pytest.mark.parametrize(
    "raw",
    [
        stream({"type": "response.created"}, end=""),
        stream({"choices": [{"delta": {"content": "Half"}}]}, end=""),
        b"data: {no json\n\n",
        b"",
    ],
)
def test_an_answer_that_breaks_off_is_no_answer(core: Core, fake: Fake, raw: bytes) -> None:
    fake.answer = lambda: httpx.Response(200, content=raw)
    with pytest.raises(ModelError) as caught:
        ask(core, fake)
    assert not caught.value.free  # it may have been charged


@pytest.mark.parametrize(
    "event",
    [
        {"type": "error", "code": "server_is_overloaded", "error": None},
        {"type": "response.failed", "response": {"error": {"code": "server_is_overloaded"}}},
        {"error": {"code": "server_is_overloaded"}},
    ],
)
def test_a_failure_halfway(core: Core, fake: Fake, event: dict[str, Any]) -> None:
    if ("type" in event) is not (fake.provider == "openai"):
        pytest.skip("a form of the other API")
    fake.answer = lambda: httpx.Response(200, content=stream(event))
    with pytest.raises(ModelError, match="provider_busy") as caught:
        ask(core, fake)
    assert not caught.value.free


def test_no_connection(core: Core, fake: Fake) -> None:
    def gone() -> httpx.Response:
        raise httpx.ConnectError("no route")

    fake.answer = gone
    with pytest.raises(ModelError, match="provider_unreachable") as caught:
        ask(core, fake)
    assert caught.value.free


def test_stopped_halfway(core: Core, fake: Fake) -> None:
    fake.says("Too late.")
    late = fake.answer

    def slow() -> httpx.Response:
        time.sleep(1.5)
        return late()

    fake.answer = slow
    with pytest.raises(Stopped):
        ask(core, fake, may_go_on=lambda: False)


def test_the_list_comes_from_the_provider(core: Core, fake: Fake) -> None:
    rows = [{"id": "old", "created": 1}, {"id": "gpt-6.2-sol", "created": 9}, {"id": 5}, "x"]
    fake.answer = lambda: httpx.Response(200, json={"data": rows})
    layer = Layer(core.settings)
    assert [m.id for m in layer.models(fake.provider)] == ["gpt-6.2-sol", "old"]
    assert fake.sent[0].method == "GET"

    def check(model: str) -> str:
        source = layer.source(Choice(fake.provider, model))
        assert source is not None
        return layer.check(source)

    assert (check("old"), check("gone")) == ("", "model_missing")
    fake.refuses(401)
    assert check("old") == "key_refused"


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("https://ai.example.test/v1/", "https://ai.example.test/v1"),
        ("https://ai.example.test", "https://ai.example.test/v1"),
        ("http://127.0.0.1:11434", "http://127.0.0.1:11434/v1"),
        ("http://localhost:11434/v1", "http://localhost:11434/v1"),
        ("http://[::1]:8080/v1", "http://[::1]:8080/v1"),
        ("http://10.0.0.5/v1", "http://10.0.0.5/v1"),
        ("http://[2002:808:808::1]/v1", ""),  # 8.8.8.8 inside
        ("http://[::ffff:8.8.8.8]/v1", ""),
        ("http://[fd00::5]/v1", "http://[fd00::5]/v1"),
        ("http://box.lan:1/v1", "http://box.lan:1/v1"),
        ("http://ai.example.test/v1", ""),
        ("http://169.254.169.254/v1", ""),
        ("http://8.8.8.8/v1", ""),
        ("https://user:word@ai.example.test/v1", ""),
        ("https://ai.example.test/v1?key=x", ""),
        ("ftp://box/v1", ""),
        ("http://134744072/v1", ""),
        ("http://0x08080808/v1", ""),
        ("http://8.8.2056/v1", ""),
        ("https://", ""),
        ("https://ai.example.test:port/v1", ""),
    ],
)
def test_the_address(core: Core, text: str, kept: str) -> None:
    setting = core.settings.get(ADDRESS)
    if not kept:
        with pytest.raises(SettingError):
            setting.normalise(text)
    else:
        assert setting.normalise(text) == kept


def test_an_address_needs_a_price_and_not_a_key(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    layer = Layer(core.settings)
    choice = Choice("compatible", "llama")
    monkeypatch.delenv("MVD_AI_COMPATIBLE_KEY_FILE")
    assert layer.missing("compatible") == (ADDRESS, CENTS_IN, CENTS_OUT)
    assert layer.source(choice) is None
    core.settings.save(ADDRESS, WHERE, "person:maintainer")
    core.settings.save(CENTS_IN, 0, "person:maintainer")
    assert layer.missing("compatible") == (CENTS_OUT,)
    core.settings.save(CENTS_OUT, 0, "person:maintainer")
    assert layer.source(choice) == Source(choice, "", WHERE)
    assert layer.most(choice, 100_000) == 0
    assert core.settings.get(ADDRESS_KEY).tied == (ADDRESS,)


def test_an_unknown_model_counts_as_the_dearest(core: Core) -> None:
    gone = {"o1-pro", "gpt-4.5-preview"}  # no longer in the provider's list, with their last price
    dearest = max(openai_models.most(name, 5000) for name in set(openai_models.PRICES) - gone)
    assert openai_models.most("never-heard-of", 5000) == dearest
    dated = openai_models.most("gpt-5.4-pro-2026-03-05", 5000)
    assert dated == openai_models.most("gpt-5.4-pro", 5000) > openai_models.most("gpt-5.4", 5000)
    usage = {"input_tokens": 300_000, "output_tokens": 0}
    assert openai_models._cost(usage, "gpt-6.2-sol")[0] == 1_200_001  # a long one costs double
    assert compatible.most((0, 0), 10**6) == 0


def test_the_key_goes_only_where_it_was_saved_for(core: Core, fake: Fake) -> None:
    layer = Layer(core.settings)
    source = layer.source(Choice(fake.provider, "gpt-6.2-sol"))
    assert source is not None
    assert KEY not in repr(source)
    if fake.provider == "compatible":
        core.settings.save(ADDRESS, "https://other.example.test/v1", "person:maintainer")
    fake.says("Hello.")
    layer.ask(source, system=SYSTEM, tools=[], messages=[ASKED], last=True, may_go_on=lambda: True)
    assert fake.sent[0].url.host != "other.example.test"


def _browser(core: Core, *actions: str) -> TestClient:
    who = core.identities.add("person-a", Kind.PERSON)
    for action in actions:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    browser = TestClient(create_app(core), base_url="https://mvd.example.test")
    token, _ = core.identities.issue_token(who.id, "sign-in link")
    browser.cookies.set(COOKIE, core.sessions.start(token)[0])
    return browser


def test_the_page_reads_the_models(core: Core, fake: Fake) -> None:
    fake.answer = lambda: httpx.Response(200, json={"data": [{"id": "one"}]})
    browser = _browser(core, MANAGE)
    where = f"/api/ai/models?provider={fake.provider}"
    answer = browser.get(where)
    one = {"id": "one", "name": "one", "levels": []}
    assert answer.json() == {"models": [one], "why": "", "first": ""}
    fake.answer = lambda: httpx.Response(200, json={"data": []})
    assert browser.get(where).json() == {"models": [], "why": "no_list", "first": ""}
    fake.refuses(401)
    assert browser.get(where).json() == {"models": [], "why": "key_refused", "first": ""}
    assert browser.get("/api/ai/models?provider=other").status_code == 404


def test_only_who_changes_settings_reads_the_models(core: Core, fake: Fake) -> None:
    browser = _browser(core, "core.settings.read")
    assert browser.get(f"/api/ai/models?provider={fake.provider}").status_code == 403
    assert fake.sent == []


def test_claude_lists_its_levels_and_can_go_without(monkeypatch: pytest.MonkeyPatch) -> None:
    levels = {name: {"supported": name != "max"} for name in ("low", "medium", "high", "max")}
    row = {
        "id": "claude-made-up",
        "type": "model",
        "display_name": "Made up",
        "created_at": "2026-12-01T00:00:00Z",
        "capabilities": {"effort": {"supported": True, **levels}},
    }
    sent: list[dict[str, Any]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(200, json={"data": [row], "has_more": False})
        sent.append(json.loads(request.content))
        said = "effort: this model does not support it"
        error = {"type": "invalid_request_error", "message": said}
        return httpx2.Response(400, json={"type": "error", "error": error})

    monkeypatch.setattr(claude, "TRANSPORT", httpx2.MockTransport(answer))
    [found] = claude.models(KEY)
    assert (found.name, found.levels) == ("Made up", ("low", "medium", "high"))
    for level in ("high", ""):
        with pytest.raises(ModelError, match="level_refused"):
            claude.ask(
                KEY,
                found.id,
                level=level,
                system=SYSTEM,
                tools=[],
                messages=[ASKED],
                last=True,
                may_go_on=lambda: True,
            )
    assert [body.get("output_config") for body in sent] == [{"effort": "high"}, None]


def _parts(core: Core, fake: Fake, finish: str, *calls: dict[str, Any]) -> Answer:
    parts = [{"choices": [{"delta": {"tool_calls": [c]}}]} for c in calls]
    end = {"choices": [{"delta": {}, "finish_reason": finish}]}
    fake.answer = lambda: httpx.Response(200, content=stream(*parts, end))
    return ask(core, fake)


def _call(id: str, name: str, arguments: str, **more: Any) -> dict[str, Any]:
    return {"id": id, "function": {"name": name, "arguments": arguments}, **more}


@pytest.mark.parametrize("fake", ["compatible"], indirect=True)
@pytest.mark.parametrize("finish", ["error", "abort", "something_new"])
def test_only_a_known_good_end_runs_a_tool(core: Core, fake: Fake, finish: str) -> None:
    with pytest.raises(ModelError, match="provider_failed") as caught:
        _parts(core, fake, finish, _call("a", "tasks", "{}"))
    assert not caught.value.free


@pytest.mark.parametrize("fake", ["compatible"], indirect=True)
@pytest.mark.parametrize("more", [{}, {"index": 0}])
def test_calls_without_a_number_stay_apart(core: Core, fake: Fake, more: dict[str, Any]) -> None:
    got = _parts(
        core,
        fake,
        "stop",
        _call("a", "task_get", '{"task": "7"}', **more),
        _call("b", "task_close", "", **more),
    )
    assert got.calls == (("a", "task_get", {"task": "7"}), ("b", "task_close", {}))
    # Some give the id first and then the name.
    got = _parts(
        core,
        fake,
        "tool_calls",
        {"id": "a", "function": {}, **more},
        {"function": {"name": "task_get", "arguments": "{}"}, **more},
    )
    assert got.calls == (("a", "task_get", {}),)
    # The same call in pieces, with its id and name each time, is still one.
    got = _parts(
        core,
        fake,
        "tool_calls",
        _call("a", "task_get", '{"task"', **more),
        _call("a", "task_get", ': "7"}', **more),
    )
    assert got.calls == (("a", "task_get", {"task": "7"}),)


@pytest.mark.parametrize(("status", "free"), [(500, True), (502, False), (504, False)])
def test_a_gateway_that_gave_up_may_have_cost_something(
    core: Core, fake: Fake, status: int, free: bool
) -> None:
    fake.refuses(status)
    with pytest.raises(ModelError) as caught:
        ask(core, fake)
    assert caught.value.free is free


def test_a_level_refused_in_words_only(core: Core, fake: Fake) -> None:
    fake.says("Hello.")
    good = fake.answer
    words = {"error": '"made-up:8b" does not support thinking'}
    fake.answer = lambda: httpx.Response(400, json=words) if len(fake.sent) == 1 else good()
    assert ask(core, fake, level="medium").text == "Hello."
    fake.sent.clear()
    fake.answer = lambda: httpx.Response(400, json=words)
    with pytest.raises(ModelError, match="provider_failed"):  # not the level: there was none
        ask(core, fake)
    assert len(fake.sent) == 1


def test_a_level_refused_halfway_is_not_asked_twice(core: Core, fake: Fake) -> None:
    error = {"code": "unsupported_value", "param": "reasoning.effort"}
    fake.answer = lambda: httpx.Response(200, content=stream({"type": "error", "error": error}))
    with pytest.raises(ModelError, match="provider_failed") as caught:
        ask(core, fake, level="high")
    assert not caught.value.free
    assert len(fake.sent) == 1


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        (b'{"data": [{"id": "a", "created": 1' + b"0" * 400 + b"}]}", ["a"]),
        (b'{"data": [{"id": "\\ud800"}, {"id": "a b"}, {"id": "a"}]}', ["a"]),
        (b'{"data": ' + b"[" * 100_000 + b"}", None),
    ],
)
def test_a_strange_list_is_no_fault(
    core: Core, fake: Fake, raw: bytes, kept: list[str] | None
) -> None:
    fake.answer = lambda: httpx.Response(200, content=raw)
    layer = Layer(core.settings)
    if kept is None:
        with pytest.raises(ModelError, match="provider_failed"):
            layer.models(fake.provider)
    else:
        assert [m.id for m in layer.models(fake.provider)] == kept


def test_a_list_in_drips_ends_in_time(monkeypatch: pytest.MonkeyPatch) -> None:
    def drips() -> Iterator[bytes]:
        for _ in range(100):
            time.sleep(0.05)
            yield b" "

    answer = httpx.Response(200, stream=_Drips(drips))
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(lambda _: answer))
    begin = time.monotonic()
    with pytest.raises(ModelError, match="provider_unreachable"):
        wire.get("https://ai.example.test/v1/models", "", 0.2)
    assert time.monotonic() - begin < 2


class _Drips(httpx.SyncByteStream):
    def __init__(self, source: Callable[[], Iterator[bytes]]) -> None:
        self.source = source

    def __iter__(self) -> Iterator[bytes]:
        return self.source()


def test_the_key_and_the_address_from_the_server(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(Locked):  # its key is there, so it goes nowhere else
        core.settings.save(ADDRESS, WHERE, "person:maintainer")
    monkeypatch.setenv("MVD_AI_COMPATIBLE_ADDRESS", WHERE)
    core.settings.save(CENTS_IN, 0, "person:maintainer")
    core.settings.save(CENTS_OUT, 0, "person:maintainer")
    choice = Choice("compatible", "llama")
    assert Layer(core.settings).source(choice) == Source(choice, KEY, WHERE)


def test_a_new_key_does_not_go_to_the_old_address(
    core: Core, fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    if fake.provider == "openai":
        pytest.skip("its address is fixed")

    def secret(settings: Settings, key: str) -> str:
        settings.save(ADDRESS, "https://other.example.test/v1", "person:maintainer")
        return "the-key-for-the-other"

    monkeypatch.setattr(Settings, "secret", secret)
    assert Layer(core.settings).source(Choice("compatible", "llama")) is None


def test_what_is_known_of_a_key_is_of_one_provider(core: Core, fake: Fake) -> None:
    layer = Layer(core.settings)
    assert layer.about(Choice("openai", "x")) != layer.about(Choice("anthropic", "x"))
