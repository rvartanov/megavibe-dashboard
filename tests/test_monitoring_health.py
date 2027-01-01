"""The `http` monitor type reading the health answer of an app. Synthetic data only."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import health, http, net
from mvd.monitoring.registry import Check

T0 = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def ask(
    monkeypatch: pytest.MonkeyPatch, body: Any, code: int = 200, **settings: object
) -> Observation:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    monkeypatch.setattr(
        net, "get", lambda *a, max_bytes, **k: net.Response(code, body=raw[:max_bytes])
    )
    settings = {"url": "https://app.example.test/health", "health": True, **settings}
    return http.run(Check("app.health", "app", "http", 60, 1, settings), T0)


@pytest.mark.parametrize(
    ("word", "code", "expected"),
    [
        ("pass", 200, Status.HEALTHY),
        ("ok", 200, Status.HEALTHY),
        ("WARN", 200, Status.DEGRADED),
        ("warning", 200, Status.DEGRADED),
        ("degraded", 200, Status.DEGRADED),
        ("fail", 503, Status.FAILED),
        ("down", 200, Status.FAILED),
        ("pass", 503, Status.FAILED),  # the code still has to be the expected one
        ("warn", 500, Status.FAILED),
    ],
)
def test_the_word_of_the_app(
    monkeypatch: pytest.MonkeyPatch, word: str, code: int, expected: Status
) -> None:
    assert ask(monkeypatch, {"status": word}, code).status is expected


def test_the_incident_names_the_parts_the_worst_first(monkeypatch: pytest.MonkeyPatch) -> None:
    body = {
        "status": "fail",
        "checks": {
            "web": [{"status": "pass", "output": "not shown"}],
            "backup": [{"status": "pass"}, {"status": "warn", "output": "3 days old"}],
            "database": {"status": "fail"},
        },
    }
    obs = ask(monkeypatch, body, 503)
    assert obs.status is Status.FAILED
    assert obs.summary_en == "The app reports a failure: database, backup (3 days old)"
    assert obs.summary_nl == "De app meldt een storing: database, backup (3 days old)"
    assert obs.facts == {"status_code": 503, "health": "failed"}


def test_texts_are_untrusted(monkeypatch: pytest.MonkeyPatch) -> None:
    checks: dict[str, Any] = {
        f"part {i}\r\nSubject: x\u202e": [{"status": "warn", "output": "a\n\tb " + "z" * 9000}]
        for i in range(9)
    }
    obs = ask(monkeypatch, {"status": "warn", "checks": checks})
    assert obs.status is Status.DEGRADED
    assert len(obs.summary_en) <= 500
    assert obs.summary_en.endswith("…) +6")
    assert "part 0 Subject: x (a b zzz" in obs.summary_en


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"ok",
        b"\xff\xfe",
        b"[" * 100_000,
        [],
        "pass",
        {},
        {"status": True},
        {"status": "fine"},
        {"status": ["pass"]},
        {"status": "pass", "checks": []},
        {"status": "pass", "checks": None},
        {"status": "pass", "checks": {"a": []}},
        {"status": "pass", "checks": {"a": ["fail"]}},
        {"status": "pass", "checks": {"a": [{"status": "odd"}]}},
        {"status": "pass", "checks": {str(i): [{"status": "pass"}] for i in range(101)}},
    ],
)
def test_a_wrong_shape_is_unknown(monkeypatch: pytest.MonkeyPatch, body: Any) -> None:
    obs = ask(monkeypatch, body)
    assert obs.status is Status.UNKNOWN
    assert "health" not in obs.facts
    assert ask(monkeypatch, body, 502).status is Status.FAILED  # a proxy's page: it is down


def test_a_text_that_is_not_a_text_is_left_out() -> None:
    told = health.read(b'{"status":"warn","checks":{"a":[{"status":"warn","output":{"b":1}}]}}')
    assert told.described() == "a"


def test_contains_and_slow_still_count(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ask(monkeypatch, {"status": "pass"}, contains="absent").status is Status.FAILED
    assert ask(monkeypatch, {"status": "pass"}, slow_ms=-1).status is Status.DEGRADED


def test_without_the_option_the_answer_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ask(monkeypatch, {"status": "fail"}, health=False).status is Status.HEALTHY


def test_the_option_is_a_flag() -> None:
    settings: dict[str, object] = {"url": "https://app.example.test/health", "health": "yes"}
    with pytest.raises(ValueError, match="health"):
        http.validate(Check("app.health", "app", "http", 60, 1, settings))
