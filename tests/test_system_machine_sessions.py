"""Sessions on machines (ADR 0016 step 4), MVD's side: over the API and the MCP tools."""

from __future__ import annotations

import base64
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from test_system_machine_tools import Tools
from test_system_orders import ACCESS, BASE, World, add_machine, bearer, outcomes, world

from mvd.core.identity import Kind
from mvd.core.permissions import Mode
from mvd.system.errors import StateError
from mvd.system.machine_sessions import Sessions
from mvd.system.orders import KEEP, Orders, masked_command

__all__ = ["world"]

SSH, ROOT = "system.machine.ssh", "system.machine.root"
ON = "machine:server-a"
LS: dict[str, Any] = {"command": "ls -l /srv"}


def allow(
    world: World, *rights: str, minutes: int = 60, agent: dict[str, str] | None = None
) -> None:
    access = {**ACCESS, "roles": {"director": {"allow": list(rights), "max_minutes": minutes}}}
    world.client.post(f"{BASE}/agent/access", json={"access": access}, headers=world.agent)


@pytest.fixture(autouse=True)
def may_grant(world: World) -> None:
    for right in (SSH, ROOT):
        world.core.permissions.grant(
            world.person, by=world.person, bootstrap=True, pattern=right, scope=ON
        )


@pytest.fixture
def shell(world: World) -> World:
    allow(world, "actions", "ssh", "root")
    world.grant(SSH, ON)
    world.grant(ROOT, ON)
    return world


def opened(world: World, right: str = "ssh", minutes: int = 30, machine: str = "server-a") -> Any:
    body = {"right": right, "minutes": minutes, "reason": "look at the disk"}
    return world.client.post(f"{BASE}/machines/{machine}/sessions", json=body, headers=world.token)


def session(world: World, right: str = "ssh") -> str:
    answer = opened(world, right)
    assert answer.status_code == 201, answer.text
    return str(answer.json()["id"])


def run(world: World, session: str, **changes: Any) -> Any:
    return world.client.post(
        f"{BASE}/machine-sessions/{session}/commands", json={**LS, **changes}, headers=world.token
    )


def close(world: World, session: str) -> Any:
    return world.client.post(f"{BASE}/machine-sessions/{session}/close", headers=world.token)


def code(answer: Any) -> str:
    return str(answer.json()["detail"]["code"])


def test_a_command_goes_out_signed_within_its_session(shell: World) -> None:
    mine = session(shell)
    made = run(shell, mine, seconds=90)
    assert made.status_code == 201, made.text
    payload = shell.claimed()  # opened with the runner's own code
    asked = payload["session"]
    assert (payload["right"], payload["role"], asked["id"]) == ("ssh", "director", mine)
    assert (asked["command"], asked["seconds"]) == (LS["command"], 90)
    assert asked["ends_at"] - asked["opened_at"] == 1800
    assert "action" not in payload
    shell.finish(payload["number"], output=base64.b64encode(b"total 0\n").decode())
    done = shell.follow(made.json()["id"])
    assert (done["status"], done["session"], done["output"]["text"]) == ("done", mine, "total 0\n")
    assert done["parameters"] == {"command": LS["command"]}


def test_the_chain_names_every_command_and_never_its_text(shell: World) -> None:
    mine = session(shell)
    run(shell, mine)
    shell.claimed()
    found = [target for _, target in outcomes(shell.core, SSH)]
    assert any("session minutes=30" in t for t in found)
    assert any(f"session={mine}" in t and "command=" in t for t in found)
    assert any("given" in t for t in found)
    assert not any("ls -l" in t for t in found)


def test_each_right_is_its_own(world: World) -> None:
    allow(world, "actions", "ssh", "root")
    assert opened(world).status_code == 403
    world.grant(SSH, ON)
    assert opened(world).status_code == 201
    assert opened(world, "root").status_code == 403
    add_machine(world.client, world.admin, "server-b")
    assert opened(world, machine="server-b").status_code == 403


def test_a_grant_for_every_machine_or_a_person_opens_nothing(world: World) -> None:
    allow(world, "ssh")
    world.core.permissions.grant(world.person, by=world.person, bootstrap=True, pattern=SSH)
    world.grant(SSH, None)
    assert code(opened(world)) == "order_role_only"
    world.token = world.admin
    assert code(opened(world)) == "order_role_only"


def test_the_machine_has_the_last_word(shell: World) -> None:
    allow(shell, "ssh", minutes=20)
    assert code(opened(shell)) == "machine_session_too_long"
    assert opened(shell, minutes=20).status_code == 201
    assert code(opened(shell, "root", minutes=5)) == "order_not_allowed_there"
    assert opened(shell, minutes=61).status_code == 422


