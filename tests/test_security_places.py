"""One vault item as its own place: rights on it, moving it and its old address (ADR 0012).
Synthetic vault fixture only."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd import security
from mvd.app import DOMAINS, build_core, create_app
from mvd.core.audit import AuditChain
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode
from mvd.core.sessions import COOKIE
from mvd.core.storage import utc_now
from mvd.security.actions import item_scope, scope_ok, split_scope
from mvd.security.compat import compat_app
from mvd.security.places import Places
from mvd.security.service import Settings
from mvd.security.vault import Vault

ORIGIN = "https://mvd.example.test"
KEY = bytes(range(32))
FIXTURE = Path(__file__).parent / "fixtures" / "security" / "ss-vault-v3.sqlite3"
ITEM = {"folder": "demo", "name": "example-service"}
MOVE = {**ITEM, "to_folder": "roles/concierge", "to_name": "service"}
NEW = {"folder": "roles/concierge", "name": "service"}
READ, WRITE, LIST = "security.secret.read", "security.secret.write", "security.folder.read"
API = "/api/security"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURE, directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    return Settings(directory=directory, key=KEY)


@pytest.fixture
def core(tmp_path: Path, settings: Settings) -> Iterator[Core]:
    domains = [security.domain(settings) if d.name == "security" else d for d in DOMAINS]
    built = build_core(tmp_path / "data", domains=domains, origins=[ORIGIN])
    yield built
    built.store.close()


@pytest.fixture
def vault(settings: Settings) -> Vault:
    assert settings.directory is not None
    found = Vault(settings.directory, KEY)
    found.create_folder("roles/concierge")
    return found


@pytest.fixture
def client(core: Core, vault: Vault) -> TestClient:
    return TestClient(create_app(core), base_url=ORIGIN)


def agent(core: Core, name: str, *grants: tuple[str, str | None]) -> dict[str, str]:
    who = core.identities.add(name, Kind.AGENT)
    boss = core.identities.by_name("boss") or core.identities.add("boss", Kind.PERSON)
    for pattern, scope in grants:
        core.permissions.grant(who, by=boss, bootstrap=True, pattern=pattern, scope=scope)
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def mover(core: Core) -> dict[str, str]:
    return agent(core, "mover", ("security.secret.move", None))


def person(core: Core, client: TestClient, *patterns: str) -> dict[str, str]:
    """A person in the browser with a fresh passkey sign-in; returns the headers."""
    who = core.identities.by_name("boss") or core.identities.add("boss", Kind.PERSON)
    for pattern in patterns:
        core.permissions.grant(who, by=who, pattern=pattern, bootstrap=True)
    token_id, _ = core.identities.issue_token(who.id, "passkey")
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle, rp_id,"
            " name, token, created_at) VALUES ('pk_a', ?, 'cred-a', x'00', x'00',"
            " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
            (who.id, token_id),
        )
    client.cookies.set(COOKIE, core.sessions.start(token_id)[0])
    return {"Origin": ORIGIN}


def read(client: TestClient, auth: dict[str, str], ref: dict[str, str] = ITEM) -> Any:
    return client.post(f"{API}/secrets/read", json=ref, headers=auth)


def move(client: TestClient, auth: dict[str, str], **more: Any) -> Any:
    return client.post(f"{API}/secrets/move", json={**MOVE, **more}, headers=auth)


# -- the scope of one item -----------------------------------------------------------------------


def test_the_scope_of_an_item_is_never_a_folder(vault: Vault) -> None:
    mark = vault.item_mark("demo", "child")
    scope = item_scope("demo", mark)
    assert split_scope(scope) == ("demo", mark)
    assert split_scope("vault:demo/child") == ("demo/child", None)
    assert scope_ok("vault:My%20keys")
    for odd in (
        "vault:demo/%2Fchild",  # a name instead of a mark
        f"vault:%2F{mark}",  # in no folder
        f"vault:demo/%2F{mark}/deeper",
        "vault:demo%2Fchild",  # a folder path in one part
        "vault:%64emo",  # needlessly encoded
        "vault:%FF",
        "other:demo",
    ):
        assert not scope_ok(odd), odd


def test_a_grant_in_another_spelling_is_refused(core: Core) -> None:
    boss = core.identities.add("boss", Kind.PERSON)
    who = core.identities.add("agent-a", Kind.AGENT)
    with pytest.raises(ValueError, match="invalid scope"):
        core.permissions.grant(
            who, by=boss, bootstrap=True, pattern=READ, scope="vault:demo/%2Fexample-service"
        )


def test_a_right_on_one_item_gives_that_item_only(
    core: Core, client: TestClient, vault: Vault
) -> None:
    vault.put("demo", "other", "synthetic-other")
    scope = item_scope("demo", vault.item_mark(**ITEM))
    auth = agent(core, "agent-a", (READ, scope), (LIST, scope))
    assert read(client, auth).json() == {"value": "synthetic-value-1"}
    assert read(client, auth, {"folder": "demo", "name": "other"}).status_code == 403
    assert client.get(f"{API}/folders", headers=auth).json()["folders"] == ["demo"]
    listed = client.get(f"{API}/folders/demo/items", headers=auth).json()
    assert listed["items"] == ["example-service"]
    counted = client.get(f"{API}/folders", params={"counts": True}, headers=auth).json()
    assert counted["counts"] == {"demo": 1}  # the other item is not given away
    found = client.get(f"{API}/search", params={"q": "e"}, headers=auth).json()
    assert found["items"] == [{"folder": "demo", "name": "example-service"}]
    # A folder without anything to see and one that is not there answer the same.
    assert client.get(f"{API}/folders/infra/items", headers=auth).status_code == 403
    assert client.get(f"{API}/folders/nowhere/items", headers=auth).status_code == 403


def test_an_exception_for_one_item_hides_and_refuses_it(
    core: Core, client: TestClient, vault: Vault
) -> None:
    vault.put("demo", "other", "synthetic-other")
    auth = agent(core, "agent-a")
    who, boss = core.identities.by_name("agent-a"), core.identities.by_name("boss")
    assert who is not None
    assert boss is not None
    cut = [item_scope("demo", vault.item_mark(**ITEM))]
    for pattern in (READ, LIST):
        core.permissions.grant(
            who, by=boss, bootstrap=True, pattern=pattern, scope="vault:demo", excluded=cut
        )
    assert read(client, auth).status_code == 403
    assert read(client, auth, {"folder": "demo", "name": "other"}).status_code == 200
    assert client.get(f"{API}/folders/demo/items", headers=auth).json()["items"] == ["other"]
    assert client.get(f"{API}/search", params={"q": "example"}, headers=auth).json()["items"] == []


# -- moving --------------------------------------------------------------------------------------


def test_a_moved_item_is_read_and_written_at_its_old_address(
    core: Core, client: TestClient, vault: Vault
) -> None:
    auth = agent(core, "agent-a", *((p, "vault:demo") for p in (READ, WRITE, LIST)))
    done = move(client, mover(core))
    assert done.status_code == 200, done.text
    assert done.json() == {"to": NEW, "done": True, "kept": 3, "kept_out": 0, "changes": []}
    assert vault.names("demo") == []
    assert vault.names("roles/concierge") == ["service"]
    assert read(client, auth).json() == {"value": "synthetic-value-1", "moved_to": NEW}
    changed = client.put(f"{API}/secrets", json={**ITEM, "secret": "synthetic-new"}, headers=auth)
    assert changed.status_code == 200
    assert vault.names("demo") == []
    assert read(client, auth, NEW).json() == {"value": "synthetic-new"}


def test_the_move_is_audited_without_names_or_value(
    core: Core, client: TestClient, vault: Vault
) -> None:
    move(client, mover(core))
    entry = core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("security.secret.move", "ok")
    old, new = vault.item_mark(**ITEM), vault.item_mark(**NEW)
    assert entry.target.startswith(f"vault:demo/%2F{old} to vault:roles/concierge/%2F{new} kept=0")
    rows = b"".join(core.store.path.read_bytes().splitlines())
    assert b"example-service" not in rows


def test_the_right_is_needed_at_both_places(core: Core, client: TestClient, vault: Vault) -> None:
    for name, scope in (("from-only", "vault:demo"), ("to-only", "vault:roles")):
        auth = agent(core, name, ("security.secret.move", scope))
        assert move(client, auth).status_code == 403
        plan = client.post(f"{API}/secrets/move/plan", json=MOVE, headers=auth)
        assert plan.status_code == 403
    assert vault.names("demo") == ["example-service"]


def test_the_plan_shows_who_would_get_it_and_changes_nothing(
    core: Core, client: TestClient, vault: Vault
) -> None:
    agent(core, "agent-b", (READ, "vault:roles"), (LIST, "vault:roles"))
    auth = agent(core, "mover", ("security.secret.move", None), ("core.principal.read", None))
    plan = client.post(f"{API}/secrets/move/plan", json=MOVE, headers=auth).json()
    (row,) = plan["changes"]
    assert (row["kind"], row["name"], row["gains"]) == ("agent", "agent-b", ["names", "read"])
    stopped = move(client, auth)
    assert stopped.status_code == 409
    assert stopped.json()["detail"]["code"] == "move_widens"
    assert stopped.json()["detail"]["changes"] == plan["changes"]
    assert vault.names("demo") == ["example-service"]
    assert vault.names("roles/concierge") == []
    kept_out = client.post(
        f"{API}/secrets/move/plan", json={**MOVE, "keep_out": True}, headers=auth
    ).json()
    assert (kept_out["changes"], kept_out["kept_out"]) == ([], 2)
    assert Places(core, vault).aliases() == []


def test_keeping_out_moves_it_without_giving_it_away(core: Core, client: TestClient) -> None:
    b = agent(core, "agent-b", (READ, "vault:roles"))
    assert move(client, mover(core), keep_out=True).status_code == 200
    assert read(client, b, NEW).status_code == 403
    assert read(client, b).status_code == 403


def test_only_a_person_accepts_that_others_get_it(core: Core, client: TestClient) -> None:
    b = agent(core, "agent-b", (READ, "vault:roles"))
    auth = agent(core, "mover", ("security.secret.move", None), ("core.principal.read", None))
    plan = client.post(f"{API}/secrets/move/plan", json=MOVE, headers=auth).json()
    assert plan["may_accept"] is False
    accept = [c["id"] for c in plan["changes"]]
    refused = move(client, auth, accept=accept)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "a_person_accepts"
    # Accepting is giving a right: the right to do that, and the item itself, are needed.
    browser = person(core, client, "security.secret.move", "core.principal.read")
    boss = core.identities.by_name("boss")
    assert boss is not None
    for pattern in ("core.grant.manage", READ):
        refused = move(client, browser, accept=accept)
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "not_yours_to_give"
        core.permissions.grant(boss, by=boss, pattern=pattern, bootstrap=True)
    # Not with the person's own token, only in the browser.
    token = core.identities.issue_token(boss.id, "own")[1]
    cookies = dict(client.cookies)
    client.cookies.clear()
    refused = move(client, {"Authorization": f"Bearer {token}"}, accept=accept)
    assert refused.json()["detail"]["code"] == "strong_sign_in"
    client.cookies.update(cookies)
    plan = client.post(f"{API}/secrets/move/plan", json=MOVE, headers=browser).json()
    assert plan["may_accept"] is True
    assert move(client, browser, accept=accept).status_code == 200
    entry = core.audit.entries()[-1]
    assert entry.target.endswith(f"accepted={accept[0].replace(' ', ':')}")
    assert accept[0].endswith(" +read=free")
    client.cookies.clear()
    assert read(client, b, NEW).json() == {"value": "synthetic-value-1"}


def test_who_would_get_it_stays_unnamed_for_who_may_not_see_them(
    core: Core, client: TestClient
) -> None:
    agent(core, "agent-b", (READ, "vault:roles"))
    plan = client.post(f"{API}/secrets/move/plan", json=MOVE, headers=mover(core))
    (row,) = plan.json()["changes"]
    assert (row["id"], row["kind"], row["name"]) == (None, "agent", None)
    assert "agent-b" not in plan.text


def test_an_equal_value_at_the_new_place_is_still_another_item(
    core: Core, client: TestClient, vault: Vault
) -> None:
    vault.put("roles/concierge", "service", "synthetic-value-1")
    b = agent(core, "agent-b", (READ, "vault:roles"))
    auth = mover(core)
    plan = client.post(f"{API}/secrets/move/plan", json=MOVE, headers=auth)
    assert plan.status_code == move(client, auth, keep_out=True).status_code == 409
    assert read(client, b, NEW).status_code == 200


def test_moving_in_the_browser_needs_a_fresh_passkey(core: Core, client: TestClient) -> None:
    browser = person(core, client, "security.secret.move")
    with core.store.transaction() as conn:
        conn.execute("UPDATE web_session SET created_at = '2026-01-01T00:00:00+00:00'")
    assert move(client, browser).status_code in (401, 403)


def test_what_cannot_be_moved(core: Core, client: TestClient, vault: Vault) -> None:
    auth = mover(core)
    vault.create_folder("mvd")

    def code(**more: Any) -> Any:
        answer = move(client, auth, **more)
        detail = answer.json()["detail"]
        return detail["code"] if isinstance(detail, dict) else answer.status_code

    assert code(to_folder="mvd") == "reserved_folder"
    assert code(folder="mvd") == "reserved_folder"
    assert code(to_folder="nowhere") == "no_such_folder"
    assert code(to_folder="demo", to_name="example-service") == "same_place"
    assert code(name="missing") == 404
    vault.put("roles/concierge", "service", "another value")
    assert code() == 409
    assert vault.get("roles/concierge", "service") == "another value"


def test_a_second_move_and_back_again(core: Core, client: TestClient, vault: Vault) -> None:
    a = agent(core, "agent-a", (READ, "vault:demo"), (LIST, "vault:demo"))
    auth = mover(core)
    assert move(client, auth).status_code == 200
    second = {**NEW, "to_folder": "infra", "to_name": "service"}
    assert client.post(f"{API}/secrets/move", json=second, headers=auth).status_code == 200
    at = {"folder": "infra", "name": "service"}
    assert read(client, a).json()["moved_to"] == at
    assert read(client, a, NEW).json()["moved_to"] == at
    # The first address is taken as long as it is an old one of this item...
    vault.put("infra", "else", "synthetic-else")
    other = {"folder": "infra", "name": "else", "to_folder": "demo", "to_name": "example-service"}
    taken = client.post(f"{API}/secrets/move", json=other, headers=auth)
    assert taken.json()["detail"]["code"] == "old_address"
    # ...and the item itself can go back there, asked for by an old address too.
    back = {**NEW, "to_folder": "demo", "to_name": "example-service"}
    assert client.post(f"{API}/secrets/move", json=back, headers=auth).status_code == 200
    assert read(client, a).json() == {"value": "synthetic-value-1"}
    assert read(client, a, at).json()["moved_to"] == ITEM
    assert len(Places(core, vault).aliases()) == 2


def test_a_failed_commit_moves_nothing(
    core: Core, client: TestClient, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = mover(core)
    append = AuditChain.append

    def broken(self: AuditChain, actor: str, action: str, target: str, outcome: str) -> Any:
        if action == "security.secret.move":
            raise OSError("disk full")
        return append(self, actor, action, target, outcome)

    monkeypatch.setattr(AuditChain, "append", broken)
    assert move(client, auth).status_code == 503
    monkeypatch.undo()
    assert vault.names("roles/concierge") == []
    assert vault.names("demo") == ["example-service"]
    assert move(client, auth).status_code == 200


def test_a_move_cut_off_halfway_is_finished_by_whoever_asks_next(
    core: Core, client: TestClient, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = agent(core, "agent-a", (READ, "vault:demo"), (WRITE, "vault:demo"))
    b = agent(core, "agent-b", (READ, "vault:roles"), (WRITE, "vault:roles"))

    def full(*_: Any) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(Vault, "move", full)
    # Decided and recorded, but the item did not follow yet.
    assert move(client, mover(core), keep_out=True).status_code == 200
    assert vault.names("demo") == ["example-service"]
    assert vault.names("roles/concierge") == []
    # Until it does it is shut, at both addresses, so nothing lands beside it.
    new = {"secret": "synthetic-new"}
    assert read(client, a).status_code == 503
    assert client.put(f"{API}/secrets", json={**ITEM, **new}, headers=a).status_code == 503
    assert client.put(f"{API}/secrets", json={**NEW, **new}, headers=b).status_code == 403
    c = agent(core, "agent-c", (WRITE, None))
    assert client.put(f"{API}/secrets", json={**NEW, **new}, headers=c).status_code == 503
    # Nor can another item take the place.
    vault.put("infra", "else", "synthetic-else")
    other = {"folder": "infra", "name": "else", "to_folder": NEW["folder"], "to_name": NEW["name"]}
    auth = agent(core, "mover-2", ("security.secret.move", None))
    taken = client.post(f"{API}/secrets/move", json={**other, "keep_out": True}, headers=auth)
    assert taken.json()["detail"]["code"] == "still_moving"
    monkeypatch.undo()
    assert read(client, b, NEW).status_code == 403  # kept out, and it finishes the move
    assert vault.names("demo") == []
    assert read(client, a).json() == {"value": "synthetic-value-1"}


def test_a_check_from_before_a_move_does_not_count_after_it(
    core: Core, client: TestClient, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one kept out asks for the new address while the item is on its way there."""
    b = agent(core, "agent-b", (READ, "vault:roles"))
    auth = mover(core)
    mode, busy = core.permissions.mode, [True]

    def slow(who: Principal, action: str, scope: str | None = None) -> Mode | None:
        found = mode(who, action, scope)
        if busy and who.name == "agent-b" and action == READ:
            busy.clear()
            assert move(client, auth, keep_out=True).status_code == 200
        return found

    monkeypatch.setattr(core.permissions, "mode", slow)
    assert read(client, b, NEW).status_code == 403


