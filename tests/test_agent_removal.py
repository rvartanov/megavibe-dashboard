"""Removing a paused agent for good (``mvd.core.removal``): what goes, what stays under its
name, who may do it, the same on the command line, and the old vault. Synthetic data."""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_principals_detail import _admin, _bearer, _strong
from test_security_compat import FIXTURES, KEY, LISTEN, TOKENS, call
from test_wake_claude import TASK, TASK_KEY

from mvd import cli, security
from mvd.app import DOMAINS, build_core, create_app
from mvd.communication.conversations import Conflict, ConversationError, Conversations
from mvd.communication.hub_compat import authenticate
from mvd.communication.hub_import import HubImportError, read_people
from mvd.communication.requests import Requests
from mvd.concierge import own
from mvd.core import removal
from mvd.core.context import Core
from mvd.core.identity import IdentityError, Kind, Principal, token_hash
from mvd.core.oauth import digest
from mvd.core.permissions import GrantError
from mvd.core.roles import RoleError
from mvd.core.sessions import COOKIE, FRESH_MINUTES
from mvd.core.storage import utc_now
from mvd.core.wake import WakeError, key_name
from mvd.docs.proposals import Proposals
from mvd.security import compat
from mvd.security.importer import SERVICE_PRINCIPAL, ImportError_, run_import
from mvd.security.service import Settings
from mvd.security.vault import Vault, VaultError

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
LATER = "2999-01-01T00:00:00+00:00"
API = "/api/core/principals"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


HUB_KEY = "hub_" + "A" * 43


def _busy_agent(core: Core, admin: Principal, name: str = "agent-a") -> tuple[Principal, str]:
    """An agent with one of everything, paused; with its key."""
    agent = core.identities.add(name, Kind.AGENT)
    core.identities.set_display_name(agent.id, name.replace("-", " ").title())
    role = core.roles.create_role(f"role-{name}", by=admin)
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    _, key = core.identities.issue_token(agent.id, "key", assignment=assignment.id)
    group = core.roles.create_group(f"group-{name}", by=admin)
    core.roles.add_member(group.id, agent, by=admin)
    core.permissions.grant(agent, by=admin, pattern="communication.conversation.read")
    core.wakes.set_schedule(agent.id, 30, admin)
    under = core.identities.add(f"{name}-2", Kind.AGENT)
    core.identities.set_connection_of(under.id, agent.id)
    core.identities.set_active(under.id, False)
    now = utc_now()
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO oauth_grant (id, client, principal, assignment, resource, refresh_hash,"
            " expires_at, created_by, created_at) VALUES (?, 'c', ?, ?, 'r', ?, ?, ?, ?)",
            (f"og_{name}", agent.id, assignment.id, digest(f"r{name}"), LATER, admin.id, now),
        )
        conn.execute(
            "INSERT INTO oauth_access VALUES (?, ?, ?)", (digest(f"a{name}"), f"og_{name}", LATER)
        )
        conn.execute(
            "INSERT INTO approval (id, principal, actor, action, digest, summary, created_at,"
            " expires_at) VALUES (?, ?, 'agent:a', 'core.token.issue', 'd', 's', ?, ?)",
            (f"ap_{name}", agent.id, now, LATER),
        )
        conn.execute(
            "INSERT INTO comm_hub_token (id, hash, principal, label, created_at)"
            " VALUES (?, ?, ?, 'hub', ?)",
            (f"ht_{name}", token_hash(HUB_KEY if name == "agent-a" else name), agent.id, now),
        )
        conn.execute(
            "INSERT INTO dropbox (name, title, about, created_by, created_at)"
            " VALUES (?, 'Box', '', ?, ?)",
            (f"box-{name}", admin.id, now),
        )
        conn.execute(
            "INSERT INTO dropbox_receiver VALUES (?, 'principal', ?)", (f"box-{name}", agent.id)
        )
    talks = Conversations(core.store)
    talk = talks.start(admin, "Talk", members=[agent.id])
    talks.post(agent, talk, "written by the agent")
    Requests(core.store, talks).ask(
        agent,
        talk,
        person=admin.id,
        worker=None,
        kind="work",
        summary="May I?",
        action="Do the work",
        may_decide=lambda _: True,
        principal=core.identities.get,
    )
    Proposals(core.store).propose(agent, f"notes/{name}", "# Notes", 0)
    core.identities.set_active(agent.id, False)
    return agent, key


