"""Server settings, part 2 (ADR 0011; design section 3.3): who gets monitoring notices and
monitoring sending through core mail, the DNS login, zones and key on Settings > DNS, the
heartbeats of the background work, and the vault folder ``mvd/`` kept for MVD itself.
Synthetic data only."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_settings import (
    FIXTURE,
    HEADERS,
    KEY,
    ORIGIN,
    admin,
    bearer,
    by_key,
    make,
    person,
    strong,
)
from test_system_dns import KEY as DNS_KEY
from test_system_dns import Provider

from mvd import app as mvd_app
from mvd import monitoring, security
from mvd.app import DOMAINS, build_core, create_app
from mvd.core import heartbeat
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.settings import LANGUAGE, Locked, Setting, SettingError
from mvd.core.settings import Kind as SettingKind
from mvd.core.tools import ToolError
from mvd.monitoring import notify
from mvd.monitoring.service import RECIPIENTS
from mvd.security import web as security_web
from mvd.security.service import Service as VaultService
from mvd.security.service import Settings as VaultSettings
from mvd.system import dns
from mvd.system import web as system_web
from mvd.system.errors import StateError
from mvd.system.orders import SharedOrders

PEM = DNS_KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()
PASSWORD_ENV = "MVD_MAIL_SMTP_PASSWORD_FILE"


def with_vault(tmp_path: Path, **kwargs: Any) -> Core:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURE, directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    vault = VaultSettings(directory=directory, key=KEY)
    domains = [security.domain(vault) if d.name == "security" else d for d in DOMAINS]
    return make(tmp_path, domains=domains, **kwargs)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = make(tmp_path)
    yield built
    built.store.close()


@pytest.fixture
def vault_core(tmp_path: Path) -> Iterator[Core]:
    built = with_vault(tmp_path)
    yield built
    built.store.close()


def confirm(core: Core, who: Principal, address: str) -> None:
    """A confirmed mail address, as the confirmation code leaves it (synthetic row)."""
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO person_email (principal, address, confirmed_at) VALUES (?, ?, ?)",
            (who.id, address, "2026-01-01T00:00:00+00:00"),
        )


def maintainer(core: Core, name: str = "maint-a") -> Principal:
    """The first administrator, as ``mvd init`` makes it: an admin grant given to itself."""
    who = core.identities.add(name, Kind.PERSON)
    core.permissions.grant(who, by=who, role="admin", bootstrap=True)
    return who


def mail_env(tmp_path: Path) -> dict[str, str]:
    secret = tmp_path / "smtp-password"
    secret.write_text("synthetic-password")
    return {
        "MVD_MAIL_SMTP_HOST": "smtp.example.test",
        "MVD_MAIL_SMTP_USER": "mvd@example.test",
        "MVD_MAIL_SENDER": "mvd@example.test",
        PASSWORD_ENV: str(secret),
    }


# -- who gets notices -------------------------------------------------------------------


def test_the_notice_list_offers_people_and_never_their_addresses(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    boss = maintainer(core)
    reachable = person(core, "person-r")
    confirm(core, reachable, "r@example.test")
    person(core, "person-u")
    reader = person(core, "reader-a", "core.settings.read")
    answer = client.get("/api/core/settings", headers=bearer(core, reader))
    assert answer.status_code == 200
    found = by_key(answer.json(), RECIPIENTS)
    assert found["kind"] == "people"
    assert found["topic"] == "notices"
    assert found["source"] == "default"
    assert found["default_people"] == [{"id": boss.id, "name": boss.name}]
    flags = {p["name"]: p["address"] for p in found["people"]}
    assert flags["person-r"] is True
    assert flags["person-u"] is False
    assert "example.test" not in answer.text.replace("smtp.example.test", "")


def test_only_people_with_a_confirmed_address_can_be_picked(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    reachable = person(core, "person-r")
    confirm(core, reachable, "r@example.test")
    unreachable = person(core, "person-u")
    url = f"/api/core/settings/{RECIPIENTS}"
    for wrong in ([unreachable.id], ["p_0000000000000000"], [], "p_1", [reachable.id, 3]):
        refused = client.put(url, json={"value": wrong}, headers=HEADERS)
        assert refused.status_code == 400, wrong
    saved = client.put(url, json={"value": [reachable.id, reachable.id]}, headers=HEADERS)
    assert saved.status_code == 200, saved.text
    assert saved.json()["value"] == [reachable.id]
    assert saved.json()["source"] == "saved"
    entries = [e for e in core.audit.entries() if e.action == "core.settings.manage"]
    assert entries[-1].outcome == "ok"
    assert reachable.id not in entries[-1].target
    assert "r@example.test" not in entries[-1].target
    back = client.delete(url, headers=HEADERS)
    assert back.status_code == 200
    assert back.json()["source"] == "default"


def test_changing_the_list_needs_the_right_and_a_strong_session(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    reachable = person(core, "person-r")
    confirm(core, reachable, "r@example.test")
    url = f"/api/core/settings/{RECIPIENTS}"
    reader = person(core, "reader-a", "core.settings.read")
    strong(core, client, reader)
    assert client.put(url, json={"value": [reachable.id]}, headers=HEADERS).status_code == 403
    client.cookies.clear()
    manager = person(core, "manager-a", "core.settings.read", "core.settings.manage")
    token = bearer(core, manager)
    assert client.put(url, json={"value": [reachable.id]}, headers=token).status_code == 403
    assert core.settings.resolved(RECIPIENTS).source.value == "default"


def test_the_older_address_on_the_server_wins_and_locks(tmp_path: Path) -> None:
    core = make(tmp_path, environ={"MVD_MONITORING_MAIL_RECIPIENT": "old@example.test"})
    try:
        client = TestClient(create_app(core), base_url=ORIGIN)
        admin(core, client)
        found = by_key(client.get("/api/core/settings").json(), RECIPIENTS)
        assert (found["source"], found["legacy"], found["editable"]) == ("environment", True, False)
        reachable = person(core, "person-r")
        confirm(core, reachable, "r@example.test")
        refused = client.put(
            f"/api/core/settings/{RECIPIENTS}", json={"value": [reachable.id]}, headers=HEADERS
        )
        assert refused.status_code == 409
        assert refused.json()["detail"]["code"] == "locked_environment"
        service = monitoring.Service(core, monitoring.Settings(environ={}))
        assert service.recipients() == ["old@example.test"]
    finally:
        core.store.close()


# -- monitoring through core mail -------------------------------------------------------


def test_notices_go_through_core_mail_to_each_person(tmp_path: Path) -> None:
    core = make(tmp_path, environ=mail_env(tmp_path))
    try:
        service = monitoring.Service(core, monitoring.Settings(environ={}))
        # Mail works, nobody reachable: notices cannot go, and the card says why.
        assert service.mail_state() == "broken"
        notices = {s.topic: s for s in service.setup()}["notices"]
        assert (notices.state, notices.reason) == ("problem", "settings.status.notices.nobody")
        # The default is the maintainer, once their address is confirmed.
        boss = maintainer(core)
        confirm(core, boss, "boss@example.test")
        assert service.recipients() == ["boss@example.test"]
        other = person(core, "person-r")
        confirm(core, other, "r@example.test")
        core.settings.save(RECIPIENTS, [other.id, boss.id], "nobody")
        core.settings.save("core.general.address", "https://mvd.example.test", "nobody")
        core.settings.save(LANGUAGE, "en", "nobody")
        configs = service.mail_configs()
        assert configs is not None
        assert [c.recipient for c in configs] == ["r@example.test", "boss@example.test"]
        first = configs[0]
        assert (first.host, first.user, first.sender) == (
            "smtp.example.test",
            "mvd@example.test",
            "mvd@example.test",
        )
        assert first.language == "en"
        assert first.status_page == "https://mvd.example.test/#/monitoring"
        assert first.password_reader is not None
        assert first.password_reader() == "synthetic-password"
        notices = {s.topic: s for s in service.setup()}["notices"]
        assert (notices.state, notices.values["count"]) == ("works", "2")
        # A person who leaves is no longer told.
        core.identities.set_active(other.id, False)
        assert service.recipients() == ["boss@example.test"]
    finally:
        core.store.close()


def test_without_core_mail_notices_are_not_set_up(core: Core) -> None:
    service = monitoring.Service(core, monitoring.Settings(environ={}))
    assert service.mail_configs() is None
    assert service.mail_state() == "missing"
    notices = {s.topic: s for s in service.setup()}["notices"]
    assert notices.state == "not_set_up"


def test_the_older_monitoring_mail_settings_still_win(tmp_path: Path) -> None:
    core = make(tmp_path, environ=mail_env(tmp_path))
    try:
        older = {
            "MVD_MONITORING_SMTP_HOST": "smtp-old.example.test",
            "MVD_MONITORING_SMTP_USER": "alerts@example.test",
            "MVD_MONITORING_MAIL_SENDER": "alerts@example.test",
            "MVD_MONITORING_MAIL_RECIPIENT": "owner@example.test",
            "MVD_MONITORING_SMTP_PASSWORD_FILE": str(tmp_path / "pw"),
        }
        service = monitoring.Service(core, monitoring.Settings(environ=older))
        configs = service.mail_configs()
        assert configs is not None
        assert [(c.host, c.recipient) for c in configs] == [
            ("smtp-old.example.test", "owner@example.test")
        ]
        notices = {s.topic: s for s in service.setup()}["notices"]
        assert (notices.state, notices.reason) == ("works", "settings.status.notices.legacy")
    finally:
        core.store.close()


def test_a_notice_reaches_each_person_and_waits_only_when_every_send_fails(
    tmp_path: Path,
) -> None:
    from test_monitoring_api import REGISTRY, World
    from test_monitoring_api import person as monitoring_person

    from mvd.monitoring.model import Status
    from mvd.monitoring.monitors import PullType

    world = World(tmp_path)
    to: list[str] = []
    refuse: set[str] = set()

    def send(notice: notify.Mail, config: notify.MailConfig) -> None:
        if config.recipient in refuse:
            raise notify.NotifyError("sending failed: OSError")
        to.append(config.recipient)
        world.mails.append(notice)

    registry = tmp_path / "monitoring.toml"
    registry.write_text(REGISTRY)
    settings = monitoring.Settings(
        registry=registry,
        pull={"http": PullType(world.measure, lambda check: None)},
        clock=lambda: world.now,
        environ={},
        send=send,
    )
    domains = [monitoring.domain(settings) if d.name == "monitoring" else d for d in DOMAINS]
    core = build_core(tmp_path / "data", domains=domains, environ=mail_env(tmp_path))
    try:
        client = TestClient(create_app(core))
        boss = maintainer(core)
        confirm(core, boss, "boss@example.test")
        other = person(core, "person-r")
        confirm(core, other, "r@example.test")
        core.settings.save(RECIPIENTS, [boss.id, other.id], "nobody")
        operator = monitoring_person(core, "operator", {"role": "monitoring-operator"})
        world.http = Status.FAILED
        run = "/api/monitoring/checks/run"
        assert client.post(run, headers=operator).json()["mail"] == "none"
        # Every send fails: the notice waits for the next round.
        refuse.update({"boss@example.test", "r@example.test"})
        world.now += timedelta(seconds=60)
        assert client.post(run, headers=operator).json()["mail"] == "failed"
        assert to == []
        # One works: the notice went out, one mail per person, and does not repeat.
        refuse.discard("r@example.test")
        world.now += timedelta(seconds=60)
        assert client.post(run, headers=operator).json()["mail"] == "sent"
        assert to == ["r@example.test"]
        refuse.clear()
        world.now += timedelta(seconds=60)
        client.post(run, headers=operator)
        assert to == ["r@example.test"]
    finally:
        core.store.close()


def test_the_notice_transport_is_core_mail() -> None:
    config = notify.MailConfig("smtp.example.test", 465, "u", "mvd@example.test", "a@x.test", None)
    notice = notify.Mail("s", "h", "w", [], None, "f", "en")
    # Without a password core mail refuses before connecting; never a secret in the error.
    with pytest.raises(notify.NotifyError, match="no SMTP password"):
        notify.send(notice, config)


# -- background work --------------------------------------------------------------------


def test_background_work_lists_each_job(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    reader = person(core, "reader-a", "core.settings.read")

    def background() -> dict[str, Any]:
        topics = client.get("/api/core/settings/status", headers=bearer(core, reader)).json()
        found: dict[str, Any] = next(t for t in topics["topics"] if t["topic"] == "background")
        return found

    first = background()
    jobs = {i["job"]: i for i in first["items"]}
    assert set(jobs) == {
        "core.wake",
        "monitoring.run",
        "system.watch",
        "system.export",
        "docs.export",
    }
    assert first["state"] == "not_set_up"
    assert jobs["monitoring.run"]["state"] == "not_used"  # nothing is watched
    assert jobs["system.watch"]["state"] == "not_set_up"
    assert jobs["system.watch"]["command"] == "mvd system watch"
    mvd_app.system_watch(core)
    mvd_app.wake_send(core)
    now = background()
    jobs = {i["job"]: i for i in now["items"]}
    assert jobs["system.watch"]["state"] == "works"
    assert jobs["system.watch"]["last_run_at"]
    assert jobs["core.wake"]["state"] == "works"
    # The daily exports are optional: never run is not set up for them, the card works.
    assert jobs["docs.export"]["state"] == "not_set_up"
    assert jobs["docs.export"]["required"] == "false"  # the page shows it as not used
    assert jobs["system.watch"]["required"] == "true"
    assert now["state"] == "works"


def test_a_late_job_is_a_problem(core: Core) -> None:
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    heartbeat.beat(core.store, "system.watch", long_ago)
    line = heartbeat.status(core, [j for d in core.domains for j in d.jobs])
    assert line.state == "problem"
    watch = next(i for i in line.items if i["job"] == "system.watch")
    assert watch["state"] == "problem"
    assert watch["late_after_minutes"] == "20"


def test_wake_delivery_beats(core: Core) -> None:
    before = heartbeat.status(core, [heartbeat.WAKE])
    assert before.items[0]["state"] == "not_set_up"
    # Wake delivery is optional: never run does not make the card "not set up".
    assert before.state == "works"
    mvd_app.wake_send(core)
    after = heartbeat.status(core, [heartbeat.WAKE])
    assert after.items[0]["state"] == "works"
    assert after.items[0]["last_run_at"]
    late = heartbeat.status(core, [heartbeat.WAKE], now=datetime.now(UTC) + timedelta(hours=1))
    assert late.state == "problem"


def test_job_names_are_checked() -> None:
    with pytest.raises(ValueError, match=r"domain\.job"):
        heartbeat.Job("Bad Name", "x", "mvd x", timedelta(minutes=1))


# -- DNS --------------------------------------------------------------------------------


def test_dns_login_zones_and_key_are_set_on_the_page(
    vault_core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = vault_core
    provider = Provider()
    monkeypatch.setattr(dns, "_fetch", provider)
    client = TestClient(create_app(core), base_url=ORIGIN)
    who = admin(core, client)
    core.permissions.grant(
        who, by=core.identities.by_name("boss") or who, bootstrap=True, pattern="system.dns.read"
    )
    status = {t["topic"]: t for t in client.get("/api/core/settings/status").json()["topics"]}
    assert status["dns"]["state"] == "not_set_up"

    def put(key: str, value: Any) -> Any:
        return client.put(f"/api/core/settings/{key}", json={"value": value}, headers=HEADERS)

    assert put(dns.LOGIN, "account-a").status_code == 200
    status = {t["topic"]: t for t in client.get("/api/core/settings/status").json()["topics"]}
    assert (status["dns"]["state"], status["dns"]["missing"]) == ("not_set_up", [dns.KEY])
    # A key that is not a PEM RSA key is refused, and never repeated.
    refused = put(dns.KEY, "not-a-key-synthetic")
    assert refused.status_code == 400
    assert "not-a-key-synthetic" not in refused.text
    assert put(dns.KEY, PEM).status_code == 200
    assert put(dns.ZONES, "Example.test.").status_code == 200
    body = client.get("/api/core/settings").json()
    key = by_key(body, dns.KEY)
    assert (key["present"], key["value"], key["source"]) == (True, None, "saved")
    assert "PRIVATE KEY" not in str(body)
    assert core.settings.secrets is not None
    assert core.settings.secrets.read("dns-transip-key") is not None
    status = {t["topic"]: t for t in client.get("/api/core/settings/status").json()["topics"]}
    assert (status["dns"]["state"], status["dns"]["reason"]) == (
        "works",
        "settings.status.dns.ready",
    )
    # "Read the zones now": the overview's own read, fresh, with the key from the vault.
    read = client.get("/api/system/dns?fresh=true", headers=HEADERS)
    assert read.status_code == 200, read.text
    assert [z["name"] for z in read.json()["zones"]] == ["example.test"]
    assert provider.auths == 1
    # Another zone list makes a new reader at once.
    assert put(dns.ZONES, "example.nl").status_code == 200
    again = client.get("/api/system/dns", headers=HEADERS).json()
    assert [z["name"] for z in again["zones"]] == ["example.nl"]
    assert not any("PRIVATE" in e.target for e in core.audit.entries())


def test_dns_set_on_the_server_wins_and_locks(tmp_path: Path) -> None:
    core = make(tmp_path, environ={"MVD_DNS_TRANSIP_LOGIN": "account-a"})
    try:
        with pytest.raises(Locked):
            core.settings.save(dns.LOGIN, "account-b", "nobody")
        # A login without any key is a problem the card names, never a crash at start.
        reader = dns.Dns.from_settings(core.settings)
        assert reader.problem is not None
    finally:
        core.store.close()


def test_the_dns_key_check_never_repeats_the_key() -> None:
    for wrong in ("x", "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----"):
        with pytest.raises(SettingError) as caught:
            dns.check_key(wrong)
        assert "AAAA" not in str(caught.value)
    assert dns.check_key(PEM).startswith("-----BEGIN")


def test_a_dns_key_needs_the_vault(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    refused = client.put(f"/api/core/settings/{dns.KEY}", json={"value": PEM}, headers=HEADERS)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "needs_vault"


# -- the vault folder mvd/ --------------------------------------------------------------


def test_the_folder_mvd_is_kept_for_mvd_itself(vault_core: Core) -> None:
    core = vault_core
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    core.settings.save(dns.KEY, PEM, "nobody")
    keeper = person(core, "keeper-a", "security.*")
    for pattern in ("security.secret.read", "security.secret.write", "security.folder.create"):
        core.permissions.grant(keeper, by=keeper, bootstrap=True, pattern=pattern)
    strong(core, client, keeper)
    folders = client.get("/api/security/folders").json()
    assert "mvd" in folders["folders"]
    assert folders["reserved"] == ["mvd"]
    items = client.get("/api/security/folders/mvd/items").json()
    assert items == {"folder": "mvd", "items": ["dns-transip-key"], "reserved": True}
    ref = {"folder": "mvd", "name": "dns-transip-key"}
    read = client.post("/api/security/secrets/read", json=ref, headers=HEADERS)
    assert read.status_code == 409
    assert read.json()["detail"]["code"] == "reserved_folder"
    write = client.put("/api/security/secrets", json={**ref, "secret": "x"}, headers=HEADERS)
    assert write.status_code == 409
    made = client.post("/api/security/folders", json={"name": "mvd/extra"}, headers=HEADERS)
    assert made.status_code == 409
    denied = [e for e in core.audit.entries() if e.outcome == "denied" and "reserved" in e.target]
    assert len(denied) == 3
    # The setting still reads its key: only the page and tools are refused.
    assert core.settings.secret(dns.KEY) is not None


def test_the_vault_tools_refuse_the_folder_mvd(vault_core: Core) -> None:
    core = vault_core
    keeper = person(core, "keeper-a", "security.secret.read", "security.secret.write")
    tools = {t.name: t for t in security_web.tools(core)}
    with pytest.raises(ToolError, match="used by MVD itself"):
        tools["vault_read"].handler(keeper, {"folder": "mvd", "name": "mail-smtp-password"})
    with pytest.raises(ToolError, match="used by MVD itself"):
        tools["vault_write"].handler(
            keeper, {"folder": "mvd", "name": "mail-smtp-password", "secret": "x"}
        )


# -- review fixes: DNS fails closed, older items in mvd/, unreachable picks ----------------


def test_an_invalid_zone_list_on_the_server_reads_no_dns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_file = tmp_path / "dns-key"
    key_file.write_text(PEM)
    key_file.chmod(0o600)
    provider = Provider()
    monkeypatch.setattr(dns, "_fetch", provider)
    core = make(
        tmp_path,
        environ={
            "MVD_DNS_TRANSIP_LOGIN": "account-a",
            "MVD_DNS_TRANSIP_KEY_FILE": str(key_file),
            "MVD_DNS_ZONES": "not a zone!",
        },
    )
    try:
        assert core.settings.invalid("dns") == (dns.ZONES,)
        # Never every zone on the account: no reader at all, and nothing asked.
        with pytest.raises(StateError) as caught:
            dns.settings_from(core.settings)
        assert caught.value.code == "dns_settings_invalid"
        reader = dns.Dns.from_settings(core.settings)
        assert reader.client is None
        assert reader.problem is not None
        with pytest.raises(StateError):
            reader.read(fresh=True)
        client = TestClient(create_app(core), base_url=ORIGIN)
        who = admin(core, client)
        core.permissions.grant(who, by=who, bootstrap=True, pattern="system.dns.*")
        status = {t["topic"]: t for t in client.get("/api/core/settings/status").json()["topics"]}
        assert (status["dns"]["state"], status["dns"]["reason"], status["dns"]["missing"]) == (
            "problem",
            "settings.status.dns.server_invalid",
            [dns.ZONES],
        )
        assert client.get("/api/system/dns?fresh=true").status_code != 200
        page = system_web.router(core)
        tools = {t.name: t for t in system_web.tools(core, dns.SharedDns(), SharedOrders(), page)}
        with pytest.raises((ToolError, HTTPException)) as refused:
            tools["dns_records"].handler(who, {"fresh": True})
        assert "dns_settings_invalid" in str(getattr(refused.value, "detail", refused.value))
        assert provider.auths == 0
    finally:
        core.store.close()


def test_a_zone_list_naming_nothing_never_means_every_zone() -> None:
    env = {"MVD_DNS_TRANSIP_LOGIN": "account-a", "MVD_DNS_TRANSIP_KEY_FILE": "/nowhere"}
    assert dns.settings_from_env(env) is not None
    with pytest.raises(StateError):
        dns.settings_from_env({**env, "MVD_DNS_ZONES": " , "})


def _old_vault(tmp_path: Path) -> VaultSettings:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURE, directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    settings = VaultSettings(directory=directory, key=KEY)
    vault = VaultService(settings).vault()
    # A vault from before MVD reserved the folder (synthetic items).
    vault.create_folder("mvd")
    vault.put("mvd", "old-item", "synthetic-old-value")
    vault.put("mvd", "mail-smtp-password", "synthetic-password")
    vault.create_folder("mvd/older")
    vault.put("mvd/older", "other-item", "synthetic-other-value")
    return settings


def test_older_items_in_the_folder_mvd_are_reported_not_hidden(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _old_vault(tmp_path)
    domains = [security.domain(settings) if d.name == "security" else d for d in DOMAINS]
    with caplog.at_level("WARNING", logger="mvd.security.secrets"):
        core = make(tmp_path, domains=domains)
    try:
        warned = [r.getMessage() for r in caplog.records if r.name == "mvd.security.secrets"]
        assert len(warned) == 1
        # The count and the folders; never an item name or a value.
        assert "2 item(s)" in warned[0]
        assert "mvd, mvd/older" in warned[0]
        assert "old-item" not in warned[0]
        assert "synthetic" not in warned[0]
        client = TestClient(create_app(core), base_url=ORIGIN)
        admin(core, client)
        status = {t["topic"]: t for t in client.get("/api/core/settings/status").json()["topics"]}
        vault = status["vault"]
        assert (vault["state"], vault["reason"]) == (
            "problem",
            "settings.status.vault.reserved_items",
        )
        assert vault["values"] == {"count": "2", "folders": "mvd, mvd/older"}
        assert "old-item" not in str(status)
        # Still refused: the reserved folder is not opened for them.
        keeper = person(core, "keeper-a", "security.secret.read")
        strong(core, client, keeper)
        ref = {"folder": "mvd", "name": "old-item"}
        read = client.post("/api/security/secrets/read", json=ref, headers=HEADERS)
        assert read.status_code == 409
        assert read.json()["detail"]["code"] == "reserved_folder"
    finally:
        core.store.close()


def test_mvd_own_items_in_the_folder_mvd_are_fine(vault_core: Core) -> None:
    vault_core.settings.save(dns.KEY, PEM, "nobody")
    lines = {
        s.topic: s
        for d in vault_core.domains
        if d.setup is not None and d.name == "security"
        for s in d.setup(vault_core)
    }
    assert lines["vault"].state == "works"


def test_when_nobody_picked_can_be_reached_the_maintainer_is_told(tmp_path: Path) -> None:
    core = make(tmp_path, environ=mail_env(tmp_path))
    try:
        service = monitoring.Service(core, monitoring.Settings(environ={}))
        boss = maintainer(core)
        confirm(core, boss, "boss@example.test")
        other = person(core, "person-r")
        confirm(core, other, "r@example.test")
        core.settings.save(RECIPIENTS, [other.id], "nobody")
        assert service.recipients() == ["r@example.test"]
        assert service.picked_unreachable() is False
        core.identities.set_active(other.id, False)
        assert service.picked_unreachable() is True
        assert service.recipients() == ["boss@example.test"]
        configs = service.mail_configs()
        assert configs is not None
        assert [c.recipient for c in configs] == ["boss@example.test"]
        notices = {s.topic: s for s in service.setup()}["notices"]
        assert (notices.state, notices.reason) == ("problem", "settings.status.notices.fallback")
    finally:
        core.store.close()


def test_the_status_link_is_the_monitoring_page_at_the_mvd_address(tmp_path: Path) -> None:
    core = make(tmp_path, environ={"MVD_MONITORING_STATUS_URL": "https://status.example.test"})
    try:
        service = monitoring.Service(core, monitoring.Settings(environ={}))
        assert service.status_link() is None
        core.settings.save("core.general.address", "https://mvd.example.test/", "nobody")
        assert service.status_link() == "https://mvd.example.test/#/monitoring"
    finally:
        core.store.close()


def test_the_dns_settings_pass_the_credentials_directory(tmp_path: Path) -> None:
    creds = tmp_path / "credentials"
    creds.mkdir()
    (creds / "dns-transip-key").write_text(PEM)
    core = make(
        tmp_path,
        environ={"MVD_DNS_TRANSIP_LOGIN": "account-a", "CREDENTIALS_DIRECTORY": str(creds)},
    )
    try:
        made = dns.settings_from(core.settings)
        assert made is not None
        assert made.key_file == creds / "dns-transip-key"
        assert made.credentials_directory == str(creds)
    finally:
        core.store.close()


def test_a_secret_that_mvd_gets_itself_is_not_for_the_page(vault_core: Core) -> None:
    core, client = vault_core, TestClient(create_app(vault_core), base_url=ORIGIN)
    where = Setting("mail.made.address", SettingKind.TEXT, "settings.mail.host", "mail")
    made = replace(where, key="mail.made.sign_in", kind=SettingKind.SECRET, made=True)
    core.settings.register((where, replace(made, tied=(where.key,))), domain="mail")
    who = admin(core, client)
    core.settings.save(made.key, "made-up", who.id)
    url = f"/api/core/settings/{made.key}"
    refused = [
        client.put(url, json={"value": "mine"}, headers=HEADERS),
        client.delete(url, headers=HEADERS),
    ]
    assert [(r.status_code, r.json()["detail"]["code"]) for r in refused] == [
        (409, "locked_made")
    ] * 2
    assert core.settings.secret(made.key) == "made-up"
    assert by_key(client.get("/api/core/settings").json(), made.key)["made"] is True
    # It goes when what decides where it is sent changes, as every secret does.
    core.settings.save(where.key, "elsewhere", who.id)
    assert core.settings.secret(made.key) is None
    with pytest.raises(ValueError, match="keeps itself"):
        replace(where, made=True)


def test_the_sign_in_at_a_provider_is_kept_good_while_nothing_is_asked(
    core: Core, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = threading.Event()
    assert core.ai.port is not None
    monkeypatch.setattr(type(core.ai.port), "tend", lambda self: called.set())
    with TestClient(create_app(core), base_url=ORIGIN):
        assert called.wait(10)
