"""Server settings (ADR 0011 decisions 7 and 8): read and manage rights, a fresh strong
sign-in, the environment winning, secrets write only through the vault, the mail test and
the setup status. Synthetic data only."""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd import monitoring, security
from mvd.app import DOMAINS, build_core, create_app
from mvd.core import mail
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.sessions import COOKIE, digest
from mvd.core.settings import (
    TIMEZONE,
    Locked,
    Setting,
    SettingError,
    Settings,
)
from mvd.core.settings import (
    Kind as SettingKind,
)
from mvd.security.service import Settings as VaultSettings

ORIGIN = "https://mvd.example.test"
KEY = bytes(range(32))
FIXTURE = Path(__file__).parent / "fixtures" / "security" / "ss-vault-v3.sqlite3"
HEADERS = {"Origin": ORIGIN}


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    def __call__(self, to: str, subject: str, text: str) -> None:
        self.sent.append((to, subject, text))


def make(tmp_path: Path, **kwargs: object) -> Core:
    kwargs.setdefault("environ", {})
    return build_core(tmp_path / "data", origins=[ORIGIN], **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = make(tmp_path)
    yield built
    built.store.close()


@pytest.fixture
def vault_core(tmp_path: Path) -> Iterator[Core]:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURE, directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    vault = VaultSettings(directory=directory, key=KEY)
    domains = [security.domain(vault) if d.name == "security" else d for d in DOMAINS]
    built = make(tmp_path, domains=domains)
    yield built
    built.store.close()


def person(core: Core, name: str = "person-a", *patterns: str) -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    boss = core.identities.by_name("boss") or core.identities.add("boss", Kind.PERSON)
    for pattern in patterns:
        core.permissions.grant(who, by=boss, bootstrap=True, pattern=pattern)
    return who


def bearer(core: Core, who: Principal) -> dict[str, str]:
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def strong(core: Core, client: TestClient, who: Principal) -> str:
    """A session on a token a passkey owns, as a passkey sign-in starts (synthetic row)."""
    token_id, _ = core.identities.issue_token(who.id, "passkey")
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle, rp_id,"
            " name, token, created_at) VALUES (?, ?, ?, x'00', x'00',"
            " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
            (f"pk_{who.id}", who.id, f"cred-{who.id}", token_id),
        )
    sid, _, _ = core.sessions.start(token_id)
    client.cookies.set(COOKIE, sid)
    return sid


def admin(core: Core, client: TestClient) -> Principal:
    who = person(core, "admin-a", "core.settings.read", "core.settings.manage")
    strong(core, client, who)
    return who


def by_key(answer: dict[str, Any], key: str) -> dict[str, Any]:
    found = [s for s in answer["settings"] if s["key"] == key]
    assert len(found) == 1
    return dict(found[0])


# -- reading ------------------------------------------------------------------


