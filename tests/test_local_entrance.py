"""A local entrance (ADR 0013 A.5): MVD on its address on the home network, for when names,
the internet and the private network do not work."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_entrances import SESSION, Outbox, password_sign_in, ready
from test_passkeys import sign_in_token

from mvd import cli
from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.passkeys import OriginError, Origins

MVD = "https://mvd.example.test"
ADDRESS = "https://192.0.2.10"
NAME = "https://server-a.local"


@pytest.fixture
def outbox() -> Outbox:
    return Outbox()


@pytest.fixture
def core(tmp_path: Path, outbox: Outbox) -> Iterator[Core]:
    built = build_core(
        tmp_path / "data", origins=[MVD], local_origins=[ADDRESS, NAME], mail_sender=outbox
    )
    yield built
    built.store.close()


def browser(core: Core, base: str) -> TestClient:
    return TestClient(create_app(core), base_url=base)


@pytest.mark.parametrize(
    "address",
    [
        "https://192.0.2.10",
        "https://10.1.2.3:8443",
        "https://[fd00::1]",
        "https://Server-A.local",
        "https://mvd.server-a.local",
    ],
)
def test_a_local_address_is_an_ip_address_or_a_local_name(address: str) -> None:
    origins = Origins([MVD], local=[address])
    host = address.removeprefix("https://")
    assert origins.local_host(host)
    assert origins.local_host(host.upper())
    assert not origins.local_host("mvd.example.test")


@pytest.mark.parametrize(
    "address",
    [
        "http://192.0.2.10",  # the session cookie needs https
        "https://8.8.8.8",  # an address on the internet
        "https://0.0.0.0",
        "https://[ff02::1]",
        "https://169.254.1.1",
        "https://[fe80::1]",
        "https://[::ffff:10.0.0.1]",
        "https://local",
        "https://.local",
        "https://other.example.test",
        MVD,
        "https://192.0.2.10/path",
        "nonsense",
    ],
)
def test_other_addresses_are_refused(address: str) -> None:
    with pytest.raises(OriginError):
        Origins([MVD], local=[address])


@pytest.mark.parametrize("host", ["[fd00::1]", "[fd00::1]:443", "[FD00::1]"])
def test_an_ipv6_address_counts_however_it_was_written(host: str) -> None:
    assert Origins([MVD], local=["https://[fd00:0::1]"]).local_host(host) == "https://[fd00::1]"


def test_a_local_address_cannot_be_the_only_one() -> None:
    with pytest.raises(OriginError):
        Origins([], local=[ADDRESS])


def test_a_local_address_is_never_an_address_for_passkeys_links_or_oauth() -> None:
    origins = Origins([MVD], local=[ADDRESS, NAME])
    assert origins.all() == (MVD,)
    assert origins.rp_ids() == {"mvd.example.test"}
    for address in (ADDRESS, NAME):
        assert origins.match(address) is None
        assert origins.at(address.removeprefix("https://")) is None
        with pytest.raises(OriginError):
            Origins([MVD], consent=address, local=[address])
        with pytest.raises(OriginError):
            Origins([MVD], public=[address], local=[address])


@pytest.mark.parametrize("address", [ADDRESS, NAME])
def test_the_local_entrance_offers_only_the_password(core: Core, address: str) -> None:
    assert browser(core, address).get(f"{SESSION}/methods").json() == {
        "passkey": False,
        "password": True,
        "token": False,
        "link": False,
        "remember": False,
    }
    assert browser(core, MVD).get(f"{SESSION}/methods").json()["passkey"] is True


@pytest.mark.parametrize("address", [ADDRESS, NAME])
def test_a_person_signs_in_with_password_and_second_step(
    core: Core, outbox: Outbox, address: str
) -> None:
    who, phone, _ = ready(core, outbox)
    client = browser(core, address)
    assert client.get("/").status_code == 200
    assert password_sign_in(client, address, phone) == 200
    me = client.get("/api/core/me").json()
    assert me["name"] == who.name
    assert me["session"]["strong"] is True
    assert me["session"]["remembered"] is False
    # A change from the page itself works: the address counts as MVD's own.
    done = client.delete(SESSION, headers={"Origin": address})
    assert done.status_code < 300, done.text
    assert client.get("/api/core/me").status_code == 401


def test_the_other_ways_in_are_closed(core: Core, outbox: Outbox) -> None:
    _, _, token = ready(core, outbox)
    client = browser(core, ADDRESS)
    assert sign_in_token(client, token, ADDRESS).status_code == 403
    for path in ("link", "recover"):
        answer = client.post(f"{SESSION}/{path}", json={}, headers={"Origin": ADDRESS})
        assert answer.status_code == 403
    options = client.post("/api/core/session/passkey/options", json={}, headers={"Origin": ADDRESS})
    assert options.status_code == 403


def test_a_passkey_is_not_added_on_the_local_entrance(core: Core, outbox: Outbox) -> None:
    _, phone, _ = ready(core, outbox)
    client = browser(core, ADDRESS)
    assert password_sign_in(client, ADDRESS, phone) == 200
    answer = client.post("/api/core/passkeys/options", headers={"Origin": ADDRESS})
    assert answer.status_code == 403


def test_the_local_address_counts_only_where_the_request_went(core: Core, outbox: Outbox) -> None:
    """A page on the local address (another program can sit on that name) does not drive MVD
    on its usual address, and the other way round."""
    ready(core, outbox)
    body = {"name": "person-a", "password": "wrong"}
    for base, origin in ((MVD, ADDRESS), (NAME, ADDRESS), (ADDRESS, MVD), (ADDRESS, NAME)):
        answer = browser(core, base).post(
            f"{SESSION}/password", json=body, headers={"Origin": origin}
        )
        assert answer.status_code == 403, (base, origin)
    for origin in (f"{ADDRESS}:8443", "http://192.0.2.10"):
        answer = browser(core, ADDRESS).post(
            f"{SESSION}/password", json=body, headers={"Origin": origin}
        )
        assert answer.status_code == 403, origin


def test_a_remembered_session_does_not_count_there(core: Core, outbox: Outbox) -> None:
    _, phone, _ = ready(core, outbox)
    usual = browser(core, MVD)
    assert password_sign_in(usual, MVD, phone) == 200
    assert usual.get("/api/core/me").json()["session"]["remembered"] is True
    local = browser(core, ADDRESS)
    for equals in ("=", " ="):
        cookie = "; ".join(f"{c.name}{equals}{c.value}" for c in usual.cookies.jar)
        assert local.get("/api/core/me", headers={"Cookie": cookie}).status_code == 401


def test_a_public_listener_stays_public_whatever_the_host(core: Core) -> None:
    outside = TestClient(create_app(core, public_listener=True), base_url=ADDRESS)
    body = {"name": "person-a", "password": "wrong"}
    start = outside.post(f"{SESSION}/password", json=body, headers={"Origin": ADDRESS})
    assert start.status_code == 403
    agent = core.identities.add("agent-a", Kind.AGENT)
    _, token = core.identities.issue_token(agent.id, "test")
    answer = outside.get("/api/core/me", headers={"Authorization": f"Bearer {token}"})
    assert answer.status_code == 403
    assert outside.get("/api/core/files").status_code == 403


def test_the_sign_in_is_in_the_audit_log_as_local(core: Core, outbox: Outbox) -> None:
    _, phone, _ = ready(core, outbox)
    assert password_sign_in(browser(core, ADDRESS), ADDRESS, phone) == 200
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if any("entrance=local" in str(row) for row in core.audit.entries()):
            return
        time.sleep(0.02)
    raise AssertionError("no local sign-in in the audit log")


def test_serve_refuses_a_wrong_local_address(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["serve", "--data", str(tmp_path / "data"), "--origin", MVD]
    assert cli.main([*args, "--local-origin", "http://192.0.2.10"]) == cli.EXIT_UNREADABLE
    assert "http://192.0.2.10" in capsys.readouterr().err


def test_no_strict_transport_security_on_the_local_entrance(core: Core) -> None:
    """The rule holds for a whole name, every port: it would take plain pages of other
    programs on that name away."""
    header = "strict-transport-security"
    assert header not in browser(core, NAME).get("/").headers
    assert header in browser(core, MVD).get("/").headers


@pytest.mark.parametrize(
    "host", ["server-a.local.", "192.0.2.10:8443", "[fd00::1]", "other.example.test", "x"]
)
def test_an_unknown_host_gets_no_more_ways_in(core: Core, outbox: Outbox, host: str) -> None:
    """With a local entrance the home network reaches MVD, so a made-up ``Host`` must not
    open what is closed there."""
    _, _, token = ready(core, outbox)
    client = browser(core, ADDRESS)
    ways = client.get(f"{SESSION}/methods", headers={"Host": host}).json()
    assert [way for way, open_ in ways.items() if open_] == ["password"]
    for headers in ({}, {"Origin": MVD}):
        answer = client.post(SESSION, json={"token": token}, headers={"Host": host, **headers})
        assert answer.status_code == 403


def test_without_a_local_entrance_an_unknown_host_is_as_before(tmp_path: Path) -> None:
    built = build_core(tmp_path / "plain", origins=[MVD])
    try:
        ways = browser(built, "https://other.example.test").get(f"{SESSION}/methods").json()
        assert ways["token"] is True
    finally:
        built.store.close()


def test_an_agent_token_works_on_the_api_as_on_a_private_entrance(core: Core) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    _, token = core.identities.issue_token(agent.id, "test")
    auth = {"Authorization": f"Bearer {token}"}
    assert browser(core, ADDRESS).get("/api/core/me", headers=auth).status_code == 200