def test_what_goes_goes_and_what_it_wrote_stays(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    agent, key = _busy_agent(core, admin)
    _strong(core, client, admin)
    seen = client.get(f"{API}/{agent.id}/removal").json()
    assert seen["refused"] is None
    assert seen["goes"] == {
        "keys": 1,
        "oauth": 1,
        "roles": 1,
        "rights": 1,
        "groups": 1,
        "wake": 1,
        "asked": 1,
        "connections": 1,
        "conversations": 1,
        "hub_keys": 1,
        "requests": 1,
        "dropboxes": 1,
        "proposals": 1,
    }
    assert seen["stays"]["messages"] >= 1
    before = [tuple(e.__dict__.items()) for e in core.audit.entries()]

    answer = client.delete(f"{API}/{agent.id}", headers=ORIGIN)
    assert (answer.status_code, answer.json()["removed"]) == (200, True)

    # The hub key would work for an agent that is there and active; this one is gone twice.
    assert authenticate(core, [f"Bearer {HUB_KEY}"]) is None
    # Nothing it had is left, and the overview agrees.
    left = removal.overview(core, agent)
    assert (left.refused, left.goes, left.stays) == (removal.UNKNOWN, {}, seen["stays"])
    assert core.identities.authenticate(key) is None
    assert core.oauth.lookup("aagent-a", issuer=MVD) is None
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM oauth_access").fetchone()[0] == 0
        assert conn.execute("SELECT revoked_at FROM comm_hub_token").fetchone()[0] is not None
        assert conn.execute("SELECT status FROM docs_proposal").fetchone()[0] == "withdrawn"
        step = conn.execute("SELECT author FROM docs_proposal_step WHERE kind = 'withdrawn'")
        assert [r[0] for r in step] == [admin.id]  # who removed it, not the agent itself
        assert conn.execute("SELECT status FROM approval").fetchone()[0] == "rejected"
        asked = conn.execute("SELECT status, closed_how FROM comm_request").fetchone()
        assert tuple(asked) == ("pending", "withdrawn")  # never a yes
        wrote = conn.execute(
            "SELECT p.name FROM comm_message m JOIN principal p ON p.id = m.author"
            " WHERE m.body = 'written by the agent'"
        ).fetchone()
        assert wrote[0] == "agent-a"
    # In no list, and there for nobody to act on.
    assert agent.id not in {p["id"] for p in client.get(API).json()}
    assert agent.id not in {p.id for p in core.identities.all()}
    assert agent.id in {p.id for p in core.identities.all(removed=True)}
    assert client.get(f"{API}/{agent.id}").status_code == 404
    assert client.get(f"{API}/{agent.id}/tokens").status_code == 404
    assert client.delete(f"{API}/{agent.id}", headers=ORIGIN).status_code == 404
    woken = client.put(f"{API}/{agent.id}/active", json={"active": True}, headers=ORIGIN)
    assert woken.status_code == 404
    # Its paused connection is an agent of its own now.
    assert core.identities.connected() == {}
    # The log only grew, and its chain holds.
    entries = core.audit.entries()
    assert [tuple(e.__dict__.items()) for e in entries][: len(before)] == before
    assert core.audit.verify().ok
    assert any(
        e.action == removal.MANAGE and "remove name=agent-a" in e.target and e.outcome == "ok"
        for e in entries
    )


def test_the_name_is_never_given_out_again(core: Core) -> None:
    admin = _admin(core)
    agent, _ = _busy_agent(core, admin)
    other = core.identities.add("agent-b", Kind.AGENT)
    removal.remove(core, agent.id, admin)
    for kind in Kind:
        with pytest.raises(IdentityError):
            core.identities.add("agent-a", kind)
    with pytest.raises(IdentityError):
        core.identities.set_display_name(other.id, "Agent A")
    role = core.roles.create_role("fresh", by=admin)
    with pytest.raises(RoleError):
        core.roles.connect(role.id, "agent-a", by=admin, days=1)
    # And nothing brings the account itself back.
    with pytest.raises(IdentityError):
        core.identities.set_active(agent.id, True)
    with pytest.raises(IdentityError):
        core.identities.issue_token(agent.id, "again")
    with pytest.raises(IdentityError):
        core.identities.set_connection_of(agent.id, other.id)
    with pytest.raises(IdentityError):
        core.identities.set_connection_of(other.id, agent.id)
    with pytest.raises(RoleError):
        core.roles.assign(role.id, by=admin, principal=agent)
    with pytest.raises(GrantError):
        core.permissions.grant(agent, by=admin, pattern="core.audit.read")
    with pytest.raises(WakeError):
        core.wakes.set_schedule(agent.id, 30, admin)
    with pytest.raises(ConversationError):
        Conversations(core.store).start(admin, "New", members=["agent-a"])
    for change in (
        "UPDATE principal SET active = 1 WHERE id = ?",
        "UPDATE principal SET removed_at = NULL WHERE id = ?",
        "UPDATE principal SET name = 'free-again' WHERE id = ?",
        "DELETE FROM principal WHERE id = ?",
    ):
        with pytest.raises(sqlite3.IntegrityError), core.store.transaction() as conn:
            conn.execute(change, (agent.id,))


def test_who_stays(core: Core) -> None:
    admin = _admin(core)
    active = core.identities.add("active", Kind.AGENT)
    head = core.identities.add("head", Kind.AGENT)
    under = core.identities.add("under", Kind.AGENT)
    core.identities.set_connection_of(under.id, head.id)
    core.identities.set_active(head.id, False)
    person = core.identities.add("person-a", Kind.PERSON)
    core.identities.set_active(person.id, False)
    machine = core.identities.add("machine.server-a", Kind.AGENT)
    core.identities.set_active(machine.id, False)
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO system_machine (name, created_at, created_by, creator, principal)"
            " VALUES ('server-a', ?, 'x', ?, ?)",
            (utc_now(), admin.id, machine.id),
        )
    own.make_agent(core)
    concierge = own.agent_id(core)
    assert concierge is not None
    core.identities.set_active(concierge, False)
    for one, code in (
        (active.id, removal.ACTIVE),
        (head.id, removal.CONNECTIONS),
        (person.id, removal.PERSON),
        (machine.id, removal.MACHINE),
        (concierge, removal.BUILTIN),
        ("p_nobody", removal.UNKNOWN),
    ):
        with pytest.raises(removal.RemovalError) as refused:
            removal.remove(core, one, admin)
        assert refused.value.code == code
        assert core.identities.present(one) is not None or code == removal.UNKNOWN
    # Paused as well, the connection no longer keeps its agent.
    core.identities.set_active(under.id, False)
    removal.remove(core, head.id, admin)
    # The account of a machine that is gone is like any other.
    with core.store.transaction() as conn:
        conn.execute("DELETE FROM system_machine")
    removal.remove(core, machine.id, admin)


