"""Monitor type `github`: the whole way from the registry through the GitHub App to one line
on the status page. GitHub is a stand-in, the key is made here, every name is synthetic."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from mvd import monitoring
from mvd.app import MONITORING, _watch_repository, build_core, create_app, monitoring_service
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import repository
from mvd.monitoring.registry import Check
from mvd.security import github

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
TOKEN = "ghs_synthetic-watch-token"
SHA = "a" * 40
HAND = "workflow_dispatch"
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


def run_of(workflow: int, conclusion: str, day: int, event: str = "push") -> dict[str, Any]:
    return {
        "event": event,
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

    def finished(self, workflow: int, event: str | None) -> list[dict[str, Any]]:
        return [r for r in self.runs if (r["workflow_id"], r["event"]) == (workflow, event)]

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
        event = request.url.params.get("event")
        code, answer = {
            "": (200, {"default_branch": "main"}),
            "/actions/workflows": (200, {"workflows": self.workflows}),
            "/actions/workflows/1/runs": (200, {"workflow_runs": self.finished(1, event)}),
            "/actions/workflows/2/runs": (200, {"workflow_runs": self.finished(2, event)}),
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


@pytest.mark.parametrize(
    ("runs", "status"),
    [
        ([("success", 5, HAND), ("failure", 3, "push")], Status.HEALTHY),
        ([("failure", 5, HAND), ("success", 3, "push")], Status.FAILED),
        # The newest one decides, whichever kind it is.
        ([("success", 3, HAND), ("failure", 5, "push")], Status.FAILED),
        ([("failure", 3, HAND), ("success", 5, "push")], Status.HEALTHY),
        # A cancelled one says nothing: the one before it counts, of either kind.
        ([("cancelled", 5, HAND), ("failure", 3, "push")], Status.FAILED),
        ([("cancelled", 5, HAND), ("success", 4, HAND), ("failure", 3, "push")], Status.HEALTHY),
        # A schedule and a pull request stay out, and so does what only runs by hand.
        ([("success", 5, "schedule"), ("failure", 3, "push")], Status.FAILED),
        ([("failure", 5, "pull_request"), ("success", 3, "push")], Status.HEALTHY),
        ([("failure", 5, HAND)], Status.HEALTHY),
    ],
)
def test_a_run_started_by_hand_counts_for_what_runs_on_a_push(
    core: Core,
    hub: FakeGithub,
    tmp_path: Path,
    runs: list[tuple[str, int, str]],
    status: Status,
) -> None:
    hub.runs = [run_of(1, conclusion, day, event) for conclusion, day, event in runs]
    assert look(core, tmp_path).status is status
    assert hub.queries["/actions/workflows/1/runs"]["branch"] == "main"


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


KNOWN, OTHER = "GHSA-aaaa-bbbb-cccc", "GHSA-dddd-eeee-ffff"


def advisory(number: int, ghsa: str) -> dict[str, Any]:
    return {
        "number": number,
        "dependency": {"package": {"name": "example-lib"}},
        "security_advisory": {"ghsa_id": ghsa},
        "security_vulnerability": {"severity": "medium"},
    }


def look_accepting(core: Core, until: date, now: datetime) -> Observation:
    kind = repository.monitor(partial(_watch_repository, core))
    return kind(check(repository="acme/app", accepted_alerts=[f"{KNOWN} {until}"]), now)


def test_an_accepted_alert_counts_again_from_its_day_and_another_always(
    core: Core, hub: FakeGithub
) -> None:
    now = datetime.now(UTC)
    tomorrow = now.date() + timedelta(days=1)
    hub.dependencies = (200, [advisory(5, KNOWN)])
    seen = look_accepting(core, tomorrow, now)
    assert (seen.status, seen.facts["dependency_alerts"]) == (Status.HEALTHY, "accepted")
    assert "accepted for now" in seen.summary_en
    assert KNOWN not in json.dumps(seen.to_dict())
    assert look_accepting(core, now.date(), now).status is Status.DEGRADED
    hub.dependencies = (200, [advisory(6, OTHER), advisory(5, KNOWN)])
    assert look_accepting(core, tomorrow, now).status is Status.DEGRADED
    taken = check(repository="acme/app", accepted_alerts=[f"{KNOWN} {tomorrow}"])
    listed = repository.open_alerts(partial(_watch_repository, core), taken)
    until = {a["advisory"]: a["accepted_until"] for a in listed["dependencies"]["alerts"]}
    assert until == {KNOWN: tomorrow.isoformat(), OTHER: None}
    # A full page may have another one behind it.
    hub.dependencies = (200, [advisory(n, KNOWN) for n in range(100)])
    assert look_accepting(core, tomorrow, now).status is Status.DEGRADED


@pytest.mark.parametrize("entry", [KNOWN, f"{KNOWN} soon", "example-lib 2027-02-01", 5])
def test_an_accepted_alert_needs_an_advisory_and_a_day(entry: Any) -> None:
    with pytest.raises(ValueError, match="accepted_alerts"):
        repository.validate(check(repository="acme/app", accepted_alerts=[entry]))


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


# -- which alerts, for who may see them ---------------------------------------------------


def dependency(number: int, severity: str, name: str, fixed: str | None) -> dict[str, Any]:
    return {
        "number": number,
        "html_url": "https://elsewhere.example.test/",
        "dependency": {
            "package": {"name": name, "ecosystem": "pip"},
            "manifest_path": "uv.lock",
        },
        "security_advisory": {"ghsa_id": "GHSA-aaaa-bbbb-cccc", "summary": "Reads\n too far"},
        "security_vulnerability": {
            "severity": severity,
            "vulnerable_version_range": "< 2.0",
            "first_patched_version": {"identifier": fixed} if fixed else None,
        },
    }


@pytest.fixture
def client(core: Core, hub: FakeGithub, tmp_path: Path) -> Iterator[TestClient]:
    """The app with one open problem of the repository."""
    hub.dependencies = (200, [{"number": 5}])
    now = datetime.now(UTC)
    clock = [now, now + timedelta(minutes=20)]
    settings = replace(MONITORING, registry=tmp_path / "monitoring.toml", clock=lambda: clock[0])
    service = monitoring.Service(core, settings)
    service.run()
    clock.pop(0)
    service.run()
    with TestClient(create_app(core)) as opened:
        yield opened


def reader(core: Core, *grants: dict[str, str]) -> dict[str, str]:
    who = core.identities.add(f"agent-{len(core.identities.all())}", Kind.AGENT)
    for grant in ({"pattern": "monitoring.incident.read"}, *grants):
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


READS = {"pattern": "monitoring.alert.read", "scope": "check:repo-app.github"}
ALERTS = "/api/monitoring/incidents/1/alerts"


def test_who_has_the_right_sees_which_alerts_are_open(
    core: Core, hub: FakeGithub, client: TestClient
) -> None:
    hub.dependencies = (
        200,
        [dependency(5, "medium", "calm-pkg", None), dependency(6, "critical", "leaky-pkg", "2.0")],
    )
    hub.secrets = (
        200,
        [{"number": 7, "secret": "synthetic-leak", "secret_type_display_name": "Some Token"}],
    )
    me = reader(core, READS)
    answer = client.get(ALERTS, headers=me)
    assert answer.status_code == 200
    found = answer.json()
    assert (found["allowed"], found["error"]) == (True, None)
    first, second = found["dependencies"]["alerts"]
    assert first == {
        "package": "leaky-pkg",
        "ecosystem": "pip",
        "file": "uv.lock",
        "severity": "critical",
        "summary": "Reads too far",
        "advisory": "GHSA-aaaa-bbbb-cccc",
        "affected": "< 2.0",
        "fixed_in": "2.0",
        "accepted_until": None,
        "link": "https://github.com/Acme/App/security/dependabot/6",
    }
    assert (second["package"], second["fixed_in"]) == ("calm-pkg", None)
    (secret,) = found["secrets"]["alerts"]
    assert secret == {
        "name": "Some Token",
        "link": "https://github.com/Acme/App/security/secret-scanning/7",
    }
    assert "synthetic-leak" not in answer.text
    assert hub.queries["/secret-scanning/alerts"]["hide_secret"] == "true"
    assert hub.seen[-1] == ("DELETE", "/installation/token")
    # The page also has the plain address of the repository.
    row = client.get("/api/monitoring/incidents/1", headers=me).json()
    assert row["link"] == "https://github.com/Acme/App"


@pytest.mark.parametrize(
    "grant",
    [
        None,
        {"pattern": "monitoring.alert.read", "scope": "check:repo-other.github"},
        {"pattern": "security.github.read", "scope": "github:acme/app"},
        {"pattern": "*.read"},
        {**READS, "mode": "approve"},
    ],
)
def test_nobody_else_learns_which_and_github_is_not_asked(
    core: Core, hub: FakeGithub, client: TestClient, grant: dict[str, str] | None
) -> None:
    hub.seen.clear()
    answer = client.get(ALERTS, headers=reader(core, *([grant] if grant else [])))
    assert (answer.status_code, answer.json()) == (200, {"allowed": False})
    assert hub.seen == []


def test_the_right_on_alerts_does_not_replace_the_right_on_problems(
    core: Core, client: TestClient
) -> None:
    who = core.identities.add("agent-x", Kind.AGENT)
    core.permissions.grant(who, by=who, bootstrap=True, **READS)
    me = {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}
    assert client.get(ALERTS, headers=me).status_code == 403


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ((500, {}), "GitHub gave no usable answer."),
        ((200, [{"number": 5}]), "GitHub gave no usable answer."),
        ((200, ["text"]), "GitHub gave no usable answer."),
    ],
)
def test_an_answer_that_cannot_be_read_says_so(
    core: Core, hub: FakeGithub, client: TestClient, answer: Any, said: str
) -> None:
    hub.dependencies = answer
    found = client.get(ALERTS, headers=reader(core, READS)).json()
    assert (found["allowed"], found["error"]["en"]) == (True, said)
    assert "dependencies" not in found


def test_each_look_is_in_the_log_and_github_is_asked_once_a_minute(
    core: Core, hub: FakeGithub, client: TestClient
) -> None:
    hub.dependencies = (200, [dependency(6, "high", "leaky-pkg", "2.0")])
    me = reader(core, {**READS, "mode": "report"})
    hub.seen.clear()
    for _ in range(2):
        assert client.get(ALERTS, headers=me).json()["allowed"] is True
    assert hub.seen.count(("GET", "/repos/acme/app/dependabot/alerts")) == 1
    logged = [e for e in core.audit.entries() if e.action == "monitoring.alert.read"]
    assert [e.target for e in logged] == ["check:repo-app.github"] * 2
    assert "leaky-pkg" not in str(core.audit.entries())


def test_the_most_serious_alerts_come_first_also_when_they_are_old(
    core: Core, hub: FakeGithub, client: TestClient
) -> None:
    calm = [dependency(n, "low", f"calm-{n}", None) for n in range(30, 5, -1)]
    hub.dependencies = (200, [*calm, dependency(1, "critical", "leaky-pkg", "2.0")])
    found = client.get(ALERTS, headers=reader(core, READS)).json()["dependencies"]
    assert found["alerts"][0]["package"] == "leaky-pkg"
    assert (len(found["alerts"]), found["more"]) == (20, True)


def test_alerts_exist_only_for_a_problem_of_a_repository(core: Core, client: TestClient) -> None:
    answer = client.get("/api/monitoring/incidents/99/alerts", headers=reader(core, READS))
    assert answer.status_code == 404


def test_an_agent_reads_the_same_with_a_tool(
    core: Core, hub: FakeGithub, client: TestClient
) -> None:
    hub.dependencies = (200, [dependency(6, "high", "leaky-pkg", "2.0")])
    who = core.identities.add("agent-t", Kind.AGENT)
    for grant in ({"pattern": "monitoring.incident.read"}, READS):
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    call = {"name": "monitoring_incident_alerts", "arguments": {"incident": 1}}
    answer = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call},
        headers={
            "Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}",
            "Accept": "application/json, text/event-stream",
        },
    )
    assert "leaky-pkg" in answer.text
