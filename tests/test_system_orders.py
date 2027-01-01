"""Orders for machines (ADR 0016 step 2): who may ask, the last check when the agent claims,
the signature the runner accepts, results, the log and the stop on everything. Synthetic data."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import stat
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi.testclient import TestClient
from mvd_agent.runner import Refused
from mvd_agent.runner import orders as runner_orders
from mvd_agent.runner.gate import Gate
from mvd_agent.runner.service import describe
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core import choices
from mvd.core.context import Core
from mvd.core.events import Event
from mvd.core.identity import Kind, Principal, Restriction
from mvd.core.oauth import canonical_resource
from mvd.core.permissions import Mode
from mvd.system import orders as orders_module
from mvd.system.errors import StateError
from mvd.system.orders import KEY_FILE, MAX_OWN, Orders, Outputs
from mvd.system.store import SCHEMA
from mvd.system.watch import watch

BASE = "/api/system"
RIGHTS = ("system.machine.read", "system.machine.actions", "system.machine.sudo")
ACCESS: dict[str, Any] = {
    "policy": "a" * 64,
    "roles": {"director": {"allow": ["actions", "sudo"], "max_minutes": 60}},
    "actions": [
        {
            "name": "restart-service",
            "digest": "b" * 64,
            "right": "actions",
            "seconds": 60,
            "parameters": {"service": {"values": ["web-app.service"]}},
        },
        {
            "name": "upgrade",
            "digest": "c" * 64,
            "right": "sudo",
            "seconds": 600,
            "parameters": {},
        },
    ],
}
RESTART = {
    "action": "restart-service",
    "parameters": {"service": "web-app.service"},
    "reason": "it hangs",
}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def opened(message: dict[str, str]) -> dict[str, Any]:
    padded = message["payload"] + "=" * (-len(message["payload"]) % 4)
    return dict(json.loads(base64.urlsafe_b64decode(padded)))


@dataclass
class World:
    core: Core
    client: TestClient
    person: Principal
    admin: dict[str, str]
    role: str
    entity: Principal
    assignment: str
    token: dict[str, str]
    agent: dict[str, str]

    def ask(self, body: dict[str, Any] | None = None, machine: str = "server-a") -> Any:
        return self.client.post(
            f"{BASE}/machines/{machine}/orders", json=body or RESTART, headers=self.token
        )

    def claim(self) -> dict[str, Any]:
        answer = self.client.post(f"{BASE}/agent/orders/claim?wait=0", headers=self.agent)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def claimed(self) -> dict[str, Any]:
        """The payload of the next order, opened the way the runner does."""
        message = self.claim()["order"]
        assert message is not None
        key = self.client.get(f"{BASE}/order-key", headers=self.admin).json()["key"]
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(key))
        runner_orders.open_order(json.dumps(message).encode(), public)
        payload = opened(message)
        taken = self.client.post(
            f"{BASE}/agent/orders/{payload['number']}/taken", headers=self.agent
        )
        assert taken.json() == {"taken": True}
        return payload

    def follow(self, order: str) -> dict[str, Any]:
        answer = self.client.get(f"{BASE}/orders/{order}", headers=self.token)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def finish(self, number: int, **fields: Any) -> Any:
        body = {"status": "done", "exit_code": 0, **fields}
        return self.client.post(
            f"{BASE}/agent/orders/{number}/result", json=body, headers=self.agent
        )

    def revoke(self, pattern: str) -> None:
        holder = self.core.roles.role(self.role)
        assert holder is not None
        for grant in self.core.permissions.holder_grants(holder.holder):
            if grant.pattern == pattern:
                self.core.permissions.revoke_holder(grant.id)

    def grant(self, pattern: str, scope: str | None, mode: Mode = Mode.REPORT) -> None:
        holder = self.core.roles.role(self.role)
        assert holder is not None
        self.core.permissions.grant_holder(
            holder.holder, by=self.person, pattern=pattern, scope=scope, mode=mode
        )


def add_machine(client: TestClient, admin: dict[str, str], name: str) -> dict[str, str]:
    code = client.post(f"{BASE}/machines", json={"name": name}, headers=admin).json()["code"]
    made = client.post(
        f"{BASE}/agent/enrol", json={"machine": name, "code": code, "version": "0.1"}
    )
    agent = bearer(made.json()["token"])
    told = client.post(f"{BASE}/agent/access", json={"access": ACCESS}, headers=agent)
    assert told.json() == {"changed": True}
    return agent


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    core = build_core(tmp_path / "data")
    client = TestClient(create_app(core))
    person = core.identities.add("person-a", Kind.PERSON)
    for pattern in (
        "*",
        *RIGHTS[1:],
        "system.machine.manage",
        "system.machine.resume",
        "core.role.manage",
        "core.grant.manage",
    ):
        core.permissions.grant(person, by=person, bootstrap=True, pattern=pattern)
    admin = strong_headers(core, core.identities.issue_token(person.id, "t")[1])
    agent = add_machine(client, admin, "server-a")
    role = core.roles.create_role("director", by=person)
    for right in RIGHTS:
        core.permissions.grant_holder(
            role.holder, by=person, pattern=right, scope="machine:server-a", mode=Mode.REPORT
        )
    entity, assignment, token = core.roles.connect(role.id, "agent-a", by=person, days=30)
    assert token is not None
    yield World(core, client, person, admin, role.id, entity, assignment.id, bearer(token), agent)
    core.store.close()


def outcomes(core: Core, action: str) -> list[tuple[str, str]]:
    return [(e.outcome, e.target) for e in core.audit.entries() if e.action == action]


def client_answer(world: World, path: str, body: dict[str, Any]) -> Any:
    return world.client.post(f"{BASE}/agent/{path}", json=body, headers=world.agent).json()


# -- the whole way ------------------------------------------------------------------------


def test_an_order_goes_out_signed_and_its_result_comes_back(world: World) -> None:
    made = world.ask()
    assert made.status_code == 201, made.text
    order = made.json()
    assert (order["status"], order["role"], order["number"]) == ("waiting", "director", None)

    payload = world.claimed()
    assert payload["machine"] == "server-a"
    assert (payload["role"], payload["right"]) == ("director", "actions")
    assert payload["policy"] == ACCESS["policy"]
    assert payload["action"] == {
        "name": "restart-service",
        "digest": "b" * 64,
        "parameters": {"service": "web-app.service"},
    }
    assert world.follow(order["id"])["status"] == "running"
    assert world.claim() == {"order": None, "stop": []}

    output = base64.b64encode(b"restarted\n").decode()
    sent = world.finish(payload["number"], output=output, output_size=10, output_digest="d" * 64)
    assert sent.json() == {"stored": True}
    # The agent sends again when it did not hear the answer.
    entries = len(world.core.audit.entries())
    assert world.finish(payload["number"], status="failed").json() == {"stored": False}
    assert len(world.core.audit.entries()) == entries
    done = world.follow(order["id"])
    assert (done["status"], done["exit_code"]) == ("done", 0)
    assert done["output"] == {"text": "restarted\n", "truncated": False}

    # Reported to the maintainer, and recorded without the parameters.
    with world.core.store.reading() as conn:
        (reports,) = conn.execute(
            "SELECT COUNT(*) FROM report_entry WHERE action = 'system.machine.actions'"
        ).fetchone()
    assert reports == 1
    lines = outcomes(world.core, "system.machine.actions")
    assert [outcome for outcome, _ in lines] == ["ok", "ok"]
    assert not any("web-app" in target for _, target in lines)
    assert world.core.audit.verify().ok


def test_numbers_rise_also_when_the_clock_goes_back(world: World) -> None:
    clock = [datetime.now(UTC)]
    held = Orders(world.core, now=lambda: clock[0])
    world.ask()
    first, _ = held.claim("server-a")
    assert first is not None
    held.taken("server-a", first["number"])
    clock[0] -= timedelta(minutes=2)
    world.ask()
    second, _ = held.claim("server-a")
    assert second is not None
    assert second["number"] == first["number"] + 1


def test_the_signing_key_is_a_private_file_and_used_for_orders_only(world: World) -> None:
    assert orders_module.CONTEXT == runner_orders.CONTEXT
    world.client.get(f"{BASE}/order-key", headers=world.admin)
    path = world.core.store.path.parent / KEY_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.chmod(0o644)
    world.ask()
    refused = world.client.post(f"{BASE}/agent/orders/claim?wait=0", headers=world.agent)
    assert refused.status_code == 503
    path.chmod(0o600)
    assert world.claim()["order"] is not None  # the order was not used up


# -- who may ask --------------------------------------------------------------------------


def test_a_person_as_themselves_gives_no_order(world: World) -> None:
    answer = world.client.post(
        f"{BASE}/machines/server-a/orders", json=RESTART, headers=world.admin
    )
    assert answer.status_code == 403
    assert answer.json()["detail"]["code"] == "order_role_only"
    assert world.claim()["order"] is None


def test_a_single_right_gives_no_order(world: World) -> None:
    """Rights add up, but a machine only listens to a role that has the right by name."""
    world.revoke("system.machine.actions")
    acting = world.core.identities.authenticate(world.token["Authorization"].split()[1])
    assert acting is not None
    who = world.core.identities.get(acting.id)
    assert who is not None
    world.core.permissions.grant(
        who, by=world.person, pattern="system.machine.actions", scope="machine:server-a"
    )
    assert world.core.permissions.allowed(acting, "system.machine.actions", "machine:server-a")
    assert world.ask().json()["detail"]["code"] == "order_role_only"
    # Neither does a role that only counts beside a key of its own.
    world.grant("system.machine.actions", "machine:server-a")
    plain = world.core.identities.issue_token(who.id, "plain")[1]
    world.token = {"Authorization": f"Bearer {plain}"}
    assert world.ask().json()["detail"]["code"] == "order_role_only"


def test_a_grant_for_every_machine_gives_no_order(world: World) -> None:
    world.revoke("system.machine.actions")
    world.grant("system.machine.actions", None)
    assert world.ask().json()["detail"]["code"] == "order_role_only"


def test_a_grant_on_one_machine_says_nothing_about_another(world: World) -> None:
    add_machine(world.client, world.admin, "server-b")
    world.grant("system.machine.read", "machine:server-b")
    assert world.ask(machine="server-b").status_code == 403


def test_the_rights_do_not_give_each_other(world: World) -> None:
    world.revoke("system.machine.sudo")
    upgrade = {"action": "upgrade", "reason": "security fixes"}
    assert world.ask(upgrade).status_code == 403
    world.revoke("system.machine.actions")
    world.grant("system.machine.sudo", "machine:server-a")
    assert world.ask(upgrade).status_code == 201
    assert world.ask().status_code == 403


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({**RESTART, "action": "format-disk"}, "order_action_unknown"),
        ({**RESTART, "parameters": {}}, "order_parameters_invalid"),
        ({**RESTART, "parameters": {"service": "a\nb"}}, "order_parameters_invalid"),
        ({**RESTART, "parameters": {"service": "a", "more": "b"}}, "order_parameters_invalid"),
    ],
)
def test_an_order_fits_the_machine_s_list(world: World, body: dict[str, Any], code: str) -> None:
    assert world.ask(body).json()["detail"]["code"] == code


def test_the_machine_s_policy_counts_before_anything_is_sent(world: World) -> None:
    less = {**ACCESS, "roles": {"director": {"allow": ["ssh"], "max_minutes": 5}}}
    world.client.post(f"{BASE}/agent/access", json={"access": less}, headers=world.agent)
    assert world.ask().json()["detail"]["code"] == "order_not_allowed_there"
    world.client.post(f"{BASE}/agent/access", json={"access": None}, headers=world.agent)
    assert world.ask().json()["detail"]["code"] == "machine_no_runner"


def test_mode_approve_waits_for_a_person(world: World) -> None:
    world.revoke("system.machine.actions")
    world.grant("system.machine.actions", "machine:server-a", Mode.APPROVE)
    wrong = world.ask({**RESTART, "parameters": {}})
    assert wrong.status_code == 400  # nobody is asked to approve this
    assert world.ask().status_code == 202
    assert world.claim()["order"] is None


def test_a_full_queue_refuses(world: World) -> None:
    for _ in range(MAX_OWN):
        assert world.ask().status_code == 201
    assert world.ask().json()["detail"]["code"] == "order_queue_full"


# -- the last moment ----------------------------------------------------------------------


def test_what_was_taken_from_the_connection_stops_its_order_too(world: World) -> None:
    """A person took this part of MVD from the connection that asked (ADR 0027 decision 34)."""
    first = world.ask().json()["id"]
    token = world.token["Authorization"].removeprefix("Bearer ")
    key = world.core.identities.lookup(token)[0]  # type: ignore[index]

    def see(places: list[str] | None) -> None:
        with world.core.store.unit() as conn:
            choices.put_own(conn, key, places)

    see(["part:tasks"])
    assert Orders(world.core).claim("server-a") == (None, [])
    see(None)
    assert world.follow(first)["code"] == "right_ended"
    second = world.ask().json()["id"]
    see(["part:system"])
    offered, _ = Orders(world.core).claim("server-a")
    assert offered is not None
    see(None)
    assert world.follow(second)["code"] is None


def test_what_ended_after_the_ask_gives_no_order(world: World) -> None:
    first = world.ask().json()["id"]
    world.revoke("system.machine.actions")
    assert world.claim()["order"] is None
    assert world.follow(first)["code"] == "right_ended"
    world.grant("system.machine.actions", "machine:server-a")
    second = world.ask().json()["id"]
    world.core.roles.end_assignment(world.assignment, by=world.person)
    assert world.claim()["order"] is None
    refused = [t for o, t in outcomes(world.core, "system.machine.actions") if o == "denied"]
    assert [first in refused[0], second in refused[1]] == [True, True]


def test_a_blocked_entity_gets_no_order(world: World) -> None:
    world.ask()
    world.core.identities.set_active(world.entity.id, False)
    assert world.claim()["order"] is None


def test_a_grant_that_became_stricter_gives_no_order(world: World) -> None:
    order = world.ask().json()["id"]
    world.grant("system.machine.actions", "machine:server-a", Mode.APPROVE)
    assert world.claim()["order"] is None
    assert world.follow(order)["code"] == "needs_approval"


def test_a_role_added_later_does_not_save_an_order(world: World) -> None:
    """The right moves to a second role after the ask: the order does not follow it."""
    world.ask()
    world.revoke("system.machine.actions")
    other = world.core.roles.create_role("other", by=world.person)
    world.core.permissions.grant_holder(
        other.holder, by=world.person, pattern=RIGHTS[1], scope="machine:server-a"
    )
    world.core.roles.assign(other.id, by=world.person, principal=world.entity)
    assert world.claim()["order"] is None


def test_an_order_nobody_fetches_ends(world: World) -> None:
    order = world.ask().json()["id"]
    later = datetime.now(UTC) + timedelta(minutes=6)
    assert Orders(world.core, now=lambda: later).claim("server-a") == (None, [])
    assert world.follow(order)["status"] == "expired"


def test_an_agent_reaches_its_own_machine_only(world: World) -> None:
    other = add_machine(world.client, world.admin, "server-b")
    world.ask()
    claim = f"{BASE}/agent/orders/claim?wait=0"
    assert world.client.post(claim, headers=other).json()["order"] is None
    assert world.client.post(claim, headers=world.token).status_code == 403
    number = world.claimed()["number"]
    wrong = world.client.post(
        f"{BASE}/agent/orders/{number}/result", json={"status": "done"}, headers=other
    )
    assert wrong.status_code == 409


def test_an_order_that_did_not_arrive_is_offered_again_under_its_number(world: World) -> None:
    clock = [datetime.now(UTC)]
    held = Orders(world.core, now=lambda: clock[0])
    first = world.ask().json()["id"]
    world.ask()
    lost, _ = held.claim("server-a")
    assert lost is not None
    assert held.claim("server-a") == (None, [])  # perhaps it is still on its way
    assert not held.pending("server-a")
    clock[0] += timedelta(seconds=11)
    assert held.pending("server-a")
    again, _ = held.claim("server-a")
    assert again is not None
    assert again["number"] == lost["number"]
    assert again["signed_at"] > lost["signed_at"]
    assert held.taken("server-a", again["number"])
    clock[0] += timedelta(seconds=11)
    second, _ = held.claim("server-a")
    assert second is not None
    assert second["number"] > again["number"]
    # The first offer did arrive after all, and the runner refused the second: no result.
    repeated = world.finish(again["number"], status="refused", code="order_repeated")
    assert repeated.json() == {"stored": False}
    assert world.follow(first)["status"] == "running"


def test_an_order_nobody_confirmed_is_not_offered_for_ever(world: World) -> None:
    clock = [datetime.now(UTC)]
    held = Orders(world.core, now=lambda: clock[0])
    order = world.ask().json()["id"]
    held.claim("server-a")
    clock[0] += timedelta(minutes=8)
    assert held.claim("server-a") == (None, [])
    held.tidy()
    assert [lost["id"] for lost in held.lost_untold()] == [order]
    assert (world.follow(order)["status"], world.follow(order)["code"]) == ("lost", "not_confirmed")


def test_an_unconfirmed_order_whose_right_ended_is_stopped_not_offered(world: World) -> None:
    clock = [datetime.now(UTC)]
    held = Orders(world.core, now=lambda: clock[0])
    world.ask()
    payload, _ = held.claim("server-a")
    assert payload is not None
    world.revoke("system.machine.actions")
    clock[0] += timedelta(seconds=11)
    assert held.claim("server-a") == (None, [payload["number"]])


def test_a_stopped_order_that_was_never_confirmed_holds_nothing_up(world: World) -> None:
    clock = [datetime.now(UTC)]
    held = Orders(world.core, now=lambda: clock[0])
    first = world.ask().json()["id"]
    held.claim("server-a")
    world.client.post(f"{BASE}/orders/{first}/stop", headers=world.token)
    assert held.claim("server-a")[0] is None  # tells the machine to stop it
    assert not held.pending("server-a")
    world.ask()
    world.ask()
    second, _ = held.claim("server-a")  # goes into a dead connection
    assert second is not None
    assert held.claim("server-a") == (None, [])  # the third waits for the second
    clock[0] += timedelta(seconds=11)
    again, _ = held.claim("server-a")
    assert again is not None
    assert again["number"] == second["number"]


def test_a_token_taken_back_cancels_what_it_asked(world: World) -> None:
    world.ask()
    number = world.claimed()["number"]
    world.ask()
    for token in world.core.identities.tokens(world.entity.id):
        world.core.identities.revoke_token(str(token["id"]))
    assert world.claim() == {"order": None, "stop": [number]}


def test_an_app_that_is_disconnected_cancels_what_it_asked(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its role stays (ADR 0028 decision 8), so the order looks at the sign-in itself."""
    core, later = world.core, "2999-01-01T00:00:00+00:00"
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO oauth_grant (id, client, principal, assignment, resource, expires_at,"
            " created_by, created_at) VALUES ('og_a', 'c', ?, ?, ?, ?, 'person:x', ?)",
            (
                world.entity.id,
                world.assignment,
                canonical_resource("https://mvd.test"),
                later,
                later,
            ),
        )
        conn.execute(
            "INSERT INTO oauth_access (hash, grant_id, expires_at) VALUES ('h', 'og_a', ?)",
            (later,),
        )
    app = core.oauth.access_principal("h", issuer="https://mvd.test")
    assert app is not None
    own = core.identities.authenticate
    secret = world.token["Authorization"].removeprefix("Bearer ")
    monkeypatch.setattr(
        core.identities, "authenticate", lambda t, **more: app if t == secret else own(t, **more)
    )
    world.ask()
    number = world.claimed()["number"]
    world.ask()
    assert core.oauth.end_connection("og_a")
    assert core.roles.live_roles_direct(world.entity)
    assert world.claim() == {"order": None, "stop": [number]}