def test_accepting_goes_by_what_one_held_before_the_move(
    core: Core, client: TestClient, vault: Vault
) -> None:
    agent(core, "agent-b", (READ, "vault:roles"))
    browser = person(core, client, "security.secret.move", "core.principal.read")
    boss = core.identities.by_name("boss")
    assert boss is not None
    one = item_scope("demo", vault.item_mark(**ITEM))
    core.permissions.grant(boss, by=boss, pattern="core.grant.manage", bootstrap=True)
    core.permissions.grant(boss, by=boss, pattern=READ, scope="vault:demo", bootstrap=True)
    strict = core.permissions.grant(
        boss, by=boss, pattern=READ, scope=one, mode=Mode.APPROVE, bootstrap=True
    )

    def plan() -> Any:
        return client.post(f"{API}/secrets/move/plan", json=MOVE, headers=browser).json()

    # Reading it needs an approval for them, so they cannot let somebody else read it freely.
    assert plan()["may_accept"] is False
    accept = [c["id"] for c in plan()["changes"]]
    refused = move(client, browser, accept=accept)
    assert refused.json()["detail"]["code"] == "not_yours_to_give"
    core.permissions.revoke(strict.id)
    # Something else than the plan showed is not accepted with it.
    b = core.identities.by_name("agent-b")
    assert b is not None
    core.permissions.grant(b, by=boss, pattern=WRITE, scope="vault:roles", bootstrap=True)
    assert move(client, browser, accept=accept).json()["detail"]["code"] == "move_widens"
    core.permissions.grant(boss, by=boss, pattern=WRITE, scope=one, bootstrap=True)
    assert plan()["may_accept"] is True
    accept = [c["id"] for c in plan()["changes"]]
    assert move(client, browser, accept=accept).status_code == 200


