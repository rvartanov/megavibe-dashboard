"""The fallback of the Concierge's AI (ADR 0029 decisions 12 to 17): when it takes over, when it
does not, that nothing is done twice, and what stands under the answer. No test reaches a
provider."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from test_ai_providers import Fake as OtherApi
from test_concierge_ai import (
    Fake,
    _agent,
    _answer,
    _ask,
    _audit,
    _on,
    _on_role,
    _person,
    _said,
    _send,
    _tasks,
    client,
    core,
    fake,
    maintainer,
)

from mvd.ai import claude as model
from mvd.ai import wire
from mvd.concierge import runner
from mvd.concierge.ai import FALLBACK, FALLBACK_MODEL, MONTH, Ai
from mvd.concierge.threads import Threads
from mvd.core.aiport import ModelError, Stopped, renumber
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Principal

__all__ = ["client", "core", "fake", "maintainer"]

FIRST = f"anthropic/{model.OPUS}"
SECOND = f"anthropic/{model.SONNET}"


@pytest.fixture(autouse=True)
def _soon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "BUSY_WAIT", 0.01)


def _with_fallback(core: Core, maintainer: Principal, **more: Any) -> Principal:
    _agent(core, maintainer)
    _on(core, **{FALLBACK: "anthropic", FALLBACK_MODEL: model.SONNET, **more})
    return _person(core, maintainer, "person-a", "tasks.*")


def _under(core: Core, thread: str) -> list[tuple[str, str]]:
    found = Threads(core.store, core.audit).messages(thread)
    return [(m.made_by, m.moved) for m in found if m.concierge]


@pytest.mark.parametrize("code", sorted(runner.TAKES_OVER))
def test_it_takes_over_and_says_why(
    core: Core, maintainer: Principal, fake: Callable[..., Fake], code: str
) -> None:
    person = _with_fallback(core, maintainer)
    tries = 2 if code == "provider_busy" else 1  # only busy: asked once more first
    provider = fake(*[ModelError(code, free=True)] * tries, _answer("All is well."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert _said(core, thread) == ["All is well."]
    assert _under(core, thread) == [(SECOND, f"{FIRST} {code}")]
    assert [s["model"] for s in provider.sent] == [model.OPUS] * tries + [model.SONNET]
    assert Ai(core).spent() == 1000  # what was refused is free
    end = [t for _, _, t, o in _audit(core) if o == "ok" and t.startswith("ai ")][-1]
    assert f"by={SECOND}" in end
    assert code in end


@pytest.mark.parametrize("code", ["provider_failed", "model_missing", "too_long"])
def test_a_request_that_is_wrong_stays_where_it_is(
    core: Core, maintainer: Principal, fake: Callable[..., Fake], code: str
) -> None:
    person = _with_fallback(core, maintainer)
    provider = fake(ModelError(code, free=True))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert len(provider.sent) == 1
    assert _under(core, thread) == [("", "")]  # a text of MVD itself


def test_without_a_fallback_nothing_changes(
    core: Core, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    _agent(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a")
    fake(ModelError("provider_down", free=True), _answer("Fine."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert _said(core, thread) == [translate("concierge.ai.error.provider_down", "en")]
    other = _ask(core, person)
    assert runner.run_once(core)
    assert _under(core, other) == [(FIRST, "")]


def test_busy_for_a_moment_is_not_a_reason_to_move(
    core: Core, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    person = _with_fallback(core, maintainer)
    fake(ModelError("provider_busy", free=True), _answer("Here I am."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert _under(core, thread) == [(FIRST, "")]


def test_both_cannot(core: Core, maintainer: Principal, fake: Callable[..., Fake]) -> None:
    person = _with_fallback(core, maintainer)
    provider = fake(
        ModelError("provider_down", free=True), ModelError("provider_unreachable", free=True)
    )
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert len(provider.sent) == 2
    assert _said(core, thread) == [translate("concierge.ai.error.provider_unreachable", "en")]


def test_the_limit_of_the_month_holds_for_both(
    core: Core, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    person = _with_fallback(core, maintainer, **{MONTH: 10})
    # It broke off, so what it can have cost stays counted: no room for a second.
    room = Ai(core).port.most(Ai(core).choice(), 0)
    first = _ask(core, person, "one")
    fake(_answer("One.", cost=10_000_000 - room - room // 2))
    assert runner.run_once(core)
    provider = fake(ModelError("provider_unreachable"), _answer("Never."))
    thread = _ask(core, person, "two")
    assert runner.run_once(core)
    assert _said(core, first) == ["One."]
    assert _said(core, thread) == [translate("concierge.ai.limit", "en")]
    assert len(provider.sent) == 1  # the fallback was not asked
    assert Ai(core).spent() <= 10_000_000


def test_the_stop_is_no_reason_to_move(
    core: Core, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    person = _with_fallback(core, maintainer)

    def stopped() -> Any:
        Ai(core).stop()
        raise Stopped

    provider = fake(stopped)
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert len(provider.sent) == 1
    assert _said(core, thread) == [translate("concierge.ai.was_stopped", "en")]


def test_another_provider_goes_on_after_a_change(
    core: Core,
    maintainer: Principal,
    fake: Callable[..., Fake],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Claude makes a task and then cannot; the other gets what was done and does not redo it."""
    key = tmp_path / "other.key"
    key.write_text("another-made-up-key", encoding="utf-8")
    key.chmod(0o600)
    monkeypatch.setenv("MVD_AI_OPENAI_KEY_FILE", str(key))
    person = _with_fallback(core, maintainer, **{FALLBACK: "openai", FALLBACK_MODEL: "gpt-6.2-sol"})
    _on_role(core, maintainer, "tasks.*")
    other = OtherApi("openai")
    other.says("It is there.")
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(other))
    fake(
        _answer("I make it.", ("task_create", {"title": "Buy milk"})),
        ModelError("provider_down", free=True),
        _answer("Mine again."),
    )
    thread = _ask(core, person, "make a task: buy milk", strong=True)
    assert runner.run_once(core)
    assert [t["title"] for t in _tasks(core, person)] == ["Buy milk"]
    assert _under(core, thread) == [("openai/gpt-6.2-sol", f"{FIRST} provider_down")]
    [request] = other.sent
    assert request.headers["authorization"] == "Bearer another-made-up-key"
    sent = json.dumps(other.body)
    assert "Buy milk" in sent
    assert "function_call_output" in sent
    assert "made-up-key" not in sent
    # The next question begins with the first choice.
    again = _ask(core, person)
    assert runner.run_once(core)
    assert _under(core, again) == [(FIRST, "")]