def test_only_a_person_with_the_right_in_a_strong_sign_in(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.identities.set_active(agent.id, False)
    url = f"{API}/{agent.id}"
    # Not with a key of a person, nor as an agent that holds the right.
    keeper = core.identities.add("keeper", Kind.AGENT)
    for action in (removal.MANAGE, "core.principal.read"):
        core.permissions.grant(keeper, by=admin, pattern=action)
    for who in (admin, keeper):
        assert client.delete(url, headers=_bearer(core, who)).status_code == 403
    # Not in a session that did not start with a passkey or a second step.
    token, _ = core.identities.issue_token(admin.id, "plain")
    sid, _, _ = core.sessions.start(token)
    client.cookies.set(COOKIE, sid)
    weak = client.delete(url, headers=ORIGIN)
    assert weak.status_code == 403
    # Not without the right; the overview says nothing either.
    reader = core.identities.add("reader", Kind.PERSON)
    core.permissions.grant(reader, by=admin, pattern="core.principal.read")
    _strong(core, client, reader)
    assert client.delete(url, headers=ORIGIN).status_code == 403
    assert client.get(f"{url}/removal").status_code == 403
    assert core.identities.present(agent.id) is not None
    _strong(core, client, admin)
    assert client.delete(url, headers={"Origin": "https://other.example.test"}).status_code == 403
    active = core.identities.add("active", Kind.AGENT)
    refused = client.delete(f"{API}/{active.id}", headers=ORIGIN)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "active")
    assert client.delete(url, headers=ORIGIN).status_code == 200


