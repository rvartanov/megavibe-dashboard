"""Machines and their agents (ADR 0006 step 1): enrolment with a one-time code, the agent's
scoped token, polling and reports. Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.system import certificates

BASE = "/api/system"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[tuple[Core, TestClient]]:
    core = build_core(tmp_path / "data")
    yield core, TestClient(create_app(core))
    core.store.close()


def person(core: Core, name: str, *grants: dict[str, Any]) -> dict[str, str]:
    who = core.identities.add(name, Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    return strong_headers(core, core.identities.issue_token(who.id, "t")[1])


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def admin(core: Core) -> dict[str, str]:
    return person(
        core,
        f"admin-{len(core.identities.all())}",
        {"role": "system-operator"},
        {"pattern": "system.machine.manage"},
    )


def enrol(client: TestClient, machine: str, code: str) -> Any:
    return client.post(
        f"{BASE}/agent/enrol", json={"machine": machine, "code": code, "version": "0.1"}
    )


def report(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "version": "0.1",
        "caddy": {
            "version": "v2.11",
            "sites": [
                {"host": "app.example.test", "managed": False, "upstreams": ["127.0.0.1:8080"]}
            ],
        },
        "listeners": [{"bind": "127.0.0.1", "port": 8080, "process": "app-a"}],
        "certificates": [{"host": "app.example.test", "issuer": "acme", "not_after": "2027-03-01"}],
        "tailscale": [],
    }
    body.update(overrides)
    return body


def enrolled(core: Core, client: TestClient, machine: str = "server-a") -> dict[str, str]:
    made = client.post(f"{BASE}/machines", json={"name": machine}, headers=admin(core))
    assert made.status_code == 201, made.text
    answer = enrol(client, machine, made.json()["code"])
    assert answer.status_code == 200, answer.text
    return bearer(answer.json()["token"])


def test_making_a_machine_needs_the_exact_risky_grant(world: tuple[Core, TestClient]) -> None:
    core, client = world
    operator = person(core, "operator", {"role": "system-operator"})
    everything = person(core, "everything", {"pattern": "*"})
    for auth in (operator, everything):
        refused = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=auth)
        assert refused.status_code == 403
    # The operator role reads machines.
    assert client.get(f"{BASE}/machines", headers=operator).json() == []
    made = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=admin(core))
    assert made.status_code == 201
    assert made.json()["machine"] == "server-a"
    assert len(made.json()["code"]) >= 24
    entry = core.audit.entries()[-1]
    assert entry.action == "system.machine.manage"
    assert made.json()["code"] not in entry.target


def test_a_machine_name_is_checked_and_unique(world: tuple[Core, TestClient]) -> None:
    core, client = world
    auth = admin(core)
    bad = client.post(f"{BASE}/machines", json={"name": "Server A"}, headers=auth)
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "machine_name_invalid"
    assert (
        client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=auth).status_code == 201
    )
    again = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=auth)
    assert again.json()["detail"]["code"] == "machine_exists"


def test_enrolment_trades_the_code_once_for_a_scoped_token(world: tuple[Core, TestClient]) -> None:
    core, client = world
    made = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=admin(core))
    code = made.json()["code"]
    assert enrol(client, "server-a", "x" * 32).status_code == 401
    assert enrol(client, "server-b", code).status_code == 401
    first = enrol(client, "server-a", code)
    assert first.status_code == 200
    assert first.json()["scope"] == "machine:server-a"
    used = enrol(client, "server-a", code)
    assert used.status_code == 401
    assert used.json()["detail"]["code"] == "enrol_code_invalid"
    agent = core.identities.by_name("machine.server-a")
    assert agent is not None
    assert agent.kind is Kind.AGENT
    grants = core.permissions.grants(agent)
    assert {(g.pattern, g.scope) for g in grants} == {
        ("system.agent.poll", "machine:server-a"),
        ("system.agent.report", "machine:server-a"),
    }
    assert core.audit.entries()[-1].action == "system.machine.enrol"


def test_the_agent_token_stays_restricted_when_the_principal_gains_rights(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    auth = admin(core)
    enrolled(core, client)
    agent = core.identities.by_name("machine.server-a")
    assert agent is not None
    core.permissions.grant(agent, by=agent, bootstrap=True, role="system-viewer")
    code = client.post(f"{BASE}/machines/server-a/code", headers=auth).json()["code"]
    token = bearer(enrol(client, "server-a", code).json()["token"])
    assert client.get(f"{BASE}/machines", headers=token).status_code == 403
    assert client.get(f"{BASE}/routes", headers=token).status_code == 403
    assert client.get(f"{BASE}/agent/desired", headers=token).status_code == 200


def test_enrolment_and_its_audit_entry_commit_together(
    world: tuple[Core, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client = world
    code = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=admin(core)).json()[
        "code"
    ]

    def broken(*args: Any) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(core.audit, "append", broken)
    with pytest.raises(OSError, match="disk full"):
        enrol(client, "server-a", code)
    monkeypatch.undo()
    # Nothing was used up: the same code still enrols.
    assert core.identities.by_name("machine.server-a") is None
    assert enrol(client, "server-a", code).status_code == 200


def test_an_expired_code_does_not_enrol(world: tuple[Core, TestClient]) -> None:
    core, client = world
    code = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=admin(core)).json()[
        "code"
    ]
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat(timespec="seconds")
    with core.store.transaction() as conn:
        conn.execute("UPDATE system_machine SET code_expires = ?", (past,))
    assert enrol(client, "server-a", code).status_code == 401


def test_the_agent_polls_and_reports_only_for_its_own_machine(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    agent = enrolled(core, client)
    polled = client.get(f"{BASE}/agent/desired", params={"version": "0.2"}, headers=agent)
    assert polled.status_code == 200
    assert polled.json() == {
        "machine": "server-a",
        "revision": 0,
        "routes": [],
        "file": "# Managed by MVD: changes here are overwritten. Revision 0.\n",
        "checks": [],
        "devices": [],
    }
    sent = client.post(f"{BASE}/agent/report", json=report(), headers=agent)
    assert sent.json() == {"stored": True, "changed": True}
    entry = core.audit.entries()[-1]
    assert entry.action == "system.agent.report"
    assert "app.example.test" not in entry.target
    audited = len(core.audit.entries())
    # The same report again is a sign of life, not a change: no audit entry.
    # Nor does it make every open page read its lists again.
    mark = core.store.change_mark()
    again = client.post(f"{BASE}/agent/report", json=report(), headers=agent)
    assert again.json() == {"stored": True, "changed": False}
    assert core.store.change_mark() == mark
    # A service that fails is told, although it is not audited; so is a machine that was silent.
    failed = {**report(), "inventory": {"services": [{"name": "web.service", "state": "failed"}]}}
    client.post(f"{BASE}/agent/report", json=failed, headers=agent)
    mark = core.store.change_mark()
    failed["inventory"]["services"][0]["state"] = "active"
    client.post(f"{BASE}/agent/report", json=failed, headers=agent)
    assert core.store.change_mark() != mark
    with core.store.transaction() as conn:
        conn.execute("UPDATE system_machine SET last_seen = '2026-01-01T00:00:00+00:00'")
    mark = core.store.change_mark()
    client.post(f"{BASE}/agent/report", json=failed, headers=agent)
    assert core.store.change_mark() != mark
    client.post(f"{BASE}/agent/report", json=report(), headers=agent)
    audited = len(core.audit.entries())
    client.post(f"{BASE}/agent/report", json=report(), headers=agent)
    assert len(core.audit.entries()) == audited
    # The agent cannot read machines, routes or anything else.
    assert client.get(f"{BASE}/machines", headers=agent).status_code == 403
    assert client.get(f"{BASE}/routes", headers=agent).status_code == 403
    viewer = person(core, "viewer", {"role": "system-viewer"})
    shown = client.get(f"{BASE}/machines/server-a", headers=viewer).json()
    assert shown["enrolled"] is True
    assert shown["counts"] == {"sites": 1, "listeners": 1, "certificates": 1, "tailscale": 0}
    assert shown["report"]["caddy"]["sites"][0]["host"] == "app.example.test"
    assert shown["agent_version"] == "0.1"


def test_a_person_is_not_a_machine(world: tuple[Core, TestClient]) -> None:
    core, client = world
    someone = person(core, "someone", {"pattern": "system.agent.*"})
    answer = client.post(f"{BASE}/agent/report", json=report(), headers=someone)
    assert answer.status_code == 403
    assert answer.json()["detail"]["code"] == "not_a_machine"


def test_a_report_of_unknown_shape_or_size_is_refused(world: tuple[Core, TestClient]) -> None:
    core, client = world
    agent = enrolled(core, client)
    assert client.post(f"{BASE}/agent/report", json={"oops": 1}, headers=agent).status_code == 400
    many = [{"bind": "127.0.0.1", "port": 1000 + i} for i in range(501)]
    too_many = client.post(f"{BASE}/agent/report", json=report(listeners=many), headers=agent)
    assert too_many.status_code == 400
    big = client.post(
        f"{BASE}/agent/report",
        content=b'{"version":"' + b"x" * (300 * 1024) + b'"}',
        headers={**agent, "Content-Type": "application/json"},
    )
    assert big.status_code == 400

    def chunks() -> Iterator[bytes]:
        yield b'{"version":"'
        for _ in range(400):
            yield b"x" * 1024
        yield b'"}'

    streamed = client.post(
        f"{BASE}/agent/report",
        content=chunks(),
        headers={**agent, "Content-Type": "application/json"},
    )
    assert streamed.status_code == 400


@pytest.mark.parametrize("stream", [False, True])
def test_the_small_addresses_of_the_agent_read_a_small_body_only(
    world: tuple[Core, TestClient], stream: bool
) -> None:
    core, client = world
    made = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=admin(core))
    code = {"machine": "server-a", "code": made.json()["code"], "version": "0.1"}

    def send(path: str, body: dict[str, Any], room: int, **headers: str) -> Any:
        text = json.dumps(body).encode() + b" " * room  # still good JSON
        content = iter([text[:50], text[50:]]) if stream else text
        return client.post(f"{BASE}/agent/{path}", content=content, headers=headers)

    # Nobody has to sign in for this one.
    assert send("enrol", code, 5000).status_code == 400
    answer = send("enrol", code, 0)  # the code was not used up
    assert answer.status_code == 200
    agent = bearer(answer.json()["token"])
    applied = {"revision": 0, "ok": True}
    assert send("applied", applied, 5000, **agent).status_code == 400
    assert send("applied", applied, 0, **agent).status_code == 200


def test_a_new_code_cuts_off_the_old_agent_and_removal_cuts_off_all(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    old = enrolled(core, client)
    auth = admin(core)
    code = client.post(f"{BASE}/machines/server-a/code", headers=auth).json()["code"]
    # Until the new code is used the old agent keeps working.
    assert client.get(f"{BASE}/agent/desired", headers=old).status_code == 200
    new = bearer(enrol(client, "server-a", code).json()["token"])
    assert client.get(f"{BASE}/agent/desired", headers=old).status_code == 401
    assert client.get(f"{BASE}/agent/desired", headers=new).status_code == 200
    assert client.delete(f"{BASE}/machines/server-a", headers=auth).json() == {"removed": True}
    assert "machine=server-a" in core.audit.entries()[-1].target
    assert client.get(f"{BASE}/agent/desired", headers=new).status_code == 401
    assert client.get(f"{BASE}/machines", headers=auth).json() == []
    # The name stays taken: the old principal is never handed out again.
    again = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=auth)
    assert again.json()["detail"]["code"] == "machine_exists"
    old_agent = core.identities.by_name("machine.server-a")
    assert old_agent is not None
    assert not old_agent.active


def test_an_existing_principal_with_the_agent_name_is_never_taken_over(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    core.identities.add("machine.server-a", Kind.AGENT)
    taken = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=admin(core))
    assert taken.status_code == 409
    assert taken.json()["detail"]["code"] == "machine_exists"


def test_the_agent_records_who_made_the_machine(world: tuple[Core, TestClient]) -> None:
    core, client = world
    who = core.identities.add("maker", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, pattern="system.machine.manage")
    auth = strong_headers(core, core.identities.issue_token(who.id, "t")[1])
    code = client.post(f"{BASE}/machines", json={"name": "server-a"}, headers=auth).json()["code"]
    assert enrol(client, "server-a", code).status_code == 200
    agent = core.identities.by_name("machine.server-a")
    assert agent is not None
    assert core.identities.created_by(agent.id) == who.id


def test_a_right_on_one_machine_shows_that_machine_only(world: tuple[Core, TestClient]) -> None:
    core, client = world
    for machine in ("server-a", "server-b"):
        enrolled(core, client, machine)
    read = {"pattern": "system.machine.read"}
    one = person(core, "one-machine", {**read, "scope": "machine:server-a"})
    none = person(core, "none", {"pattern": "system.route.read"})
    every = person(core, "every", read)

    def names(auth: dict[str, str]) -> list[str]:
        return [m["name"] for m in client.get(f"{BASE}/machines", headers=auth).json()]

    assert names(one) == ["server-a"]
    assert names(every) == ["server-a", "server-b"]
    assert client.get(f"{BASE}/machines", headers=none).status_code == 403
    assert client.get(f"{BASE}/machines/server-a", headers=one).json()["name"] == "server-a"
    # Refused in the same way whether the machine exists or not.
    for other in ("server-b", "server-z"):
        assert client.get(f"{BASE}/machines/{other}", headers=one).status_code == 403


def test_unknown_machines_are_told(world: tuple[Core, TestClient]) -> None:
    core, client = world
    auth = admin(core)
    assert client.get(f"{BASE}/machines/server-z", headers=auth).status_code == 404
    assert client.post(f"{BASE}/machines/server-z/code", headers=auth).status_code == 404
    assert client.delete(f"{BASE}/machines/server-z", headers=auth).status_code == 404


def test_certificates_of_machines_come_soonest_first(world: tuple[Core, TestClient]) -> None:
    core, client = world
    agent = enrolled(core, client)
    certs = [
        {"host": "late.example.test", "issuer": "Example CA", "not_after": "2099-03-01"},
        {"host": "gone.example.test", "issuer": None, "not_after": "2020-03-01T00:00:00+00:00"},
        {"host": "odd.example.test", "issuer": None, "not_after": "soon"},
    ]
    sent = client.post(f"{BASE}/agent/report", json=report(certificates=certs), headers=agent)
    assert sent.status_code == 200, sent.text
    rows = client.get(f"{BASE}/certificates", headers=admin(core)).json()
    assert [(c["domain"], c["state"], c["machine"]) for c in rows] == [
        ("gone.example.test", "expired", "server-a"),
        ("late.example.test", "valid", "server-a"),
        ("odd.example.test", "unknown", "server-a"),
    ]
    # Without the right to read machines, what they serve stays out.
    narrow = person(core, "narrow", {"pattern": "system.certificate.read"})
    assert client.get(f"{BASE}/certificates", headers=narrow).json() == []


def test_a_right_on_some_machines_covers_their_certificates_too(
    world: tuple[Core, TestClient],
) -> None:
    core, client = world
    for machine in ("server-a", "server-ab", "server-b"):
        agent = enrolled(core, client, machine)
        cert = {"host": f"{machine}.example.test", "issuer": None, "not_after": "2099-03-01"}
        sent = client.post(f"{BASE}/agent/report", json=report(certificates=[cert]), headers=agent)
        assert sent.status_code == 200, sent.text
    certificates = {"pattern": "system.certificate.read"}
    read = {"pattern": "system.machine.read"}

    def seen(auth: dict[str, str]) -> tuple[list[str], list[str]]:
        rows = client.get(f"{BASE}/certificates", headers=auth).json()
        machines = client.get(f"{BASE}/machines", headers=auth).json()
        return sorted(c["machine"] for c in rows), [m["name"] for m in machines]

    one = person(core, "one-machine", certificates, {**read, "scope": "machine:server-a"})
    assert seen(one) == (["server-a"], ["server-a"])
    but = person(core, "all-but-one", certificates, {**read, "excluded": ["machine:server-b"]})
    assert seen(but) == (["server-a", "server-ab"], ["server-a", "server-ab"])
    assert client.get(f"{BASE}/machines/server-b", headers=but).status_code == 403
    gone = person(core, "gone", certificates, {**read, "scope": "machine:server-z"})
    assert seen(gone) == ([], [])


def test_a_machine_row_says_what_needs_a_look(world: tuple[Core, TestClient]) -> None:
    core, client = world
    agent = enrolled(core, client)
    boss = admin(core)
    row = client.get(f"{BASE}/machines", headers=boss).json()[0]
    assert (row["unmanaged"], row["next_expiry"], row["paused"]) == (0, None, False)
    certs = [
        {"host": "late.example.test", "issuer": None, "not_after": "2099-03-01"},
        {"host": "app.example.test", "issuer": None, "not_after": "2098-03-01"},
    ]
    body = report(
        caddy={
            "version": "v2.11",
            "sites": [
                {"host": "app.example.test", "managed": True, "upstreams": []},
                {"host": "late.example.test", "managed": False, "upstreams": []},
            ],
        },
        certificates=certs,
    )
    assert client.post(f"{BASE}/agent/report", json=body, headers=agent).status_code == 200
    row = client.get(f"{BASE}/machines", headers=boss).json()[0]
    assert (row["unmanaged"], row["next_expiry"]) == (1, "2098-03-01T00:00:00+00:00")
    assert "certificates" not in row
    one = client.get(f"{BASE}/machines/server-a", headers=boss).json()
    assert [c["domain"] for c in one["certificates"]] == ["app.example.test", "late.example.test"]


@pytest.mark.parametrize(
    ("written", "shown"),
    [
        ("2099-01-01T00:00:00+05:30:15", "2098-12-31T18:29:45+00:00"),
        ("2099-01-01", "2099-01-01T00:00:00+00:00"),
        ("9999-12-31T23:59:59-05:00", None),
        ("soon", None),
    ],
)
def test_an_agents_date_is_one_every_browser_reads(written: str, shown: str | None) -> None:
    found = certificates.when(written)
    assert (None if found is None else found.isoformat()) == shown
