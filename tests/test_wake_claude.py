"""Waking a Claude Code session through a scheduled task with an API trigger: the task's key is
kept in the vault and goes to Anthropic's address only, the call says what waits in fixed
words, and at most one call per five minutes. Synthetic keys and addresses only."""

from __future__ import annotations

import json
import logging
import os
import shutil
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from strong import strong_headers
from test_settings import FIXTURE, KEY

from mvd import cli, security
from mvd.app import DOMAINS, build_core, create_app
from mvd.core import wake
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.wake import WakeError, WakeNoVault, WakeTooSoon, key_name
from mvd.security.secrets import foreign_items
from mvd.security.service import Settings as VaultSettings

MVD = "https://mvd.example.test"
TASK = "https://api.anthropic.com/v1/claude_code/routines/trig_example/fire"
TASK_KEY = "sk-ant-oat01-" + "a" * 32
OTHER_KEY = "sk-ant-oat01-" + "b" * 32
HOOK = "https://agent.example.test/wake"
T0 = (datetime.now(UTC) - timedelta(minutes=1)).replace(microsecond=0)


@pytest.fixture
def vault(tmp_path: Path) -> VaultSettings:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURE, directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    return VaultSettings(directory=directory, key=KEY)


@pytest.fixture
def core(tmp_path: Path, vault: VaultSettings) -> Iterator[Core]:
    domains = [security.domain(vault) if d.name == "security" else d for d in DOMAINS]
    built = build_core(tmp_path / "data", origins=[MVD], environ={}, domains=domains)
    yield built
    built.store.close()


class Inbox:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str], bytes]] = []
        self.fail: str | None = None

    def __call__(self, url: str, headers: Mapping[str, str], body: bytes) -> None:
        self.calls.append((url, dict(headers), body))
        if self.fail:
            raise WakeError(self.fail)


def _person(core: Core) -> Principal:
    who = core.identities.add("maintainer", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    core.permissions.grant(who, by=who, bootstrap=True, pattern="core.wake.manage")
    return who


def _kept(core: Core, agent: Principal) -> str | None:
    assert core.wakes.secrets is not None
    kept = core.wakes.secrets.read(key_name(agent.id))
    return None if kept is None else kept.partition(":")[2]


def _database(core: Core) -> str:
    with core.store.reading() as conn:
        return "\n".join(conn.iterdump())


def test_the_call_has_the_key_and_fixed_words_only(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    assert _kept(core, agent) == TASK_KEY
    assert TASK_KEY not in _database(core)
    option = core.wakes.get(agent.id)
    assert option is not None
    assert (option.kind, option.url) == ("claude", TASK)
    assert TASK_KEY not in json.dumps(option.to_json())
    inbox = Inbox()
    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(inbox, now=T0) == 1
    url, headers, body = inbox.calls[0]
    assert url == TASK
    assert headers == {
        "content-type": "application/json",
        "authorization": f"Bearer {TASK_KEY}",
        "anthropic-version": "2023-06-01",
    }
    assert json.loads(body) == {"text": "MVD: other 1"}


def test_many_changes_give_one_wake_per_five_minutes(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    inbox = Inbox()
    for second in range(0, 3600, 20):  # the server's round, with news every time
        core.wakes.wake([agent.id])
        core.wakes.deliver_due(inbox, now=T0 + timedelta(seconds=second))
    assert len(inbox.calls) == 12  # a task takes 30 an hour


def test_a_refusal_is_shown_and_tried_again_later(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    inbox = Inbox()
    inbox.fail = "HTTP 401"
    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(inbox, now=T0) == 0
    option = core.wakes.get(agent.id)
    assert option is not None
    assert (option.failures, option.last_error) == (1, "HTTP 401")
    assert option.pending_since is not None  # nothing is lost
    inbox.fail = None
    # Retries keep to the five minutes too.
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=4)) == 0
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=5)) == 1


def test_a_test_counts_as_a_call(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    inbox = Inbox()
    assert core.wakes.attempt(core.wakes.hook(agent.id), inbox) is None
    with pytest.raises(WakeTooSoon):
        core.wakes.hook(agent.id)
    core.wakes.set_claude(agent.id, TASK, OTHER_KEY, person)  # saving it again changes nothing
    with pytest.raises(WakeTooSoon):
        core.wakes.hook(agent.id)
    core.wakes.wake([agent.id])
    now = datetime.now(UTC)
    assert core.wakes.deliver_due(inbox, now=now) == 0
    assert core.wakes.deliver_due(inbox, now=now + timedelta(minutes=5)) == 1
    assert len(inbox.calls) == 2


def test_an_answer_of_a_person_waits_two_minutes_at_most(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    inbox = Inbox()
    core.wakes.hurry([agent.id])  # nothing waits: nobody is woken
    assert core.wakes.deliver_due(inbox, now=T0) == 0
    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(inbox, now=T0) == 1
    # Two answers right after each other go in one call.
    for _ in range(2):
        core.wakes.wake([agent.id])
        core.wakes.hurry([agent.id])
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(seconds=119)) == 0
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=2)) == 1
    # What is no answer waits its five minutes again.
    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=5)) == 0
    assert core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=7)) == 1