def test_a_sign_in_of_a_while_ago_is_not_enough(core: Core, client: TestClient) -> None:
    admin = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.identities.set_active(agent.id, False)
    _strong(core, client, admin)
    with core.store.transaction() as conn:
        long_ago = (datetime.now(UTC) - timedelta(minutes=FRESH_MINUTES + 1)).isoformat()
        conn.execute("UPDATE web_session SET created_at = ?", (long_ago,))
    assert client.delete(f"{API}/{agent.id}", headers=ORIGIN).status_code == 403
    assert core.identities.present(agent.id) is not None


def test_nobody_else_gets_the_name_people_read(core: Core) -> None:
    admin = _admin(core)
    agent = core.identities.add("bot-17", Kind.AGENT)
    core.identities.set_display_name(agent.id, "Ledger Keeper")
    core.identities.set_active(agent.id, False)
    other = core.identities.add("bot-18", Kind.AGENT)
    removal.remove(core, agent.id, admin)
    with pytest.raises(IdentityError):
        core.identities.set_display_name(other.id, "Ledger Keeper")
    with pytest.raises(IdentityError):
        core.identities.add("ledger-keeper", Kind.AGENT)


@pytest.mark.parametrize("filled", [False, True])
def test_mvd_does_not_take_over_a_removed_agent(core: Core, filled: bool) -> None:
    admin = _admin(core)
    old = core.identities.add("concierge", Kind.AGENT)
    if filled:
        own.make_role(core)
        role = core.roles.role_by_name("concierge")
        assert role is not None
        with core.store.transaction() as conn:
            conn.execute(
                "INSERT INTO assignment (id, role, principal, grp, created_by, created_at)"
                " VALUES ('a_old', ?, ?, NULL, ?, ?)",
                (role.id, old.id, admin.actor, utc_now()),
            )
    core.identities.set_active(old.id, False)
    removal.remove(core, old.id, admin)
    own.make_agent(core)
    made = own.agent_id(core)
    assert made is not None
    assert made != old.id
    assert core.identities.present(made) is not None


def test_a_withdrawn_request_of_a_removed_agent_stays_closed(core: Core) -> None:
    admin = _admin(core)
    agent, _ = _busy_agent(core, admin)
    removal.remove(core, agent.id, admin)
    talks = Conversations(core.store)
    requests = Requests(core.store, talks)
    with core.store.reading() as conn:
        found = str(conn.execute("SELECT id FROM comm_request").fetchone()[0])
    one = requests.get(found)
    with pytest.raises(Conflict, match="no longer active"):
        requests.reopen(
            admin,
            talks.visible(admin, one.conversation),
            one.id,
            principal=core.identities.get,
        )


