"""Monitor type `github`: the whole way from the registry through the GitHub App to one line
on the status page. GitHub is a stand-in, the key is made here, every name is synthetic."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from mvd.app import build_core, monitoring_service
from mvd.core.context import Core
from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import repository
from mvd.monitoring.registry import Check
from mvd.security import github

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
TOKEN = "ghs_synthetic-watch-token"
SHA = "a" * 40
REGISTRY = """
[[system]]
id = "repo-app"
kind = "external"

[[check]]
id = "repo-app.github"
system = "repo-app"
type = "github"
interval_seconds = 900
repository = "Acme/App"
"""


def run_of(workflow: int, conclusion: str, day: int) -> dict[str, Any]:
    return {
        "workflow_id": workflow,
        "conclusion": conclusion,
        "created_at": f"2026-12-{day:02d}T12:00:00Z",
    }


def pull(number: int, idle: timedelta) -> dict[str, Any]:
    at = (datetime.now(UTC) - idle).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"number": number, "updated_at": at, "head": {"sha": SHA}}


@dataclass
class FakeGithub:
    holds: dict[str, str] = field(default_factory=lambda: dict(github._WATCH))
    workflows: list[dict[str, Any]] = field(
        default_factory=lambda: [{"id": 1, "state": "active"}, {"id": 2, "state": "active"}]
    )
    runs: list[dict[str, Any]] = field(default_factory=lambda: [run_of(1, "success", 1)])
    pulls: list[dict[str, Any]] = field(default_factory=list)
    mergeable: bool | None = True
    checks: list[str | None] = field(default_factory=lambda: ["success", None])
    dependencies: Any = field(default_factory=lambda: (200, []))
    secrets: Any = field(default_factory=lambda: (200, []))
    broken: dict[str, Any] = field(default_factory=dict)
    asked: dict[str, Any] = field(default_factory=dict)
    seen: list[tuple[str, str]] = field(default_factory=list)
    queries: dict[str, dict[str, str]] = field(default_factory=dict)

    def finished(self, workflow: int) -> list[dict[str, Any]]:
        return [r for r in self.runs if r["workflow_id"] == workflow]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.seen.append((request.method, path))
        bearer = request.headers["authorization"].removeprefix("Bearer ")
        if path == "/repos/acme/app/installation":
            return httpx.Response(200, json={"id": 7, "permissions": self.holds})
        if path == "/app/installations/7/access_tokens":
            self.asked = json.loads(request.content)
            ends = datetime.now(UTC) + timedelta(hours=1)
            return httpx.Response(
                201,
                json={
                    "token": TOKEN,
                    "expires_at": ends.isoformat(),
                    "permissions": self.asked["permissions"],
                    "repository_selection": "selected",
                    "repositories": [{"full_name": "Acme/App"}],
                },
            )
        assert bearer == TOKEN, path
        if (request.method, path) == ("DELETE", "/installation/token"):
            return httpx.Response(204)
        assert request.method == "GET"
        below = path.removeprefix("/repos/acme/app")
        self.queries[below] = dict(request.url.params)
        if below in self.broken:
            code, body = self.broken[below]
            return httpx.Response(code, json=body)
        code, answer = {
            "": (200, {"default_branch": "main"}),
            "/actions/workflows": (200, {"workflows": self.workflows}),
            "/actions/workflows/1/runs": (200, {"workflow_runs": self.finished(1)}),
            "/actions/workflows/2/runs": (200, {"workflow_runs": self.finished(2)}),
            "/pulls": (200, self.pulls),
            f"/commits/{SHA}/check-runs": (
                200,
                {"check_runs": [{"conclusion": c} for c in self.checks]},
            ),
            "/dependabot/alerts": self.dependencies,
            "/secret-scanning/alerts": self.secrets,
        }.get(below, (200, {"mergeable": self.mergeable}))
        return httpx.Response(code, json=answer)


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> FakeGithub:
    fake = FakeGithub()
    monkeypatch.setattr(github, "TRANSPORT", httpx.MockTransport(fake))
    return fake


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    key = tmp_path / "app-key.pem"
    key.write_bytes(
        KEY.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key.chmod(0o600)
    (tmp_path / "monitoring.toml").write_text(REGISTRY)
    built = build_core(
        tmp_path / "data",
        monitoring_registry=tmp_path / "monitoring.toml",
        environ={"MVD_GITHUB_APP_ID": "12345", "MVD_GITHUB_APP_KEY_FILE": str(key)},
    )
    yield built
    built.store.close()


def look(core: Core, tmp_path: Path) -> Observation:
    """What ``mvd monitoring run`` measures."""
    batch = monitoring_service(core, tmp_path / "monitoring.toml").measure()
    assert [m.check.id for m in batch.measured] == ["repo-app.github"]
    return batch.measured[0].observation


def test_the_types_stay_slow_with_the_connections_of_the_app(core: Core, tmp_path: Path) -> None:
    pull = monitoring_service(core, tmp_path / "monitoring.toml")._pull()
    assert {name for name, kind in pull.items() if kind.slow} == {"site", "github", "usage"}


def test_a_quiet_repository_is_healthy_and_the_token_reads_no_code_and_ends(
    core: Core, hub: FakeGithub, tmp_path: Path
) -> None:
    seen = look(core, tmp_path)
    assert (seen.status, seen.summary_en) == (
        Status.HEALTHY,
        "The main branch builds, nothing is waiting.",
    )
    assert seen.facts == {"secret_alerts": "none", "dependency_alerts": "none"}
    assert hub.asked["repositories"] == ["app"]
    assert set(hub.asked["permissions"].values()) == {"read"}
    assert "contents" not in hub.asked["permissions"]
    assert hub.seen[-1] == ("DELETE", "/installation/token")
    assert hub.queries["/actions/workflows/1/runs"]["branch"] == "main"
    assert TOKEN not in json.dumps(seen.to_dict())


def test_the_last_finished_run_of_each_active_workflow_decides(
    core: Core, hub: FakeGithub, tmp_path: Path
) -> None:
    # Newest first: a cancelled run says nothing, so the failure before it still counts.
    hub.runs = [
        run_of(1, "skipped", 5),
        run_of(1, "cancelled", 4),
        run_of(1, "failure", 3),
        run_of(1, "success", 2),
    ]
    seen = look(core, tmp_path)
    assert (seen.status, seen.summary_nl) == (
        Status.FAILED,
        "De laatste build van de hoofdtak is mislukt.",
    )
    hub.runs = [run_of(1, "success", 4), run_of(1, "failure", 3)]
    assert look(core, tmp_path).status is Status.HEALTHY
    # A workflow that was turned off does not keep the branch red.
    hub.runs = [run_of(2, "failure", 3), run_of(1, "success", 2)]
    hub.workflows[1]["state"] = "disabled_manually"
    assert look(core, tmp_path).status is Status.HEALTHY


def test_only_a_pull_request_that_is_left_alone_counts(
    core: Core, hub: FakeGithub, tmp_path: Path
) -> None:
    hub.checks = ["success", "failure"]
    hub.pulls = [pull(1, timedelta(hours=2))]
    assert look(core, tmp_path).status is Status.HEALTHY
    assert ("GET", "/repos/acme/app/pulls/1") not in hub.seen
    hub.pulls = [pull(2, timedelta(days=30)), pull(1, timedelta(days=2))]
    seen = look(core, tmp_path)
    assert seen.status is Status.DEGRADED
    assert (
        seen.summary_en
        == "1 pull request with a failing check; 1 pull request untouched for 14 days."
    )
    hub.mergeable = False
    hub.pulls = [pull(1, timedelta(days=2)), pull(3, timedelta(days=2))]
    assert look(core, tmp_path).summary_nl == "2 pull requests met een conflict."
    # GitHub is still working out whether it conflicts, and its checks pass.
    hub.mergeable, hub.checks = None, ["success"]
    assert look(core, tmp_path).status is Status.HEALTHY


def test_a_run_looks_at_a_limited_number_of_pull_requests(
    core: Core, hub: FakeGithub, tmp_path: Path
) -> None:
    hub.pulls = [pull(n, timedelta(days=2)) for n in range(1, 24)]
    seen = look(core, tmp_path)
    assert seen.metrics["pull_requests_open"] == 23
    assert seen.metrics["pull_requests_not_looked_at"] == 3
    assert "3 more not looked at" in seen.summary_en


def test_alerts_show_as_open_or_not_and_never_which(
    core: Core, hub: FakeGithub, tmp_path: Path
) -> None:
    hub.dependencies = (200, [{"number": 5, "dependency": {"package": {"name": "leaky-pkg"}}}])
    seen = look(core, tmp_path)
    assert (seen.status, seen.summary_en) == (
        Status.DEGRADED,
        "An alert about a vulnerable dependency is open.",
    )
    hub.secrets = (200, [{"number": 6, "secret": "synthetic-leak"}])
    seen = look(core, tmp_path)
    assert seen.status is Status.FAILED
    written = json.dumps(seen.to_dict())
    assert "leaky-pkg" not in written
    assert "synthetic-leak" not in written


def test_alerts_that_are_off_or_not_allowed_are_named_and_change_nothing_else(
    core: Core, hub: FakeGithub, tmp_path: Path
) -> None:
    hub.dependencies = (403, {"message": "Dependabot alerts are disabled for this repository."})
    del hub.holds["secret_scanning_alerts"]
    seen = look(core, tmp_path)
    assert seen.status is Status.HEALTHY
    assert seen.facts == {"secret_alerts": "no_access", "dependency_alerts": "off"}
    assert "the App may not read alerts about secrets; alerts about dep" in seen.summary_en
    assert ("GET", "/repos/acme/app/secret-scanning/alerts") not in hub.seen


@pytest.mark.parametrize(
    ("path", "answer"),
    [
        ("/actions/workflows/1/runs", (500, {})),
        ("/pulls", (403, {"message": "rate limit"})),
        ("/actions/workflows/1/runs", (200, {"unexpected": True})),
        ("/pulls", (200, [{"number": 1}])),
        ("", (200, None)),
        ("/dependabot/alerts", (500, {})),
        ("/secret-scanning/alerts", (403, {"message": "You have exceeded a rate limit"})),
        ("/dependabot/alerts", (429, {"message": "slow down"})),
    ],
)
def test_an_answer_that_cannot_be_used_is_unknown_never_healthy(
    core: Core, hub: FakeGithub, tmp_path: Path, path: str, answer: Any
) -> None:
    hub.broken[path] = answer
    seen = look(core, tmp_path)
    assert (seen.status, seen.summary_en) == (Status.UNKNOWN, repository.NO_ANSWER[0])
    assert hub.seen[-1] == ("DELETE", "/installation/token")


def test_an_app_that_may_not_read_builds_says_so(
    core: Core, hub: FakeGithub, tmp_path: Path
) -> None:
    del hub.holds["actions"]
    seen = look(core, tmp_path)
    assert (seen.status, seen.facts) == (Status.UNKNOWN, {"error": "github_no_permission"})
    assert ("POST", "/app/installations/7/access_tokens") not in hub.seen


def test_without_the_app_the_line_says_what_to_do(tmp_path: Path, hub: FakeGithub) -> None:
    (tmp_path / "monitoring.toml").write_text(REGISTRY)
    core = build_core(tmp_path / "data", environ={})
    seen = look(core, tmp_path)
    core.store.close()
    assert seen.status is Status.UNKNOWN
    assert "Settings, GitHub" in seen.summary_en
    assert hub.seen == []


def test_a_repository_without_builds_is_not_called_working(
    core: Core, hub: FakeGithub, tmp_path: Path
) -> None:
    hub.runs = []
    assert "the main branch has no builds" in look(core, tmp_path).summary_en


def test_the_status_page_gets_the_name_and_a_link(core: Core, tmp_path: Path) -> None:
    (row,) = monitoring_service(core, tmp_path / "monitoring.toml").status()["tree"][0]["checks"]
    assert (row["target"], row["link"]) == ("Acme/App", "https://github.com/Acme/App")


def check(**settings: Any) -> Check:
    interval = settings.pop("interval_seconds", 900)
    return Check("r.github", "r", "github", interval, 2, settings)


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"repository": "acme"},
        {"repository": "acme/.."},
        {"repository": "acme/app.git"},
        {"repository": "acme/app/pulls"},
        {"repository": "acme/app?x=1"},
        {"repository": "acme/app\n"},
        {"repository": "acme/app", "token": "x"},
        {"repository": "acme/app", "stale_days": 1},
        {"repository": "acme/app", "interval_seconds": 60},
    ],
)
def test_wrong_settings_are_refused(settings: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"^check r\.github: "):
        repository.validate(check(**settings))


def test_a_look_that_takes_too_long_is_unknown(
    core: Core, hub: FakeGithub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks = iter(range(0, 10_000, 5))
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks))
    seen = look(core, tmp_path)
    assert (seen.status, seen.facts) == (Status.UNKNOWN, {"error": "github_slow"})
    assert hub.seen[-1] == ("DELETE", "/installation/token")


def test_nobody_can_ask_for_the_watch_token() -> None:
    assert "watch" not in github.LEVELS
    assert "watch" not in github.ACTION_OF
