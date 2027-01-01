"""GatewaySynergy as a choice of the AI layer (ADR 0029): what is different about it, and that
nothing moves to paid use without a yes. No test reaches a real one."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_ai_providers import ASKED, SYSTEM, TOOLS, stream
from test_concierge_ai import (
    Fake,
    _agent,
    _answer,
    _ask,
    _case,
    _later,
    _person,
    _said,
    client,
    core,
    fake,
    maintainer,
)

from mvd.ai import wire
from mvd.ai.layer import GATEWAY_ADDRESS, GATEWAY_KEY, Layer
from mvd.concierge import runner
from mvd.concierge.ai import (
    ALONE,
    FALLBACK,
    FALLBACK_MODEL,
    FALLBACK_PAID,
    MODEL,
    MONTH,
    PROVIDER,
    Ai,
)
from mvd.core.aiport import Answer, Choice, ModelError
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Principal

__all__ = ["client", "core", "fake", "maintainer"]

WHERE = "https://gateway.example.test/v1"
KEY = "made-up-gateway-key"
PLAN, PAID = "sub-a-main/big", "api-a-main/big"


class Gateway:
    def __init__(self) -> None:
        self.sent: list[httpx.Request] = []
        self.answer: Callable[[], httpx.Response] = lambda: httpx.Response(500)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.sent.append(request)
        made = self.answer()
        return httpx.Response(made.status_code, stream=httpx.ByteStream(made.content))

    def says(self, text: str, bill: Any) -> None:
        usage = {"prompt_tokens": 10, "completion_tokens": 5}
        raw = stream(
            {"choices": [{"delta": {"content": text}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": usage, "gs": bill},
        )
        self.answer = lambda: httpx.Response(200, content=raw)

    def refuses(self, status: int, code: str) -> None:
        error = {"message": "words of the gateway", "type": "x", "code": code, "param": None}
        self.answer = lambda: httpx.Response(status, json={"error": error})


@pytest.fixture
def gateway(core: Core, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Gateway:
    made = Gateway()
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(made))
    file = tmp_path / "gateway.key"
    file.write_text(KEY, encoding="utf-8")
    file.chmod(0o600)
    monkeypatch.setenv("MVD_AI_GATEWAY_KEY_FILE", str(file))
    monkeypatch.setenv("MVD_AI_GATEWAY_ADDRESS", WHERE)
    monkeypatch.setattr(runner, "BUSY_WAIT", 0.01)
    return made


def ask(core: Core, model: str = PAID, level: str = "high") -> Answer:
    layer = Layer(core)
    source = layer.source(Choice("gateway", model, level))
    assert source is not None
    return layer.ask(
        source,
        system=SYSTEM,
        tools=TOOLS,
        messages=[ASKED],
        last=False,
        may_go_on=lambda: True,
    )


def test_its_own_tools_stay_off_and_each_question_is_new(core: Core, gateway: Gateway) -> None:
    gateway.says("Hello.", {"payment": "paid", "cost": 0.0123, "currency": "USD"})
    assert ask(core).cost == 12_301
    ask(core)
    first, second = gateway.sent
    assert str(first.url) == f"{WHERE}/chat/completions"
    assert first.headers["gs-tools"] == "none"
    assert first.headers["authorization"] == f"Bearer {KEY}"
    assert first.headers["idempotency-key"] != second.headers["idempotency-key"]
    sent = json.loads(first.content)
    assert (sent["model"], sent["reasoning_effort"]) == (PAID, "high")


@pytest.mark.parametrize(
    ("bill", "cost"),
    [
        ({"payment": "plan", "cost": None}, 0),
        ({"payment": "local", "cost": None}, 0),
        ({"payment": "paid", "cost": None, "currency": "USD"}, None),
        ({"payment": "paid", "cost": 1.5, "currency": "EUR"}, None),
        ({"payment": "paid", "cost": -3, "currency": "USD"}, None),
        ({"payment": "paid", "cost": True, "currency": "USD"}, None),
        ({"payment": "paid", "cost": float("inf"), "currency": "USD"}, None),
        ({"payment": ["plan"], "cost": 1, "currency": "USD"}, 1_000_001),
        ({"payment": "plan", "cost": 2.0, "currency": "USD"}, 2_000_001),
        ("free", None),
        (None, None),
    ],
)
def test_what_it_cost_is_what_the_gateway_says(
    core: Core, gateway: Gateway, bill: Any, cost: int | None
) -> None:
    gateway.says("Hello.", bill)
    assert ask(core).cost == cost


def test_what_is_set_aside_is_of_the_model_behind_the_name(core: Core) -> None:
    layer = Layer(core)
    for name, provider, model in (
        ("api-openai-main/o1-pro", "openai", "o1-pro"),
        ("api-openai-main/gpt-6.2-sol/high", "openai", "gpt-6.2-sol"),
        ("api-anthropic-main/claude-opus-5-6/max", "anthropic", "claude-opus-5-6"),
        ("api-anthropic-main/claude-opus-5-6/off", "anthropic", "claude-opus-5-6"),
        ("api-compatible-shop/gpt-6.2-sol", "openai", "of nobody"),
        (PAID, "openai", "of nobody"),
    ):
        for size in (0, 100_000, 2_000_000):
            most = layer.most(Choice("gateway", name), size)
            assert most == layer.most(Choice(provider, model), size) > 0
    assert layer.most(Choice("gateway", PLAN), 10**6) == 0
    assert layer.most(Choice("gateway", "local-box/llama"), 10**6) == 0


def test_a_level_the_model_does_not_have_is_left_out(core: Core, gateway: Gateway) -> None:
    """Its refusal names no field and does not say that it is about the level."""
    answers = [400, 200]
    gateway.says("Hello.", {"payment": "plan", "cost": None})
    good = gateway.answer
    error = {"message": "words of the gateway", "type": "x", "code": "unsupported", "param": None}

    def answer() -> httpx.Response:
        return good() if answers.pop(0) == 200 else httpx.Response(400, json={"error": error})

    gateway.answer = answer
    assert ask(core, level="medium").text == "Hello."
    assert ["reasoning_effort" in json.loads(r.content) for r in gateway.sent] == [True, False]
    # Another field that it does not take is no reason to ask again.
    error["param"], answers[:] = "tools", [400, 200]
    with pytest.raises(ModelError, match="provider_failed"):
        ask(core, level="medium")


def test_a_key_withdrawn_while_it_answers(core: Core, gateway: Gateway) -> None:
    raw = stream({"error": {"message": "words", "code": "denied"}})
    gateway.answer = lambda: httpx.Response(200, content=raw)
    with pytest.raises(ModelError, match="key_refused"):
        ask(core)


@pytest.mark.parametrize(
    ("status", "code", "word"),
    [
        (429, "limit", "provider_limit"),
        (403, "paid_off", "provider_limit"),
        (403, "denied", "key_refused"),
        (401, "invalid_key", "key_refused"),
        (400, "unknown_model", "model_missing"),
        (400, "context_too_long", "too_long"),
        (403, "side_chat_needed", "no_chat"),
        (403, "side_chat_blocked", "no_chat"),
        (409, "side_chat_busy", "provider_busy"),
        (429, "queue_full", "provider_busy"),
        (429, "queue_timeout", "provider_busy"),
        (400, "effort_needed", "level_needed"),
    ],
)
def test_its_refusals(core: Core, gateway: Gateway, status: int, code: str, word: str) -> None:
    gateway.refuses(status, code)
    with pytest.raises(ModelError) as caught:
        ask(core)
    assert (caught.value.code, caught.value.free) == (word, True)


def test_each_model_stands_in_the_list_once(core: Core, gateway: Gateway) -> None:
    names = [PLAN, f"{PLAN}/low", f"{PLAN}/high", f"{PLAN}/off", PAID, "local-box/odd/high"]
    gateway.answer = lambda: httpx.Response(200, json={"data": [{"id": n} for n in names]})
    found = {m.id: list(m.levels) for m in Layer(core).models("gateway")}
    assert found == {
        PLAN: ["low", "high"],
        PAID: [],
        "local-box/odd/high": [],
    }


def _plan_first(core: Core, maintainer: Principal, **more: str) -> Principal:
    _agent(core, maintainer)
    chosen = {PROVIDER: "gateway", MODEL: PLAN, FALLBACK: "anthropic"}
    for key, value in {**chosen, FALLBACK_MODEL: "claude-sonnet-5-6", **more}.items():
        core.settings.save(key, value, "person:maintainer")
    return _person(core, maintainer, "person-a")


def test_from_a_plan_to_paid_only_after_a_yes(
    core: Core, maintainer: Principal, fake: Callable[..., Fake], gateway: Gateway
) -> None:
    person = _plan_first(core, maintainer)
    gateway.refuses(429, "limit")
    provider = fake(_answer("Paid."))
    assert Ai(core).status().reason == "settings.status.concierge.fallback_paid"
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert provider.sent == []
    assert _said(core, thread) == [translate("concierge.ai.error.provider_limit", "en")]
    assert Ai(core).spent() == 0
    core.settings.save(FALLBACK_PAID, "yes", "person:maintainer")
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert _said(core, thread) == ["Paid."]


def test_the_key_belongs_to_the_address(core: Core) -> None:
    assert core.settings.get(GATEWAY_KEY).tied == (GATEWAY_ADDRESS,)
    assert Layer(core).missing("gateway") == (GATEWAY_ADDRESS, GATEWAY_KEY)
    with pytest.raises(ModelError, match="no_address"):
        Layer(core).models("gateway")


def test_what_began_on_a_plan_stays_off_paid_credit_when_the_choice_changes(
    core: Core, maintainer: Principal, fake: Callable[..., Fake], gateway: Gateway
) -> None:
    person = _plan_first(core, maintainer)

    def refuses() -> httpx.Response:
        core.settings.save(MODEL, PAID, "person:maintainer")
        error = {"message": "words of the gateway", "type": "x", "code": "limit", "param": None}
        return httpx.Response(429, json={"error": error})

    gateway.answer = refuses
    provider = fake(_answer("Paid."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert provider.sent == []
    assert _said(core, thread) == [translate("concierge.ai.error.provider_limit", "en")]


def test_a_free_name_with_a_bill_counts(core: Core, gateway: Gateway) -> None:
    layer = core.ai.port
    assert isinstance(layer, Layer)
    choice = Choice("gateway", PLAN)
    source = layer.source(choice)
    assert source is not None

    def cost() -> int | None:
        return layer.ask(
            source, system=SYSTEM, tools=TOOLS, messages=[ASKED], last=False, may_go_on=lambda: True
        ).cost

    gateway.says("Hello.", {"payment": "plan", "cost": None})
    assert cost() == 0
    assert layer.most(choice, 0) == 0
    gateway.says("Hello.", {"payment": "paid", "cost": None, "currency": "USD"})
    dearest = cost()
    assert dearest is not None
    assert dearest > 1_000_000
    # Until it is free again: the limit of the month holds for it.
    assert layer.most(choice, 1) > 0
    gateway.says("Hello.", {"payment": "plan", "cost": None})
    assert cost() == 0
    assert layer.most(choice, 1) == 0
    gateway.says("Hello.", {"payment": "paid", "cost": 0.01, "currency": "USD"})
    assert cost() == 10_001
    assert layer.most(choice, 1) > 0
    # Without room nothing is asked, so no bill lifts it: it ends by itself.
    layer._charged[PLAN] -= 3601
    assert layer.most(choice, 1) == 0


def test_a_plan_with_a_bill_keeps_to_the_limits(
    core: Core, maintainer: Principal, gateway: Gateway
) -> None:
    _plan_first(core, maintainer, **{ALONE: "asks"})
    core.settings.save(MONTH, 2, "person:maintainer")
    _case(core)
    ai = _later(core)
    assert ai.state() == "ready"
    layer = core.ai.port
    assert isinstance(layer, Layer)
    layer._charged[PLAN] = time.monotonic()
    assert ai.state() == "little"
    assert ai.take_case(ai.choice()) is None  # it waits, and is not used up without a look
    layer._charged.clear()
    assert ai.take_case(ai.choice()) is not None


def test_a_bill_for_a_plan_is_no_yes_to_paid_credit(
    core: Core, maintainer: Principal, fake: Callable[..., Fake], gateway: Gateway
) -> None:
    person = _plan_first(core, maintainer)
    gateway.says("Hello.", {"payment": "paid", "cost": 0.01, "currency": "USD"})
    _ask(core, person)
    assert runner.run_once(core)
    assert Ai(core).spent() == 10_001
    gateway.refuses(429, "limit")
    provider = fake(_answer("Paid."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert provider.sent == []
    assert _said(core, thread) == [translate("concierge.ai.error.provider_limit", "en")]