def test_many_moves_into_one_folder_leave_no_pile_of_exceptions(
    core: Core, client: TestClient
) -> None:
    agent(core, "agent-b", (READ, "vault:roles"))
    auth, at = mover(core), dict(ITEM)
    for n in range(4):
        to = {"folder": "roles/concierge", "name": f"service-{n}"}
        body = {**at, "to_folder": to["folder"], "to_name": to["name"], "keep_out": True}
        assert client.post(f"{API}/secrets/move", json=body, headers=auth).status_code == 200
        at = to
    b = core.identities.by_name("agent-b")
    assert b is not None
    (grant,) = core.permissions.grants(b)
    assert len(grant.excluded) == 1


def test_who_was_kept_out_sees_no_name_while_the_next_move_hangs(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    b = agent(core, "agent-b", (READ, "vault:roles"), (LIST, "vault:roles"))
    auth = mover(core)
    assert move(client, auth, keep_out=True).status_code == 200

    def full(*_: Any) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(Vault, "move", full)
    on = {**NEW, "to_folder": "infra"}
    assert client.post(f"{API}/secrets/move", json=on, headers=auth).json()["done"] is False
    assert client.get(f"{API}/folders/roles/concierge/items", headers=b).json()["items"] == []


def test_an_approval_for_an_old_address_ends_with_it(
    core: Core, client: TestClient, vault: Vault
) -> None:
    a = agent(core, "agent-a")
    who, boss = core.identities.by_name("agent-a"), core.identities.by_name("boss")
    assert who is not None
    assert boss is not None
    core.permissions.grant(
        who, by=boss, pattern=READ, scope="vault:demo", mode=Mode.APPROVE, bootstrap=True
    )
    assert read(client, a).status_code == 202
    move(client, mover(core))
    places = Places(core, vault)
    (one,) = places.aliases()
    places.remove_alias(one["id"], item_scope("demo", one["id"]))
    with core.store.reading() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM approval WHERE expires_at > ?", (utc_now(),)
        ).fetchone() == (0,)


