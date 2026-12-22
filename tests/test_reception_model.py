"""What the Reception makes of its lists (``mvd/ui/static/reception_model.js``), in Node."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import mvd.ui

NODE = shutil.which("node")
MODULE = Path(mvd.ui.__file__).parent / "static" / "reception_model.js"
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")


def _run(tmp_path: Path, expression: str) -> Any:
    module = tmp_path / "model.mjs"
    module.write_text(MODULE.read_text(encoding="utf-8"), encoding="utf-8")
    script = (
        f"import * as m from {json.dumps(module.as_uri())};"
        f"console.log(JSON.stringify({expression}));"
    )
    done = subprocess.run(
        [str(NODE), "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_only_machines_that_do_not_simply_report_are_named(tmp_path: Path) -> None:
    machines = [
        {"name": "server-a", "is": "online"},
        {"name": "server-b", "is": "online", "paused": True},
        {"name": "server-c", "is": "stale", "paused": True},
    ]
    found = _run(tmp_path, f"m.machineTrouble({json.dumps(machines)}, (x) => x.is)")
    assert found == [
        {"name": "server-b", "state": "paused"},
        {"name": "server-c", "state": "stale"},
    ]


def test_the_certificate_that_ends_first_and_all_within_thirty_days(tmp_path: Path) -> None:
    certs = [
        {"domain": "late", "expires": "2027-06-01", "days_left": 90},
        {"domain": "managed", "expires": None, "days_left": None},
        {"domain": "edge", "expires": "2027-04-01", "days_left": 30},
        {"domain": "gone", "expires": "2027-01-01", "days_left": -2},
    ]
    found = _run(tmp_path, f"m.expiries({json.dumps(certs)})")
    assert found["next"]["domain"] == "gone"
    assert [c["domain"] for c in found["soon"]] == ["gone", "edge"]
    assert _run(tmp_path, "m.expiries([])") == {"next": None, "soon": []}


def test_agents_without_the_machines_own_agents_and_with_their_wake(tmp_path: Path) -> None:
    principals = [
        {"id": "2", "name": "beta", "kind": "agent", "active": True, "roles": []},
        {"id": "1", "name": "alpha", "kind": "agent", "active": True, "roles": []},
        {"id": "3", "name": "machine.server-a", "kind": "agent", "active": True},
        {"id": "4", "name": "old", "kind": "agent", "active": False},
        {"id": "5", "name": "robin", "kind": "person", "active": True},
    ]
    wakes = [{"principal": "2", "kind": "webhook"}]
    found = _run(tmp_path, f"m.agentsOf({json.dumps(principals)}, {json.dumps(wakes)})")
    assert [(a["name"], a["wake"]["kind"]) for a in found] == [
        ("alpha", "none"),
        ("beta", "webhook"),
    ]
    # Without the right to read how agents are woken, nothing is claimed about it.
    assert _run(tmp_path, f"m.agentsOf({json.dumps(principals)}, null)")[0]["wake"] is None


@pytest.mark.parametrize(
    ("roles", "missing"),
    [([], True), ([{"name": "concierge"}], False), (None, False)],
)
def test_nobody_in_the_concierge_role_shows_only_when_roles_are_known(
    tmp_path: Path, roles: list[dict[str, str]] | None, missing: bool
) -> None:
    who = [{"name": "robin", "kind": "person", "active": True, "roles": roles}]
    assert _run(tmp_path, f"m.conciergeMissing({json.dumps(who)})") is missing


def test_recent_changes_leave_out_sign_ins_refusals_and_agent_traffic(tmp_path: Path) -> None:
    entries = [
        {"action": "core.session.start", "outcome": "ok"},
        {"action": "system.agent.report", "outcome": "ok"},
        {"action": "core.role.manage", "outcome": "denied"},
        *({"action": "core.role.manage", "outcome": "ok", "seq": n} for n in range(12)),
    ]
    found = _run(tmp_path, f"m.recentChanges({json.dumps(entries)})")
    assert [e["seq"] for e in found] == list(range(10))


FRESH = {
    "signIn": {"passkeys": 0, "email": None},
    "topics": [
        {"topic": "mail", "state": "not_set_up"},
        {"topic": "vault", "state": "works"},
        {"topic": "background", "state": "not_used"},
        {"topic": "dns", "state": "not_set_up"},
    ],
    "machines": [{"name": "server-a", "reported_at": None}],
    "checks": 0,
    "principals": [{"name": "robin", "active": True, "roles": []}],
}


def test_the_setup_steps_follow_the_lists(tmp_path: Path) -> None:
    steps = _run(tmp_path, f"m.setupSteps({json.dumps(FRESH)})")
    assert {s["id"]: s["done"] for s in steps} == {
        "passkey": False,
        "mail": False,
        "address": False,
        "vault": True,
        "machine": False,
        "checks": False,
        "background": True,
        "concierge": False,
        "dns": False,
    }
    assert [s["id"] for s in steps if s.get("optional")] == ["concierge", "dns"]
    # What could not be read is no step, rather than a step that looks undone.
    unread = dict.fromkeys(FRESH)
    assert _run(tmp_path, f"m.setupSteps({json.dumps(unread)})") == []


@pytest.mark.parametrize(
    ("required", "optional", "hidden", "asked", "shown"),
    [
        (False, False, True, False, True),
        (True, False, False, False, True),
        (True, False, True, False, False),
        (True, True, False, False, False),
        (True, True, True, True, True),
    ],
)
def test_the_checklist_goes_when_it_may(
    tmp_path: Path, required: bool, optional: bool, hidden: bool, asked: bool, shown: bool
) -> None:
    steps = json.dumps([{"done": required}, {"done": optional, "optional": True}])
    how = json.dumps({"hidden": hidden, "asked": asked})
    assert _run(tmp_path, f"m.setupShown({steps}, {how})") is shown
