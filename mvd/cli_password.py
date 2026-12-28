"""``mvd password``: a new password for a person, on the machine itself.

The way back in that needs no mail, no link and no internet, so also for the addresses at
home (ADR 0013 A.5), where a one-time link does not work. Whoever can run it can already read
the database. The password is typed twice and never shown, and never comes from an argument or
a pipe. The second step stays: with no authenticator, or with ``--new-authenticator`` for a
lost one, it sets up a new one first and shows its key once.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import sqlite3
import sys
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mvd.core import i18n

EXIT_OK = 0
EXIT_PROBLEMS = 1
TRIES = 3


def add_parser(commands: Any, t: Callable[[str], str]) -> None:
    parser = commands.add_parser("password", help=t("cli.help.password"))
    parser.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    parser.add_argument(
        "--new-authenticator", action="store_true", help=t("cli.help.password_authenticator")
    )
    parser.add_argument("name", help=t("cli.help.link_name"))
    parser.set_defaults(func=_password)


def _terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


class Refused(Exception):
    """Nothing changed; the message is already translated."""


def _password(args: argparse.Namespace, lang: str) -> int:
    from mvd.app import build_core
    from mvd.core.credentials import CredentialError
    from mvd.core.oidc import KeyFileError
    from mvd.core.paths import InsecurePathError
    from mvd.core.storage import StorageError

    try:
        if not _terminal():
            raise Refused(i18n.translate("cli.password.terminal", lang))
        _check_database(args.data, lang)
        core = build_core(args.data)
        try:
            name = _change(core, args.name, args.new_authenticator, lang)
        finally:
            core.store.close()
    except Refused as exc:
        print(exc, file=sys.stderr)
    except (EOFError, KeyboardInterrupt):
        print("\n" + i18n.translate("cli.password.stopped", lang), file=sys.stderr)
    except (
        StorageError,
        InsecurePathError,
        KeyFileError,
        CredentialError,
        sqlite3.Error,
        OSError,  # also: this user may not read MVD's folder
    ) as exc:
        print(i18n.translate("cli.password.failed", lang, reason=exc), file=sys.stderr)
    else:
        with contextlib.suppress(OSError):  # the terminal is gone; the change stands
            print(i18n.translate("cli.password.done", lang, name=name))
        return EXIT_OK
    return EXIT_PROBLEMS


def _check_database(data: Path, lang: str) -> None:
    """Opening a database brings it to this program's version. That belongs to an update, not
    here, next to a server that may run another version."""
    from mvd.app import DATABASE, database_schemas
    from mvd.core.storage import recorded_versions

    path = data / DATABASE
    if not path.is_file():
        raise Refused(i18n.translate("cli.password.no_database", lang, path=data))
    with contextlib.closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    ) as conn:
        found = recorded_versions(conn)
    # Also one that this program does not know: then the server is newer.
    if found != {schema.name: schema.version for schema in database_schemas()}:
        raise Refused(i18n.translate("cli.password.other_version", lang))


def _change(core: Any, name: str, new_authenticator: bool, lang: str) -> str:
    """Ask and save; returns whose password it was."""
    from mvd.core.identity import Kind

    who = core.identities.by_name(name)
    if who is None or who.kind is not Kind.PERSON or not who.active:
        raise _unknown(name, lang)
    # Everything is asked first; then all of it changes, or nothing.
    password = _new_password(lang)
    if not new_authenticator and core.credentials.status(who).totp:
        _save(core, who, password, lang)
    else:
        _with_authenticator(core, who, password, lang)
    return str(who.name)


def _unknown(name: str, lang: str) -> Refused:
    return Refused(i18n.translate("cli.password.unknown", lang, name=name))


def _ask(key: str, lang: str) -> str:
    # Where the terminal cannot hide what is typed, getpass would ask it visibly.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(i18n.translate(key, lang) + " ")
        except getpass.GetPassWarning:
            raise Refused(i18n.translate("cli.password.visible", lang)) from None


def _new_password(lang: str) -> str:
    from mvd.core.credentials import PASSWORD_MAX, PASSWORD_MIN

    for _ in range(TRIES):
        password = _ask("cli.password.new", lang)
        if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            wrong = i18n.translate(
                "cli.password.length", lang, least=PASSWORD_MIN, most=PASSWORD_MAX
            )
        elif password != _ask("cli.password.again", lang):
            wrong = i18n.translate("cli.password.differs", lang)
        else:
            return password
        print(wrong, file=sys.stderr)
    raise Refused(i18n.translate("cli.password.stopped", lang))


def _with_authenticator(core: Any, who: Any, password: str, lang: str) -> None:
    """A fresh key and its first code; until that code the old authenticator keeps working.

    The key is stored only with that code: an open setup in the database can be read by
    whoever is signed in as this person."""
    from mvd.core.credentials import CredentialError

    secret, text, uri = core.credentials.totp_fresh(who)
    groups = " ".join(text[i : i + 4] for i in range(0, len(text), 4))
    print(i18n.translate("cli.password.authenticator", lang, secret=groups, uri=uri))
    for _ in range(TRIES):
        code = _ask("cli.password.code", lang)
        try:
            _save(core, who, password, lang, (secret, code))
        except CredentialError:
            print(i18n.translate("cli.password.wrong_code", lang), file=sys.stderr)
        else:
            return
    raise Refused(i18n.translate("cli.password.stopped", lang))


def _save(
    core: Any, who: Any, password: str, lang: str, fresh: tuple[bytes, str] | None = None
) -> None:
    """The change, its audit entries and the notice to the person, in one transaction.

    The server goes on while the person types, so what was looked up before is checked again."""
    with core.store.atomic():
        now = core.identities.get(who.id)
        if now is None or not now.active:
            raise _unknown(who.name, lang)
        actions = []
        if fresh is None:
            # A mail address would do for ``set_password``, and not for signing in at home.
            if not core.credentials.status(who).totp:
                raise Refused(i18n.translate("cli.password.no_authenticator", lang))
        else:
            replaced = core.credentials.totp_set(who, *fresh)
            actions.append("core.totp.replace" if replaced else "core.totp.add")
        core.credentials.set_password(who, password)
        core.credentials.forget_failures(who)
        actions.append("core.password.set")
        for action in actions:
            core.audit.append("operator:cli", action, f"principal:{who.id}", "ok")
            _tell(core, who, action)


def _tell(core: Any, who: Any, action: str) -> None:
    """Put the security notice in the queue; the running server sends it as a push message,
    or by mail when no device takes it."""
    from mvd.core.push import PushError, both
    from mvd.core.web import METHODS_LINK

    with contextlib.suppress(PushError):  # no notice never undoes the change; the audit has it
        core.push.from_system(
            who, both("push.message.signin_change"), both("action." + action), METHODS_LINK
        )