def test_the_card_says_that_the_fallback_misses_something(
    core: Core, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    _with_fallback(core, maintainer, **{FALLBACK: "openai", FALLBACK_MODEL: "gpt-6.2-sol"})
    line = Ai(core).status()
    assert (line.state, line.reason) == ("works", "settings.status.concierge.fallback")
    # And the first choice's own reason is what a person hears.
    person = core.identities.by_name("person-a")
    assert person is not None
    provider = fake(ModelError("provider_down", free=True))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert len(provider.sent) == 1
    assert _said(core, thread) == [translate("concierge.ai.error.provider_down", "en")]


WRONG = "invalid_request_error"


def _refusal(status: int, kind: str, words: str = "", code: str = "") -> httpx2.Response:
    error: dict[str, Any] = {"type": kind, "message": words}
    if code:
        error["details"] = {"error_code": code}
    body = {"type": "error", "error": error}
    if status != 200:
        return httpx2.Response(status, json=body)
    # Once the answer streams, the status stays what it was.
    return httpx2.Response(
        200,
        content=f"event: error\ndata: {json.dumps(body)}\n\n".encode(),
        headers={"content-type": "text/event-stream"},
    )


@pytest.mark.parametrize(
    ("status", "kind", "words", "own", "code", "free"),
    [
        (400, WRONG, "You have reached your API usage limits.", "", "provider_limit", True),
        (400, WRONG, "Your credit balance is too low.", "", "provider_limit", True),
        (402, "billing_error", "", "", "provider_limit", True),
        (429, "rate_limit_error", "", model.SPENT, "provider_limit", True),
        (429, "rate_limit_error", "", "", "provider_busy", True),
        (503, "overloaded_error", "", "", "provider_busy", True),
        (529, "overloaded_error", "", "", "provider_busy", True),
        (504, "timeout_error", "", "", "provider_down", False),
        (500, "timeout_error", "", "", "provider_down", False),
        (500, "api_error", "", "", "provider_down", True),
        (200, "overloaded_error", "", "", "provider_busy", True),
        (200, "api_error", "", "", "provider_down", True),
        (200, "authentication_error", "", "", "key_refused", True),
        (400, WRONG, "messages: wrong", "", "provider_failed", True),
    ],
)  # fmt: skip
def test_why_anthropic_cannot(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    kind: str,
    words: str,
    own: str,
    code: str,
    free: bool,
) -> None:
    with pytest.raises(ModelError) as caught:
        _send(monkeypatch, lambda _: _refusal(status, kind, words, own))
    assert (caught.value.code, caught.value.free) == (code, free)


def test_busy_again_at_a_later_step_waits_again(
    core: Core, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    person = _with_fallback(core, maintainer)
    busy = ModelError("provider_busy", free=True)
    provider = fake(busy, _answer("", ("concierge_cases", {})), busy, _answer("Done."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert len(provider.sent) == 4
    assert _under(core, thread) == [(FIRST, "")]


def test_turning_it_off_ends_what_it_took_over(
    core: Core, maintainer: Principal, fake: Callable[..., Fake], monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _with_fallback(core, maintainer)
    provider = fake(
        ModelError("provider_down", free=True),
        _answer("", ("concierge_cases", {})),
        _answer("Never."),
    )
    use = runner._Work._use

    def then_off(self: Any, *args: Any) -> dict[str, Any]:
        core.settings.save(FALLBACK, "off", "person:maintainer")
        return use(self, *args)

    monkeypatch.setattr(runner._Work, "_use", then_off)
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert len(provider.sent) == 2
    assert _said(core, thread) == [translate("concierge.ai.was_stopped", "en")]


def test_what_was_broken_off_does_not_round_off_the_work(
    core: Core, maintainer: Principal, fake: Callable[..., Fake], monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _with_fallback(core, maintainer)
    monkeypatch.setattr(runner._Work, "max_cost", runner.ALONE_COST)
    look = _answer("", ("concierge_cases", {}))
    provider = fake(ModelError("provider_unreachable"), look, look, look, _answer("Done."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert _said(core, thread) == ["Done."]
    assert [s["last"] for s in provider.sent] == [False] * 5
    assert Ai(core).spent() > runner.ALONE_COST  # the month still counts it


def test_the_calls_get_numbers_of_their_own_for_another_model() -> None:
    def round_(*names: str) -> list[dict[str, Any]]:
        calls = [{"type": "tool_use", "id": "x:0", "name": n, "input": {}} for n in names]
        results = [{"type": "tool_result", "tool_use_id": "x:0", "content": n} for n in names]
        return [{"role": "assistant", "content": calls}, {"role": "user", "content": results}]

    messages = [{"role": "user", "content": "hi"}, *round_("a", "b"), *round_("c")]
    renumber(messages)
    given = [b for m in messages[1:] for b in m["content"]]
    calls = {b["id"]: b["name"] for b in given if b["type"] == "tool_use"}
    assert list(calls.values()) == ["a", "b", "c"]
    assert {b["tool_use_id"]: b["content"] for b in given if b["type"] == "tool_result"} == calls


def test_the_card_says_who_answers(core: Core, maintainer: Principal) -> None:
    _with_fallback(core, maintainer)
    ai = Ai(core)
    ai.key_said(ai._about_key(), "key_refused")
    line = ai.status()
    assert (line.state, line.reason) == ("problem", "settings.status.concierge.on_fallback")
    core.settings.save(FALLBACK_MODEL, model.OPUS, "person:maintainer")
    assert ai.fallback() is None
    assert ai.status().reason == "settings.status.concierge.key_refused"
    ai.key_said(ai._about_key(), "")
    assert ai.status().reason == "settings.status.concierge.fallback_same"