def test_a_waiting_claim_gets_an_order_that_comes_in_and_two_never_get_one(world: World) -> None:
    def claim() -> dict[str, Any]:
        answer = world.client.post(f"{BASE}/agent/orders/claim?wait=4", headers=world.agent)
        return dict(answer.json())

    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(claim) for _ in range(2)]
        order = world.ask().json()["id"]
        got = [call.result()["order"] for call in calls]
    assert sorted(message is None for message in got) == [False, True]
    follow = f"{BASE}/orders/{order}?wait=1"
    assert world.client.get(follow, headers=world.token).json()["status"] == "running"


def test_the_runner_itself_accepts_the_order(world: World, tmp_path: Path) -> None:
    """MVD's order through every check of the machine, with the machine's own files."""
    root = tmp_path / "machine"
    folder = root / "etc"
    (folder / "actions.d").mkdir(parents=True)
    program = root / "restart"
    program.write_text("#!/bin/sh\n")
    policy = b'[role.director]\naccount = "mvd-r-director"\nallow = ["actions"]\nmax_minutes = 60\n'
    action = (
        f'right = "actions"\nprogram = "{program}"\narguments = ["{{service}}"]\n'
        'account = "root"\nseconds = 60\n[parameter.service]\nvalues = ["web-app.service"]\n'
    ).encode()
    (folder / "policy.toml").write_bytes(policy)
    (folder / "actions.d" / "restart-service.toml").write_bytes(action)
    key = world.client.get(f"{BASE}/order-key", headers=world.admin).json()["key"]
    (folder / "order-key.pub").write_text(key + "\n")
    state = root / "state"
    state.mkdir(mode=0o700)
    for path in (root, *root.rglob("*")):
        path.chmod(0o700)
    owner = os.getuid()
    numbers = state / "last-number"
    runner_orders.Numbers(numbers, owner).create()

    access = json.loads(json.dumps(ACCESS))
    access["policy"] = hashlib.sha256(policy).hexdigest()
    access["actions"][0]["digest"] = hashlib.sha256(action).hexdigest()
    world.client.post(f"{BASE}/agent/access", json={"access": access}, headers=world.agent)
    world.ask()
    message = json.dumps(world.claim()["order"]).encode()
    gate = Gate("server-a", folder=folder, numbers=numbers, owner=owner)
    command = gate.decide(message)
    assert command.argv == (str(program), "web-app.service")
    with pytest.raises(Refused, match="order_repeated"):
        gate.decide(message)

    # MVD takes what the runner tells about this machine word for word.
    told = client_answer(world, "access", {"access": describe(folder, owner)})
    assert told == {"changed": True}
    assert world.ask().status_code == 201