def test_finishing_a_move_twice_changes_nothing(
    core: Core, client: TestClient, vault: Vault
) -> None:
    move(client, mover(core))
    # As after a crash between the vault's commit and the database's.
    with core.store.transaction() as conn:
        conn.execute("UPDATE vault_alias SET moving = 1")
    places = Places(core, vault)
    places.settle()
    assert vault.get("roles/concierge", "service") == "synthetic-value-1"
    assert places.find("demo", "example-service").address == ("roles/concierge", "service")


def test_reads_go_along_so_a_move_is_no_alarm(core: Core, client: TestClient, vault: Vault) -> None:
    a = agent(core, "agent-a", (READ, "vault:demo"))
    read(client, a)
    move(client, mover(core))
    read(client, a)
    with core.store.reading() as conn:
        rows = conn.execute("SELECT item, SUM(reads) FROM vault_read_hour GROUP BY item").fetchall()
    assert [tuple(r) for r in rows] == [(vault.item_mark(**NEW), 2)]


# -- old addresses -------------------------------------------------------------------------------


def test_the_old_service_address_works_through_the_compatibility_api(
    core: Core, client: TestClient, settings: Settings
) -> None:
    auth = agent(core, "agent-a", (READ, "vault:demo"), (WRITE, "vault:demo"))
    move(client, mover(core))
    old = TestClient(
        compat_app(core, "127.0.0.1:8099", settings),
        base_url="http://127.0.0.1:8099",
        client=("127.0.0.1", 50000),
    )
    got = old.post("/api/v1/get", json=ITEM, headers=auth)
    assert (got.status_code, got.json()) == (200, {"value": "synthetic-value-1"})
    put = old.post("/api/v1/put", json={**ITEM, "value": "synthetic-new"}, headers=auth)
    assert put.json() == {"saved": True}
    assert old.post("/api/v1/get", json=NEW, headers=auth).json() == {"value": "synthetic-new"}
    b = agent(core, "agent-b")
    assert old.post("/api/v1/get", json=ITEM, headers=b).status_code == 403


