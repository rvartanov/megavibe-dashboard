"""``mvd password``: back in from the server itself, without mail or a link."""

from __future__ import annotations

import getpass
import io
import re
import sqlite3
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd import cli_password
from mvd.app import build_core, create_app
from mvd.cli import main
from mvd.core.context import Core
from mvd.core.credentials import LOCK_FAILURES, Credentials, SignInFailed, _unb32, totp_code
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

        def next_answer(_: str) -> str:
            if not queue:
                raise EOFError
            return queue.pop(0)

        monkeypatch.setattr(cli_password, "_terminal", lambda: True)
        monkeypatch.setattr("getpass.getpass", next_answer)

    return answers


def earlier_code(secret: bytes) -> str:
    """The code of the step before this one, so that the code of now is still unused. It is
    taken only while this step lasts, so close to its end the next one is waited for."""
    left = 30 - time.time() % 30
    if left < 5:
        time.sleep(left + 0.1)
    return totp_code(secret, int(time.time()) // 30 - 1)


def with_authenticator(core: Core, name: str = "person-a") -> tuple[Principal, bytes]:
    who = core.identities.add(name, Kind.PERSON)
    text, _ = core.credentials.totp_begin(who)
    secret = _unb32(text)
    core.credentials.totp_confirm(who, earlier_code(secret))
    return who, secret


def run(data: Path, *more: str) -> int:
    return main(["password", "--data", str(data), "person-a", *more])


def test_sets_the_password_and_the_authenticator_keeps_working(
    core: Core, data: Path, typed: Callable[..., None]
) -> None:
    who, secret = with_authenticator(core)
    core.credentials.set_password(who, "the forgotten one")
    typed(NEW, NEW)

    assert run(data) == 0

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
    keys: list[str] = []

    def answer(prompt: str) -> str:
        if "6-digit" not in prompt:
            return NEW
        key = re.search(r"secret=([A-Z2-7]+)", capsys.readouterr().out)
        assert key is not None
        keys.append(key[1])
        return earlier_code(_unb32(key[1]))

    monkeypatch.setattr(cli_password, "_terminal", lambda: True)
    monkeypatch.setattr("getpass.getpass", answer)

    assert run(data, *(["--new-authenticator"] if lost else [])) == 0

    if old is not None:
        ticket, _, _ = core.credentials.check_password("person-a", NEW)
        with pytest.raises(SignInFailed):
            core.credentials.second_step(ticket, totp_code(old, int(time.time()) // 30))
    ticket, _, _ = core.credentials.check_password("person-a", NEW)
    assert core.credentials.second_step(ticket, totp_code(_unb32(keys[0]), int(time.time()) // 30))

    done = "core.totp.replace" if lost else "core.totp.add"
    assert {done, "core.password.set"} <= {e.action for e in core.audit.recent(10)}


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


def everything(core: Core) -> dict[str, list[tuple[object, ...]]]:
    tables = (
        "person_password",
        "person_totp",
        "totp_setup",
        "password_ticket",
        "signin_failure",
        "token",
        "web_session",
        "audit_log",
        "push_message",
    )
    with core.store.reading() as conn:
        return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in tables}


@pytest.mark.parametrize(
    ("given", "more"),
    [
        (("one password here", "another password") * 3, ()),
        (("short",) * 3, ("--new-authenticator",)),
        ((NEW, NEW, "000000", "000000", "000000"), ("--new-authenticator",)),
        ((NEW, NEW), ("--new-authenticator",)),  # the person stops at the code
    ],
)
def test_all_of_it_changes_or_nothing(
    core: Core,
    data: Path,
    typed: Callable[..., None],
    given: tuple[str, ...],
    more: tuple[str, ...],
) -> None:
    who, _ = with_authenticator(core)
    core.credentials.set_password(who, "the one that stays")
    before = everything(core)
    typed(*given)
    assert run(data, *more) == 1
    assert everything(core) == before


def app_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    meanwhile: Callable[[], object] = lambda: None,
) -> None:
    """Types the new password, and the right code of the key on the screen; ``meanwhile``
    happens at the first question."""
    asked: list[str] = []

    def answer(prompt: str) -> str:
        if not asked:
            meanwhile()
        asked.append(prompt)
        if "6-digit" not in prompt:
            return NEW
        key = re.search(r"secret=([A-Z2-7]+)", capsys.readouterr().out)
        assert key is not None
        return totp_code(_unb32(key[1]), int(time.time()) // 30)

    monkeypatch.setattr(cli_password, "_terminal", lambda: True)
    monkeypatch.setattr("getpass.getpass", answer)


@pytest.mark.parametrize("trouble", [KeyboardInterrupt(), sqlite3.OperationalError("locked")])
def test_a_failure_after_the_first_change_undoes_all_of_it(
    core: Core,
    data: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    trouble: BaseException,
) -> None:
    who, _ = with_authenticator(core)
    core.credentials.set_password(who, "the one that stays")
    with pytest.raises(SignInFailed):
        core.credentials.check_password("person-a", "a wrong password")
    before = everything(core)
    reached: list[bool] = []

    def fails(*_: object) -> None:
        reached.append(True)
        raise trouble

    app_code(monkeypatch, capsys)
    monkeypatch.setattr(cli_password, "_tell", fails)
    assert run(data, "--new-authenticator") == 1
    assert reached
    assert everything(core) == before


@pytest.mark.parametrize("more", [(), ("--new-authenticator",)])
def test_a_person_switched_off_meanwhile_gets_nothing(
    core: Core,
    data: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    more: tuple[str, ...],
) -> None:
    who, _ = with_authenticator(core)
    before: list[object] = []

    def switched_off() -> None:
        core.identities.set_active(who.id, False)
        before.append(everything(core))

    app_code(monkeypatch, capsys, switched_off)
    assert run(data, *more) == 1
    assert [everything(core)] == before
    assert "no active person" in capsys.readouterr().err


def test_nobody_else_can_read_the_new_key_and_an_open_setup_stays(
    core: Core, data: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Someone in the account may ask the web for the open setup while the command waits."""
    who, _ = with_authenticator(core)
    begun, _ = core.credentials.totp_begin(who)
    before = everything(core)
    seen: list[str] = []

    def answer(prompt: str) -> str:
        if "6-digit" not in prompt:
            return NEW
        key = re.search(r"secret=([A-Z2-7]+)", capsys.readouterr().out)
        assert key is not None
        seen.append(key[1])
        assert core.credentials.totp_begin(who)[0] == begun
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_password, "_terminal", lambda: True)
    monkeypatch.setattr("getpass.getpass", answer)
    assert run(data, "--new-authenticator") == 1
    assert seen
    assert seen[0] != begun
    assert everything(core) == before


def test_an_authenticator_removed_meanwhile_changes_nothing(
    core: Core, data: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Also when a mail address would do as the second step: that needs the internet."""
    who, _ = with_authenticator(core)
    monkeypatch.setattr(Credentials, "_usable", lambda *_: ["mail"])
    save = cli_password._save

    def removed_just_before(*args: Any) -> None:
        core.credentials.totp_remove(who)
        save(*args)

    monkeypatch.setattr(cli_password, "_save", removed_just_before)
    app_code(monkeypatch, capsys)
    assert run(data) == 1
    assert "was removed in the meantime" in capsys.readouterr().err
    assert not core.credentials.status(who).password


def test_the_key_never_goes_into_a_file(
    core: Core, data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    with_authenticator(core)
    monkeypatch.setattr("sys.stdin", Terminal())
    monkeypatch.setattr("sys.stdout", io.StringIO())
    monkeypatch.setattr("getpass.getpass", lambda _: NEW)
    assert run(data) == 1


def test_a_terminal_that_cannot_hide_the_answer_stops_it(
    core: Core, data: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def visible(_: str) -> str:
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
        return NEW

    with_authenticator(core)
    monkeypatch.setattr(cli_password, "_terminal", lambda: True)
    monkeypatch.setattr("getpass.getpass", visible)
    assert run(data) == 1
    assert "cannot hide" in capsys.readouterr().err


def test_a_typing_error_may_be_tried_again(
    core: Core, data: Path, typed: Callable[..., None]
) -> None:
    with_authenticator(core)
    typed(NEW, "a typing error", NEW, NEW)
    assert run(data) == 0
    assert core.credentials.check_password("person-a", NEW)


def test_ends_password_sessions_only_and_tells_the_person(
    core: Core, data: Path, typed: Callable[..., None]
) -> None:
    who, secret = with_authenticator(core)
    core.credentials.set_password(who, "the forgotten one")
    ticket, _, _ = core.credentials.check_password("person-a", "the forgotten one")
    old, _, _ = core.credentials.second_step(ticket, totp_code(secret, int(time.time()) // 30))
    token, _ = core.identities.issue_token(who.id, "another way in", 1)
    other, _, _ = core.sessions.start(token)
    typed(NEW, NEW)

    assert run(data) == 0

    assert core.sessions.live(old, touch=False) is None
    assert core.sessions.live(other, touch=False) is not None
    with core.store.reading() as conn:
        (waiting,) = conn.execute(
            "SELECT COUNT(*) FROM push_message WHERE principal = ?", (who.id,)
        ).fetchone()
    assert waiting == 1


@pytest.mark.parametrize("kind", [Kind.AGENT, Kind.PERSON])
def test_only_for_an_active_person(
    core: Core, data: Path, typed: Callable[..., None], kind: Kind
) -> None:
    who = core.identities.add("person-a", kind)
    if kind is Kind.PERSON:
        core.identities.set_active(who.id, False)
    typed()
    assert run(data) == 1


def test_a_missing_database_is_not_made(tmp_path: Path, typed: Callable[..., None]) -> None:
    typed()
    assert run(tmp_path / "typo") == 1
    assert not (tmp_path / "typo").exists()


@pytest.mark.parametrize(
    "change",
    [
        "DELETE FROM mvd_schema WHERE schema_name = 'push'",
        "INSERT INTO mvd_schema VALUES ('a_new_part', 1, 'made up', '2026-01-01T00:00:00+00:00')",
    ],
)
def test_a_database_of_another_version_is_left_alone(
    core: Core,
    data: Path,
    typed: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
    change: str,
) -> None:
    with_authenticator(core)
    with core.store.transaction() as conn:
        conn.execute(change)
    before = everything(core)
    typed(NEW, NEW)
    assert run(data) == 1
    assert "another version" in capsys.readouterr().err
    assert everything(core) == before


def test_a_folder_of_another_user_is_a_plain_message(
    data: Path,
    typed: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refused(_: Path) -> bool:
        raise PermissionError(13, "Permission denied")

    typed()
    monkeypatch.setattr(Path, "is_file", refused)
    assert run(data) == 1
    assert "nothing changed" in capsys.readouterr().err


def test_a_terminal_that_is_gone_after_the_change_does_not_deny_it(
    core: Core,
    data: Path,
    typed: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def gone(*_: object, **__: object) -> None:
        raise OSError(5, "Input/output error")

    with_authenticator(core)
    typed(NEW, NEW)
    monkeypatch.setattr(cli_password, "print", gone, raising=False)
    assert run(data) == 0
    assert capsys.readouterr().err == ""
    assert core.credentials.check_password("person-a", NEW)


def test_a_password_never_comes_through_a_pipe(
    core: Core, data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_authenticator(core)
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{NEW}\n{NEW}\n"))
    before = everything(core)
    assert run(data) == 1
    assert everything(core) == before