# -- stopping -----------------------------------------------------------------------------


def test_stop_all_ends_what_waits_and_stops_what_runs(world: World) -> None:
    running = world.ask().json()["id"]
    number = world.claimed()["number"]
    waiting = world.ask().json()["id"]
    done = world.client.post(f"{BASE}/stop-all", headers=world.admin)
    assert done.json() == {"waiting": 1, "running": 1}
    assert world.follow(waiting)["status"] == "stopped"
    assert world.claim() == {"order": None, "stop": [number]}
    assert world.claim() == {"order": None, "stop": []}  # told a moment ago
    assert world.ask().json()["detail"]["code"] == "machines_stopped"
    world.finish(number, status="stopped", exit_code=None)
    assert world.follow(running)["status"] == "stopped"

    # A role cannot start it again on its own.
    world.grant("system.machine.resume", None, Mode.FREE)
    again = world.client.delete(f"{BASE}/stop-all", headers=world.token)
    assert again.status_code == 202
    assert world.client.delete(f"{BASE}/stop-all", headers=world.admin).json() == {"resumed": True}
    assert world.ask().status_code == 201


def test_whoever_sees_the_machines_may_stop_them(world: World) -> None:
    viewer = world.core.identities.add("person-b", Kind.PERSON)
    world.core.permissions.grant(viewer, by=viewer, bootstrap=True, role="system-viewer")
    headers = bearer(world.core.identities.issue_token(viewer.id, "t")[1])
    assert world.client.post(f"{BASE}/stop-all", headers=headers).status_code == 200
    assert world.client.delete(f"{BASE}/stop-all", headers=headers).status_code == 403


