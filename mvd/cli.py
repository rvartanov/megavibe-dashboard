"""The ``mvd`` command.

Subcommands: ``mvd --version``, ``mvd init``, ``mvd serve`` and
``mvd link`` and ``mvd audit verify <path>``.
Messages come from the i18n catalogues; the language follows ``MVD_LANG``,
then ``LC_ALL``, ``LC_MESSAGES`` and ``LANG``.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from mvd import __version__
from mvd.core import audit, i18n
from mvd.core.storage import StorageError

EXIT_OK = 0
EXIT_PROBLEMS = 1
EXIT_UNREADABLE = 2


def language_from_env(env: Mapping[str, str]) -> str:
    for name in ("MVD_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        if env.get(name):
            return i18n.resolve_language(env[name])
    return i18n.DEFAULT_LANGUAGE


def build_parser(lang: str) -> argparse.ArgumentParser:
    def t(key: str) -> str:
        return i18n.translate(key, lang)

    parser = argparse.ArgumentParser(prog="mvd", description=t("cli.description"))
    parser.add_argument(
        "--version", action="version", version=f"mvd {__version__}", help=t("cli.help.version")
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

    audit_parser = commands.add_parser("audit", help=t("cli.help.audit"))
    audit_commands = audit_parser.add_subparsers(dest="audit_command", metavar="COMMAND")
    verify = audit_commands.add_parser("verify", help=t("cli.help.audit_verify"))
    verify.add_argument("path", type=Path, help=t("cli.help.audit_path"))
    verify.add_argument(
        "--checkpoint",
        type=Path,
        action="append",
        default=[],
        metavar="FILE",
        help=t("cli.help.checkpoint"),
    )
    verify.set_defaults(func=_audit_verify)

    init = commands.add_parser("init", help=t("cli.help.init"))
    init.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    init.add_argument("--admin", required=True, help=t("cli.help.admin"))
    init.set_defaults(func=_init)

    serve = commands.add_parser("serve", help=t("cli.help.serve"))
    serve.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    serve.add_argument("--host", default="127.0.0.1", help=t("cli.help.host"))
    serve.add_argument("--port", type=int, default=8470, help=t("cli.help.port"))
    serve.add_argument(
        "--origin",
        action="append",
        default=[],
        metavar="URL",
        help=t("cli.help.origin"),
    )
    serve.add_argument(
        "--trusted-proxy",
        action="append",
        default=[],
        metavar="ADDRESS",
        help=t("cli.help.trusted_proxy"),
    )
    serve.set_defaults(func=_serve)

    link = commands.add_parser("link", help=t("cli.help.link"))
    link.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    link.add_argument("--origin", metavar="URL", help=t("cli.help.link_origin"))
    link.add_argument("name", help=t("cli.help.link_name"))
    link.set_defaults(func=_link)
    return parser


def _init(args: argparse.Namespace, lang: str) -> int:
    """Create the first administrator and print its token once."""
    from mvd.app import build_core
    from mvd.core.identity import Kind
    from mvd.core.web import RISKY_ACTIONS

    core = build_core(args.data)
    try:
        if core.identities.all():
            print(i18n.translate("cli.init.exists", lang), file=sys.stderr)
            return EXIT_PROBLEMS
        admin = core.identities.add(args.admin, Kind.PERSON)
        # The first administrator is the one grant nobody else could give.
        # Risky actions are never in a template or wildcard: grant them by name.
        grants = [core.permissions.grant(admin, by=admin, role="admin", bootstrap=True)]
        grants += [
            core.permissions.grant(admin, by=admin, pattern=name, bootstrap=True)
            for name in RISKY_ACTIONS
        ]
        token_id, token = core.identities.issue_token(admin.id, "init")
        target = f"principal:{admin.id}"
        core.audit.append(admin.actor, "core.principal.manage", f"{target} bootstrap", "ok")
        for grant in grants:
            what = f"role={grant.role}" if grant.role else f"pattern={grant.pattern}"
            core.audit.append(
                admin.actor, "core.grant.manage", f"{target} {what} grant={grant.id}", "ok"
            )
        core.audit.append(admin.actor, "core.token.issue", f"{target} token={token_id}", "ok")
        print(i18n.translate("cli.init.done", lang, name=admin.name))
        print(token)
    finally:
        core.store.close()
    return EXIT_OK


def _serve(args: argparse.Namespace, lang: str) -> int:
    import uvicorn

    from mvd.app import build_core, create_app
    from mvd.core.passkeys import OriginError

    try:
        core = build_core(args.data, origins=args.origin)
    except OriginError as exc:
        print(i18n.translate("cli.serve.bad_origin", lang, origin=exc), file=sys.stderr)
        return EXIT_UNREADABLE
    try:
        trusted = ",".join(args.trusted_proxy)
        uvicorn.run(
            create_app(core),
            host=args.host,
            port=args.port,
            # Only a proxy named here may tell us the client address (for throttling).
            proxy_headers=bool(trusted),
            forwarded_allow_ips=trusted or None,
        )
    finally:
        core.store.close()
    return EXIT_OK


def _link(args: argparse.Namespace, lang: str) -> int:
    """Print a one-time sign-in link for a person: the way back in without a passkey."""
    from mvd.app import build_core
    from mvd.core.identity import Kind
    from mvd.core.passkeys import normalize_origin
    from mvd.core.sessions import LINK_MINUTES, SessionError

    base = ""
    if args.origin:
        normal = normalize_origin(args.origin)
        if normal is None:
            print(i18n.translate("cli.serve.bad_origin", lang, origin=args.origin), file=sys.stderr)
            return EXIT_UNREADABLE
        base = normal
    core = build_core(args.data)
    try:
        person = core.identities.by_name(args.name)
        try:
            if person is None or person.kind is not Kind.PERSON:
                raise SessionError("no such person")
            secret = core.sessions.new_link(person.id)
        except SessionError:
            print(i18n.translate("cli.link.unknown", lang, name=args.name), file=sys.stderr)
            return EXIT_PROBLEMS
        core.audit.append("operator:cli", "core.session.link", f"principal:{person.id}", "ok")
        print(i18n.translate("cli.link.done", lang, name=person.name, minutes=LINK_MINUTES))
        # The secret sits in the fragment: it never reaches a server log or a Referer header.
        print(f"{base}/#link={secret}")
    finally:
        core.store.close()
    return EXIT_OK


def _load_checkpoints(paths: Sequence[Path]) -> list[audit.Checkpoint]:
    checkpoints: list[audit.Checkpoint] = []
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else [data]
        checkpoints.extend(audit.Checkpoint.from_json(item) for item in items)
    return checkpoints


def _audit_verify(args: argparse.Namespace, lang: str) -> int:
    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    try:
        checkpoints = _load_checkpoints(args.checkpoint)
    except (OSError, ValueError) as exc:
        path = getattr(exc, "filename", None) or ", ".join(map(str, args.checkpoint))
        print(t("cli.audit.verify.bad_checkpoint", path=path, reason=exc), file=sys.stderr)
        return EXIT_UNREADABLE
    try:
        result = audit.verify_file(args.path, checkpoints)
    except (OSError, sqlite3.Error, StorageError) as exc:
        print(t("cli.audit.verify.cannot_open", path=args.path, reason=exc), file=sys.stderr)
        return EXIT_UNREADABLE
    if result.ok:
        print(t("cli.audit.verify.ok", count=result.count, digest=result.head.digest))
        return EXIT_OK
    for problem in result.problems:
        print(t(f"audit.problem.{problem.kind}", seq=problem.seq))
    print(t("cli.audit.verify.failed", problems=len(result.problems)))
    return EXIT_PROBLEMS


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    lang = language_from_env(os.environ if env is None else env)
    parser = build_parser(lang)
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return EXIT_UNREADABLE
    result: int = func(args, lang)
    return result


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
