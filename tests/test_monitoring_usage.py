"""Monitor types `usage` and `usage_push`: what a provider or a script says about an AI
service, held against one threshold. The providers are stand-ins and every key is made up."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from mvd.app import build_core, monitoring_service
from mvd.core.context import Core
from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import usage
from mvd.monitoring.registry import Check, RegistryError
from mvd.monitoring.service import load_registry

KEY = "synthetic-usage-key"
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def check(provider: str = "openrouter", interval: int = 900, **settings: Any) -> Check:
    return Check("ai.usage", "ai", "usage", interval, 2, {"provider": provider, **settings})


class Providers:
    def __init__(self) -> None:
        self.answer: tuple[int, Any] = (200, {})
        self.seen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        code, body = self.answer
        if isinstance(body, Exception):
            raise body
        return httpx.Response(code, json=body, headers={"location": "https://other.test/"})


@pytest.fixture
def providers(monkeypatch: pytest.MonkeyPatch) -> Providers:
    fake = Providers()
    monkeypatch.setattr(usage, "TRANSPORT", httpx.MockTransport(fake))
    return fake


def look(item: Check, key: str | None = KEY) -> Observation:
    return usage.monitor(lambda provider: key)(item, NOW)


def budget(left: float) -> dict[str, Any]:
    return {
        "data": {
            "usage": 500,
            "limit": None,
            "limit_remaining": None,
            "effective_budget": {
                "limit_usd": 100,
                "remaining_usd": left,
                "resets_at": "2027-01-01T00:00:00Z",
            },
        }
    }


@pytest.mark.parametrize(
    ("left", "status", "text"),
    [
        (20.5, Status.HEALTHY, "79% used: 79.50 of 100 USD."),
        (20, Status.DEGRADED, "80% used: 80 of 100 USD."),
        (0.4, Status.DEGRADED, "99% used: 99.60 of 100 USD."),
        (0, Status.FAILED, "Used up, the service stops; 100% used: 100 of 100 USD."),
    ],
)
def test_openrouter_counts_the_budget_that_blocks_first(
    providers: Providers, left: float, status: Status, text: str
) -> None:
    providers.answer = (200, budget(left))
    seen = look(check())
    assert (seen.status, seen.summary_en) == (status, text)
    assert seen.facts == {"unit": "USD", "resets_at": "2027-01-01T00:00:00Z"}
    (asked,) = providers.seen
    assert str(asked.url) == "https://openrouter.ai/api/v1/key"
    assert asked.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in json.dumps(seen.to_dict())


def test_openrouter_without_a_budget_uses_the_limit_of_the_key_or_says_there_is_none(
    providers: Providers,
) -> None:
    data = {"usage": 12.5, "limit": 50, "limit_remaining": 5, "effective_budget": None}
    providers.answer = (200, {"data": data})
    assert look(check(warn_percent=95)).status is Status.HEALTHY
    assert look(check()).summary_nl == "90% gebruikt: 45 van 50 USD."
    providers.answer = (200, {"data": {**data, "limit": None, "limit_remaining": None}})
    seen = look(check())
    assert seen.status is Status.HEALTHY
    assert seen.summary_nl == (
        "Geen limiet op deze sleutel; tot nu toe 12,50 USD gebruikt; het tegoed van het account "
        "wordt niet bewaakt."
    )


def test_elevenlabs_counts_characters(providers: Providers) -> None:
    providers.answer = (
        200,
        {
            "character_count": 90_000,
            "character_limit": 100_000,
            "next_character_count_reset_unix": 1_798_761_600,
        },
    )
    seen = look(check("elevenlabs"))
    assert seen.status is Status.DEGRADED
    assert seen.summary_nl == "90% gebruikt: 90.000 van 100.000 tekens."
    assert seen.facts["resets_at"] == "2027-01-01T00:00:00Z"
    assert providers.seen[0].headers["xi-api-key"] == KEY


def test_elevenlabs_past_the_limit_only_stops_without_extra_use(providers: Providers) -> None:
    body: dict[str, Any] = {"character_count": 110, "character_limit": 100}
    providers.answer = (200, body)
    assert look(check("elevenlabs")).status is Status.FAILED
    body |= {"can_extend_character_limit": True, "max_credit_limit_extension": "unlimited"}
    assert look(check("elevenlabs")).status is Status.DEGRADED


@pytest.mark.parametrize(
    ("total", "available", "status"),
    [
        ("12.00", True, Status.HEALTHY),
        ("4.99", True, Status.DEGRADED),
        ("0.00", False, Status.FAILED),
    ],
)
def test_deepseek_warns_below_a_balance(
    providers: Providers, total: str, available: bool, status: Status
) -> None:
    providers.answer = (
        200,
        {"is_available": available, "balance_infos": [{"currency": "USD", "total_balance": total}]},
    )
    assert look(check("deepseek")).status is status


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ((401, {}), "refused"),
        ((403, {}), "refused"),
        ((302, {}), "no_answer"),
        ((500, {}), "no_answer"),
        ((200, []), "no_answer"),
        ((200, {"data": None}), "no_answer"),
        ((200, {"data": {"usage": True, "limit": None, "limit_remaining": None}}), "no_answer"),
        ((200, httpx.ConnectError(f"no route for {KEY}")), "no_answer"),
    ],
)
def test_an_answer_that_cannot_be_used_is_unknown_and_never_holds_the_key(
    providers: Providers, answer: tuple[int, Any], error: str
) -> None:
    providers.answer = answer
    seen = look(check())
    assert (seen.status, seen.facts) == (Status.UNKNOWN, {"error": error})
    assert len(providers.seen) == 1  # a redirect is not followed with the key
    assert KEY not in json.dumps(seen.to_dict())


@pytest.mark.parametrize(
    "item",
    [
        check("other"),
        check(warn_percent=0),
        check(warn_percent=101),
        check(minimum=5),
        check("deepseek", warn_percent=80),
        check("deepseek", minimum=-1),
        check(key="x"),
        check(interval=60),
    ],
)
def test_wrong_settings_are_refused(item: Check) -> None:
    with pytest.raises(ValueError, match=r"^check ai\.usage: "):
        usage.validate(item)


# -- in the app --------------------------------------------------------------------------------

REGISTRY = """
[[system]]
id = "ai"
kind = "external"