def test_the_page_about_rights_asks_the_machine_too(world: World) -> None:
    """ADR 0028 decision 13: only through a role, on this machine by name, and when it agrees."""
    client = world.client
    found = client.get("/api/core/principals", headers=world.admin).json()
    agent = next(p["id"] for p in found if any(r["name"] == "director" for r in p["roles"]))

    def told() -> tuple[set[str], set[tuple[str, str | None]]]:
        answer = client.get(f"/api/core/principals/{agent}/may", headers=world.admin)
        assert answer.status_code == 200, answer.text
        [one] = answer.json()["may"]
        can = {a["name"] for line in one["lines"] for a in line["actions"]}
        refused = {(r["name"], r["place"]) for r in one["refused"] if r["name"] in (SSH, ROOT)}
        return can & {SSH, ROOT}, refused

    world.grant(SSH, ON)
    world.grant(ROOT, ON)
    allow(world, "ssh")
    assert told() == ({SSH}, {(ROOT, ON)})
    allow(world, "ssh", "root")
    assert told() == ({SSH, ROOT}, set())
    # The role and the machine say the same as the agent.
    role = client.get(f"/api/core/estate/roles/{world.role}/may", headers=world.admin).json()
    assert {SSH, ROOT} <= {a["name"] for line in role["lines"] for a in line["actions"]}
    there = client.get(f"/api/core/reach?place={ON}", headers=world.admin).json()
    [mine] = [one for one in there if one["id"] == agent]
    assert {SSH, ROOT} <= {a["name"] for line in mine["lines"] for a in line["actions"]}
    # The same right for every machine besides does nothing, and hides nothing.
    world.core.permissions.grant(world.person, by=world.person, bootstrap=True, pattern=SSH)
    world.grant(SSH, None)
    assert told() == ({SSH, ROOT}, {(SSH, None)})
    # A single right of one's own opens nothing on a machine.
    single = world.core.identities.add("agent-single", Kind.AGENT)
    world.core.permissions.grant(
        single, by=world.person, bootstrap=True, pattern=SSH, scope="machine:a/b"
    )
    world.core.permissions.grant(single, by=world.person, bootstrap=True, pattern=SSH)
    world.core.identities.issue_token(single.id, "one")
    agent = single.id
    assert told() == (set(), {(SSH, None), (SSH, "machine:a/b")})


def test_one_root_session_at_a_time(shell: World) -> None:
    first = session(shell, "root")
    assert code(opened(shell, "root")) == "machine_session_busy"
    assert opened(shell).status_code == 201
    assert close(shell, first).json()["open"] is False
    session(shell, "root")


def test_a_root_session_without_its_right_holds_nobody_up(shell: World) -> None:
    first = session(shell, "root")
    shell.revoke(ROOT)
    assert code(run(shell, first)) == "machine_session_ended"
    shell.grant(ROOT, ON)
    # The right is back, the session is not: it stood on the grant that is gone.
    assert code(run(shell, first)) == "machine_session_ended"
    (kept,) = shell.client.get(f"{BASE}/machines/server-a/sessions", headers=shell.admin).json()
    assert (kept["open"], kept["close_code"]) == (False, "right_ended")
    session(shell, "root")


def test_a_session_seen_as_over_does_not_come_back(shell: World) -> None:
    mine = session(shell)
    who = Tools(shell).who
    shell.core.identities.set_active(who.id, False)
    Orders(shell.core).tidy()
    shell.core.identities.set_active(who.id, True)
    (kept,) = shell.client.get(f"{BASE}/machines/server-a/sessions", headers=shell.admin).json()
    assert (kept["id"], kept["open"], kept["close_code"]) == (mine, False, "right_ended")


def test_what_waits_in_a_closed_session_never_starts(shell: World) -> None:
    mine = session(shell)
    order = run(shell, mine).json()["id"]
    assert close(shell, mine).status_code == 200
    assert shell.claim()["order"] is None
    found = shell.follow(order)
    assert (found["status"], found["code"]) == ("ended", "session_closed")
    assert code(run(shell, mine)) == "machine_session_ended"


@pytest.mark.parametrize("end", ["close", "revoke", "stop-all"])
def test_what_runs_is_stopped_when_the_session_ends(shell: World, end: str) -> None:
    mine = session(shell)
    run(shell, mine)
    number = shell.claimed()["number"]
    if end == "close":
        close(shell, mine)
    elif end == "revoke":
        shell.revoke(SSH)
    else:
        shell.client.post(f"{BASE}/stop-all", headers=shell.admin)
    assert shell.claim()["stop"] == [number]


def test_after_a_stop_of_everything_a_new_session_is_needed(shell: World) -> None:
    mine = session(shell)
    shell.core.permissions.grant(
        shell.person, by=shell.person, bootstrap=True, pattern="system.machine.stop"
    )
    shell.client.post(f"{BASE}/stop-all", headers=shell.admin)
    assert code(opened(shell)) == "machines_stopped"
    shell.client.delete(f"{BASE}/stop-all", headers=shell.admin)
    assert code(run(shell, mine)) == "machine_session_ended"
    session(shell)


