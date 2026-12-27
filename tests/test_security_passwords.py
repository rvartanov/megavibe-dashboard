"""Weak and leaked passwords in the vault (issue #344). Synthetic values, no network."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from test_security_places import (
    API,
    LIST,
    READ,
    agent,
    client,
    core,
    person,
    settings,
    vault,
)

from mvd.core.audit import AuditChain
from mvd.core.context import Core
from mvd.core.permissions import Mode
from mvd.security import passwords, web
from mvd.security.passwords import weak
from mvd.security.vault import Vault

__all__ = ["client", "core", "settings", "vault"]  # fixtures

GOOD = "kV7-made-up-Rz42qLw"
LEAKED = "made-up-and-leaked-1"


def digest(value: str) -> str:
    return hashlib.sha1(value.encode(), usedforsecurity=False).hexdigest().upper()


def ask(client: TestClient, auth: dict[str, str], what: str) -> Any:
    return client.post(f"{API}/look/{what}", headers=auth)


def names(answer: Any) -> list[str]:
    assert answer.status_code == 200, answer.text
    return sorted(one["name"] for one in answer.json()["items"])


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """The outside service: it knows one leaked password, and what it was asked is kept."""
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        padding = digest(GOOD)[5:] + ":0"
        return httpx.Response(200, text=f"{padding}\r\n{digest(LEAKED)[5:]}:12\r\n")

    monkeypatch.setattr(passwords, "TRANSPORT", httpx.MockTransport(handle))
    return seen


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("made-up", "short"),
        ("ababababababab", "few"),
        ("1234567890123", "digits"),
        ("person-alpha-2026", "name"),
        ("Example-Mail-99", "name"),
        ("mailX9$kQ2!vBz7", ""),
        (GOOD, ""),
        ("purple kettle walks north", ""),
        ("12345678901234567890", ""),
    ],
)
def test_what_is_weak(value: str, why: str) -> None:
    assert weak(value, "person-alpha", "mail", "example") == why


def test_weak_passwords_by_name_and_reason_only(
    core: Core, client: TestClient, vault: Vault, asked: list[httpx.Request]
) -> None:
    vault.put("demo", "short", "made-up")
    vault.put("demo", "good", GOOD)
    vault.put("demo", "api-key", "made-up")
    vault.describe("demo", "api-key", {"kind": "key"})
    auth = person(core, client, READ, LIST)
    answer = ask(client, auth, "weak")
    assert "short" in names(answer)
    assert not {"good", "api-key"} & set(names(answer))
    assert "made-up" not in answer.text
    assert asked == []  # nothing goes out for this
    last = AuditChain(core.store).entries()[-1]
    assert last.target == f"judged {answer.json()['checked']} passwords"


def test_a_leaked_password_is_found_with_five_characters(
    core: Core, client: TestClient, vault: Vault, asked: list[httpx.Request]
) -> None:
    vault.put("demo", "leaked", LEAKED)
    vault.put("demo", "leaked-too", LEAKED)
    vault.put("demo", "good", GOOD)  # the service names it with a count of 0: padding
    answer = ask(client, person(core, client, READ, LIST), "leaked")
    assert names(answer) == ["leaked", "leaked-too"]
    assert answer.json()["missed"] == 0
    paths = [one.url.path for one in asked]
    assert f"/range/{digest(LEAKED)[:5]}" in paths
    assert len(paths) == len(set(paths))
    for one in asked:
        assert one.url.host == "api.pwnedpasswords.com"
        assert one.url.scheme == "https"
        assert len(one.url.path) == len("/range/") + 5
        assert not one.url.query
        assert one.headers["add-padding"] == "true"
        sent = f"{one.url}{one.headers}"
        assert "demo" not in sent
        assert "leaked" not in sent
        assert digest(LEAKED)[5:] not in sent
    last = AuditChain(core.store).entries()[-1]
    assert last.action == READ
    assert "asked an outside service" in last.target


def refuse(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503)


def move_on(request: httpx.Request) -> httpx.Response:
    return httpx.Response(302, headers={"location": "https://elsewhere.example.test/"})


def fall_away(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("made up")


def flood(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=b"A" * (passwords.MAX_ANSWER + 1))


def empty(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200)


def other_page(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="<html>Sign in to the network</html>")


@pytest.mark.parametrize("handle", [refuse, move_on, fall_away, flood, empty, other_page])
def test_without_an_answer_nothing_is_called_safe(
    core: Core,
    client: TestClient,
    vault: Vault,
    monkeypatch: pytest.MonkeyPatch,
    handle: Callable[[httpx.Request], httpx.Response],
) -> None:
    monkeypatch.setattr(passwords, "TRANSPORT", httpx.MockTransport(handle))
    vault.put("demo", "leaked", LEAKED)
    answer = ask(client, person(core, client, READ, LIST), "leaked").json()
    assert answer["items"] == []
    assert answer["checked"] == 0
    assert answer["missed"] >= 1


def test_the_time_is_for_all_questions_together(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    class Clock:
        """Each question takes a second, however fast or slow the machine is."""

        @staticmethod
        def monotonic() -> float:
            return float(len(asked))

    def slow(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, text=digest(GOOD)[5:] + ":0")

    monkeypatch.setattr(passwords, "TRANSPORT", httpx.MockTransport(slow))
    monkeypatch.setattr(passwords, "time", Clock)
    found = passwords._leaked([f"{n:05X}" for n in range(200)])
    # Those under way when the time runs out, at most one per thread, may go either way.
    most = int(passwords.SECONDS) + passwords.AT_ONCE
    assert passwords.SECONDS - passwords.AT_ONCE <= len(found) <= len(asked) <= most


def test_what_is_no_password_is_counted(
    core: Core, client: TestClient, vault: Vault, asked: list[httpx.Request]
) -> None:
    auth = person(core, client, READ, LIST)
    before = ask(client, auth, "weak").json()["skipped"]
    vault.put("demo", "from-a-file", LEAKED + "\n")
    vault.put("demo", "two-lines", "made-up\nmade-up")
    vault.put("demo", "long", "x" * 200)
    vault.put("demo", "empty", "")
    answer = ask(client, auth, "leaked")
    assert names(answer) == ["from-a-file"]
    assert answer.json()["skipped"] == before + 3


def test_one_check_at_a_time(
    core: Core, client: TestClient, vault: Vault, asked: list[httpx.Request]
) -> None:
    auth = person(core, client, READ, LIST)
    with passwords._asking:
        assert ask(client, auth, "leaked").json()["detail"]["code"] == "already_checking"
    assert ask(client, auth, "leaked").status_code == 200


@pytest.mark.parametrize("what", ["weak", "leaked"])
def test_who_may_ask(
    core: Core,
    client: TestClient,
    vault: Vault,
    asked: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
    what: str,
) -> None:
    refused = ask(client, agent(core, "a", (READ, None), (LIST, None)), what)
    assert refused.json()["detail"]["code"] == "person_only"
    auth = person(core, client, LIST)
    assert ask(client, auth, what).json()["checked"] == 0  # no right to read a value
    boss = core.identities.by_name("boss")
    assert boss is not None
    for mode in (Mode.REPORT, Mode.APPROVE):
        core.permissions.grant(boss, by=boss, bootstrap=True, pattern=READ, mode=mode)
        assert ask(client, auth, what).json()["checked"] == 0
    monkeypatch.setattr(web, "CONFIRM_MINUTES", 0)
    assert ask(client, auth, what).status_code == 403
    assert asked == []
