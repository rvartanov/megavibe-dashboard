"""Server settings after review: mail settings read outside a store transaction, a saved SMTP
password that cannot be pointed at another server, the mail test outside the store
transaction, environment values checked, and heartbeats that cannot break the status.
Synthetic data only."""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_settings import HEADERS, ORIGIN, admin, bearer, by_key, make, person, strong

from mvd.app import create_app
from mvd.core import heartbeat, mail
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.settings import ADDRESS, Locked, NoSecretStore, Setting, Settings
from mvd.core.settings import Kind as SettingKind

PASSWORD = "correct horse battery"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = make(tmp_path)
    yield built
    built.store.close()


class FakeVault:
    """An in-memory stand-in for the vault folder ``mvd/``."""

    def __init__(self) -> None:
        self.items: dict[str, str] = {}

    def available(self) -> bool:
        return True

    def read(self, name: str) -> str | None:
        return self.items.get(name)

    def write(self, name: str, value: str) -> None:
        self.items[name] = value

    def remove(self, name: str) -> None:
        self.items.pop(name, None)


def mail_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    secret = tmp_path / "smtp-password"
    secret.write_text("not-a-real-password\n")
    return {
        "MVD_MAIL_SMTP_HOST": "smtp.example.test",
        "MVD_MAIL_SMTP_USER": "mvd",
        "MVD_MAIL_SENDER": "mvd@example.test",
        "MVD_MAIL_SMTP_PASSWORD_FILE": str(secret),
        **extra,
    }


class Delivered:
    """Takes the place of the SMTP session; keeps the messages and the password used."""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []
        self.passwords: list[str | None] = []

    def __call__(self, settings: mail.MailSettings, msg: EmailMessage) -> None:
        reader = settings.password_reader
        self.passwords.append(reader() if reader else None)
        self.messages.append(msg)

    def last_code(self) -> str:
        body = self.messages[-1].get_content()
        found: list[str] = re.findall(r"\b\d{6}\b", body)
        assert found
        return found[0]


# -- 1. mail settings are read before a store transaction -------------------------------


def test_sign_in_with_mail_settings_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivered = Delivered()
    monkeypatch.setattr(mail, "deliver", delivered)
    # No fixed sender: the mail settings in force are read at each use.
    core = make(tmp_path, environ=mail_env(tmp_path))
    assert core.credentials.mail is True
    who = core.identities.add("person-a", Kind.PERSON)
    _, code = core.credentials.email_begin(who, "person-a@example.test")
    core.credentials.email_confirm(who, code)
    core.credentials.set_password(who, PASSWORD)
    client = TestClient(create_app(core), base_url=ORIGIN)
    first = client.post(
        "/api/core/session/password",
        json={"name": "person-a", "password": PASSWORD},
        headers=HEADERS,
    )
    assert first.status_code == 200
    assert first.json() == {"second_step": ["mail"]}
    assert client.post("/api/core/session/second-step/mail", headers=HEADERS).status_code == 202
    assert delivered.messages[-1]["To"] == "person-a@example.test"
    assert delivered.passwords[-1] == "not-a-real-password"
    done = client.post(
        "/api/core/session/second-step",
        json={"code": delivered.last_code(), "method": "mail"},
        headers=HEADERS,
    )
    assert done.status_code == 200
    assert client.get("/api/core/me").json()["id"] == who.id
    # Removing an authenticator also asks whether mail works, inside its transaction.
    with pytest.raises(Exception, match="no authenticator"):
        core.credentials.totp_remove(who)
    core.store.close()


# -- 2. a saved SMTP password cannot be pointed at another server -----------------------


def test_a_password_on_the_server_locks_where_it_goes(tmp_path: Path) -> None:
    secret = tmp_path / "smtp-password"
    secret.write_text("not-a-real-password\n")
    core = make(tmp_path, environ={"MVD_MAIL_SMTP_PASSWORD_FILE": str(secret)})
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    for key, value in (
        (mail.HOST, "smtp.example.test"),
        (mail.PORT, 2525),
        (mail.SECURITY, "starttls"),
        (mail.USER, "someone"),
    ):
        refused = client.put(f"/api/core/settings/{key}", json={"value": value}, headers=HEADERS)
        assert refused.status_code == 409, key
        assert refused.json()["detail"]["code"] == "locked_environment"
        assert client.delete(f"/api/core/settings/{key}", headers=HEADERS).status_code == 409
    body = client.get("/api/core/settings").json()
    host = by_key(body, mail.HOST)
    assert (host["source"], host["editable"], host["locked"]) == ("default", False, "environment")
    # The sender address is not where the password goes: it stays editable.
    assert by_key(body, mail.SENDER)["editable"] is True
    with pytest.raises(Locked):
        core.settings.save(mail.HOST, "smtp.example.test", "nobody")
    core.store.close()