def test_a_session_ends_on_time(shell: World) -> None:
    mine = session(shell)
    order = run(shell, mine).json()["id"]
    clock = datetime.now(UTC) + timedelta(minutes=31)
    late = Orders(shell.core, now=lambda: clock)
    who = Tools(shell).who
    with pytest.raises(StateError) as refused:
        Sessions(shell.core, late).run(who, mine, "id", 5)
    assert (refused.value.code, refused.value.detail) == ("machine_session_ended", "session_over")
    assert late.claim("server-a") == (None, [])
    assert shell.follow(order)["status"] in ("ended", "expired")
    # Root is free again, and after a year nothing is left.
    Sessions(shell.core, late).open(who, "server-a", "root", 5, "r")
    clock += KEEP + timedelta(days=1)
    late.tidy()
    assert Sessions(shell.core, late).log("server-a") == []


def test_nobody_runs_a_command_in_a_session_for_someone(shell: World) -> None:
    """An order in a session does not keep for whom it is, so nobody would check their rights."""
    mine = session(shell)
    who = Tools(shell).who
    sessions = Sessions(shell.core, Orders(shell.core))
    with pytest.raises(StateError) as refused:
        sessions.run(replace(who, within=shell.person), mine, "id", 5)
    assert refused.value.code == "order_role_only"
    assert sessions.run(who, mine, "id", 5)["status"] == "waiting"


def test_an_approval_is_for_the_session_and_not_for_every_command(world: World) -> None:
    allow(world, "ssh")
    world.grant(SSH, ON, Mode.APPROVE)
    asked = opened(world)
    assert asked.status_code == 202
    assert asked.json()["detail"]["status"] == "approval_required"
    world.revoke(SSH)
    world.grant(SSH, ON)
    mine = session(world)
    # Stricter since: this session was never approved.
    world.revoke(SSH)
    world.grant(SSH, ON, Mode.APPROVE)
    assert code(run(world, mine)) == "machine_session_ended"


def test_a_session_of_another_is_unknown(shell: World) -> None:
    mine = session(shell)
    shell.token = shell.admin
    assert code(run(shell, mine)) == "machine_session_unknown"
    assert code(close(shell, mine)) == "machine_session_unknown"


@pytest.mark.parametrize("bad", [" \n", "a\0b", "a\x1bb", "é" * 9000])
def test_a_wrong_command_is_refused(shell: World, bad: str) -> None:
    assert code(run(shell, session(shell), command=bad)) == "machine_command_invalid"


def test_the_log_keeps_sessions_and_hides_secrets(shell: World) -> None:
    mine = session(shell)
    run(shell, mine, command="PASSWORD=made-up tool --token made-up -v")
    shell.claimed()
    headers = shell.admin
    (kept,) = shell.client.get(f"{BASE}/machines/server-a/sessions", headers=headers).json()
    assert (kept["id"], kept["right"], kept["open"]) == (mine, "ssh", True)
    (order,) = shell.client.get(f"{BASE}/machines/server-a/orders", headers=headers).json()
    assert order["parameters"] == {"command": "PASSWORD=••• tool --token ••• -v"}


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("ls -l", "ls -l"),
        ("a=1 b", "a=1 b"),
        ('export API_KEY="two words"; id', "export API_KEY=•••; id"),
        ("curl -H 'Authorization: Bearer made-up'", "curl -H 'Authorization: Bearer •••'"),
        ("git clone https://me:made-up@example.test/x", "git clone https://me:•••@example.test/x"),
        ("echo sk-made-up", "echo •••"),
        ("cat <<E\nline\nE", "cat <<E\nline\nE"),
        ("cat <<E\n-----BEGIN A KEY-----\nabc\n-----END A KEY-----\nE", "cat <<E\n•••\nE"),
        ("cat <<E\n-----BEGIN A KEY-----\nabc", "cat <<E\n•••"),
        ("mysql -h db -pmade-up shop", "mysql -h db -p••• shop"),
        # In two parts: whole, the secret scan takes the made-up sign-in for a real one.
        ("curl -u " + "me:made-up https://example.test", "curl -u me:••• https://example.test"),
        ("sshpass -p made-up ssh x", "sshpass -p ••• ssh x"),
        ("tool --password 'made up", "tool --password •••"),
    ],
)
def test_masking(text: str, kept: str) -> None:
    assert masked_command(text) == kept