def test_it_is_reminded_once_after_an_hour(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    inbox = Inbox()
    core.wakes.wake([agent.id])
    for minute in range(0, 240, 5):
        core.wakes.deliver_due(inbox, now=T0 + timedelta(minutes=minute))
    assert len(inbox.calls) == 2


def test_a_key_replaced_during_a_send_does_not_go_to_the_old_task(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    old = core.wakes.hook(agent.id)
    core.wakes.set_claude(agent.id, TASK.replace("example", "other"), OTHER_KEY, person)
    inbox = Inbox()
    assert core.wakes.attempt(old, inbox) == "the key is not in the vault"
    assert inbox.calls == []


def test_a_key_that_cannot_be_removed_keeps_the_option(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)

    def broken(*_: object, **__: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("mvd.security.vault.Vault.put", broken)
    with pytest.raises(WakeNoVault):
        core.wakes.clear(agent.id)
    with pytest.raises(WakeNoVault):
        core.wakes.set_claude(agent.id, TASK, OTHER_KEY, person)
    option = core.wakes.get(agent.id)
    assert option is not None
    assert option.kind == "claude"
    assert _kept(core, agent) == TASK_KEY


def test_the_task_address_is_no_plain_webhook(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    with pytest.raises(WakeError):
        core.wakes.set_webhook(agent.id, TASK, person)


def test_without_its_key_nothing_is_called(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    assert core.wakes.secrets is not None
    core.wakes.secrets.remove(key_name(agent.id))
    inbox = Inbox()
    assert core.wakes.attempt(core.wakes.hook(agent.id), inbox) == "the key is not in the vault"
    core.wakes.wake([agent.id])
    assert core.wakes.deliver_due(inbox, now=datetime.now(UTC) + timedelta(minutes=5)) == 0
    assert inbox.calls == []
    option = core.wakes.get(agent.id)
    assert option is not None
    assert option.last_error == "the key is not in the vault"


@pytest.mark.parametrize(
    "url",
    [
        "https://agent.example.test/v1/claude_code/routines/trig_example/fire",
        "http://api.anthropic.com/v1/claude_code/routines/trig_example/fire",
        "https://api.anthropic.com.example.test/v1/claude_code/routines/trig_example/fire",
        "https://api.anthropic.com/v1/claude_code/routines/../../messages/fire",
        TASK + "?x=1",
        TASK + "\n",
        None,
    ],
)
def test_the_key_goes_to_anthropic_only(core: Core, url: str | None) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    with pytest.raises(WakeError):
        core.wakes.set_claude(agent.id, url, TASK_KEY, person)
    assert core.wakes.get(agent.id) is None
    assert _kept(core, agent) is None


@pytest.mark.parametrize("key", [None, "", 7, "secret", "sk-ant-short", TASK_KEY + "\r\nx: y"])
def test_a_wrong_key_is_refused_without_repeating_it(core: Core, key: object) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    with pytest.raises(WakeError) as refused:
        core.wakes.set_claude(agent.id, TASK, key, person)
    assert TASK_KEY not in str(refused.value)
    assert core.wakes.get(agent.id) is None


def test_the_key_leaves_the_vault_with_the_option(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    core.wakes.set_claude(agent.id, TASK, OTHER_KEY, person)
    assert _kept(core, agent) == OTHER_KEY
    core.wakes.set_webhook(agent.id, HOOK, person)
    assert _kept(core, agent) is None
    option = core.wakes.get(agent.id)
    assert option is not None
    assert option.kind == "webhook"
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    core.wakes.set_schedule(agent.id, 30, person)
    assert _kept(core, agent) is None
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    assert core.wakes.clear(agent.id)
    assert _kept(core, agent) is None


def test_without_a_vault_it_cannot_be_set_or_left_behind(core: Core) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    other = core.identities.add("agent-b", Kind.AGENT)
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    core.wakes.secrets = None
    with pytest.raises(WakeNoVault):
        core.wakes.set_claude(other.id, TASK, TASK_KEY, person)
    assert core.wakes.get(other.id) is None
    for change in (
        lambda: core.wakes.clear(agent.id),
        lambda: core.wakes.set_webhook(agent.id, HOOK, person),
        lambda: core.wakes.set_schedule(agent.id, 30, person),
    ):
        with pytest.raises(WakeNoVault):
            change()
    option = core.wakes.get(agent.id)
    assert option is not None
    assert option.kind == "claude"


def test_its_key_is_no_stranger_in_the_reserved_folder(core: Core, vault: VaultSettings) -> None:
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    before = foreign_items(vault, core.wakes.key_names())[1]
    core.wakes.set_claude(agent.id, TASK, TASK_KEY, person)
    assert core.wakes.key_names() == {key_name(agent.id)}
    assert foreign_items(vault, core.wakes.key_names())[1] == before
    assert foreign_items(vault, set())[1] == before + 1


def test_the_api_takes_the_key_and_never_gives_it_back(
    core: Core, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    person = _person(core)
    agent = core.identities.add("agent-a", Kind.AGENT)
    auth = strong_headers(core, core.identities.issue_token(person.id, "t")[1])
    inbox = Inbox()
    monkeypatch.setattr("mvd.core.wake.http_send", inbox)
    at = f"/api/core/wake/{agent.id}"
    with TestClient(create_app(core), base_url=MVD) as client:
        told = {"kind": "claude", "url": TASK, "key": TASK_KEY}
        made = client.put(at, json=told, headers=auth)
        assert made.status_code == 200, made.text
        assert "secret" not in made.json()
        assert client.post(f"{at}/test", headers=auth).json() == {"sent": True, "error": None}
        assert inbox.calls[0][1]["authorization"] == f"Bearer {TASK_KEY}"
        bad = client.put(at, json={**told, "url": HOOK}, headers=auth)
        assert bad.status_code == 400
        listed = client.get("/api/core/wake", headers=auth)
        for answer in (made, bad, listed):
            assert TASK_KEY not in answer.text
        assert TASK_KEY not in _database(core)
        assert TASK_KEY not in caplog.text
        core.wakes.secrets = None
        refused = client.delete(at, headers=auth)
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "vault_needed"
        # An agent cannot set its own wake option.
        own = {"Authorization": f"Bearer {core.identities.issue_token(agent.id, 't')[1]}"}
        assert client.put(at, json=told, headers=own).status_code == 403


def test_claude_gets_more_time_to_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    waited: list[Any] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        waited.append((kwargs["timeout"], kwargs["follow_redirects"]))
        return httpx.Response(200)

    monkeypatch.setattr(httpx, "post", post)
    wake.http_send(TASK, {}, b"{}")
    wake.http_send(HOOK, {}, b"{}")
    assert waited == [(wake.CLAUDE_TIMEOUT, False), (wake.TIMEOUT, False)]
    assert timedelta(seconds=wake.CLAUDE_TIMEOUT) < wake.LEASE


def test_the_operator_sets_it_from_a_private_file(
    tmp_path: Path,
    vault: VaultSettings,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "data"
    env = {"MVD_LANG": "en"}
    assert cli.main(["init", "--data", str(data), "--admin", "admin-a"], env) == 0
    domains = [security.domain(vault) if d.name == "security" else d for d in DOMAINS]

    def built(path: Path) -> Core:
        return build_core(path, environ={}, domains=domains)

    first = built(data)
    agent = first.identities.add("agent-a", Kind.AGENT)
    admin = first.identities.by_name("admin-a")
    assert admin is not None
    first.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.wake.manage")
    first.store.close()
    monkeypatch.setattr("mvd.app.build_core", built)
    key_file = tmp_path / "key"
    key_file.write_text(TASK_KEY + "\n")

    def run(name: str = "agent-a") -> int:
        return cli.main(
            ["operator", "wake", "--data", str(data), "--admin", "admin-a", "--agent", name,
             "--url", TASK, "--key-file", str(key_file)],
            env,
        )  # fmt: skip

    key_file.chmod(0o644)
    assert run() == 1  # others may read it
    key_file.chmod(0o600)
    assert run("nobody") == 1
    assert run() == 0
    said = capsys.readouterr()
    assert TASK_KEY not in said.out + said.err
    after = built(data)
    try:
        assert _kept(after, agent) == TASK_KEY
        last = next(e for e in after.audit.recent(20) if e.action == "core.wake.manage")
        assert "via=cli" in last.target
        assert TASK_KEY not in last.target
    finally:
        after.store.close()