def test_old_addresses_say_who_still_uses_them(core: Core, client: TestClient) -> None:
    a = agent(core, "agent-a", (READ, "vault:demo"))
    move(client, mover(core))
    read(client, a)
    read(client, a)
    read(client, agent(core, "agent-b"))  # refused, so not a use
    looker = agent(core, "looker", ("*.read", None))
    (one,) = client.get(f"{API}/aliases", headers=looker).json()["aliases"]
    assert (one["folder"], one["name"], one["now"]) == ("demo", "example-service", NEW)
    assert [(u["name"], u["uses"]) for u in one["used"]] == [("agent-a", 2)]
    # Names of items stay with who may see them.
    assert client.get(f"{API}/aliases", headers=a).json() == {"aliases": []}


def test_an_old_address_ends_on_a_persons_word(
    core: Core, client: TestClient, vault: Vault
) -> None:
    a = agent(core, "agent-a", (READ, "vault:demo"))
    move(client, mover(core))
    (one,) = Places(core, vault).aliases()
    helper = agent(core, "helper", ("security.alias.remove", None))
    assert client.delete(f"{API}/aliases/{one['id']}", headers=helper).status_code == 202
    assert read(client, a).status_code == 200
    browser = person(core, client, "security.alias.remove")
    assert client.delete(f"{API}/aliases/{one['id']}", headers=browser).status_code == 200
    assert client.delete(f"{API}/aliases/{one['id']}", headers=browser).status_code == 404
    client.cookies.clear()
    assert read(client, a).status_code == 404
    assert read(client, a, NEW).status_code == 200
    # What comes at the old address now is something new, under the rights of its folder.
    vault.put("demo", "example-service", "synthetic-fresh")
    assert read(client, a).json() == {"value": "synthetic-fresh"}


