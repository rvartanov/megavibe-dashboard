"""``mvd password``: a new password for a person, on the machine itself.

The way back in that needs no mail, no link and no internet, so also for the addresses at
home (ADR 0013 A.5), where a one-time link does not work. Whoever can run it can already read
the database. The password is typed twice and never shown, and never comes from an argument or
a pipe. The second step stays: with no authenticator, or with ``--new-authenticator`` for a
lost one, it sets up a new one first and shows its key once.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mvd.core import i18n

EXIT_OK = 0
EXIT_PROBLEMS = 1
EXIT_UNREADABLE = 2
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
    return sys.stdin.isatty()


def _password(args: argparse.Namespace, lang: str) -> int:
    from fastapi import BackgroundTasks

    from mvd.app import DATABASE, build_core
    from mvd.core.credentials import PASSWORD_MAX, PASSWORD_MIN
    from mvd.core.identity import Kind
    from mvd.core.web import method_notice

    def refuse(key: str, **values: object) -> int:
        print(i18n.translate(key, lang, **values), file=sys.stderr)
        return EXIT_PROBLEMS

    def ask(key: str) -> str:
        return getpass.getpass(i18n.translate(key, lang) + " ")

    if not _terminal():
        return refuse("cli.password.terminal")
    if not (args.data / DATABASE).is_file():
        refuse("cli.password.no_database", path=args.data)
        return EXIT_UNREADABLE
    core = build_core(args.data)
    try:
        who = core.identities.by_name(args.name)
        if who is None or who.kind is not Kind.PERSON or not who.active:
            return refuse("cli.password.unknown", name=args.name)
        changed = []
        if args.new_authenticator or not core.credentials.status(who).totp:
            secret, uri = core.credentials.totp_begin(who)
            groups = " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))
            print(i18n.translate("cli.password.authenticator", lang, secret=groups, uri=uri))
            if not _confirm(core, who, lambda: ask("cli.password.code")):
                return refuse("cli.password.wrong_code")
            changed.append("core.totp.add")
            core.audit.append("operator:cli", "core.totp.add", f"principal:{who.id}", "ok")
        password = ask("cli.password.new")
        if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
            return refuse("cli.password.length", least=PASSWORD_MIN, most=PASSWORD_MAX)
        if password != ask("cli.password.again"):
            return refuse("cli.password.differs")
        core.credentials.set_password(who, password)
        core.credentials.forget_failures(who)
        changed.append("core.password.set")
        core.audit.append("operator:cli", "core.password.set", f"principal:{who.id}", "ok")
        print(i18n.translate("cli.password.done", lang, name=who.name))
        # The person hears of it as after a change in the browser. No mail server: no matter.
        notices = BackgroundTasks()
        for action in changed:
            method_notice(core, who, action, notices)
        asyncio.run(notices())
    finally:
        core.store.close()
    return EXIT_OK


def _confirm(core: Any, who: Any, ask: Callable[[], str]) -> bool:
    """The first code of the new authenticator; until then the old one keeps working."""
    from mvd.core.credentials import CredentialError

    for _ in range(TRIES):
        try:
            core.credentials.totp_confirm(who, ask())
        except CredentialError:
            continue
        return True
    return False
