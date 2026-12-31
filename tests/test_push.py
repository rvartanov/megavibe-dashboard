"""Push messages (ADR 0014): devices per person, encryption to the browser (RFC 8291), the
sender proof (RFC 8292), quiet hours, limits and the mail fallback. Synthetic data only."""

from __future__ import annotations

import json
import struct
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, hmac
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core import web as core_web
from mvd.core.context import Core, Forbidden
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode
from mvd.core.push import (
    MAIL_TRIES,
    MAX_TRIES,
    PER_HOUR,
    PushError,
    check_endpoint,
    check_link,
    quiet_end,
)
from mvd.core.web_push import send_message
from mvd.core.webpush import b64url, encrypt, public_bytes, unb64url

MVD = "https://mvd.example.test"
ORIGIN = {"Origin": MVD}
APPLE = "https://web.push.apple.com/QGuQyavXutnMH-example"
NOON = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


class Browser:
    """A browser's push subscription: its key pair and auth secret, and a decryptor."""

    def __init__(self, endpoint: str = APPLE) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = b"0123456789abcdef"
        self.endpoint = endpoint

    def subscription(self) -> dict[str, Any]:
        return {
            "endpoint": self.endpoint,
            "keys": {
                "p256dh": b64url(public_bytes(self.key.public_key())),
                "auth": b64url(self.auth),
            },
        }

    def decrypt(self, body: bytes) -> Any:
        salt, (rs, idlen) = body[:16], struct.unpack("!IB", body[16:21])
        as_public = body[21 : 21 + idlen]
        sender = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
        shared = self.key.exchange(ec.ECDH(), sender)
        ua_public = public_bytes(self.key.public_key())

        def mac(key: bytes, data: bytes) -> bytes:
            h = hmac.HMAC(key, hashes.SHA256())
            h.update(data)
            return h.finalize()

        ikm = mac(mac(self.auth, shared), b"WebPush: info\x00" + ua_public + as_public + b"\x01")
        prk = mac(salt, ikm)
        cek = mac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
        nonce = mac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
        assert rs == 4096
        plain = AESGCM(cek).decrypt(nonce, body[21 + idlen :], None)
        assert plain.endswith(b"\x02")
        return json.loads(plain[:-1])


class Service:
    """A push service: records what it got and answers with ``status``."""

    def __init__(self, status: int = 201) -> None:
        self.status = status
        self.calls: list[tuple[str, dict[str, str], bytes]] = []

    def __call__(self, url: str, headers: Mapping[str, str], body: bytes) -> int:
        self.calls.append((url, dict(headers), body))
        return self.status


class Mail:
    def __init__(self, ok: bool | None = True) -> None:
        self.ok = ok
        self.sent: list[tuple[str, str, str, str]] = []

    def __call__(self, principal: str, title: str, text: str, link: str) -> bool | None:
        self.sent.append((principal, title, text, link))
        return self.ok


def person(core: Core, name: str = "person-a") -> Principal:
    return core.identities.add(name, Kind.PERSON)


def sender(core: Core, *actions: str) -> Principal:
    agent = core.identities.add("agent-a", Kind.AGENT)
    maker = person(core, "maker")
    for action in actions:
        core.permissions.grant(agent, by=maker, bootstrap=True, pattern=action)
    return agent


def signed_in(core: Core, who: Principal) -> TestClient:
    client = TestClient(create_app(core), base_url=MVD)
    _, token = core.identities.issue_token(who.id, "test")
    assert client.post("/api/core/session", json={"token": token}, headers=ORIGIN).is_success
    return client


# -- the wire format --------------------------------------------------------------------


def test_the_encryption_matches_the_rfc_8291_example() -> None:
    sender_key = ec.derive_private_key(
        int.from_bytes(unb64url("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"),
        ec.SECP256R1(),
    )
    body = encrypt(
        b"When I grow up, I want to be a watermelon",
        unb64url(
            "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
        ),
        unb64url("BTBZMqHH6r4Tts7J_aSIgg"),
        salt=unb64url("DGv6ra1nlYgDCS1FRnbzlw"),
        sender=sender_key,
    )
    assert b64url(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInm"
        "YWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQe"
        "xSgSxsj_Qulcy4a-fN"
    )


def test_the_sender_proof_is_a_signed_token_for_the_push_service(core: Core) -> None:
    vapid = core.push._vapid
    header = vapid.header(APPLE, now=NOON.timestamp())
    token = header.split("t=")[1].split(",")[0]
    key = header.split("k=")[1]
    assert key == core.push.public_key
    head, claims, signature = token.split(".")
    assert json.loads(unb64url(claims)) == {
        "aud": "https://web.push.apple.com",
        "exp": int(NOON.timestamp()) + 12 * 3600,
        "sub": MVD,
    }
    raw = unb64url(signature)
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64url(key))
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    public.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