# -- who reaches what ----------------------------------------------------------------------------


def test_who_reaches_a_folder_and_an_item(core: Core, client: TestClient, vault: Vault) -> None:
    agent(core, "agent-a", (READ, item_scope("demo", vault.item_mark(**ITEM))))
    maker = core.identities.add("maker", Kind.AGENT)
    boss = core.identities.by_name("boss")
    assert boss is not None
    role = core.roles.create_role("concierge", by=maker)
    for pattern in (LIST, READ):
        core.permissions.grant(boss, by=boss, bootstrap=True, pattern=pattern)
        core.permissions.grant_holder(role.holder, by=boss, pattern=pattern, scope="vault:demo")
    looker = agent(core, "looker", ("*.read", None))

    def names(**params: str) -> list[tuple[str, str, list[str]]]:
        answer = client.get(f"{API}/reach", params=params, headers=looker).json()
        return [(h["kind"], h["name"], h["can"]) for h in answer["holders"]]

    folder = names(folder="demo")
    assert folder[0] == ("role", "concierge", ["names", "read"])
    assert ("agent", "agent-a", ["read"]) not in folder
    assert ("agent", "agent-a", ["read"]) in names(**ITEM)
    # Without the right to see people and agents they are only counted.
    narrow = agent(core, "narrow", (LIST, "vault:demo"), ("core.role.read", None))
    some = client.get(f"{API}/reach", params=ITEM, headers=narrow).json()
    assert {h["kind"] for h in some["holders"]} == {"role"}
    assert some["hidden"] > 0
    other = client.get(f"{API}/reach", params={"folder": "infra"}, headers=narrow)
    assert other.status_code == 403


