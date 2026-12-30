"""The fallback of the Concierge's AI (ADR 0029 decisions 12 to 17): when it takes over, when it
does not, that nothing is done twice, and what stands under the answer. No test reaches a
provider."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from test_ai_providers import Fake as OtherApi
from test_concierge_ai import (
    CASES,
    Fake,
    _agent,
    _answer,
    _ask,
    _audit,
    _case,
    _later,
    _notes,
    _on,
    _on_role,
    _person,
    _said,
    _send,
    _spent,
    _tasks,
    client,
    core,
    fake,
    maintainer,
)

from mvd.ai import claude as model
from mvd.ai import wire
from mvd.ai.layer import ADDRESS, CENTS_IN, CENTS_OUT, Layer
from mvd.concierge import ai as ai_module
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
from mvd.concierge.threads import Threads
from mvd.core.aiport import ModelError, Stopped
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
    assert _said(core, thread) == [translate("concierge.ai.both_failed", "en")]
    # The first one only had a fault for a moment: that is no reason to check anything.
    assert Ai(core).status().reason == "settings.status.concierge.ready"
    for why in ("provider_unreachable", "model_missing"):
        fake(ModelError("key_refused", free=True), ModelError(why, free=True))
        asked = _ask(core, person)
        assert runner.run_once(core)
        assert _said(core, asked) == [translate("concierge.ai.both_failed", "en")]
        line = Ai(core).status()
        assert (line.state, line.reason) == ("problem", "settings.status.concierge.both_failed")
    # The next one goes well at the fallback: then it is only the first choice that cannot.
    fake(ModelError("key_refused", free=True), _answer("Here."))
    other = _ask(core, person)
    assert runner.run_once(core)
    assert _said(core, other) == ["Here."]
    assert Ai(core).status().reason == "settings.status.concierge.on_fallback"


def test_after_a_while_it_looks_again_whether_the_first_one_can(
    core: Core, maintainer: Principal, fake: Callable[..., Fake], monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _with_fallback(core, maintainer)
    monkeypatch.setattr(core.ai.port, "check", lambda _: "")
    later = Ai(core, now=lambda: datetime.now(UTC) + timedelta(minutes=6))
    # Whether there is credit the look cannot see, so that stays until a question goes well.
    for why, then in (("provider_limit", "both_failed"), ("provider_unreachable", "ready")):
        fake(ModelError(why, free=True), ModelError("key_refused", free=True))
        _ask(core, person)
        assert runner.run_once(core)
        assert later.state() == "both_failed"
        later.check_key()
        assert later.state() == then


def test_the_card_does_not_say_that_the_fallback_takes_over_when_it_cannot(
    core: Core, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    person = _with_fallback(core, maintainer)
    fake(ModelError("provider_limit", free=True), _answer("Here."))
    _ask(core, person)
    assert runner.run_once(core)
    assert Ai(core).shown() == "on_fallback"
    core.settings.save(MONTH, "1", "person:maintainer")  # too little for one question
    assert Ai(core).shown() == "little"


@pytest.mark.parametrize("code", ["provider_limit", "provider_unreachable"])
def test_the_card_says_what_the_last_question_found(
    core: Core, maintainer: Principal, fake: Callable[..., Fake], code: str
) -> None:
    _agent(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a")
    fake(ModelError(code, free=True), _answer("Fine again."))
    _ask(core, person)
    assert runner.run_once(core)
    line = Ai(core).status()
    assert (line.state, line.reason) == ("problem", f"settings.status.concierge.{code}")
    _ask(core, person)
    assert runner.run_once(core)
    assert Ai(core).status().reason == "settings.status.concierge.ready"


def test_too_little_left_is_not_the_same_as_all_used(core: Core, maintainer: Principal) -> None:
    _agent(core, maintainer)
    _on(core, **{MONTH: 1})
    assert Ai(core).spent() == 0
    assert Ai(core).state() == "little"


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


@pytest.fixture
def free_first(
    core: Core, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> tuple[Principal, OtherApi]:
    """A model on a machine of one's own first, and a paid one as the fallback."""
    person = _with_fallback(core, maintainer)
    own = {ADDRESS: "https://ai.example.test/v1", CENTS_IN: 0, CENTS_OUT: 0}
    for key, value in {**own, PROVIDER: "compatible", MODEL: "llama"}.items():
        core.settings.save(key, value, "person:maintainer")
    other = OtherApi("compatible")
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(other))
    return person, other