def test_the_server_key_stays_the_same_across_restarts(tmp_path: Path) -> None:
    first = build_core(tmp_path / "data", origins=[MVD])
    key = first.push.public_key
    first.store.close()
    again = build_core(tmp_path / "data", origins=[MVD])
    assert again.push.public_key == key
    again.store.close()


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://web.push.apple.com/abc",
        "https://fcm.googleapis.com/fcm/send/abc",
        "https://updates.push.services.mozilla.com/wpush/v2/abc",
        "https://db5p.notify.windows.com/w/?token=abc",
    ],
)
def test_the_push_services_of_the_platforms_are_accepted(endpoint: str) -> None:
    assert check_endpoint(endpoint) == endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://web.push.apple.com/abc",
        "https://push.apple.com.example.test/abc",
        "https://evilpush.apple.com.example.test/abc",
        "https://127.0.0.1/abc",
        "https://user:pw@web.push.apple.com/abc",
        "https://web.push.apple.com:8443/abc",
        "https://mvd.example.test/api/core/session",
        "https://[",
        "https://web.push.apple.com:abc/x",
    ],
)
def test_any_other_address_is_refused(endpoint: str) -> None:
    with pytest.raises(PushError):
        check_endpoint(endpoint)


@pytest.mark.parametrize("link", ["https://example.test/", "//example.test/x", "javascript:x"])
def test_a_link_stays_inside_mvd(link: str) -> None:
    with pytest.raises(PushError):
        check_link(link)
    assert check_link("#/approvals") == "#/approvals"
    assert check_link("") == "#/"


def test_quiet_hours_across_midnight() -> None:
    zone = "Europe/Amsterdam"  # UTC+2 in June
    late = datetime(2026, 6, 1, 22, 30, tzinfo=UTC)  # 00:30 local
    assert quiet_end(late, "23:00", "08:00", zone) == datetime(2026, 6, 2, 6, 0, tzinfo=UTC)
    evening = datetime(2026, 6, 1, 21, 30, tzinfo=UTC)  # 23:30 local
    assert quiet_end(evening, "23:00", "08:00", zone) == datetime(2026, 6, 2, 6, 0, tzinfo=UTC)
    assert quiet_end(NOON, "23:00", "08:00", zone) is None
    assert quiet_end(NOON, None, None, zone) is None
    assert quiet_end(NOON, "13:00", "15:00", zone) == datetime(2026, 6, 1, 13, 0, tzinfo=UTC)


# -- devices ------------------------------------------------------------------------------


def test_a_person_adds_tests_and_removes_a_device(core: Core) -> None:
    who = person(core)
    client = signed_in(core, who)
    service = Service()
    core.push.poster = service
    phone = Browser()
    added = client.post(
        "/api/core/push/devices",
        json={**phone.subscription(), "name": "phone", "time_zone": "Europe/Amsterdam"},
        headers=ORIGIN,
    )
    assert added.status_code == 201, added.text
    device = added.json()
    assert [d["id"] for d in client.get("/api/core/push/devices").json()] == [device["id"]]
    assert client.get("/api/core/push/quiet").json() == {
        "from": "23:00",
        "to": "08:00",
        "time_zone": "Europe/Amsterdam",
    }
    tested = client.post(f"/api/core/push/devices/{device['id']}/test", headers=ORIGIN)
    assert tested.json() == {"delivered": True}
    url, headers, body = service.calls[0]
    assert url == APPLE
    assert headers["content-encoding"] == "aes128gcm"
    assert headers["authorization"].startswith("vapid t=")
    shown = phone.decrypt(body)
    assert shown["web_push"] == 8030
    assert shown["notification"]["navigate"] == MVD + "/#/push"
    removed = client.delete(f"/api/core/push/devices/{device['id']}", headers=ORIGIN)
    assert removed.json() == {"removed": True}
    assert client.get("/api/core/push/devices").json() == []


