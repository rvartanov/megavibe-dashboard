"""Reading values with a credential: the limit, the signal and the item marks (#169)."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd import cli, security
from mvd.app import DOMAINS, build_core, create_app
from mvd.concierge.cases import Cases
from mvd.core.context import Core
from mvd.core.events import Event
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import run_tool, tools_of
from mvd.security import compat
from mvd.security import reads as reads_module
from mvd.security.importer import run_import
from mvd.security.reads import EVENT, HISTORY_DAYS, ITEMS_PER_DAY, PER_MINUTE, Reads, TooManyReads
from mvd.security.service import Settings
from mvd.security.vault import Vault, VaultNotFound

ORIGIN = "https://mvd.example.test"
LISTEN = "127.0.0.1:18471"
KEY = bytes(range(32))
FIXTURE = Path(__file__).parent / "fixtures" / "security" / "ss-vault-v3.sqlite3"
TOKENS = json.loads(FIXTURE.with_suffix(".json").read_text())["tokens"]
READ = "/api/security/secrets/read"
ITEM = {"folder": "demo", "name": "example-service"}
DAY = 86_400


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """One clock for every counter, so nothing depends on how fast a test runs."""
    clock = Clock()

    class Clocked(Reads):
        def __init__(self, core: Core) -> None:
            super().__init__(core, clock)

    monkeypatch.setattr("mvd.security.web.Reads", Clocked)
    monkeypatch.setattr("mvd.security.compat.Reads", Clocked)
    return clock


@pytest.fixture
def vault(tmp_path: Path) -> Vault:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURE, directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    return Vault(directory, KEY)


@pytest.fixture
def settings(vault: Vault) -> Settings:
    return Settings(directory=vault.directory, key=KEY)


@pytest.fixture
def core(tmp_path: Path, settings: Settings) -> Iterator[Core]:
    domains = [security.domain(settings) if d.name == "security" else d for d in DOMAINS]
    built = build_core(tmp_path / "data", domains=domains, origins=[ORIGIN])
    yield built
    built.store.close()


@pytest.fixture
def boss(core: Core) -> Principal:
    boss = core.identities.add("boss", Kind.PERSON)
    core.permissions.grant(boss, by=boss, role="admin", bootstrap=True)
    return boss


@pytest.fixture
def agent(core: Core, boss: Principal) -> Principal:
    who = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(who, by=boss, bootstrap=True, pattern="security.secret.read")
    return who


@pytest.fixture
def events(core: Core) -> list[Event]:
    seen: list[Event] = []
    core.events.subscribe(EVENT, seen.append)
    return seen


def _bearer(core: Core, who: Principal) -> dict[str, str]:
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def _limit(core: Core, boss: Principal, key: str, value: int) -> None:
    core.settings.save(key, value, boss.actor)


def _cases(core: Core) -> list[tuple[str, str]]:
    with core.store.reading() as conn:
        return [
            (str(r[0]), str(r[1])) for r in conn.execute("SELECT kind, subject FROM concierge_case")
        ]


def _pushes(core: Core) -> list[tuple[str, str, int]]:
    with core.store.reading() as conn:
        rows = conn.execute("SELECT principal, body, urgent FROM push_message").fetchall()
    return [(str(a), str(b), int(c)) for a, b, c in rows]


def test_the_limit_is_shared_by_every_entrance_and_token(
    core: Core, boss: Principal, agent: Principal, settings: Settings, clock: Clock
) -> None:
    _limit(core, boss, PER_MINUTE, 3)
    api = TestClient(create_app(core), base_url=ORIGIN)
    old = TestClient(
        compat.compat_app(core, LISTEN, settings),
        base_url=f"http://{LISTEN}",
        client=("127.0.0.1", 50000),
    )
    tool = tools_of(core)["vault_read"]
    first, second = _bearer(core, agent), _bearer(core, agent)

    assert api.post(READ, json=ITEM, headers=first).json() == {"value": "synthetic-value-1"}
    assert old.post("/api/v1/get", json=ITEM, headers=second).status_code == 200
    assert not run_tool(core, agent, tool, ITEM).is_error

    refused = api.post(READ, json=ITEM, headers=second)
    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == "20"
    assert "try again in 20 seconds" in refused.json()["detail"]
    assert "synthetic" not in refused.text
    denied = old.post("/api/v1/get", json=ITEM, headers=first)
    assert (denied.status_code, denied.json()) == (429, {"error": "too_many_requests"})
    assert denied.headers["Retry-After"] == "20"
    told = run_tool(core, agent, tool, ITEM)
    assert told.is_error
    assert "try again in 20 seconds" in told.content[0].text
    assert core.audit.entries()[-1].outcome == "failed"

    clock.now += 20
    assert api.post(READ, json=ITEM, headers=first).status_code == 200
    assert api.post(READ, json=ITEM, headers=first).status_code == 429


def test_a_new_core_on_the_same_data_keeps_the_count(
    core: Core, boss: Principal, agent: Principal, vault: Vault
) -> None:
    _limit(core, boss, PER_MINUTE, 1)
    clock = Clock()
    Reads(core, clock).get(agent, vault, **ITEM)
    with pytest.raises(TooManyReads):
        Reads(core, clock).get(agent, vault, **ITEM)
    clock.now -= 5  # a small step back gives no extra room, and no longer wait
    with pytest.raises(TooManyReads) as refused:
        Reads(core, clock).get(agent, vault, **ITEM)
    assert refused.value.wait == 60


def test_reaching_the_limit_opens_a_case_and_pushes_once(
    core: Core, boss: Principal, agent: Principal, events: list[Event], clock: Clock
) -> None:
    other = core.identities.add("person-b", Kind.PERSON)  # may not revoke tokens
    _limit(core, boss, PER_MINUTE, 1)
    api = TestClient(create_app(core), base_url=ORIGIN)
    headers = _bearer(core, agent)
    answers = [api.post(READ, json=ITEM, headers=headers).status_code for _ in range(4)]
    assert answers == [200, 429, 429, 429]
    assert [e.data for e in events] == [{"principal": "agent:agent-a", "why": "limit", "limit": 1}]
    assert _cases(core) == [("security.vault_reads", "agent:agent-a")]
    pushes = _pushes(core)
    assert [(p[0], p[2]) for p in pushes] == [(boss.id, 1)]
    assert other.id not in {p[0] for p in pushes}
    assert "agent:agent-a" in pushes[0][1]
    assert "demo" not in pushes[0][1]

    clock.now += DAY
    assert [api.post(READ, json=ITEM, headers=headers).status_code for _ in range(2)] == [200, 429]
    assert len(events) == 2  # the next day it is told again
    assert len(_cases(core)) == 1


def _read_items(core: Core, who: Principal, vault: Vault, clock: Clock, count: int) -> None:
    reads = Reads(core, clock)
    for n in range(count):
        clock.now += 1
        with reads.watched(who):
            core.perform(
                who,
                "security.secret.read",
                lambda n=n: reads.get(who, vault, "many", f"item-{n}"),  # type: ignore[misc]
                scope="vault:many",
            )


def _many(vault: Vault, count: int) -> None:
    vault.create_folder("many")
    for n in range(count):
        vault.put("many", f"item-{n}", "synthetic")


def test_many_more_different_items_than_before_is_told(
    core: Core, boss: Principal, agent: Principal, vault: Vault, events: list[Event]
) -> None:
    _many(vault, 30)
    _limit(core, boss, ITEMS_PER_DAY, 4)
    clock = Clock()
    _read_items(core, agent, vault, clock, 4)
    _read_items(core, agent, vault, clock, 4)  # the same items again
    assert events == []
    clock.now += 9 * DAY
    _read_items(core, agent, vault, clock, 12)  # three times the busiest day: still usual
    assert events == []
    _read_items(core, agent, vault, clock, 19)
    # Told once, not for every item after it.
    assert [e.data for e in events] == [
        {"principal": "agent:agent-a", "why": "items", "items": 13, "usual": 4}
    ]
    _read_items(core, agent, vault, clock, 30)
    assert [e.data["items"] for e in events] == [13, 20, 30]  # and when it grew by half
    # Another caller has its own history.
    fresh = core.identities.add("agent-b", Kind.AGENT)
    core.permissions.grant(fresh, by=boss, bootstrap=True, pattern="security.secret.read")
    _read_items(core, fresh, vault, clock, 5)
    assert events[-1].data["principal"] == "agent:agent-b"


def test_a_day_boundary_or_a_slow_climb_does_not_hide_it(
    core: Core, boss: Principal, agent: Principal, vault: Vault, events: list[Event]
) -> None:
    _many(vault, 30)
    _limit(core, boss, ITEMS_PER_DAY, 4)
    clock = Clock()
    clock.now -= clock.now % DAY + 10  # ten seconds before midnight UTC
    _read_items(core, agent, vault, clock, 4)
    clock.now += 60
    assert events == []
    _read_items(core, agent, vault, clock, 5)
    assert [e.data["items"] for e in events] == [5]

    slow = core.identities.add("agent-b", Kind.AGENT)
    core.permissions.grant(slow, by=boss, bootstrap=True, pattern="security.secret.read")
    for count in (4, 12, 20):
        clock.now += 9 * DAY
        _read_items(core, slow, vault, clock, count)
    assert len(events) == 1
    clock.now += 9 * DAY
    _read_items(core, slow, vault, clock, 21)  # five times the floor: always told
    assert events[-1].data == {
        "principal": "agent:agent-b",
        "why": "items",
        "items": 21,
        "usual": 20,
    }


def test_what_a_leak_read_yesterday_is_not_usual_today(
    core: Core, boss: Principal, agent: Principal, vault: Vault, events: list[Event]
) -> None:
    _many(vault, 30)
    _limit(core, boss, ITEMS_PER_DAY, 4)
    clock = Clock()
    _read_items(core, agent, vault, clock, 4)
    clock.now += 2 * DAY
    _read_items(core, agent, vault, clock, 5)
    assert [(e.data["items"], e.data["usual"]) for e in events] == [(5, 0)]


def test_a_clock_set_back_gives_no_fresh_reads(
    core: Core, boss: Principal, agent: Principal, vault: Vault, events: list[Event]
) -> None:
    _limit(core, boss, PER_MINUTE, 2)
    clock = Clock()
    reads = Reads(core, clock)

    def read() -> bool:
        try:
            with reads.watched(agent):
                core.perform(
                    agent,
                    "security.secret.read",
                    lambda: reads.get(agent, vault, **ITEM),
                    scope=f"vault:{ITEM['folder']}",
                )
        except TooManyReads:
            return False
        return True

    assert [read() for _ in range(3)] == [True, True, False]
    for _ in range(3):
        clock.now -= 2 * 3600
        assert not read()
    assert len(events) == 1
    clock.now += 31  # and it fills up from there, not only when the old time comes back
    assert read()


def test_far_more_reads_than_before_is_told(
    core: Core,
    agent: Principal,
    vault: Vault,
    events: list[Event],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reads_module, "READS_FLOOR", 10)
    _many(vault, 1)
    clock = Clock()

    def read(times: int) -> None:
        for _ in range(times):
            _read_items(core, agent, vault, clock, 1)

    read(4)
    clock.now += 9 * DAY
    read(20)
    assert events == []
    read(1)
    assert [e.data for e in events] == [
        {"principal": "agent:agent-a", "why": "reads", "reads": 21, "usual": 4}
    ]


def test_a_miss_counts_too(core: Core, boss: Principal, agent: Principal, clock: Clock) -> None:
    _limit(core, boss, PER_MINUTE, 2)
    api = TestClient(create_app(core), base_url=ORIGIN)
    headers = _bearer(core, agent)
    guesses = [
        api.post(READ, json={"folder": "demo", "name": f"guess-{n}"}, headers=headers).status_code
        for n in range(4)
    ]
    assert guesses == [404, 404, 429, 429]


def test_many_misses_are_told(
    core: Core,
    agent: Principal,
    vault: Vault,
    events: list[Event],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reads_module, "READS_FLOOR", 5)
    clock = Clock()
    reads = Reads(core, clock)
    for n in range(6):
        clock.now += 1
        with pytest.raises(VaultNotFound), reads.watched(agent):
            reads.get(agent, vault, "demo", f"guess-{n}")
    # Outside ``perform`` nothing rolls the first count back; only the misses are counted.
    assert [(e.data["why"], e.data["reads"]) for e in events] == [("reads", 6)]


def test_a_steady_caller_is_told_once(
    core: Core, boss: Principal, agent: Principal, vault: Vault, events: list[Event]
) -> None:
    _many(vault, 30)
    _limit(core, boss, ITEMS_PER_DAY, 4)
    clock = Clock()
    for _ in range(10):
        _read_items(core, agent, vault, clock, 21)
        clock.now += DAY
    counts = [e.data["items"] for e in events]
    assert counts == [5, 8, 12, 18]  # while it grew on the first day, then never again


def test_a_signal_that_could_not_be_stored_is_told_later(
    core: Core,
    boss: Principal,
    agent: Principal,
    vault: Vault,
    events: list[Event],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _limit(core, boss, PER_MINUTE, 1)
    reads = Reads(core, Clock())
    reads.get(agent, vault, **ITEM)

    def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("synthetic")

    with monkeypatch.context() as patch:
        patch.setattr(core.push, "from_system", broken)
        with pytest.raises(TooManyReads), reads.watched(agent):
            reads.get(agent, vault, **ITEM)
    with monkeypatch.context() as patch:  # the case fails, and the push is dropped
        patch.setattr(Cases, "signal", broken)
        patch.setattr(core.push, "from_system", lambda *_, **__: {"id": "", "outcome": "dropped"})
        with pytest.raises(TooManyReads), reads.watched(agent):
            reads.get(agent, vault, **ITEM)
    assert (_cases(core), _pushes(core)) == ([], [])
    with pytest.raises(TooManyReads), reads.watched(agent):
        reads.get(agent, vault, **ITEM)
    assert (len(_cases(core)), len(_pushes(core))) == (1, 1)


def test_an_admin_token_that_makes_many_tokens_is_told(
    core: Core, vault: Vault, settings: Settings, events: list[Event]
) -> None:
    run_import(core, vault, apply=True)
    with core.store.transaction() as conn:  # imported tokens are from long before
        conn.execute("UPDATE vault_token SET created_at = 1")
    old = TestClient(
        compat.compat_app(core, LISTEN, settings),
        base_url=f"http://{LISTEN}",
        client=("127.0.0.1", 50000),
    )
    headers = {"Authorization": f"Bearer {TOKENS['admin']['token']}"}
    body = {"folders": ["demo"], "label": "synthetic", "access": "read", "ttl_hours": 1}
    for _ in range(5):
        assert old.post("/api/v1/tokens/create", json=body, headers=headers).status_code == 201
    assert events == []
    for _ in range(2):
        assert old.post("/api/v1/tokens/create", json=body, headers=headers).status_code == 201
    assert [(e.data["why"], e.data["tokens"]) for e in events] == [("tokens", 6)]


def test_new_tokens_of_one_admin_token_count_together(
    core: Core, boss: Principal, vault: Vault, events: list[Event]
) -> None:
    run_import(core, vault, apply=True)
    _many(vault, 9)
    _limit(core, boss, ITEMS_PER_DAY, 4)
    clock = Clock()
    with core.store.reading() as conn:
        ss_id, admin = conn.execute(
            "SELECT ss_id, principal FROM vault_token WHERE kind = 'admin'"
        ).fetchone()
    maker = core.identities.get(admin)
    assert maker is not None
    with core.store.transaction() as conn:
        conn.execute("UPDATE vault_token SET created_at = 1")
    made = []
    for n, age in enumerate((0, 2, 8)):  # days ago
        who = core.identities.add(f"vault-made-{n}", Kind.AGENT)
        token = core.identities.issue_token(who.id, "synthetic")[0]
        made.append(who)
        with core.store.transaction() as conn:
            conn.execute(
                "INSERT INTO vault_token (ss_id, principal, token, kind, issuer, created_at,"
                " imported_at) VALUES (?, ?, ?, 'agent', ?, ?, '')",
                (
                    f"{n}" * 32,
                    who.id,
                    token,
                    ss_id,
                    int(clock.now) - age * DAY,
                ),
            )
    reads = Reads(core, clock)

    def read(who: Principal, first: int, count: int) -> None:
        for n in range(first, first + count):
            with reads.watched(who):
                reads.get(who, vault, "many", f"item-{n}")

    read(made[2], 5, 4)  # an older token stands on its own
    read(made[0], 0, 3)
    read(made[1], 0, 4)  # three of the same items, and one more
    assert events == []
    read(made[1], 4, 1)
    assert [e.data for e in events if e.data["why"] == "made"] == [
        {"principal": f"agent:{maker.name}", "why": "made", "items": 5}
    ]
    read(made[0], 3, 3)
    assert [e.data["items"] for e in events if e.data["why"] == "made"] == [5]
    read(made[0], 6, 2)  # told again only when it grew by half
    assert [e.data["items"] for e in events if e.data["why"] == "made"] == [5, 8]


def test_a_fault_in_one_comparison_does_not_hide_the_other(
    core: Core,
    boss: Principal,
    agent: Principal,
    vault: Vault,
    events: list[Event],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_: Any) -> None:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(Reads, "_compare_new_tokens", broken)
    _many(vault, 5)
    _limit(core, boss, ITEMS_PER_DAY, 4)
    _read_items(core, agent, vault, Clock(), 5)
    assert [e.data["why"] for e in events] == ["items"]


def test_old_days_are_forgotten(core: Core, agent: Principal, vault: Vault) -> None:
    clock = Clock()
    Reads(core, clock).get(agent, vault, **ITEM)
    clock.now += (HISTORY_DAYS + 1) * DAY
    Reads(core, clock).get(agent, vault, **ITEM)
    with core.store.reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM vault_read_hour").fetchone()[0] == 1


def test_a_failing_signal_does_not_fail_the_read(
    core: Core, agent: Principal, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise RuntimeError("synthetic")

    monkeypatch.setattr(Reads, "_compare", broken)
    reads = Reads(core)
    with reads.watched(agent):
        assert reads.get(agent, vault, **ITEM) == "synthetic-value-1"


def test_the_audit_names_the_item_by_its_mark_only(
    core: Core, agent: Principal, vault: Vault
) -> None:
    api = TestClient(create_app(core), base_url=ORIGIN)
    api.post(READ, json=ITEM, headers=_bearer(core, agent))
    mark = vault.item_mark("demo", "example-service")
    assert core.audit.entries()[-1].target == f"vault:demo read item={mark}"
    assert mark != vault.item_mark("demo/child", "nested")
    assert len(mark) == 16
    # Another vault key gives another mark: without the key a name cannot be tried.
    other = Vault(vault.directory.parent / "other", bytes(32), create=True)
    assert mark != other.item_mark("demo", "example-service")
    with core.store.reading() as conn:
        dump = "\n".join(conn.iterdump())
    assert "example-service" not in dump


def test_the_operator_sees_what_an_agent_read(
    core: Core,
    agent: Principal,
    vault: Vault,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clock = Clock()
    vault.put("demo", "temporary", "synthetic")
    for name in ("example-service", "example-service", "temporary"):
        Reads(core, clock).get(agent, vault, "demo", name)
    gone = vault.item_mark("demo", "temporary")
    vault.remove("demo", "temporary")
    key = tmp_path / "vault.key"
    key.write_bytes(KEY)
    key.chmod(0o600)
    monkeypatch.setenv("MVD_VAULT_DIR", str(vault.directory))
    monkeypatch.setenv("MVD_VAULT_KEY_FILE", str(key))
    run = ["security", "reads", "--data", str(tmp_path / "data"), "--name"]
    assert cli.main([*run, "agent-a"], {"MVD_LANG": "en"}) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [
        f"15-01-2027  an item that is gone ({gone})  (1 times)",
        "15-01-2027  demo/example-service  (2 times)",
    ]
    assert cli.main([*run, "nobody"], {"MVD_LANG": "en"}) == 1