def test_changing_the_server_clears_a_saved_password(core: Core) -> None:
    vault = FakeVault()
    core.settings.secrets = vault
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)

    def put(key: str, value: Any) -> dict[str, Any]:
        answer = client.put(f"/api/core/settings/{key}", json={"value": value}, headers=HEADERS)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    put(mail.HOST, "smtp.example.test")
    put(mail.PASSWORD, "not-a-real-password")
    assert core.settings.secret(mail.PASSWORD) == "not-a-real-password"
    # The same value again changes nothing.
    assert "cleared" not in put(mail.HOST, "smtp.example.test")
    assert core.settings.secret(mail.PASSWORD) == "not-a-real-password"
    # Another server: the saved password goes, and the answer says so.
    moved = put(mail.HOST, "evil.example.test")
    assert moved["cleared"] == [mail.PASSWORD]
    assert core.settings.secret(mail.PASSWORD) is None
    assert vault.items == {}
    assert by_key(client.get("/api/core/settings").json(), mail.PASSWORD)["present"] is False
    # Port, encryption and user count too, and clearing one as well.
    for key, value in ((mail.PORT, 2525), (mail.SECURITY, "starttls"), (mail.USER, "someone")):
        put(mail.PASSWORD, "not-a-real-password")
        assert put(key, value)["cleared"] == [mail.PASSWORD], key
        assert core.settings.secret(mail.PASSWORD) is None
    put(mail.PASSWORD, "not-a-real-password")
    cleared = client.delete(f"/api/core/settings/{mail.USER}", headers=HEADERS)
    assert cleared.json()["cleared"] == [mail.PASSWORD]
    assert core.settings.secret(mail.PASSWORD) is None
    # The sender address does not touch the password.
    put(mail.PASSWORD, "not-a-real-password")
    assert "cleared" not in put(mail.SENDER, "mvd@example.test")
    assert core.settings.secret(mail.PASSWORD) == "not-a-real-password"


def test_only_a_secret_has_tied_settings() -> None:
    with pytest.raises(ValueError, match="only a secret"):
        Setting("core.mail.x", SettingKind.TEXT, "x", "mail", tied=(mail.HOST,))


# -- 3. the mail test does not hold the store during the SMTP session -------------------


def test_the_mail_test_sends_outside_the_store_transaction(tmp_path: Path) -> None:
    seen: list[bool] = []

    def sender(to: str, subject: str, text: str) -> None:
        # A new top-level transaction opens while the mail goes (it would refuse to nest
        # inside the action's): the store is not held during the SMTP session.
        with built.store.atomic() as conn:
            seen.append(conn.in_transaction)

    built = make(tmp_path, mail_sender=sender)
    client = TestClient(create_app(built), base_url=ORIGIN)
    who = admin(built, client)
    _, code = built.credentials.email_begin(who, "admin@example.test")
    built.credentials.email_confirm(who, code)
    answer = client.post("/api/core/settings/mail/test", headers=HEADERS)
    assert answer.status_code == 200
    assert seen == [True]
    outcomes = [
        (e.target, e.outcome) for e in built.audit.entries() if e.action == "core.settings.manage"
    ]
    assert ("core mail test", "ok") in outcomes
    assert ("core mail test sent", "ok") in outcomes

    def broken(to: str, subject: str, text: str) -> None:
        raise mail.MailError("sending failed: ConnectionRefusedError")

    built.credentials.sender = broken
    failed = client.post("/api/core/settings/mail/test", headers=HEADERS)
    assert failed.status_code == 502
    assert failed.json()["detail"]["code"] == "send_failed"
    assert any(
        e.target == "core mail test sent" and e.outcome == "failed" for e in built.audit.entries()
    )
    built.store.close()


# -- 4. environment values are checked ----------------------------------------------------