@pytest.mark.parametrize(
    "part",
    ["pass", "a", "-key", "key ", "pass=", "pass='", 'pass="', "--pass ", "bearer ", "://", "://a:",
     "mysql ", "mysql -", "sshpass -p", "-u ", "-u a:", "-----BEGIN ", "\n-----BEGIN ", " ", "\n",
     "BEGIN", "a:", "pass\t"],
)  # fmt: skip
def test_masking_takes_no_time_whatever_the_command(part: str) -> None:
    text = (part * 16384)[:16384]
    began = time.process_time()
    masked_command(text)
    masked_command(text[:-1] + "=")
    assert time.process_time() - began < 1


# -- the tools --------------------------------------------------------------------------------


def test_the_tools_open_run_and_close(shell: World) -> None:
    tools = Tools(shell)
    offered = tools.good("machine_actions", {"machine": "server-a"})["sessions"]
    assert [(s["right"], s["usable"], s["max_minutes"]) for s in offered] == [
        ("ssh", True, 60),
        ("root", True, 60),
    ]
    mine = tools.good(
        "machine_session_open", {"machine": "server-a", "right": "root", "reason": "upgrade"}
    )
    ran = tools.good("machine_run", {"session": mine["id"], "command": "id", "wait": 0})
    assert (ran["status"], ran["session"]) == ("waiting", mine["id"])
    assert shell.claimed()["session"]["command"] == "id"
    assert tools.good("machine_stop", {"session": mine["id"]})["open"] is False
    ended = tools.bad("machine_run", {"session": mine["id"], "command": "id"})
    assert "machine_session_ended" in ended


def test_the_tools_say_what_is_wrong(shell: World) -> None:
    tools = Tools(shell)
    asked = {"machine": "server-a", "right": "sudo", "reason": "x"}
    assert "right (ssh or root)" in tools.bad("machine_session_open", asked)
    mine = session(shell)
    assert "seconds" in tools.bad("machine_run", {"session": mine, "command": "id", "seconds": 0})
    assert "either" in tools.bad("machine_stop", {"session": mine, "all": True})


# -- a folder and a number per agent ----------------------------------------------------------


def apart(world: World, at_once: int) -> None:
    there = {"allow": ["ssh", "root"], "max_minutes": 60, "at_once": at_once}
    access = {**ACCESS, "roles": {"director": there}}
    told = world.client.post(f"{BASE}/agent/access", json={"access": access}, headers=world.agent)
    assert told.status_code == 200, told.text


def another(world: World) -> dict[str, str]:
    """A second agent in the same role."""
    entity = world.core.identities.add("director-b", Kind.AGENT)
    made = world.core.roles.assign(world.role, by=world.person, principal=entity)
    token = world.core.identities.issue_token(entity.id, "b", assignment=made.id)[1]
    return bearer(token)


def test_the_order_names_the_agent_where_the_machine_keeps_them_apart(shell: World) -> None:
    mine = session(shell)
    run(shell, mine)
    first = shell.claimed()
    assert "agent" not in first["session"]
    shell.finish(first["number"])
    apart(shell, 2)
    run(shell, mine)
    assert shell.claimed()["session"]["agent"] == shell.entity.id
    root = session(shell, "root")
    run(shell, root)
    assert "agent" not in shell.claimed()["session"]


def test_an_agent_with_enough_running_waits_and_another_goes_first(shell: World) -> None:
    apart(shell, 1)
    mine = session(shell)
    run(shell, mine)
    first = shell.claimed()
    later = run(shell, mine, command="echo later").json()["id"]
    orders = Orders(shell.core)
    assert not orders.pending("server-a")  # the long poll keeps waiting
    assert shell.claim()["order"] is None

    shell.token, own = another(shell), shell.token
    theirs = session(shell)
    run(shell, theirs, command="echo theirs")
    assert orders.pending("server-a")
    assert shell.claimed()["session"]["command"] == "echo theirs"
    shell.token = own
    assert shell.follow(later)["status"] == "waiting"
    shell.finish(first["number"])
    assert orders.pending("server-a")
    assert shell.claimed()["session"]["command"] == "echo later"


def test_what_waits_for_its_turn_still_ends_with_its_session(shell: World) -> None:
    apart(shell, 1)
    mine = session(shell)
    run(shell, mine)
    shell.claimed()
    later = run(shell, mine).json()["id"]
    close(shell, mine)
    shell.claim()
    assert shell.follow(later)["status"] == "ended"


@pytest.mark.parametrize("end", ["claim", "tidy"])
def test_what_waited_too_long_for_its_turn_says_so(shell: World, end: str) -> None:
    apart(shell, 1)
    mine = session(shell)
    run(shell, mine)
    shell.claimed()
    later = run(shell, mine).json()["id"]
    late = Orders(shell.core, now=lambda: datetime.now(UTC) + timedelta(minutes=6))
    if end == "claim":
        assert late.pending("server-a")
        late.claim("server-a")
    else:
        late.tidy()
    found = shell.follow(later)
    assert (found["status"], found["code"]) == ("expired", "agent_busy")