def test_reading_needs_the_read_right(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    nobody = person(core, "person-b")
    assert client.get("/api/core/settings", headers=bearer(core, nobody)).status_code == 403
    assert client.get("/api/core/settings/status", headers=bearer(core, nobody)).status_code == 403
    reader = person(core, "reader-a", "core.settings.read")
    answer = client.get("/api/core/settings", headers=bearer(core, reader))
    assert answer.status_code == 200
    body = answer.json()
    assert body["topics"][:2] == ["general", "mail"]
    zone = by_key(body, TIMEZONE)
    assert zone["value"] == "Europe/Amsterdam"
    assert zone["source"] == "default"
    assert zone["editable"] is True
    secret = by_key(body, mail.PASSWORD)
    assert secret["kind"] == "secret"
    assert secret["value"] is None
    assert secret["present"] is False
    # A refusal is in the audit log, as every refusal is.
    assert any(
        e.action == "core.settings.read" and e.outcome == "denied" for e in core.audit.entries()
    )


def test_the_environment_wins_and_locks(tmp_path: Path) -> None:
    password = tmp_path / "smtp-password"
    password.write_text("not-a-real-password\n")
    env = {
        "MVD_MAIL_SMTP_HOST": "smtp.example.test",
        "MVD_MAIL_SMTP_PASSWORD_FILE": str(password),
        "MVD_MONITORING_TIMEZONE": "Europe/London",
    }
    core = make(tmp_path, environ=env)
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    body = client.get("/api/core/settings").json()
    host = by_key(body, mail.HOST)
    assert (host["value"], host["source"], host["editable"]) == (
        "smtp.example.test",
        "environment",
        False,
    )
    zone = by_key(body, TIMEZONE)
    assert (zone["source"], zone["legacy"]) == ("environment", True)
    secret = by_key(body, mail.PASSWORD)
    assert (secret["source"], secret["present"], secret["value"]) == ("environment", True, None)
    assert str(password) not in str(body)
    assert "not-a-real-password" not in str(body)
    refused = client.put(
        f"/api/core/settings/{mail.HOST}", json={"value": "other.example.test"}, headers=HEADERS
    )
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "locked_environment"
    assert client.delete(f"/api/core/settings/{mail.HOST}", headers=HEADERS).status_code == 409
    assert core.settings.value(mail.HOST) == "smtp.example.test"
    core.store.close()


def test_deploy_time_settings_never_show_a_path(tmp_path: Path) -> None:
    core = make(tmp_path, environ={"MVD_VAULT_DIR": "/srv/example/vault"})
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    body = client.get("/api/core/settings").json()
    directory = by_key(body, "security.vault.directory")
    assert (directory["present"], directory["value"], directory["editable"]) == (
        True,
        None,
        False,
    )
    assert "/srv/example" not in str(body)
    answer = client.put(
        "/api/core/settings/security.vault.directory", json={"value": "x"}, headers=HEADERS
    )
    assert answer.status_code == 409
    assert answer.json()["detail"]["code"] == "locked_deploy-time"
    core.store.close()


# -- changing -----------------------------------------------------------------


def test_a_change_needs_the_manage_right_and_a_strong_fresh_session(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    url = f"/api/core/settings/{TIMEZONE}"
    body = {"value": "Europe/Paris"}
    # A token never changes a setting, even with the right.
    manager = person(core, "manager-a", "core.settings.read", "core.settings.manage")
    token = client.put(url, json=body, headers=bearer(core, manager))
    assert token.status_code == 403
    assert token.json()["detail"]["code"] == "strong_sign_in"
    # A session from a token or a link is not a strong sign-in.
    plain, _, _ = core.sessions.start(core.identities.issue_token(manager.id, "t")[0])
    client.cookies.set(COOKIE, plain)
    assert client.put(url, json=body, headers=HEADERS).status_code == 403
    # A strong session without the right is refused too.
    reader = person(core, "reader-a", "core.settings.read")
    strong(core, client, reader)
    refused = client.put(url, json=body, headers=HEADERS)
    assert refused.status_code == 403
    assert "not allowed" in str(refused.json()["detail"])
    # Strong, fresh and with the right: saved.
    sid = strong(core, client, manager)
    # Another origin is refused (the cookie alone is not enough).
    assert (
        client.put(url, json=body, headers={"Origin": "https://other.example.test"}).status_code
        == 403
    )
    answer = client.put(url, json=body, headers=HEADERS)
    assert answer.status_code == 200
    assert (answer.json()["value"], answer.json()["source"]) == ("Europe/Paris", "saved")
    assert answer.json()["set_by"] == "manager-a"
    assert core.settings.value(TIMEZONE) == "Europe/Paris"
    # A sign-in older than the fresh window must be done again.
    old = (datetime.now(UTC) - timedelta(minutes=20)).isoformat()
    with sqlite3.connect(core.store.path) as conn:
        conn.execute("UPDATE web_session SET created_at = ? WHERE hash = ?", (old, digest(sid)))
    stale = client.put(url, json={"value": "Europe/Berlin"}, headers=HEADERS)
    assert stale.status_code == 403
    assert core.settings.value(TIMEZONE) == "Europe/Paris"


def test_values_are_checked_and_the_audit_names_only_the_key(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    bad = {
        TIMEZONE: "Not/AZone",
        "core.general.quiet_start": "25:00",
        "core.general.address": "http://plain.example.test",
        "core.general.language": "fr",
        mail.PORT: 70000,
        mail.SENDER: "not an address",
    }
    for key, value in bad.items():
        answer = client.put(f"/api/core/settings/{key}", json={"value": value}, headers=HEADERS)
        assert answer.status_code == 400, key
    assert (
        client.put(
            "/api/core/settings/core.general.nothing", json={"value": "x"}, headers=HEADERS
        ).status_code
        == 404
    )
    answer = client.put(
        f"/api/core/settings/{mail.SENDER}",
        json={"value": "mvd@example.test"},
        headers=HEADERS,
    )
    assert answer.status_code == 200
    entries = [e for e in core.audit.entries() if e.action == "core.settings.manage"]
    assert any(e.outcome == "ok" and f"key={mail.SENDER}" in e.target for e in entries)
    assert not any("mvd@example.test" in e.target for e in core.audit.entries())
    cleared = client.delete(f"/api/core/settings/{mail.SENDER}", headers=HEADERS)
    assert cleared.status_code == 200
    assert cleared.json()["source"] == "default"
    assert core.settings.value(mail.SENDER) is None


def test_the_manage_action_is_risky_and_never_proposed(core: Core) -> None:
    action = core.actions.get("core.settings.manage")
    assert action.risk.value == "risky"
    assert action.proposable is False
    assert core.actions.get("core.settings.read").risk.value == "read"


# -- secrets ------------------------------------------------------------------


def test_a_secret_needs_the_vault(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    assert client.get("/api/core/settings").json()["secrets"] is False
    answer = client.put(
        f"/api/core/settings/{mail.PASSWORD}", json={"value": "s3cret-example"}, headers=HEADERS
    )
    assert answer.status_code == 409
    assert answer.json()["detail"]["code"] == "needs_vault"


def test_a_secret_is_write_only_and_kept_in_the_vault(vault_core: Core) -> None:
    core = vault_core
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    assert client.get("/api/core/settings").json()["secrets"] is True
    for key, value in (
        (mail.HOST, "smtp.example.test"),
        (mail.USER, "mvd"),
        (mail.SENDER, "mvd@example.test"),
    ):
        assert (
            client.put(
                f"/api/core/settings/{key}", json={"value": value}, headers=HEADERS
            ).status_code
            == 200
        )
    assert core.credentials.mail is False  # no password yet
    answer = client.put(
        f"/api/core/settings/{mail.PASSWORD}", json={"value": "s3cret-example"}, headers=HEADERS
    )
    assert answer.status_code == 200
    assert answer.json()["present"] is True
    assert answer.json()["value"] is None
    body = client.get("/api/core/settings")
    assert "s3cret-example" not in body.text
    assert core.settings.secret(mail.PASSWORD) == "s3cret-example"
    assert not any("s3cret-example" in e.target for e in core.audit.entries())
    # Now mail works, read at each use.
    found = mail.MailSettings.from_settings(core.settings)
    assert found is not None
    assert (found.host, found.port, found.security) == ("smtp.example.test", 465, "tls")
    assert core.credentials.mail is True
    status = client.get("/api/core/settings/status").json()["topics"]
    assert {s["topic"]: s["state"] for s in status}["mail"] == "works"
    assert {s["topic"]: s["state"] for s in status}["vault"] == "works"
    # Removing it takes it out of the vault.
    assert client.delete(f"/api/core/settings/{mail.PASSWORD}", headers=HEADERS).status_code == 200
    assert core.settings.secret(mail.PASSWORD) is None
    assert core.settings.secrets is not None
    assert core.settings.secrets.read("mail-smtp-password") is None
    assert core.credentials.mail is False


# -- mail test and status -----------------------------------------------------


def test_the_mail_test_goes_to_my_own_confirmed_address(tmp_path: Path) -> None:
    outbox = Outbox()
    core = make(tmp_path, mail_sender=outbox)
    client = TestClient(create_app(core), base_url=ORIGIN)
    who = admin(core, client)
    answer = client.post("/api/core/settings/mail/test", headers=HEADERS)
    assert answer.status_code == 409
    assert answer.json()["detail"]["code"] == "no_address"
    _, code = core.credentials.email_begin(who, "admin@example.test")
    core.credentials.email_confirm(who, code)
    outbox.sent.clear()
    answer = client.post("/api/core/settings/mail/test", headers=HEADERS)
    assert answer.status_code == 200
    assert [s[0] for s in outbox.sent] == ["admin@example.test"]
    assert not any("admin@example.test" in e.target for e in core.audit.entries())
    # Without the strong session, no test mail.
    client.cookies.clear()
    token = client.post("/api/core/settings/mail/test", headers=bearer(core, who))
    assert token.status_code == 403
    core.store.close()


def test_the_mail_test_says_when_mail_is_not_set_up(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    answer = client.post("/api/core/settings/mail/test", headers=HEADERS)
    assert answer.status_code == 409
    assert answer.json()["detail"]["code"] == "mail_not_set_up"


def test_the_status_says_what_is_missing(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    reader = person(core, "reader-a", "core.settings.read")
    topics = client.get("/api/core/settings/status", headers=bearer(core, reader)).json()["topics"]
    found = {t["topic"]: t for t in topics}
    assert found["mail"]["state"] == "not_set_up"
    assert set(found["mail"]["missing"]) == {mail.HOST, mail.USER, mail.SENDER, mail.PASSWORD}
    assert found["vault"]["state"] == "not_set_up"
    assert found["dns"]["state"] == "not_set_up"
    assert found["github"]["state"] == "not_used"
    assert found["server"]["state"] == "not_used"
    assert found["about"]["values"]["version"]
    assert [t["topic"] for t in topics] == [
        "general",
        "mail",
        "notices",
        "dns",
        "github",
        "ai",
        "concierge",
        "voice",
        "vault",
        "files",
        "server",
        "background",
        "about",
    ]


def test_settings_appear_in_the_menu_only_with_the_read_right(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    nobody = person(core, "person-b")
    reader = person(core, "reader-a", "core.settings.read")

    def paths(who: Principal) -> list[str]:
        menu = client.get("/api/core/nav", headers=bearer(core, who)).json()
        return [i["path"] for d in menu for i in d["items"]]

    assert "/settings" not in paths(nobody)
    assert "/settings" in paths(reader)


# -- the mechanism --------------------------------------------------------------


def test_a_setting_belongs_to_its_domain_and_is_declared_once(core: Core) -> None:
    with pytest.raises(ValueError, match=r"domain\.topic\.name"):
        Setting("bad", SettingKind.TEXT, "x", "general")
    with pytest.raises(ValueError, match="topic"):
        Setting("core.nowhere.x", SettingKind.TEXT, "x", "nowhere")
    with pytest.raises(ValueError, match="never set from a page"):
        Setting("core.server.x", SettingKind.PATH, "x", "server")
    store = Settings(core.store, ())
    store.register(
        [Setting("monitoring.general.x", SettingKind.TEXT, "x", "general")], domain="monitoring"
    )
    with pytest.raises(ValueError, match="does not belong"):
        store.register(
            [Setting("core.general.y", SettingKind.TEXT, "x", "general")], domain="system"
        )
    with pytest.raises(ValueError, match="twice"):
        store.register(
            [Setting("monitoring.general.x", SettingKind.TEXT, "x", "general")], domain="monitoring"
        )


def test_normalising_values() -> None:
    zones = Setting("system.dns.z", SettingKind.LIST, "x", "dns")
    assert zones.normalise(" Example.TEST., b.example.test ") == "example.test,b.example.test"
    address = Setting("core.general.a", SettingKind.URL, "x", "general")
    assert address.normalise("https://mvd.example.test/") == "https://mvd.example.test"
    number = Setting("core.mail.p", SettingKind.NUMBER, "x", "mail", minimum=1, maximum=9)
    assert number.normalise("4") == 4
    for wrong in (True, 0, "x", 10):
        with pytest.raises(SettingError):
            number.normalise(wrong)
    with pytest.raises(SettingError):
        Setting("core.general.t", SettingKind.TEXT, "x", "general").normalise("two\nlines")


def test_locked_settings_cannot_be_cleared_either(tmp_path: Path) -> None:
    core = make(tmp_path, environ={"MVD_MAIL_SMTP_HOST": "smtp.example.test"})
    with pytest.raises(Locked):
        core.settings.clear(mail.HOST)
    with pytest.raises(Locked):
        core.settings.save(mail.HOST, "x.example.test", "nobody")
    core.store.close()


def test_monitoring_follows_the_server_time_zone_and_quiet_hours(core: Core) -> None:
    service = monitoring.Service(core, monitoring.Settings(environ={}))
    assert service.policy().timezone == "Europe/Amsterdam"
    core.settings.save(TIMEZONE, "Europe/Lisbon", "nobody")
    core.settings.save("core.general.quiet_start", "22:30", "nobody")
    core.settings.save("core.general.quiet_end", "07:15", "nobody")
    policy = service.policy()
    assert (policy.timezone, policy.quiet_start, policy.quiet_end) == (
        "Europe/Lisbon",
        time(22, 30),
        time(7, 15),
    )
    # The old monitoring variable in its own environment still wins.
    legacy = monitoring.Service(
        core, monitoring.Settings(environ={"MVD_MONITORING_TIMEZONE": "UTC"})
    )
    assert legacy.policy().timezone == "UTC"