def test_an_agent_or_a_bearer_token_never_adds_a_device(core: Core) -> None:
    who = person(core)
    _, token = core.identities.issue_token(who.id, "test")
    client = TestClient(create_app(core), base_url=MVD)
    answer = client.post(
        "/api/core/push/devices",
        json=Browser().subscription(),
        headers={**ORIGIN, "Authorization": f"Bearer {token}"},
    )
    assert answer.status_code == 403
    agent = core.identities.add("agent-b", Kind.AGENT)
    with pytest.raises(PushError):
        core.push.add_device(agent, APPLE, Browser().subscription()["keys"]["p256dh"], "x", "x")


def test_a_device_address_of_anyone_s_choosing_is_refused(core: Core) -> None:
    client = signed_in(core, person(core))
    answer = client.post(
        "/api/core/push/devices",
        json=Browser("https://intranet.example.test/hook").subscription(),
        headers=ORIGIN,
    )
    assert answer.status_code == 422


def test_a_page_of_another_site_cannot_add_a_device(core: Core) -> None:
    client = signed_in(core, person(core))
    answer = client.post(
        "/api/core/push/devices",
        json=Browser().subscription(),
        headers={"Origin": "https://other.example.test"},
    )
    assert answer.status_code == 403


# -- sending ------------------------------------------------------------------------------


def _device(core: Core, who: Principal, phone: Browser) -> None:
    keys = phone.subscription()["keys"]
    core.push.add_device(who, phone.endpoint, keys["p256dh"], keys["auth"], "phone")