def test_an_invalid_environment_value_is_a_problem(tmp_path: Path) -> None:
    core = make(tmp_path, environ=mail_env(tmp_path, MVD_MAIL_SMTP_PORT="abc"))
    assert core.credentials.mail is False
    assert mail.MailSettings.from_settings(core.settings) is None
    client = TestClient(create_app(core), base_url=ORIGIN)
    reader = person(core, "reader-a", "core.settings.read")
    token = {"Authorization": f"Bearer {core.identities.issue_token(reader.id, 't')[1]}"}
    topics = client.get("/api/core/settings/status", headers=token).json()["topics"]
    found = {t["topic"]: t for t in topics}
    assert found["mail"]["state"] == "problem"
    assert found["mail"]["reason"] == "settings.status.mail.invalid"
    assert found["mail"]["missing"] == [mail.PORT]
    port = by_key(client.get("/api/core/settings", headers=token).json(), mail.PORT)
    assert (port["source"], port["invalid"], port["value"]) == ("environment", True, None)
    core.store.close()


def test_environment_values_are_normalised(tmp_path: Path) -> None:
    core = make(
        tmp_path,
        environ=mail_env(tmp_path, MVD_MAIL_SMTP_PORT="2525", MVD_MAIL_SMTP_SECURITY="starttls"),
    )
    found = mail.MailSettings.from_settings(core.settings)
    assert found is not None
    assert (found.port, found.security) == (2525, "starttls")
    zone = make(tmp_path / "b", environ={"MVD_MONITORING_TIMEZONE": "Not/AZone"})
    # Readers get the default; the setting says the server value does not fit.
    assert zone.settings.value("core.general.timezone") == "Europe/Amsterdam"
    assert zone.settings.resolved("core.general.timezone").invalid is True
    core.store.close()
    zone.store.close()


def test_an_incomplete_environment_means_no_mail_not_a_failed_start(tmp_path: Path) -> None:
    core = make(tmp_path, environ={"MVD_MAIL_SMTP_HOST": "smtp.example.test"})
    assert core.credentials.mail is False
    assert set(core.settings.missing("mail")) == {mail.USER, mail.SENDER, mail.PASSWORD}
    core.store.close()


# -- 5. the status address is not the address of MVD ---------------------------------------


def test_the_monitoring_status_address_is_not_the_mvd_address(tmp_path: Path) -> None:
    core = make(tmp_path, environ={"MVD_MONITORING_STATUS_URL": "https://status.example.test"})
    found = core.settings.resolved(ADDRESS)
    assert (found.source.value, found.value) == ("default", None)
    core.store.close()


# -- 6. one broken job does not break Background work ---------------------------------------


def test_a_bad_last_run_does_not_break_the_status(core: Core) -> None:
    naive = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)
    jobs = [
        heartbeat.Job("test.naive", "x", "mvd x", timedelta(minutes=5), last_run=lambda c: naive),
        heartbeat.Job(
            "test.broken",
            "x",
            "mvd x",
            timedelta(minutes=5),
            required=False,
            last_run=lambda c: "yesterday",  # type: ignore[arg-type,return-value]
        ),
    ]
    found = heartbeat.status(core, jobs)
    states = {i["job"]: i["state"] for i in found.items}
    assert states == {"test.naive": "works", "test.broken": "not_set_up"}
    assert found.state == "works"


# -- 7. vault item names are unique; clearing a secret needs the vault ----------------------


def test_two_secrets_cannot_share_a_vault_item(core: Core) -> None:
    store = Settings(core.store, ())
    store.register(
        [Setting("monitoring.mail.key", SettingKind.SECRET, "x", "mail")], domain="monitoring"
    )
    with pytest.raises(ValueError, match="share the vault item"):
        store.register(
            [Setting("system.mail.key", SettingKind.SECRET, "x", "mail")], domain="system"
        )


def test_clearing_a_secret_needs_the_vault(core: Core) -> None:
    with pytest.raises(NoSecretStore):
        core.settings.clear(mail.PASSWORD)
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    answer = client.delete(f"/api/core/settings/{mail.PASSWORD}", headers=HEADERS)
    assert answer.status_code == 409
    assert answer.json()["detail"]["code"] == "needs_vault"