def test_an_assistant_needs_the_stop_by_name(world: World) -> None:
    holder = world.core.roles.role(world.role)
    assert holder is not None
    world.core.permissions.grant_holder(holder.holder, by=world.person, role="system-viewer")
    refused = world.client.post(f"{BASE}/stop-all", headers=world.token)
    assert refused.json()["detail"]["code"] == "stop_by_person"
    world.grant("system.machine.stop", None)
    assert world.client.post(f"{BASE}/stop-all", headers=world.token).status_code == 200


def test_the_stop_by_name_for_one_machine_stops_no_other(world: World) -> None:
    holder = world.core.roles.role(world.role)
    assert holder is not None
    world.core.permissions.grant_holder(holder.holder, by=world.person, role="system-viewer")
    world.core.permissions.grant(
        world.entity, by=world.person, pattern="system.machine.stop", scope="machine:server-a"
    )
    refused = world.client.post(f"{BASE}/stop-all", headers=world.token)
    assert refused.json()["detail"]["code"] == "stop_by_person"


def test_a_stricter_single_right_stops_what_waits(world: World) -> None:
    order = world.ask().json()["id"]
    world.core.permissions.grant(
        world.entity,
        by=world.person,
        pattern="system.machine.actions",
        scope="machine:server-a",
        mode=Mode.APPROVE,
    )
    assert world.claim()["order"] is None
    assert world.follow(order)["code"] == "needs_approval"