def test_from_free_to_paid_only_after_a_yes(
    core: Core, free_first: tuple[Principal, OtherApi], fake: Callable[..., Fake]
) -> None:
    person, own = free_first
    own.refuses(500)
    provider = fake(_answer("Paid."))
    assert Ai(core).status().reason == "settings.status.concierge.fallback_paid"
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert provider.sent == []
    assert _said(core, thread) == [translate("concierge.ai.error.provider_down", "en")]
    assert Ai(core).spent() == 0
    core.settings.save(FALLBACK_PAID, "yes", "person:maintainer")
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert _said(core, thread) == ["Paid."]


def test_what_costs_nothing_goes_on_after_the_limit(
    core: Core, free_first: tuple[Principal, OtherApi], fake: Callable[..., Fake]
) -> None:
    person, own = free_first
    core.settings.save(FALLBACK_PAID, "yes", "person:maintainer")
    own.refuses(500)
    fake(_answer("Paid.", cost=20_000_000))
    _ask(core, person)
    assert runner.run_once(core)
    core.settings.save(MONTH, 10, "person:maintainer")
    assert Ai(core).spent() > Ai(core).limit()
    assert Ai(core).state() == "ready"
    own.says("Free.")
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert _said(core, thread) == ["Free."]


def test_a_case_waits_when_not_even_one_request_fits(core: Core, maintainer: Principal) -> None:
    _with_fallback(core, maintainer, **{MONTH: 5, PROVIDER: "openai", MODEL: "made-up"})
    ai = Ai(core)
    most = ai.port.most(ai.choice(), 0)  # of a model without a known price
    assert ai_module.LOOK_ROOM < ai.room_alone() < most
    for name, fits in (("made-up", False), ("gpt-6.2-sol", True)):
        core.settings.save(MODEL, name, "person:maintainer")
        with core.store.unit() as conn:
            assert ai._free(conn, ai.now(), ai.choice()) is fits


