"""``mvd rights``: what everybody may do, written down and compared (ADR 0028 decision 21).

``list`` writes it to a new file that only its owner can read: it holds names of people, agents
and folders, never a key. It reads the database through a private copy and changes nothing.
``plan`` writes down what steps 3 to 5 of ADR 0028 would change, for whom, in the same way.
``compare`` says what differs between two of those files and ends with 1 when anything is wider.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mvd.cli_operator import EXIT_OK, EXIT_PROBLEMS, Refused, new_private_file
from mvd.core import i18n

if TYPE_CHECKING:
    from mvd.core.rights_plan import Item

EXIT_UNREADABLE = 2
MAX_BYTES = 64 * 1024 * 1024


def add_parser(commands: Any, t: Callable[[str], str]) -> None:
    group = commands.add_parser("rights", help=t("cli.help.rights"))
    sub = group.add_subparsers(dest="rights_command", metavar="COMMAND")
    listing = sub.add_parser("list", help=t("cli.help.rights_list"))
    listing.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    listing.add_argument("--out", type=Path, required=True, help=t("cli.help.rights_out"))
    listing.set_defaults(func=_list)
    plan = sub.add_parser("plan", help=t("cli.help.rights_plan"))
    plan.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    plan.add_argument("--out", type=Path, required=True, help=t("cli.help.rights_out"))
    plan.set_defaults(func=_plan)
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


def _plan(args: argparse.Namespace, lang: str) -> int:
    from mvd.app import rights_plan
    from mvd.core.storage import StorageError

    try:
        with new_private_file(args.out, lang) as write:
            found, migrated = rights_plan(args.data)
            write(told(found, lang, migrated=migrated))
    except Refused as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_PROBLEMS
    except (OSError, sqlite3.Error, StorageError) as exc:
        print(i18n.translate("cli.rights.unreadable", lang, reason=str(exc)), file=sys.stderr)
        return EXIT_UNREADABLE
    if migrated:
        print(i18n.translate("cli.plan.migrated", lang), file=sys.stderr)
    asks = sum(item.asks for item in found)
    print(i18n.translate("cli.plan.written", lang, count=len(found), asks=asks, path=str(args.out)))
    return EXIT_OK


def told(found: Sequence[Item], lang: str, *, migrated: bool = False) -> str:
    """The dry run as text: per step what changes, one heading for each kind."""

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    text = [t("cli.plan.title"), "", t("cli.plan.about")]
    if migrated:
        text += ["", t("cli.plan.migrated")]
    for step in (3, 4, 5):
        text += ["", f"## {t(f'cli.plan.step.{step}')}"]
        mine = [item for item in found if item.step == step]
        if not mine:
            text += ["", t("cli.plan.nothing")]
        for kind in dict.fromkeys(item.kind for item in mine):
            some = [item for item in mine if item.kind == kind]
            mark = t("cli.plan.asks") if any(item.asks for item in some) else ""
            text += ["", f"### {t(f'cli.plan.kind.{kind}', count=len(some))}{mark}", ""]
            text += [t(f"cli.plan.why.{kind}"), ""]
            for item in some:
                more = _more(item, t)
                text.append(f"- {_flat(item.name)}{more}")
                text += [f"  - {_line(line, t)}" for line in item.lines]
    return "\n".join(text)


def _flat(text: object) -> str:
    """On one line: a name or a label is written by somebody else."""
    return " ".join(str(text).split())


def _more(item: Item, t: Callable[..., str]) -> str:
    if "source" in item.values:
        return f": {t('cli.plan.source.' + item.values['source'])}"
    return t(f"cli.plan.values.{item.kind}", **item.values) if item.values else ""


def _action(name: str, t: Callable[..., str]) -> str:
    try:
        return f"{t(f'action.{name}')} ({name})"
    except i18n.MissingTranslationError:
        return name


def _line(line: Mapping[str, Any], t: Callable[..., str]) -> str:
    if "before" in line:
        return t(
            "cli.plan.line",
            action=_action(line["action"], t),
            place=_flat(line["place"]) or t("cli.rights.everywhere"),
            before=t(f"cli.rights.mode.{line['before']}"),
            after=t(f"cli.rights.mode.{line['after']}"),
        )
    if "way" in line:
        said = f"{t('cli.rights.way.' + line['way'])}: {_flat(line['label'])}"
        return said + (t("cli.plan.ends", date=line["ends"]) if line["ends"] else "")
    if "gives" in line:
        place = _flat(line["place"]) or t("cli.rights.everywhere")
        return t("cli.plan.gives", right=_flat(line["gives"]), place=place)
    if "role" in line:
        return t("cli.plan.role", name=_flat(line["role"]))
    if "member" in line:
        return t("cli.plan.member", name=_flat(line["member"]))
    return _action(line["action"], t) if "action" in line else _flat(line["name"])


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
    wider = [d for d in found if d.wider and not d.everyone]
    everyone = [d for d in found if d.everyone]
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
    if everyone:
        # One line: this is the same for everybody, and it was chosen.
        who = len({d.name for d in everyone})
        actions = ", ".join(sorted({d.action for d in everyone}))
        print(t("cli.rights.everyone", count=who, actions=actions))
    return EXIT_PROBLEMS if wider else EXIT_OK