[[check]]
id = "ai.usage"
system = "ai"
type = "usage"
provider = "openrouter"

[[check]]
id = "ai.agent"
system = "ai"
type = "usage_push"
warn_percent = 70
interval_seconds = 3600
"""


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    (tmp_path / "monitoring.toml").write_text(REGISTRY)
    (tmp_path / "key").write_text(KEY + "\n")
    built = build_core(
        tmp_path / "data",
        monitoring_registry=tmp_path / "monitoring.toml",
        environ={"MVD_AI_OPENROUTER_KEY_FILE": str(tmp_path / "key")},
    )
    yield built
    built.store.close()


def test_the_key_comes_from_settings(core: Core, providers: Providers, tmp_path: Path) -> None:
    providers.answer = (200, budget(50))
    service = monitoring_service(core, tmp_path / "monitoring.toml")
    (measured,) = service.measure("ai.usage").measured
    assert measured.observation.status is Status.HEALTHY
    assert providers.seen[0].headers["authorization"] == f"Bearer {KEY}"
    checks = service.status()["tree"][0]["checks"]
    assert {c["id"]: c["target"] for c in checks} == {"ai.usage": "OpenRouter", "ai.agent": None}
    line = next(t for t in service.setup() if t.topic == "ai")
    assert (line.state, line.values) == ("works", {"count": "1"})


def test_without_a_key_the_line_says_where_to_put_it(tmp_path: Path, providers: Providers) -> None:
    (tmp_path / "monitoring.toml").write_text(REGISTRY)
    core = build_core(tmp_path / "data", environ={})
    service = monitoring_service(core, tmp_path / "monitoring.toml")
    seen = service.measure("ai.usage").measured[0].observation
    state = next(t for t in service.setup() if t.topic == "ai").state
    core.store.close()
    assert (seen.status, seen.facts) == (Status.UNKNOWN, {"error": "no_key"})
    assert state == "not_used"
    assert providers.seen == []


@pytest.mark.parametrize(
    ("metrics", "said", "status"),
    [
        ({"used": 69, "limit": 100}, Status.HEALTHY, Status.HEALTHY),
        ({"used": 70, "limit": 100}, Status.HEALTHY, Status.DEGRADED),
        ({"used": 100, "limit": 100}, Status.HEALTHY, Status.FAILED),
        ({"used": 5, "limit": 0}, Status.HEALTHY, Status.HEALTHY),  # no limit
        ({"used": 1e308, "limit": 1e-9}, Status.HEALTHY, Status.FAILED),
        ({"used": 1, "limit": 100}, Status.FAILED, Status.FAILED),  # worse is believed
        ({}, Status.DEGRADED, Status.DEGRADED),
    ],
)
def test_a_script_reports_the_numbers_and_mvd_holds_the_threshold(
    core: Core, tmp_path: Path, metrics: dict[str, float], said: Status, status: Status
) -> None:
    service = monitoring_service(core, tmp_path / "monitoring.toml")
    report = Observation(
        resource_id="ai",
        source="usage-script",
        observed_at=datetime.now(UTC) - timedelta(seconds=1),
        fresh_for_seconds=3600,
        status=said,
        summary_en="Usage of the week",
        summary_nl="Verbruik van de week",
        metrics=metrics,
    )
    with core.store.atomic():
        _, outcome = service.record("ai.agent", report.to_dict())
    assert outcome.observation.status is status


def test_the_registry_refuses_a_wrong_threshold_for_a_report(tmp_path: Path) -> None:
    path = tmp_path / "monitoring.toml"
    path.write_text(REGISTRY.replace("warn_percent = 70", "warn_percent = 700"))
    with pytest.raises(RegistryError, match="warn_percent"):
        load_registry(path)