def test_a_full_machine_hears_stops_only(world: World) -> None:
    running = world.ask().json()["id"]
    number = world.claimed()["number"]
    world.ask()
    world.client.post(f"{BASE}/orders/{running}/stop", headers=world.token)
    full = world.client.post(f"{BASE}/agent/orders/claim?wait=0&full=true", headers=world.agent)
    assert full.json() == {"order": None, "stop": [number]}
    assert not Orders(world.core).pending("server-a", full=True)
    assert world.claim()["order"] is not None


def test_a_right_that_ends_stops_the_running_order(world: World) -> None:
    world.ask()
    number = world.claimed()["number"]
    world.revoke("system.machine.actions")
    assert world.claim()["stop"] == [number]


def test_the_entity_stops_its_own_order_only(world: World) -> None:
    order = world.ask().json()["id"]
    foreign = world.client.post(f"{BASE}/orders/{order}/stop", headers=world.admin)
    assert foreign.status_code == 404
    assert world.client.get(f"{BASE}/orders/{order}", headers=world.admin).status_code == 404
    stopped = world.client.post(f"{BASE}/orders/{order}/stop", headers=world.token)
    assert stopped.json()["status"] == "stopped"
    assert world.claim()["order"] is None


def test_a_narrower_token_of_the_same_entity_sees_nothing(world: World) -> None:
    order = world.ask().json()["id"]
    _, token = world.core.identities.issue_token(
        world.entity.id,
        "narrow",
        restriction=Restriction(("system.machine.read",)),
        assignment=world.assignment,
    )
    narrow = bearer(token)
    assert world.client.get(f"{BASE}/orders/{order}", headers=narrow).status_code == 404
    assert world.client.post(f"{BASE}/orders/{order}/stop", headers=narrow).status_code == 404