def test_what_a_role_reaches(core: Core, client: TestClient, vault: Vault) -> None:
    boss = core.identities.add("boss", Kind.PERSON)
    maker = core.identities.add("maker", Kind.AGENT)
    role = core.roles.create_role("concierge", by=maker)
    scope = item_scope("demo", vault.item_mark(**ITEM))
    for pattern in (LIST, READ, WRITE, "monitoring.status.read"):
        core.permissions.grant(boss, by=boss, bootstrap=True, pattern=pattern)
    give = core.permissions.grant_holder
    give(role.holder, by=boss, pattern=LIST, scope="vault:infra")
    give(role.holder, by=boss, pattern=READ, scope="vault:infra", mode="approve")
    give(role.holder, by=boss, pattern=WRITE, scope=scope)
    give(role.holder, by=boss, pattern="monitoring.status.read")
    looker = agent(core, "looker", ("*.read", None))
    rows = client.get(f"{API}/roles/{role.id}", headers=looker).json()["places"]
    assert [(r["folder"], r["name"], r["can"], r["mode"], len(r["grants"])) for r in rows] == [
        ("demo", "example-service", ["write"], "free", 1),
        ("infra", None, ["names", "read"], "approve", 2),
    ]
    # Whoever may not see the item's name learns only that it is one item.
    narrow = agent(core, "narrow", ("core.role.read", None))
    hidden = client.get(f"{API}/roles/{role.id}", headers=narrow).json()["places"][0]
    assert (hidden["name"], hidden["one_item"]) == (None, True)


