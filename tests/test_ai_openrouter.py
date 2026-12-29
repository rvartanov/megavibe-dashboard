"""OpenRouter as a choice of the AI layer (ADR 0029): what is different about it. No test reaches
the real one."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_ai_providers import ASKED, SYSTEM, TOOLS, stream
from test_concierge_ai import _agent, _ask, _on, _person, _said, client, core, maintainer

from mvd.ai import openai_models, openrouter, wire
from mvd.ai.layer import ADDRESS, CENTS_IN, CENTS_OUT, Layer
from mvd.concierge import runner
from mvd.concierge.ai import FALLBACK, FALLBACK_MODEL, MODEL, OPENROUTER, PROVIDER, PROVIDERS, Ai
from mvd.core.aiport import Answer, Choice, ModelError, as_given, size
from mvd.core.context import Core
from mvd.core.identity import Principal

__all__ = ["client", "core", "maintainer"]

KEY = "made-up-openrouter-key"
BIG = "maker/big"
END = {"choices": [{"delta": {"content": ""}, "finish_reason": "stop"}]}


class Router:
    def __init__(self) -> None:
        self.sent: list[httpx.Request] = []
        self.pages: dict[str, tuple[int, Any]] = {"/chat/completions": (500, {})}
        self.turns: list[tuple[int, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.sent.append(request)
        status, said = self.pages[request.url.path.removeprefix("/api").removeprefix("/v1")]
        if self.turns and request.method == "POST":
            status, said = self.turns.pop(0)
        raw = said if isinstance(said, bytes) else json.dumps(said).encode()
        return httpx.Response(status, stream=httpx.ByteStream(raw))

    def says(self, *events: Any) -> None:
        self.pages["/chat/completions"] = (200, stream(*events))

    def refuses(self, status: int, **error: Any) -> None:
        said = {"error": {"code": status, "message": "words of the router", **error}}
        self.pages["/chat/completions"] = (status, said)

    def body(self) -> Any:
        return json.loads(self.sent[-1].content)


@pytest.fixture
def router(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Router:
    file = tmp_path / "openrouter-key"
    file.write_text(KEY)
    file.chmod(0o600)
    monkeypatch.setenv("MVD_AI_OPENROUTER_KEY_FILE", str(file))
    made = Router()
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(made))
    return made


def ask(core: Core, model: str = BIG, level: str = "", messages: Any = None) -> Answer:
    layer = Layer(core.settings)
    source = layer.source(Choice(OPENROUTER, model, level))
    assert source is not None
    more: dict[str, Any] = {"last": False, "may_go_on": lambda: True}
    return layer.ask(source, system=SYSTEM, tools=TOOLS, messages=messages or [ASKED], **more)


def test_it_is_a_choice() -> None:
    assert OPENROUTER in PROVIDERS


def test_a_question_and_what_it_cost(core: Core, router: Router) -> None:
    usage = {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0123}
    router.says({"choices": [{"delta": {"content": "Hello."}}]}, {**END, "usage": usage})
    answer = ask(core, level="high")
    assert (answer.text, answer.stop_reason, answer.cost) == ("Hello.", "end_turn", 12_301)
    [sent] = router.sent
    assert str(sent.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    # Nothing says who asks: these headers would put MVD on a public list.
    assert not {"http-referer", "x-title", "x-openrouter-title"} & set(sent.headers)
    body = router.body()
    assert body["reasoning"] == {"effort": "high"}
    assert "reasoning_effort" not in body
    assert body["provider"]["data_collection"] == "deny"


def test_nobody_asks_more_than_was_set_aside(core: Core, router: Router) -> None:
    router.says(END)
    ask(core)
    dearest = openai_models.OTHER
    price = {"prompt": dearest.input, "completion": dearest.output, "request": 0}
    assert router.body()["provider"]["max_price"] == price
    most = Layer(core.settings).most
    assert most(Choice(OPENROUTER, BIG), 0) >= openai_models.MAX_TOKENS * dearest.output
    assert router.body()["max_tokens"] <= openai_models.MAX_TOKENS
    ask(core, f"{BIG}:free")
    assert router.body()["provider"]["max_price"] == {"prompt": 0, "completion": 0, "request": 0}
    assert most(Choice(OPENROUTER, f"{BIG}:free"), 10**6) == 0


@pytest.mark.parametrize(
    ("usage", "cost"),
    [
        ({"cost": 0}, 0),
        ({"cost": 1}, 1_000_001),
        ({"cost": 0.5, "is_byok": True, "cost_details": {"upstream_inference_cost": 1}}, 1_500_001),
        ({"cost": 0.5, "is_byok": True}, None),
        ({"cost": "1"}, None),
        ({"cost": True}, None),
        ({"cost": -1}, None),
        ({}, None),
        (None, None),
    ],
)
def test_what_it_cost(usage: Any, cost: int | None) -> None:
    assert openrouter.cost(usage) == cost


def test_the_thoughts_go_back_with_the_results(core: Core, router: Router) -> None:
    def part(**more: Any) -> dict[str, Any]:
        return {"choices": [{"delta": {"reasoning_details": [more]}}]}

    call = {"id": "c1", "function": {"name": "tasks_list", "arguments": "{}"}}
    router.says(
        part(type="reasoning.text", index=0, text="First ", signature=None, id="r"),
        part(type="reasoning.text", index=0, text="this.", signature=None, id=None),
        part(type="reasoning.text", index=0, signature="signed"),
        part(type="reasoning.encrypted", index=1, data="abc", id=None),
        {"choices": [{"delta": {"tool_calls": [{"index": 0, **call}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    )
    answer = ask(core)
    assert answer.calls == (("c1", "tasks_list", {}),)
    thoughts = [
        {"type": "reasoning.text", "index": 0, "text": "First this.", "signature": "signed"}
        | {"id": "r"},
        {"type": "reasoning.encrypted", "index": 1, "data": "abc", "id": None},
    ]
    result = {"type": "tool_result", "tool_use_id": "c1", "content": "none"}
    for by, back in ((f"{OPENROUTER}/{BIG}", thoughts), ("other/model", None)):
        said = answer.message()
        said["own"]["by"] = by
        router.says(END)
        ask(core, messages=[ASKED, said, {"role": "user", "content": [result]}])
        assert router.body()["messages"][-2].get("reasoning_details") == back


@pytest.mark.parametrize(
    ("status", "error", "code"),
    [
        (401, {}, "key_refused"),
        (402, {}, "provider_limit"),
        (404, {}, "no_provider"),
        (429, {}, "provider_busy"),
        (503, {}, "provider_busy"),
        (500, {}, "provider_down"),
        (400, {"metadata": {"error_type": "context_length_exceeded"}}, "too_long"),
    ],
)
def test_what_it_refuses(
    core: Core, router: Router, status: int, error: dict[str, Any], code: str
) -> None:
    router.refuses(status, **error)
    with pytest.raises(ModelError, match=code):
        ask(core)
    # The same halfway: the status is good by then, and only the error says what it is.
    said = {"code": status, "message": "words", **error}
    router.says({"error": said, "choices": [{"delta": {}, "finish_reason": "error"}]})
    with pytest.raises(ModelError, match=code) as raised:
        ask(core)
    assert not raised.value.free


@pytest.mark.parametrize("about", [{"reasons": ["x"]}, {"error_type": "content_policy_violation"}])
def test_a_question_that_is_not_wanted_is_no_bad_key(
    core: Core, router: Router, about: dict[str, Any]
) -> None:
    router.refuses(403, metadata=about)
    answer = ask(core)
    assert (answer.stop_reason, answer.cost) == ("refusal", 0)


def test_its_list(core: Core, router: Router) -> None:
    thinks = {"supported_efforts": ["max", "high", "minimal", "none", "low"]}
    rows = [
        {"id": "maker/old", "name": "Old", "created": 1, "pricing": {"prompt": "0.1"}},
        {"id": BIG, "name": "Maker: Big", "created": 2, "reasoning": thinks},
        {"id": "openrouter/auto", "created": 3, "pricing": {"prompt": "-1"}},
        {"id": "maker/odd", "pricing": "free"},
        {"id": 5},
        "x",
    ]
    router.pages["/models"] = (200, {"data": rows})
    found = Layer(core.settings).models(OPENROUTER)
    assert [(m.id, m.name, m.levels) for m in found] == [
        (BIG, "Maker: Big", ("low", "high", "max")),
        ("maker/old", "Old", ()),
        ("maker/odd", "maker/odd", ()),
    ]
    assert router.sent[0].url.params["supported_parameters"] == "tools"


def test_the_key_is_checked_apart_from_the_list(core: Core, router: Router) -> None:
    """Its list answers without a key too."""
    layer = Layer(core.settings)

    def check(model: str) -> str:
        source = layer.source(Choice(OPENROUTER, model))
        assert source is not None
        return layer.check(source)

    router.pages = {"/key": (200, {"data": {}}), "/models": (200, {"data": [{"id": BIG}]})}
    assert check(BIG) == ""
    assert check("maker/gone") == "model_missing"
    router.pages["/key"] = (401, {"error": {"code": 401, "message": "no"}})
    assert check(BIG) == "key_refused"


def test_without_a_key_it_asks_nothing(core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Callable[..., Any]] = []
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(asked.append))  # type: ignore[arg-type]
    with pytest.raises(ModelError, match="no_key"):
        Layer(core.settings).models(OPENROUTER)
    assert asked == []


@pytest.mark.parametrize("fails", [False, True])
def test_the_thoughts_stay_with_the_model_that_had_them(
    core: Core, maintainer: Principal, router: Router, fails: bool
) -> None:
    """Through a whole conversation: back to itself after a tool, and never to the fallback."""
    _agent(core, maintainer)
    own = {ADDRESS: "https://ai.example.test/v1", CENTS_IN: 1, CENTS_OUT: 1}
    chosen = {PROVIDER: OPENROUTER, MODEL: BIG, FALLBACK: "compatible", FALLBACK_MODEL: "llama"}
    _on(core, **{**own, **chosen})
    person = _person(core, maintainer, "person-a", "tasks.*")
    thought = {"type": "reasoning.text", "index": 0, "text": "Hm.", "signature": "signed"}
    call = {"id": "c1", "index": 0, "function": {"name": "concierge_cases", "arguments": "{}"}}
    asks = stream(
        {"choices": [{"delta": {"reasoning_details": [thought], "tool_calls": [call]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    )
    says = stream({"choices": [{"delta": {"content": "Done."}, "finish_reason": "stop"}]})
    router.turns = [(200, asks), *([(500, {})] if fails else []), (200, says)]
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert _said(core, thread) == ["Done."]
    after = json.loads(router.sent[1].content)["messages"]
    assert [m["reasoning_details"] for m in after if "reasoning_details" in m] == [[thought]]
    if fails:
        assert router.sent[-1].url.host == "ai.example.test"
        assert b"reasoning_details" not in router.sent[-1].content


def test_the_size_counts_all_that_goes_back(core: Core, router: Router) -> None:
    part = {"type": "reasoning.text", "index": 0, "text": "Hm."}
    router.says(
        {"choices": [{"delta": {"content": "x" * 50_000, "reasoning_details": [part]}}]}, END
    )
    answer = ask(core)
    assert size(as_given([answer.message()], answer.by)) > 50_000


@pytest.mark.parametrize(("listed", "state"), [(BIG, "no_provider"), ("a/b", "model_missing")])
def test_the_card_keeps_saying_that_nobody_gives_the_model(
    core: Core, maintainer: Principal, router: Router, listed: str, state: str
) -> None:
    _agent(core, maintainer)
    _on(core, **{PROVIDER: OPENROUTER, MODEL: BIG})
    person = _person(core, maintainer, "person-a")
    router.pages |= {"/key": (200, {"data": {}}), "/models": (200, {"data": [{"id": listed}]})}
    ai = Ai(core)
    ai.check_key()
    assert ai.state() == ("ready" if listed == BIG else "model_missing")
    router.refuses(404)
    _ask(core, person)
    assert runner.run_once(core)
    ai.check_key()
    assert ai.state() == state
    assert ai.status().reason == f"settings.status.concierge.{state}"
    router.says(END | {"choices": [{"delta": {"content": "Hi."}, "finish_reason": "stop"}]})
    _ask(core, person)
    assert runner.run_once(core)
    assert ai.state() == "ready"