# -- the log ------------------------------------------------------------------------------


def test_the_log_masks_secrets_and_needs_its_own_right(world: World) -> None:
    access = json.loads(json.dumps(ACCESS))
    free = {"characters": "a-z0-9_", "max_length": 60}
    access["actions"][0]["parameters"] = {"api_token": free, "service": free}
    world.client.post(f"{BASE}/agent/access", json={"access": access}, headers=world.agent)
    given = {"api_token": "abc123", "service": "ghp_abc123"}
    world.ask({**RESTART, "parameters": given, "reason": "with ghp_abc123 please"})
    assert world.claimed()["action"]["parameters"] == given
    with world.core.store.reading() as conn:
        (kept,) = conn.execute("SELECT parameters || reason FROM system_order").fetchone()
    assert "abc123" not in kept
    log = f"{BASE}/machines/server-a/orders"
    assert world.client.get(log, headers=world.token).status_code == 403
    (row,) = world.client.get(log, headers=world.admin).json()
    assert row["reason"] == "with ••• please"
    assert "abc123" not in json.dumps(row)


def test_nobody_approves_a_value_they_cannot_see(world: World) -> None:
    access = json.loads(json.dumps(ACCESS))
    access["actions"][0]["parameters"] = {"key_name": {"values": ["a"]}}
    world.client.post(f"{BASE}/agent/access", json={"access": access}, headers=world.agent)
    world.revoke("system.machine.actions")
    world.grant("system.machine.actions", "machine:server-a", Mode.APPROVE)
    answer = world.ask({**RESTART, "parameters": {"key_name": "a"}})
    assert answer.json()["detail"]["code"] == "order_hidden_parameter"


def test_a_result_that_never_comes_is_told_once_and_old_orders_go(world: World) -> None:
    order = world.ask().json()["id"]
    number = world.claimed()["number"]
    told: list[Any] = []
    world.core.events.subscribe("system.order.lost", told.append)
    now = datetime.now(UTC)
    assert watch(world.core, now + timedelta(minutes=2))["orders_lost"] == 0
    assert watch(world.core, now + timedelta(minutes=4))["orders_lost"] == 1
    assert watch(world.core, now + timedelta(minutes=9))["orders_lost"] == 0
    assert [e.data["id"] for e in told] == [order]
    cases = world.client.get("/api/concierge/cases", headers=world.admin).json()["cases"]
    assert "system.order_lost" in {c["kind"] for c in cases}
    assert world.finish(number).json() == {"stored": True}  # late is better than never
    watch(world.core, now + timedelta(days=366))
    with pytest.raises(StateError):
        Orders(world.core).numbered("server-a", number)


