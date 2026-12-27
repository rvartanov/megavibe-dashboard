"""``mvd rights``: what everybody may do, written down and compared (ADR 0028 decision 21).

``list`` writes it to a new file that only its owner can read: it holds names of people, agents
and folders, never a key. It reads the database through a private copy and changes nothing.
``compare`` says what differs between two of those files and ends with 1 when anything is wider.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mvd.cli_operator import EXIT_OK, EXIT_PROBLEMS, Refused, new_private_file
from mvd.core import i18n

EXIT_UNREADABLE = 2
MAX_BYTES = 64 * 1024 * 1024


def add_parser(commands: Any, t: Callable[[str], str]) -> None:
    group = commands.add_parser("rights", help=t("cli.help.rights"))
    sub = group.add_subparsers(dest="rights_command", metavar="COMMAND")
    listing = sub.add_parser("list", help=t("cli.help.rights_list"))
    listing.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    listing.add_argument("--out", type=Path, required=True, help=t("cli.help.rights_out"))
    listing.set_defaults(func=_list)
    compare = sub.add_parser("compare", help=t("cli.help.rights_compare"))
    compare.add_argument("before", type=Path, help=t("cli.help.rights_before"))
    compare.add_argument("after", type=Path, help=t("cli.help.rights_after"))
    compare.set_defaults(func=_compare)


def _list(args: argparse.Namespace, lang: str) -> int:
    from mvd.app import rights_list
    from mvd.core.storage import StorageError

    try:
        with new_private_file(args.out, lang) as write:
            found = rights_list(args.data)
            write(json.dumps(found, indent=1, ensure_ascii=False, sort_keys=True))
    except Refused as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_PROBLEMS
    except (OSError, sqlite3.Error, StorageError) as exc:
        print(i18n.translate("cli.rights.unreadable", lang, reason=str(exc)), file=sys.stderr)
        return EXIT_UNREADABLE
    if found["migrated"]:
        print(i18n.translate("cli.rights.migrated", lang), file=sys.stderr)
    print(
        i18n.translate("cli.rights.listed", lang, count=len(found["ways"]), path=str(args.out)),
    )
    return EXIT_OK


def _read(path: Path) -> Any:
    with path.open("rb") as file:
        raw = file.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("too large")
    return json.loads(raw)


def _compare(args: argparse.Namespace, lang: str) -> int:
    from mvd.core import rights_list

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    try:
        before, after = _read(args.before), _read(args.after)
        found = rights_list.differences(before, after)
    except rights_list.Migrated:
        print(t("cli.rights.before_migrated"), file=sys.stderr)
        return EXIT_UNREADABLE
    except (OSError, ValueError, RecursionError):
        print(t("cli.rights.not_a_list"), file=sys.stderr)
        return EXIT_UNREADABLE
    if before["rules"] == after["rules"]:
        print(t("cli.rights.same_rules"))
    if after["migrated"]:
        print(t("cli.rights.after_migrated"))
    wider = [d for d in found if d.wider]
    narrower = [d for d in found if not d.wider]
    for heading, some in (("wider", wider), ("narrower", narrower)):
        print(t(f"cli.rights.{heading}", count=len(some)))
        for d in some:
            notes = [
                t(f"cli.rights.{note}")
                for note, on in (
                    ("new_way", d.new_way),
                    ("new_action", d.new_action),
                    ("asleep", d.asleep),
                )
                if on
            ]
            print(
                t(
                    "cli.rights.line",
                    name=d.name,
                    way=t(f"cli.rights.way.{d.kind}"),
                    action=d.action,
                    place=d.place or t("cli.rights.everywhere"),
                    before=t(f"cli.rights.mode.{d.before}"),
                    after=t(f"cli.rights.mode.{d.after}"),
                )
                + "".join(f" ({n})" for n in notes)
            )
    return EXIT_PROBLEMS if wider else EXIT_OK
