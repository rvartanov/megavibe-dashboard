"""The key of the AI at the Concierge is checked with the provider when it is new."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from test_concierge_ai import (
    _agent,
    _answer,
    _ask,
    _on,
    _person,
    _said,
    client,
    core,
    fake,
    maintainer,
)

from mvd.ai import claude as model
from mvd.concierge import runner
from mvd.concierge.ai import ANTHROPIC, MODEL, PROVIDER, SETTINGS, Ai
from mvd.core.aiport import ModelError
from mvd.core.context import Core
from mvd.core.i18n import translate
from mvd.core.identity import Principal

__all__ = ["client", "core", "fake", "maintainer"]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (200, ""),
        (401, "key_refused"),
        (403, "key_refused"),
        (404, "model_missing"),
        (429, "provider_busy"),
        (500, "provider_down"),
    ],
)
def test_what_the_provider_says(monkeypatch: pytest.MonkeyPatch, status: int, code: str) -> None:
    seen: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        about = {"type": "model", "id": model.OPUS, "display_name": "O", "created_at": "2026-01-01"}
        return httpx2.Response(status, json=about if status == 200 else {"error": {}})

    monkeypatch.setattr(model, "TRANSPORT", httpx2.MockTransport(answer))
    assert model.check("made-up-key", model.OPUS) == code
    [request] = seen
    assert (request.method, str(request.url)) == (
        "GET",
        f"{model.ADDRESS}/v1/models/{model.OPUS}",
    )
    assert request.headers["authorization"] == "Bearer made-up-key"


def test_no_connection_is_no_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    def gone(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route")

    monkeypatch.setattr(model, "TRANSPORT", httpx2.MockTransport(gone))
    assert model.check("made-up-key", model.OPUS) == "provider_unreachable"


@pytest.fixture
def says(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], list[str]]:
    """What the provider answers, one after another, and the models it was asked about."""
    codes: list[str] = []
    asked: list[str] = []

    def check(key: str, name: str) -> str:
        assert key
        asked.append(name)
        return codes.pop(0)

    monkeypatch.setattr(model, "check", check)
    return codes, asked


def test_a_wrong_key_shows_at_once_and_is_asked_once(
    core: Core, maintainer: Principal, says: tuple[list[str], list[str]]
) -> None:
    codes, asked = says
    runner.check_key(core)
    assert asked == []  # off: nothing leaves MVD
    _agent(core, maintainer)
    _on(core)
    Ai(core).stop()
    runner.check_key(core)
    assert asked == []  # nor while it is stopped
    Ai(core).resume()
    codes += ["key_refused", "model_missing", ""]
    runner.check_key(core)
    runner.check_key(core)
    assert asked == [model.OPUS]
    ai = Ai(core)
    assert ai.state() == "key_refused"
    line = ai.status()
    assert (line.state, line.reason) == ("problem", "settings.status.concierge.key_refused")
    # Another model, or a new start of the server, asks again.
    _on(core, **{MODEL: model.SONNET})
    assert ai.state() == "ready"
    runner.check_key(core)
    assert (asked, ai.state()) == ([model.OPUS, model.SONNET], "model_missing")
    runner.begin(core)
    runner.check_key(core)
    assert (len(asked), ai.state()) == (3, "ready")


def test_without_a_clear_answer_it_asks_again_later(
    core: Core, maintainer: Principal, says: tuple[list[str], list[str]]
) -> None:
    codes, asked = says
    _agent(core, maintainer)
    _on(core)
    codes += ["provider_unreachable", ""]
    now = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    Ai(core, now=lambda: now).check_key()
    assert Ai(core).state() == "ready"  # it may well work
    Ai(core, now=lambda: now + timedelta(minutes=4)).check_key()
    assert len(asked) == 1
    Ai(core, now=lambda: now + timedelta(minutes=6)).check_key()
    assert len(asked) == 2


def test_a_key_that_ends_later_shows_too(
    core: Core, maintainer: Principal, fake: Callable[..., Any]
) -> None:
    _agent(core, maintainer)
    _on(core)
    person = _person(core, maintainer, "person-a")
    fake(ModelError("key_refused", free=True), _answer("All is well."))
    _ask(core, person)
    runner.run_once(core)
    assert Ai(core).state() == "key_refused"
    _ask(core, person)
    runner.run_once(core)
    assert Ai(core).state() == "ready"


def test_an_old_request_says_nothing_about_a_new_key(core: Core, maintainer: Principal) -> None:
    _agent(core, maintainer)
    _on(core)
    old = Ai(core).ready()
    assert old is not None
    _on(core, **{MODEL: model.SONNET})
    Ai(core).key_said(old.about, "key_refused")
    assert Ai(core).state() == "ready"


def test_little_is_needed_to_begin(client: TestClient) -> None:
    shown = [s for s in SETTINGS if s.only in ("", ANTHROPIC) and s.unless != ANTHROPIC]
    first = [s.key.rpartition(".")[2] for s in shown if not s.more]
    assert first == ["provider", "anthropic_key", "model", "level"]


@pytest.mark.parametrize("ends", ["answer", "refused"])
def test_turned_off_while_it_works(
    core: Core, maintainer: Principal, fake: Callable[..., Any], ends: str
) -> None:
    _agent(core, maintainer)
    _on(core)

    def off() -> Any:
        core.settings.save(PROVIDER, "off", "person:maintainer")
        if ends == "refused":
            raise ModelError("key_refused", free=True)
        return _answer("All is well.")

    fake(off)
    thread = _ask(core, _person(core, maintainer, "person-a"))
    runner.run_once(core)
    why = "concierge.ai.was_stopped" if ends == "answer" else "concierge.ai.error.key_refused"
    assert _said(core, thread) == [translate(why, "en")]
    # What the provider said about the key is known when it is on again.
    _on(core)
    assert Ai(core).state() == ("ready" if ends == "answer" else "key_refused")


def test_turned_off_while_the_key_is_checked(
    core: Core, maintainer: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    def check(key: str, name: str) -> str:
        core.settings.save(PROVIDER, "off", "person:maintainer")
        return "key_refused"

    monkeypatch.setattr(model, "check", check)
    _agent(core, maintainer)
    _on(core)
    runner.check_key(core)
    assert Ai(core).state() == "off"
    _on(core)
    assert Ai(core).state() == "key_refused"


def test_an_earlier_answer_is_counted_once(
    core: Core, maintainer: Principal, fake: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    aside: list[int] = []
    set_aside = Ai.set_aside

    def seen(self: Ai, job: Any, most: int) -> Any:
        aside.append(most)
        return set_aside(self, job, most)

    monkeypatch.setattr(Ai, "set_aside", seen)
    _agent(core, maintainer)
    _on(core)
    long = "x" * 60_000
    fake(_answer("", ("no_such_tool", {"text": long})), _answer("Done."))
    _ask(core, _person(core, maintainer, "person-a"))
    runner.run_once(core)
    more = aside[1] - aside[0]
    once = model.most(model.OPUS, 60_000) - model.most(model.OPUS, 0)
    assert once <= more < once * 1.2
