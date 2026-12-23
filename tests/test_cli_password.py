"""``mvd password``: back in from the server itself, without mail or a link."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvd import cli_password
from mvd.app import build_core, create_app
from mvd.cli import main
from mvd.core.context import Core
from mvd.core.credentials import LOCK_FAILURES, SignInFailed, _unb32, totp_code
from mvd.core.identity import Kind, Principal

MVD = "https://mvd.example.test"
HOME = "https://192.0.2.10"
NEW = "a brand new password"


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def core(data: Path) -> Iterator[Core]:
    built = build_core(data, origins=[MVD])
    yield built
    built.store.close()


@pytest.fixture
def typed(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """What the person types at the hidden prompts; a function gives an answer when asked."""

    def answers(*given: str) -> None:
        queue = list(given)
        monkeypatch.setattr(cli_password, "_terminal", lambda: True)
        monkeypatch.setattr("getpass.getpass", lambda _: queue.pop(0))

    return answers


def with_authenticator(core: Core, name: str = "person-a") -> tuple[Principal, bytes]:
    who = core.identities.add(name, Kind.PERSON)
    text, _ = core.credentials.totp_begin(who)
    secret = _unb32(text)
    core.credentials.totp_confirm(who, totp_code(secret, int(time.time()) // 30 - 1))
    return who, secret


def run(data: Path, *more: str) -> int:
    return main(["password", "--data", str(data), "person-a", *more])


def test_sets_the_password_and_the_authenticator_keeps_working(
    core: Core, data: Path, typed: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    who, secret = with_authenticator(core)
    core.credentials.set_password(who, "the forgotten one")
    typed(NEW, NEW)

    assert run(data) == 0

    shown = capsys.readouterr()
    assert NEW not in shown.out + shown.err
    ticket, _, methods = core.credentials.check_password("person-a", NEW)
    assert methods == ["totp"]
    sid, found, _ = core.credentials.second_step(ticket, totp_code(secret, int(time.time()) // 30))
    assert found.id == who.id
    assert core.sessions.live(sid, touch=False) is not None
    with pytest.raises(SignInFailed):
        core.credentials.check_password("person-a", "the forgotten one")
    entry = next(e for e in core.audit.recent(20) if e.action == "core.password.set")
    assert entry.actor == "operator:cli"
    assert entry.target == f"principal:{who.id}"


def test_ends_the_wait_after_too_many_wrong_passwords(
    core: Core, data: Path, typed: Callable[..., None]
) -> None:
    who, _ = with_authenticator(core)
    core.credentials.set_password(who, "the forgotten one")
    for _ in range(LOCK_FAILURES):
        with pytest.raises(SignInFailed):
            core.credentials.check_password("person-a", "a wrong password")
    typed(NEW, NEW)

    assert run(data) == 0
    assert core.credentials.check_password("person-a", NEW)


@pytest.mark.parametrize("lost", [False, True])
def test_sets_up_an_authenticator_when_there_is_none_or_it_is_lost(
    core: Core,
    data: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    lost: bool,
) -> None:
    old = with_authenticator(core)[1] if lost else None
    if not lost:
        core.identities.add("person-a", Kind.PERSON)
    asked: list[str] = []

    def answer(_: str) -> str:
        asked.append("")
        if len(asked) == 1:  # the first code of the new authenticator
            key = re.search(r"secret=([A-Z2-7]+)", capsys.readouterr().out)
            assert key is not None
            asked[0] = key[1]
            return totp_code(_unb32(key[1]), int(time.time()) // 30 - 1)
        return NEW

    monkeypatch.setattr(cli_password, "_terminal", lambda: True)
    monkeypatch.setattr("getpass.getpass", answer)

    assert run(data, *(["--new-authenticator"] if lost else [])) == 0

    if old is not None:
        ticket, _, _ = core.credentials.check_password("person-a", NEW)
        with pytest.raises(SignInFailed):
            core.credentials.second_step(ticket, totp_code(old, int(time.time()) // 30))
    ticket, _, _ = core.credentials.check_password("person-a", NEW)
    assert core.credentials.second_step(ticket, totp_code(_unb32(asked[0]), int(time.time()) // 30))


def test_works_for_signing_in_on_the_home_address(data: Path, typed: Callable[..., None]) -> None:
    core = build_core(data, origins=[MVD], local_origins=[HOME])
    try:
        _, secret = with_authenticator(core)
        typed(NEW, NEW)
        assert run(data) == 0
        with TestClient(create_app(core), base_url=HOME) as home:
            headers = {"Origin": HOME}
            first = home.post(
                "/api/core/session/password",
                json={"name": "person-a", "password": NEW},
                headers=headers,
            )
            assert first.json() == {"second_step": ["totp"]}
            code = totp_code(secret, int(time.time()) // 30)
            assert (
                home.post(
                    "/api/core/session/second-step", json={"code": code}, headers=headers
                ).status_code
                == 200
            )
    finally:
        core.store.close()


@pytest.mark.parametrize("given", [("one password here", "another password"), ("short", "short")])
def test_changes_nothing_after_a_typing_error(
    core: Core, data: Path, typed: Callable[..., None], given: tuple[str, str]
) -> None:
    who, _ = with_authenticator(core)
    core.credentials.set_password(who, "the one that stays")
    typed(*given)
    assert run(data) == 1
    assert core.credentials.check_password("person-a", "the one that stays")


def test_a_wrong_code_leaves_the_old_authenticator_and_password(
    core: Core, data: Path, typed: Callable[..., None]
) -> None:
    who, secret = with_authenticator(core)
    core.credentials.set_password(who, "the one that stays")
    typed("000000", "000000", "000000")
    assert run(data, "--new-authenticator") == 1
    ticket, _, _ = core.credentials.check_password("person-a", "the one that stays")
    assert core.credentials.second_step(ticket, totp_code(secret, int(time.time()) // 30))


def test_only_for_an_active_person(core: Core, data: Path, typed: Callable[..., None]) -> None:
    core.identities.add("person-a", Kind.AGENT)
    typed(NEW, NEW)
    assert run(data) == 1


def test_a_missing_database_is_not_made(tmp_path: Path, typed: Callable[..., None]) -> None:
    typed(NEW, NEW)
    assert run(tmp_path / "typo") != 0
    assert not (tmp_path / "typo").exists()


def test_a_password_never_comes_through_a_pipe(core: Core, data: Path) -> None:
    with_authenticator(core)
    assert run(data) == 1