def test_a_case_is_looked_at_again_when_only_the_fallback_did_not_fit(
    core: Core,
    maintainer: Principal,
    free_first: tuple[Principal, OtherApi],
    fake: Callable[..., Fake],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The free model is down for a moment, and the paid one is too dear for this month."""
    file = tmp_path / "openai-key"
    file.write_text("made-up-key")
    file.chmod(0o600)
    monkeypatch.setenv("MVD_AI_OPENAI_KEY_FILE", str(file))
    for right in (CASES, "concierge.case.note"):
        _on_role(core, maintainer, right)
    _, own = free_first
    key = {ALONE: "asks", FALLBACK_PAID: "yes", MONTH: 5}
    more = {FALLBACK: "openai", FALLBACK_MODEL: "made-up"}
    for name, value in {**key, **more}.items():
        core.settings.save(name, value, "person:maintainer")
    provider = fake()
    case = _case(core)
    own.refuses(500)
    assert runner.run_once(core, _later(core))
    assert _notes(core, case) == []
    own.says("It is up again.")
    assert runner.run_once(core, _later(core))
    assert _notes(core, case) == ["It is up again."]
    assert provider.sent == []


def test_what_costs_nothing_takes_no_share_of_the_day(
    core: Core, free_first: tuple[Principal, OtherApi]
) -> None:
    ai = Ai(core)
    _spent(core, _case(core), 50, ai.now())
    with core.store.unit() as conn:
        assert ai._free(conn, ai.now(), ai.choice())


@pytest.mark.parametrize("content", [None, ""])
def test_a_key_file_that_is_gone_is_said_and_asks_nobody(
    core: Core,
    maintainer: Principal,
    fake: Callable[..., Fake],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    content: str | None,
) -> None:
    file = tmp_path / "gone.key"
    if content is not None:
        file.write_text(content)
        file.chmod(0o600)
    monkeypatch.setenv("MVD_AI_OPENAI_KEY_FILE", str(file))
    openai = OtherApi("openai")
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(openai))
    person = _with_fallback(core, maintainer, **{PROVIDER: "openai", MODEL: "gpt-6.2-sol"})
    provider = fake(_answer("From the fallback."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert _said(core, thread) == ["From the fallback."]
    assert len(provider.sent) == 1
    assert Ai(core).status().reason == "settings.status.concierge.on_fallback"
    core.settings.save(FALLBACK, "off", "person:maintainer")
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert _said(core, thread) == [translate("concierge.ai.error.key_refused", "en")]
    ai = Ai(core)
    assert ai.status().reason == "settings.status.concierge.key_refused"
    ai.forget_key()
    ai.check_key()
    assert ai.state() == "key_refused"
    with pytest.raises(ModelError, match="no_key"):
        Layer(core).models("openai")
    assert openai.sent == []


def test_the_paid_fallback_keeps_to_the_share_of_the_day(
    core: Core,
    maintainer: Principal,
    free_first: tuple[Principal, OtherApi],
    fake: Callable[..., Fake],
) -> None:
    for right in (CASES, "concierge.case.note"):
        _on_role(core, maintainer, right)
    _, own = free_first
    for name, value in {ALONE: "asks", FALLBACK_PAID: "yes", MONTH: 100}.items():
        core.settings.save(name, value, "person:maintainer")
    provider = fake(_answer("Paid."))
    ai = _later(core)
    case = _case(core)
    _spent(core, case, 20, ai.now())  # of five a day
    own.refuses(500)
    assert runner.run_once(core, ai)
    assert (provider.sent, _notes(core, case)) == ([], [])
    own.says("It is up again.")
    assert runner.run_once(core, ai)
    assert _notes(core, case) == ["It is up again."]


def test_another_first_choice_ends_the_work_that_began(
    core: Core, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    _agent(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a")

    def changed() -> Any:
        core.settings.save(MODEL, model.SONNET, "person:maintainer")
        return _answer("", (CASES, {}))

    provider = fake(changed, _answer("Never."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert len(provider.sent) == 1
    assert _said(core, thread) == [translate("concierge.ai.was_stopped", "en")]


def test_another_choice_while_the_first_one_fails_ends_the_work(
    core: Core, maintainer: Principal, fake: Callable[..., Fake]
) -> None:
    person = _with_fallback(core, maintainer)

    def changed() -> Any:
        core.settings.save(MODEL, "claude-opus-5-5", "person:maintainer")
        raise ModelError("provider_down", free=True)

    provider = fake(changed, _answer("Never."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert len(provider.sent) == 1
    assert _said(core, thread) == [translate("concierge.ai.was_stopped", "en")]


def test_a_fallback_with_another_key_is_another_one(
    core: Core, maintainer: Principal, fake: Callable[..., Fake], monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _with_fallback(core, maintainer)
    about, new = Layer.about, ["old"]
    monkeypatch.setattr(
        Layer,
        "about",
        lambda self, c: about(self, c) + (new[0] if c.model == model.SONNET else ""),
    )

    def changed() -> Any:
        new[0] = "new"
        return _answer("", (CASES, {}))

    provider = fake(ModelError("provider_down", free=True), changed, _answer("Never."))
    thread = _ask(core, person)
    assert runner.run_once(core)
    assert len(provider.sent) == 2
    assert _said(core, thread) == [translate("concierge.ai.was_stopped", "en")]