def test_an_invalid_general_value_is_a_problem_on_its_card(tmp_path: Path) -> None:
    core = make(tmp_path, environ={"MVD_MONITORING_TIMEZONE": "Not/AZone"})
    client = TestClient(create_app(core), base_url=ORIGIN)
    reader = person(core, "reader-a", "core.settings.read")
    token = {"Authorization": f"Bearer {core.identities.issue_token(reader.id, 't')[1]}"}
    topics = client.get("/api/core/settings/status", headers=token).json()["topics"]
    general = {t["topic"]: t for t in topics}["general"]
    assert general["state"] == "problem"
    assert general["reason"] == "settings.status.general.invalid"
    assert general["missing"] == ["core.general.timezone"]
    core.store.close()


@pytest.mark.parametrize(
    "sender", ["mvd@localhost", "mvd@server-a", "MVD <mvd@example.test>", " mvd@example.test "]
)
def test_a_sender_on_the_server_keeps_working(tmp_path: Path, sender: str) -> None:
    core = make(tmp_path, environ=mail_env(tmp_path, MVD_MAIL_SENDER=sender))
    assert core.credentials.mail is True
    found = mail.MailSettings.from_settings(core.settings)
    assert found is not None
    assert found.sender == sender.strip()
    core.store.close()


def test_a_sender_on_the_server_still_needs_an_address(tmp_path: Path) -> None:
    core = make(tmp_path, environ=mail_env(tmp_path, MVD_MAIL_SENDER="no address"))
    assert core.credentials.mail is False
    assert core.settings.invalid("mail") == (mail.SENDER,)
    core.store.close()


class DownVault(FakeVault):
    def __init__(self) -> None:
        super().__init__()
        self.up = True

    def available(self) -> bool:
        return self.up


def test_moving_a_saved_password_needs_the_vault(core: Core) -> None:
    vault = DownVault()
    core.settings.secrets = vault
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    for key, value in ((mail.HOST, "smtp.example.test"), (mail.PASSWORD, "not-a-real-password")):
        answer = client.put(f"/api/core/settings/{key}", json={"value": value}, headers=HEADERS)
        assert answer.status_code == 200, answer.text
    vault.up = False
    moved = client.put(
        f"/api/core/settings/{mail.HOST}", json={"value": "other.example.test"}, headers=HEADERS
    )
    assert moved.status_code == 409
    assert moved.json()["detail"]["code"] == "needs_vault"
    assert core.settings.value(mail.HOST) == "smtp.example.test"
    assert vault.items  # nothing half-removed