def test_the_hub_import_leaves_a_removed_agent_alone(core: Core) -> None:
    admin = _admin(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.identities.set_active(agent.id, False)
    hub = sqlite3.connect(":memory:")
    hub.execute("CREATE TABLE participant (id, name, kind, active, created_at)")
    hub.execute("INSERT INTO participant VALUES ('h1', 'agent-a', 'agent', 1, '1')")
    assert read_people(hub, core.identities).participants["h1"].existing == agent.id
    removal.remove(core, agent.id, admin)
    with pytest.raises(HubImportError, match="removed"):
        read_people(hub, core.identities)
    hub.close()


def test_a_failure_leaves_everything(core: Core, monkeypatch: pytest.MonkeyPatch) -> None:
    admin = _admin(core)
    agent, _ = _busy_agent(core, admin)
    before = removal.overview(core, agent)

    def broken(_: str) -> bool:
        raise RuntimeError("disk")

    monkeypatch.setattr(core.wakes, "clear", broken)
    with pytest.raises(RuntimeError):
        removal.remove(core, agent.id, admin)
    assert removal.overview(core, agent) == before


# -- the command on the server ----------------------------------------------------------------


def _op(data: Path, *args: str) -> int:
    return cli.main(
        ["operator", "remove", "--data", str(data), "--admin", "admin-a", *args], {"MVD_LANG": "en"}
    )


def test_the_command_shows_first_and_removes_with_apply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    assert cli.main(["init", "--data", str(data), "--admin", "admin-a"], {"MVD_LANG": "en"}) == 0
    core = build_core(data)
    admin = core.identities.by_name("admin-a")
    assert admin is not None
    names = ("agent-a", "agent-b")
    for name in names:
        _busy_agent(core, admin, name)
    core.identities.add("active", Kind.AGENT)
    entries = len(core.audit.entries())
    core.store.close()
    both = [part for name in names for part in ("--agent", name)]
    capsys.readouterr()

    assert _op(data, *both) == 0
    out = capsys.readouterr().out
    assert all(n in out for n in names)
    assert "keys: 1" in out
    assert "messages: " in out
    # One that cannot go, or is not there, stops all of them.
    assert _op(data, *both, "--agent", "active", "--apply") == 1
    assert "active stays: Still active" in capsys.readouterr().err
    assert _op(data, *both, "--agent", "nobody", "--apply") == 1
    core = build_core(data)
    assert len(core.audit.entries()) == entries
    assert all(core.identities.present(core.identities.by_name(n).id) for n in names)  # type: ignore[union-attr]
    core.store.close()

    assert _op(data, *both, "--apply") == 0
    assert "Removed: 2." in capsys.readouterr().out
    core = build_core(data)
    try:
        assert not set(names) & {p.name for p in core.identities.all()}
        mine = [e for e in core.audit.entries() if "remove via=cli" in e.target]
        assert [e.outcome for e in mine] == ["ok", "ok"]
        assert core.audit.verify().ok
    finally:
        core.store.close()
    # Run again: there is no such agent any more.
    assert _op(data, *both, "--apply") == 1


def _wakes_with_a_key(core: Core, name: str, admin: Principal) -> Principal:
    agent = core.identities.by_name(name) or core.identities.add(name, Kind.AGENT)
    core.identities.set_active(agent.id, True)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, admin)
    core.identities.set_active(agent.id, False)
    return agent


# -- the old vault ----------------------------------------------------------------------------


@pytest.fixture
def vault_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURES / "ss-vault-v3.sqlite3", directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    return directory


def _with_vault(data: Path, settings: Settings) -> Core:
    domains = [security.domain(settings) if d.name == "security" else d for d in DOMAINS]
    return build_core(data, domains=domains)


def _imported(core: Core, name: str) -> Principal:
    found = core.identities.by_name("vault-" + TOKENS[name]["id"][:8])
    assert found is not None
    core.identities.set_active(found.id, False)
    return found


def test_an_old_vault_key_is_dead_on_both_sides(tmp_path: Path, vault_dir: Path) -> None:
    settings = Settings(directory=vault_dir, key=KEY)
    core = _with_vault(tmp_path / "data", settings)
    vault = Vault(vault_dir, KEY)
    try:
        run_import(core, vault, apply=True)
        admin = _admin(core, risky=())
        for name in ("read_demo", "policy", "admin2"):
            agent = _imported(core, name)
            assert removal.overview(core, agent).goes["vault_keys"] == 1
            removal.remove(core, agent.id, admin)
        dead = {r.id for r in vault.token_rows() if r.revoked_at is not None}
        assert {TOKENS[n]["id"] for n in ("read_demo", "policy", "admin2")} <= dead
        assert TOKENS["rw_all"]["id"] not in dead
        old = TestClient(
            compat.compat_app(core, LISTEN, settings),
            base_url=f"http://{LISTEN}",
            client=("127.0.0.1", 50000),
        )
        body = {"folder": "demo", "name": "example-service"}
        assert call(old, "get", body, "read_demo").status_code == 403
        assert call(old, "get", body, "rw_all").status_code == 200
    finally:
        core.store.close()