def test_a_lost_order_is_told_after_all_when_the_watch_stopped_halfway(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    order = world.ask().json()["id"]
    world.claimed()
    told: list[str] = []
    late = datetime.now(UTC) + timedelta(minutes=4)
    publish = world.core.events.publish

    def stops(name: str, *rest: Any) -> Event:
        if name == "system.order.lost":
            raise KeyboardInterrupt  # the process ends between the mark and the notice
        return publish(name, *rest)

    monkeypatch.setattr(world.core.events, "publish", stops)
    with pytest.raises(KeyboardInterrupt):
        watch(world.core, late)
    monkeypatch.setattr(world.core.events, "publish", publish)
    broken = [True]

    def hears(event: Event) -> None:
        if broken:
            broken.clear()
            raise RuntimeError("the database is busy")
        told.append(event.data["id"])

    world.core.events.subscribe("system.order.lost", hears)
    # Whoever had to hear it failed: that is not told either.
    assert watch(world.core, late + timedelta(minutes=5))["orders_lost"] == 0
    assert told == []
    assert watch(world.core, late + timedelta(minutes=10))["orders_lost"] == 1
    assert watch(world.core, late + timedelta(minutes=15))["orders_lost"] == 0
    assert told == [order]
    (case,) = [
        c
        for c in world.client.get("/api/concierge/cases", headers=world.admin).json()["cases"]
        if c["kind"] == "system.order_lost"
    ]
    assert case["subject"] == "machine:server-a"


@pytest.mark.parametrize("event", ["lost", "differ"])
def test_a_notice_that_goes_out_twice_opens_no_closed_case(world: World, event: str) -> None:
    """The watch can stop after it told something and before it wrote that down."""
    name = {"lost": "system.order.lost", "differ": "system.orders.differ"}[event]
    kind = {"lost": "system.order_lost", "differ": "system.orders_differ"}[event]
    first = {"machine": "server-a", "id": "o_1", "numbers": "1", "unknown": 1}
    second = {**first, "id": "o_2", "numbers": "2"}

    def open_now() -> list[dict[str, Any]]:
        found = world.client.get("/api/concierge/cases", headers=world.admin)
        return [c for c in found.json()["cases"] if c["kind"] == kind]

    for data in (first, second):
        world.core.events.publish(name, "x", data)
    (case,) = open_now()
    closed = world.client.post(
        f"/api/concierge/cases/{case['id']}/close", json={"note": "seen"}, headers=world.admin
    )
    assert closed.status_code == 200, closed.text
    for data in (first, second):
        world.core.events.publish(name, "x", data)
    assert open_now() == []
    # Another order is news.
    world.core.events.publish(name, "x", {**first, "id": "o_3", "numbers": "3"})
    assert len(open_now()) == 1


def test_a_late_result_ends_the_notice_that_was_not_given_yet(world: World) -> None:
    world.ask()
    number = world.claimed()["number"]
    late = datetime.now(UTC) + timedelta(minutes=4)
    orders = Orders(world.core, now=lambda: late)
    orders.tidy()
    assert len(orders.lost_untold()) == 1
    world.finish(number)
    assert orders.lost_untold() == []


def test_an_old_lost_order_is_told_before_it_is_forgotten(world: World) -> None:
    order = world.ask().json()["id"]
    world.claimed()
    late = Orders(world.core, now=lambda: datetime.now(UTC) + timedelta(days=366))
    late.tidy()
    assert [lost["id"] for lost in late.lost_untold()] == [order]
    late.lost_told(order)
    late.tidy()
    with world.core.store.reading() as conn:
        assert conn.execute("SELECT count(*) FROM system_order").fetchone()[0] == 0


def test_orders_lost_before_the_upgrade_are_not_told_again(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "old.db")
    for step in SCHEMA.migrations:
        if step.version == 14:
            conn.execute(
                "INSERT INTO system_order (id, machine, number, status, principal, assignment,"
                " roles, actor, role, right, mode, reason, action, action_digest, policy_digest,"
                " parameters, seconds, created_at) VALUES ('mo_1', 'server-a', 1, 'lost', 'p', 'a',"
                " '[]', 'x', 'r', 'y', 'free', 'z', 'restart', 'd', 'd', '{}', 60, '2026-01-01')"
            )
        for statement in step.statements:
            conn.execute(statement)
    assert conn.execute("SELECT lost_told_at IS NOT NULL FROM system_order").fetchone()[0] == 1


def test_output_is_forgotten_after_ten_minutes_and_bounded() -> None:
    clock = [0.0]
    held = Outputs(lambda: clock[0])
    held.put("mo_1", b"\xffhello", False)
    assert held.get("mo_1") == {"text": "\ufffdhello", "truncated": False}
    clock[0] = 601
    assert held.get("mo_1") is None
    for number in range(40):
        held.put(f"mo_{number}", b"x" * 1024 * 1024, True)
    assert held.get("mo_0") is None
    assert held.get("mo_39") is not None


@pytest.mark.parametrize(
    "body",
    [
        {"status": "running"},
        {"status": "done", "output": "not base64!"},
        {"status": "done", "extra": 1},
        {"status": "done", "output": "A" * 500_000},
    ],
)
def test_a_malformed_result_is_refused(world: World, body: dict[str, Any]) -> None:
    world.ask()
    number = world.claimed()["number"]
    answer = world.client.post(
        f"{BASE}/agent/orders/{number}/result", json=body, headers=world.agent
    )
    assert answer.status_code == 400


def differ(unknown: int = 0, missing: int = 0, unchecked: int = 0) -> dict[str, int]:
    return {"unknown": unknown, "missing": missing, "unchecked": unchecked}


def compared(world: World, numbers: list[int], *, minutes: int = 60, clock: int = 0) -> Any:
    until = int(datetime.now(UTC).timestamp())
    until += clock
    body = {"since": until - minutes * 60, "until": until, "now": until, "numbers": numbers}
    return world.client.post(f"{BASE}/agent/journal", json=body, headers=world.agent)


def ran_before(world: World, **ago: float) -> int:
    """An order that was done some time ago."""
    world.ask()
    number = int(world.claimed()["number"])
    world.finish(number)
    then = (datetime.now(UTC) - timedelta(**ago)).isoformat()
    with world.core.store.transaction() as conn:
        conn.execute("UPDATE system_order SET claimed_at = ? WHERE number = ?", (then, number))
    return number


def kinds(world: World) -> set[str]:
    cases = world.client.get("/api/concierge/cases?status=open", headers=world.admin).json()
    return {c["kind"] for c in cases["cases"]}


def test_the_journal_of_the_machine_is_compared_with_the_log(world: World) -> None:
    one = ran_before(world, minutes=30)
    good = differ(0, 0)
    assert compared(world, [one]).json() == good
    assert "system.orders_differ" not in kinds(world)
    # Ran without MVD knowing it: a stolen signing key. Told once.
    assert compared(world, [one, 7]).json() == differ(1, 0)
    assert "system.orders_differ" in kinds(world)
    assert compared(world, [one, 7]).json() == good
    assert compared(world, [one, 7, 8]).json() == differ(1, 0)
    cases = world.client.get("/api/concierge/cases", headers=world.admin).json()["cases"]
    (case,) = (c for c in cases if c["kind"] == "system.orders_differ")
    assert (case["entries"], case["last"]["data"]["numbers"]) == (2, "8")  # the second as well


def compared_to(world: World, **ago: float) -> None:
    then = (datetime.now(UTC) - timedelta(**ago)).isoformat()
    with world.core.store.transaction() as conn:
        conn.execute("UPDATE system_machine SET orders_compared_to = ?", (then,))


def test_a_journal_with_a_clock_that_is_centuries_off_is_refused(world: World) -> None:
    body = {"since": 0, "until": 2**40, "now": 2**40, "numbers": []}
    answer = world.client.post(f"{BASE}/agent/journal", json=body, headers=world.agent)
    assert 400 <= answer.status_code < 500


def test_a_list_of_the_agent_is_read_up_to_its_limit(world: World) -> None:
    def send(path: str, body: dict[str, Any], room: int = 0) -> int:
        text = json.dumps(body).encode() + b" " * room  # still good JSON
        answer = world.client.post(f"{BASE}/agent/{path}", content=text, headers=world.agent)
        return int(answer.status_code)

    now = int(datetime.now(UTC).timestamp())
    longest = [2**53 - n for n in range(5000)]
    journal = {"since": now - 60, "until": now, "now": now, "numbers": longest}
    assert send("journal", journal) == 200
    assert send("journal", journal, 128 * 1024) == 400
    # The courier takes 1 MiB from the runner, and the piece it was reading.
    assert send("access", {"access": ACCESS}, 1088 * 1024) == 200
    assert send("access", {"access": ACCESS}, 1100 * 1024) == 400


def test_an_order_that_is_not_in_the_journal_is_told_once(world: World) -> None:
    compared_to(world, hours=2)
    ran_before(world, minutes=30)
    now = ran_before(world, seconds=5)
    assert compared(world, []).json() == differ(0, 1)
    compared_to(world, hours=2)  # the journal goes back ten minutes only: that hides nothing
    assert compared(world, [], minutes=10).json() == differ(0, 0, 1)
    assert compared(world, []).json() == differ(0, 0)  # ``now`` is too fresh
    compared_to(world, seconds=-600)
    assert compared(world, [now]).json() == differ(0, 0)


def test_an_order_that_still_runs_is_looked_at_later(world: World) -> None:
    compared_to(world, hours=2)
    world.ask()
    number = world.claimed()["number"]
    then = (datetime.now(UTC) - timedelta(minutes=30)).isoformat()
    with world.core.store.transaction() as conn:
        conn.execute("UPDATE system_order SET claimed_at = ?", (then,))
    assert compared(world, []).json() == differ()
    world.finish(number)
    assert compared(world, []).json() == differ(0, 1)


def test_the_clock_of_the_machine_may_differ(world: World) -> None:
    compared_to(world, hours=2)
    fresh = ran_before(world, seconds=60)
    assert compared(world, [], clock=1800).json() == differ(0, 0)
    assert compared(world, [fresh], clock=-1800).json() == differ(0, 0)


def test_a_refused_order_that_ran_is_strange(world: World) -> None:
    world.ask()
    number = world.claimed()["number"]
    world.finish(number, status="refused", code="policy_changed", exit_code=None)
    assert compared(world, [number]).json() == differ(1, 0)


def test_a_machine_only_compares_its_own_orders(world: World) -> None:
    now = int(datetime.now(UTC).timestamp())
    body = {"since": now - 2, "until": now - 1, "now": now, "numbers": []}
    refused = world.client.post(f"{BASE}/agent/journal", json=body, headers=world.token)
    assert refused.status_code in (403, 404)
    old = {"since": 1, "until": now - 9000}
    for wrong in ({"until": now + 60}, {"since": now}, old, {"numbers": ["7"]}):
        answer = world.client.post(
            f"{BASE}/agent/journal", json={**body, **wrong}, headers=world.agent
        )
        assert answer.status_code in (400, 422), wrong


def test_a_comparison_that_stays_away_is_told(world: World) -> None:
    now = datetime.now(UTC)
    assert watch(world.core, now)["orders_not_compared"] == 0  # nothing ran there
    number = ran_before(world, minutes=30)
    assert watch(world.core, now + timedelta(days=1))["orders_not_compared"] == 0
    assert watch(world.core, now + timedelta(days=3))["orders_not_compared"] == 1
    assert "system.orders_not_compared" in kinds(world)
    compared(world, [number])
    assert "system.orders_not_compared" not in kinds(world)
    # Nothing ran since: a machine that is off needs no comparison.
    assert watch(world.core, now + timedelta(days=9))["orders_not_compared"] == 0


def test_a_difference_is_told_after_all_when_nobody_could_hear_it(world: World) -> None:
    compared_to(world, hours=2)
    one = ran_before(world, minutes=30)
    told: list[tuple[str, int, int]] = []
    broken = [True]

    def hears(event: Event) -> None:
        if broken:
            broken.clear()
            raise RuntimeError("the database is busy")
        told.append((event.data["numbers"], event.data["unknown"], event.data["missing"]))

    world.core.events.subscribe("system.orders.differ", hears)
    assert compared(world, [77]).json() == differ(1, 1)
    assert told == []
    watch(world.core)
    watch(world.core)
    assert compared(world, [one, 77]).json() == differ(0, 0)
    assert told == [(f"77, {one}", 1, 1)]