def test_the_page_learns_which_settings_a_saved_password_goes_with(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    admin(core, client)
    listed = client.get("/api/core/settings").json()
    assert by_key(listed, mail.PASSWORD)["tied"] == [mail.HOST, mail.PORT, mail.SECURITY, mail.USER]
    assert by_key(listed, mail.HOST)["tied"] == []


# -- 7. a deploy-time setting and people set on the server show status only ---------------


def test_deploy_time_and_server_people_show_no_value(tmp_path: Path) -> None:
    core = make(
        tmp_path,
        environ={"MVD_TEST_PORT": "8123", "MVD_TEST_WATCHERS": "someone@example.test"},
    )
    core.settings.register(
        [
            Setting(
                "core.server.port",
                SettingKind.NUMBER,
                "x",
                "server",
                default=8000,
                env=("MVD_TEST_PORT",),
                editable=False,
            ),
            Setting("core.server.unset", SettingKind.TEXT, "x", "server", editable=False),
            Setting(
                "core.notices.watchers",
                SettingKind.PEOPLE,
                "x",
                "notices",
                env=("MVD_TEST_WATCHERS",),
            ),
            Setting("core.notices.others", SettingKind.PEOPLE, "x", "notices"),
        ],
        domain="core",
    )
    client = TestClient(create_app(core), base_url=ORIGIN)
    who = admin(core, client)
    core.settings.save("core.notices.others", [who.id], by=who.id)
    listed = client.get("/api/core/settings").json()
    port = by_key(listed, "core.server.port")
    assert "8123" not in str(port)  # in the whole answer a time of day can hold these digits
    assert "someone@example.test" not in str(listed)
    assert (port["value"], port["present"], port["source"]) == (None, True, "environment")
    assert (port["editable"], port["locked"], port["default"]) == (False, "deploy-time", 8000)
    unset = by_key(listed, "core.server.unset")
    assert (unset["value"], unset["present"]) == (None, False)
    watchers = by_key(listed, "core.notices.watchers")
    assert (watchers["value"], watchers["present"], watchers["source"]) == (
        None,
        True,
        "environment",
    )
    assert watchers["locked"] == "environment"
    # People picked on the page are still shown (their ids, for the picker).
    assert by_key(listed, "core.notices.others")["value"] == [who.id]
    # Readers in code still get the server value.
    assert core.settings.value("core.server.port") == 8123
    core.store.close()


# -- one Save per card (#215) --------------------------------------------------------------


def _patch(client: TestClient, changes: dict[str, Any], **more: Any) -> Any:
    more.setdefault("headers", HEADERS)
    return client.patch("/api/core/settings", json={"changes": changes}, **more)


def test_a_card_is_saved_in_one_go(core: Core) -> None:
    core.settings.secrets = FakeVault()
    client = TestClient(create_app(core), base_url=ORIGIN)
    who = admin(core, client)
    core.settings.save(mail.PASSWORD, "not-a-real-password", who.id)
    core.settings.save(mail.USER, "someone", who.id)
    core.settings.save(mail.PASSWORD, "not-a-real-password", who.id)
    answer = _patch(
        client,
        {mail.HOST: "smtp.example.test", mail.PORT: 2525, mail.USER: None},
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["cleared"] == [mail.PASSWORD]
    assert [s["key"] for s in answer.json()["settings"]] == [mail.HOST, mail.PORT, mail.USER]
    assert core.settings.value(mail.PORT) == 2525
    assert core.settings.resolved(mail.USER).source == "default"
    last = [e for e in core.audit.entries() if e.action == "core.settings.manage"][-1]
    # The keys, never a value.
    assert last.target.endswith(f"keys={','.join(sorted([mail.HOST, mail.PORT, mail.USER]))}")


def test_nothing_is_saved_when_one_value_does_not_fit(core: Core) -> None:
    vault = FakeVault()
    core.settings.secrets = vault
    client = TestClient(create_app(core), base_url=ORIGIN)
    who = admin(core, client)
    core.settings.save(mail.PASSWORD, "not-a-real-password", who.id)
    answer = _patch(
        client,
        {
            mail.HOST: "smtp.example.test",
            mail.PORT: "many",
            mail.PASSWORD: "another-made-up",
            "monitoring.notices.recipients": ["p_0000000000000000"],
        },
    )
    assert answer.status_code == 400
    assert answer.json()["detail"]["refused"] == {
        mail.PORT: "invalid",
        mail.PASSWORD: "secret",
        "monitoring.notices.recipients": "invalid",
    }
    assert "many" not in answer.text
    assert core.settings.resolved(mail.HOST).source == "default"
    # The new server would have cleared the password; it is still there.
    assert core.settings.secret(mail.PASSWORD) == "not-a-real-password"
    assert _patch(client, {}).status_code in (400, 422)
    assert _patch(client, {"core.mail.unknown": 1}).status_code == 404


def test_a_card_on_the_server_or_without_the_vault_is_refused(tmp_path: Path) -> None:
    core = make(tmp_path, environ={"MVD_MAIL_SENDER": "mvd@example.test"})
    vault = DownVault()
    core.settings.secrets = vault
    client = TestClient(create_app(core), base_url=ORIGIN)
    who = admin(core, client)
    core.settings.save(mail.PASSWORD, "not-a-real-password", who.id)
    vault.up = False
    answer = _patch(client, {mail.SENDER: "a@example.test", mail.HOST: "smtp.example.test"})
    assert answer.json()["detail"]["refused"] == {
        mail.SENDER: "locked_environment",
        mail.HOST: "needs_vault",
    }
    core.store.close()


def test_saving_a_card_needs_the_same_right_and_sign_in(core: Core) -> None:
    client = TestClient(create_app(core), base_url=ORIGIN)
    reader = person(core, "reader-a", "core.settings.read")
    strong(core, client, reader)
    change = {mail.HOST: "smtp.example.test"}
    assert _patch(client, change).status_code == 403
    client.cookies.clear()
    manager = person(core, "admin-a", "core.settings.read", "core.settings.manage")
    # A token never changes a setting, and another origin is refused.
    refused = _patch(client, change, headers=bearer(core, manager))
    assert refused.json()["detail"]["code"] == "strong_sign_in"
    strong(core, client, manager)
    elsewhere = _patch(client, change, headers={"Origin": "https://other.example.test"})
    assert elsewhere.status_code == 403
    assert core.settings.resolved(mail.HOST).source == "default"
    assert _patch(client, change).status_code == 200