def test_without_the_vault_such_an_agent_stays(tmp_path: Path, vault_dir: Path) -> None:
    data = tmp_path / "data"
    core = _with_vault(data, Settings(directory=vault_dir, key=KEY))
    run_import(core, Vault(vault_dir, KEY), apply=True)
    core.store.close()
    core = _with_vault(data, Settings(directory=tmp_path / "nowhere", key=KEY))
    try:
        admin = _admin(core, risky=())
        agent = _imported(core, "read_demo")
        before = removal.overview(core, agent)
        assert before.refused == removal.VAULT
        with pytest.raises(removal.RemovalError) as refused:
            removal.remove(core, agent.id, admin)
        assert refused.value.code == removal.VAULT
        assert removal.overview(core, agent) == before
    finally:
        core.store.close()


def test_the_key_that_wakes_it_goes_and_only_when_all_else_worked(
    tmp_path: Path, vault_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(directory=vault_dir, key=KEY)
    core = _with_vault(tmp_path / "data", settings)
    try:
        run_import(core, Vault(vault_dir, KEY), apply=True)
        admin = _admin(core, risky=())
        agent = _wakes_with_a_key(core, "vault-" + TOKENS["read_demo"]["id"][:8], admin)
        secrets = core.wakes.secrets
        assert secrets is not None
        kept = secrets.read(key_name(agent.id))
        assert kept is not None

        def broken(*_: object, **__: object) -> None:
            raise VaultError("damaged")

        with monkeypatch.context() as patched:
            patched.setattr(Vault, "revoke_token", broken)
            with pytest.raises(removal.RemovalError):
                removal.remove(core, agent.id, admin)
        assert secrets.read(key_name(agent.id)) == kept
        assert core.wakes.get(agent.id) is not None
        core.wakes.secrets = None
        assert removal.overview(core, agent).refused == removal.VAULT
        core.wakes.secrets = secrets
        removal.remove(core, agent.id, admin)
        assert secrets.read(key_name(agent.id)) is None
    finally:
        core.store.close()


def test_the_command_removes_none_when_the_vault_is_missing(
    tmp_path: Path, vault_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    assert cli.main(["init", "--data", str(data), "--admin", "admin-a"], {"MVD_LANG": "en"}) == 0
    core = _with_vault(data, Settings(directory=vault_dir, key=KEY))
    run_import(core, Vault(vault_dir, KEY), apply=True)
    old = _imported(core, "read_demo")
    core.identities.set_active(core.identities.add("agent-a", Kind.AGENT).id, False)
    core.store.close()
    for how in ([], ["--apply"]):
        assert _op(data, "--agent", "agent-a", "--agent", old.name, *how) == 1
        assert "vault cannot be reached" in capsys.readouterr().err
    core = build_core(data)
    assert {"agent-a", old.name} <= {p.name for p in core.identities.all()}
    core.store.close()


def test_the_account_of_the_import_can_go(tmp_path: Path, vault_dir: Path) -> None:
    settings = Settings(directory=vault_dir, key=KEY)
    core = _with_vault(tmp_path / "data", settings)
    vault = Vault(vault_dir, KEY)
    try:
        run_import(core, vault, apply=True)
        admin = _admin(core, risky=())
        service = core.identities.by_name(SERVICE_PRINCIPAL)
        assert service is not None
        core.identities.set_active(service.id, False)
        removal.remove(core, service.id, admin)
        old = TestClient(
            compat.compat_app(core, LISTEN, settings),
            base_url=f"http://{LISTEN}",
            client=("127.0.0.1", 50000),
        )
        # Keys of before keep working; a new one of the old kind is refused, and leaves nothing.
        body = {"folder": "demo", "name": "example-service"}
        assert call(old, "get", body, "read_demo").status_code == 200
        rows = len(vault.token_rows())
        wanted = {"folders": ["demo"], "label": "new", "access": "read", "ttl_hours": 1}
        made = call(old, "tokens/create", wanted, "admin")
        assert (made.status_code, made.json()) == (503, {"error": "unavailable"})
        assert len(vault.token_rows()) == rows
        # The import still knows that it ran, also when every key is gone too.
        with core.store.reading() as conn:
            keys = [str(r[0]) for r in conn.execute("SELECT principal FROM vault_token")]
        for one in keys:
            core.identities.set_active(one, False)
            removal.remove(core, one, admin)
        with pytest.raises(ImportError_, match="runs once"):
            run_import(core, vault, apply=True)
    finally:
        core.store.close()