def test_sending_needs_the_right_and_reaches_every_device(core: Core) -> None:
    who = person(core)
    phone, laptop = Browser(), Browser("https://fcm.googleapis.com/fcm/send/abc")
    _device(core, who, phone)
    _device(core, who, laptop)
    nobody = core.identities.add("agent-z", Kind.AGENT)
    client = TestClient(create_app(core), base_url=MVD)
    _, weak = core.identities.issue_token(nobody.id, "test")
    message = {"to": "person-a", "title": "agent-a", "text": "@person-a look", "urgent": True}
    refused = client.post(
        "/api/core/push/send", json=message, headers={"Authorization": f"Bearer {weak}"}
    )
    assert refused.status_code == 403
    agent = sender(core, "core.push.send", "core.push.urgent")
    _, token = core.identities.issue_token(agent.id, "test")
    queued = client.post(
        "/api/core/push/send",
        json={**message, "link": "#/approvals"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert queued.status_code == 202, queued.text
    assert queued.json()["outcome"] == "queued"
    service = Service()
    assert core.push.deliver_due(poster=service) == 1
    assert {c[0] for c in service.calls} == {phone.endpoint, laptop.endpoint}
    shown = phone.decrypt(service.calls[0][2])
    assert shown["notification"] == {
        "title": "agent-a",
        "body": "@person-a look",
        "navigate": MVD + "/#/approvals",
    }
    assert service.calls[0][1]["urgency"] == "high"
    assert core.push.deliver_due(poster=service) == 0  # sent once


def test_urgent_is_a_right_of_its_own(core: Core) -> None:
    who = person(core)
    agent = sender(core, "core.push.send")
    client = TestClient(create_app(core), base_url=MVD)
    _, token = core.identities.issue_token(agent.id, "test")
    answer = client.post(
        "/api/core/push/send",
        json={"to": who.name, "title": "t", "text": "x", "urgent": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert answer.status_code == 403


def test_one_approval_covers_an_urgent_message(core: Core) -> None:
    who = person(core)
    boss = person(core, "boss")
    core.permissions.grant(boss, by=boss, bootstrap=True, pattern="core.push.*")
    agent = core.identities.add("agent-a", Kind.AGENT)
    core.permissions.grant(agent, by=boss, bootstrap=True, pattern="core.push.*", mode=Mode.APPROVE)
    client = TestClient(create_app(core), base_url=MVD)
    _, token = core.identities.issue_token(agent.id, "test")
    message = {"to": who.name, "title": "t", "text": "x", "urgent": True}
    auth = {"Authorization": f"Bearer {token}"}
    asked = client.post("/api/core/push/send", json=message, headers=auth)
    assert asked.status_code == 202
    approval = asked.json()["detail"]["approval"]
    assert asked.json()["detail"]["action"] == "core.push.urgent"
    core.approvals.decide(approval, boss, approve=True)
    sent = client.post(
        "/api/core/push/send", json=message, headers={**auth, "MVD-Approval": approval}
    )
    assert sent.status_code == 202, sent.text
    assert sent.json()["outcome"] == "queued"


def test_urgent_without_the_send_right_is_refused(core: Core) -> None:
    who = person(core)
    agent = sender(core, "core.push.urgent")
    with pytest.raises(Forbidden):
        send_message(core, agent, who.name, "t", "x", "", urgent=True)


def test_messages_go_to_people_only(core: Core) -> None:
    agent = sender(core, "core.push.send")
    other = core.identities.add("agent-c", Kind.AGENT)
    with pytest.raises(PushError):
        core.push.recipient(other.name)
    with pytest.raises(PushError):
        core.push.send(agent, other, "t", "x")


def test_a_message_waits_for_the_end_of_the_quiet_hours(core: Core) -> None:
    who = person(core)
    agent = sender(core)
    core.push.set_quiet(who, "23:00", "08:00", "Europe/Amsterdam")
    night = datetime(2026, 6, 1, 22, 30, tzinfo=UTC)
    core.push.send(agent, who, "t", "x", now=night)
    mail = Mail()
    assert core.push.deliver_due(mailer=mail, now=night + timedelta(hours=1)) == 0
    assert core.push.deliver_due(mailer=mail, now=datetime(2026, 6, 2, 6, 1, tzinfo=UTC)) == 1
    core.push.send(agent, who, "t", "urgent", urgent=True, now=night)
    assert core.push.deliver_due(mailer=mail, now=night) == 1


def test_a_retry_that_falls_in_the_quiet_hours_waits_for_their_end(core: Core) -> None:
    who = person(core)
    agent = sender(core)
    _device(core, who, Browser())
    core.push.set_quiet(who, "23:00", "08:00", "Europe/Amsterdam")
    before = datetime(2026, 6, 1, 20, 59, tzinfo=UTC)  # 22:59 in Amsterdam
    core.push.send(agent, who, "t", "x", now=before)
    assert core.push.deliver_due(poster=Service(503), mailer=Mail(), now=before) == 0
    up = Service(201)
    assert core.push.deliver_due(poster=up, mailer=Mail(), now=before + timedelta(minutes=3)) == 0
    assert up.calls == []
    morning = datetime(2026, 6, 2, 6, 1, tzinfo=UTC)
    assert core.push.deliver_due(poster=up, mailer=Mail(), now=morning) == 1


def test_past_the_limit_one_more_waiting_message_then_nothing(core: Core) -> None:
    who = person(core)
    agent = sender(core)
    outcomes = [core.push.send(agent, who, "t", f"x{i}", now=NOON)["outcome"] for i in range(13)]
    assert outcomes == ["queued"] * PER_HOUR + ["limited", "dropped", "dropped"]
    later = NOON + timedelta(hours=1, seconds=1)
    assert core.push.send(agent, who, "t", "x", now=later)["outcome"] == "queued"


def test_with_no_device_the_message_goes_by_mail(core: Core) -> None:
    who = person(core)
    agent = sender(core)
    core.push.send(agent, who, "agent-a", "look", "#/cases", now=NOON)
    mail = Mail()
    assert core.push.deliver_due(mailer=mail, now=NOON) == 1
    assert mail.sent == [(who.id, "agent-a", "look", MVD + "/#/cases")]


def test_failed_devices_are_tried_again_then_mail(core: Core) -> None:
    who = person(core)
    agent = sender(core)
    _device(core, who, Browser())
    core.push.send(agent, who, "t", "x", now=NOON)
    down, mail = Service(503), Mail()
    moment = NOON
    for _ in range(MAX_TRIES - 1):
        assert core.push.deliver_due(poster=down, mailer=mail, now=moment) == 0
        moment += timedelta(hours=1)
    assert core.push.deliver_due(poster=down, mailer=mail, now=moment) == 1
    assert len(down.calls) == MAX_TRIES
    assert len(mail.sent) == 1


def test_a_device_the_push_service_reports_gone_is_removed(core: Core) -> None:
    who = person(core)
    agent = sender(core)
    _device(core, who, Browser())
    core.push.send(agent, who, "t", "x", now=NOON)
    core.push.deliver_due(poster=Service(410), mailer=Mail(), now=NOON)
    assert core.push.devices(who) == []


def test_the_mcp_tool_sends_as_the_agent(core: Core) -> None:
    who = person(core)
    agent = sender(core, "core.push.send")
    tool = next(t for t in core_web.tools(core) if t.name == "notify_person")
    assert tool.action == "core.push.send"
    result = tool.handler(agent, {"to": who.name, "title": "agent-a", "text": "@person-a"})
    assert result["outcome"] == "queued"
    entries = [e for e in core.audit.recent(5) if e.action == "core.push.send"]
    assert entries
    assert "person-a" not in entries[0].target  # no text, only ids


# -- the installable app ------------------------------------------------------------------


def test_the_app_is_installable_with_its_own_icon(core: Core) -> None:
    client = TestClient(create_app(core), base_url=MVD)
    page = client.get("/").text
    for link in ('rel="manifest"', 'rel="apple-touch-icon"', 'rel="icon"'):
        assert link in page
    manifest = client.get("/static/icons/manifest.webmanifest").json()
    assert manifest["start_url"] == "/"
    assert manifest["scope"] == "/"
    assert any(i.get("purpose") == "maskable" for i in manifest["icons"])
    for icon in manifest["icons"]:
        assert client.get(icon["src"]).status_code == 200
    worker = client.get("/sw.js")
    assert worker.status_code == 200
    assert worker.headers["content-type"].startswith("text/javascript")
    assert worker.headers["cache-control"] == "no-cache"


def test_the_mail_fallback_really_sends(tmp_path: Path) -> None:
    sent: list[tuple[str, ...]] = []
    built = build_core(
        tmp_path / "mail",
        origins=[MVD],
        mail_sender=lambda *mail: sent.append(mail),
    )
    try:
        who = person(built)
        _, code = built.credentials.email_begin(who, "person-a@example.test")
        built.credentials.email_confirm(who, code)
        sent.clear()
        built.push.send(sender(built), who, "agent-a", "@person-a <b>look", "#/cases", urgent=True)
        assert core_web.deliver_push(built) == 1
        assert len(sent) == 1
        to, subject, text, html = sent[0]
        assert to == "person-a@example.test"
        assert subject.startswith("MVD: ")
        assert "@person-a <b>look" in text
        assert MVD + "/#/cases" in text
        assert "@person-a &lt;b&gt;look" in html
        assert f'href="{MVD}/#/cases"' in html
    finally:
        built.store.close()


def test_a_failing_mailer_does_not_stop_the_queue(core: Core) -> None:
    who = person(core)
    agent = sender(core)
    core.push.send(agent, who, "t", "x", now=NOON)

    def broken(*_: object) -> bool:
        raise RuntimeError("mail server down")

    assert core.push.deliver_due(mailer=broken, now=NOON) == 0


def test_a_failed_mail_is_tried_again_until_it_goes(core: Core) -> None:
    who = person(core)
    agent = sender(core)
    core.push.send(agent, who, "t", "x", now=NOON)
    assert core.push.deliver_due(mailer=Mail(False), now=NOON) == 0
    assert core.push.deliver_due(mailer=Mail(), now=NOON) == 0  # not due yet
    up = Mail()
    assert core.push.deliver_due(mailer=up, now=NOON + timedelta(hours=1)) == 1
    assert len(up.sent) == 1


def test_mail_is_tried_a_bounded_number_of_times(core: Core) -> None:
    who = person(core)
    agent = sender(core)
    core.push.send(agent, who, "t", "x", now=NOON)
    down = Mail(False)
    moment = NOON
    for _ in range(MAX_TRIES + MAIL_TRIES):
        core.push.deliver_due(mailer=down, now=moment)
        moment += timedelta(hours=1)
    assert len(down.sent) == MAX_TRIES + MAIL_TRIES
    assert core.push.deliver_due(mailer=Mail(), now=moment) == 0  # given up


def test_without_a_way_to_mail_the_message_is_dropped_at_once(core: Core) -> None:
    who = person(core)
    agent = sender(core)
    core.push.send(agent, who, "t", "x", now=NOON)
    assert core.push.deliver_due(mailer=Mail(None), now=NOON) == 0
    assert core.push.deliver_due(mailer=Mail(), now=NOON + timedelta(hours=2)) == 0