def test_the_scopes_to_give_a_grant_on(core: Core, client: TestClient, vault: Vault) -> None:
    looker = agent(core, "looker", (LIST, "vault:demo"))
    answer = client.get(f"{API}/places", params={"folder": "demo"}, headers=looker).json()
    scope = item_scope("demo", vault.item_mark(**ITEM))
    assert answer == {
        "scope": "vault:demo",
        "items": [{"name": "example-service", "scope": scope}],
    }
    for folder in ("infra", "nowhere"):
        params = {"folder": folder}
        assert client.get(f"{API}/places", params=params, headers=looker).status_code == 404


def test_who_is_paused_or_done_does_not_fill_a_role(core: Core) -> None:
    from mvd.core.identity import Kind
    from mvd.security.moving import _filled_by

    boss = core.identities.add("boss-f", Kind.PERSON)
    core.permissions.grant(boss, by=boss, role="admin", bootstrap=True)
    role = core.roles.create_role("web-f", by=boss)
    for name in ("agent-on", "agent-off", "agent-done"):
        agent(core, name)
        one = core.identities.by_name(name)
        assert one is not None
        core.roles.assign(role.id, by=boss, principal=one)
        if name == "agent-off":
            core.identities.set_active(one.id, False)
        if name == "agent-done":
            with core.store.atomic() as conn:
                conn.execute(
                    "UPDATE assignment SET ends_at = '2020-01-01T00:00:00+00:00'"
                    " WHERE principal = ?",
                    (one.id,),
                )
    assert _filled_by(core, role.id) == ["agent-on"]


def test_reach_says_how_for_each_thing_apart(core: Core, client: TestClient) -> None:
    agent(core, "agent-a", (READ, None))
    found = core.identities.by_name("agent-a")
    assert found is not None
    core.permissions.grant(found, by=found, pattern=WRITE, mode=Mode.APPROVE, bootstrap=True)
    boss = person(core, client, LIST, "core.role.read", "core.principal.read")
    rows = client.get(f"{API}/reach", params=ITEM, headers=boss).json()["holders"]
    [row] = [r for r in rows if r["name"] == "agent-a"]
    assert (row["mode"], row["modes"]) == ("approve", {"read": "free", "write": "approve"})
