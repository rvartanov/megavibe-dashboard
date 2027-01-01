"""The ``mvd`` command.

Subcommands: ``mvd --version``, ``mvd init``, ``mvd serve`` and
``mvd link``, ``mvd audit verify <path>``, ``mvd backup verify``,
``mvd monitoring validate|run|status|record|import`` and
``mvd system routes|preview|apply|rollback|status|recheck|abandon`` and
``mvd security import|reads``, ``mvd hub import``, ``mvd tasks import``,
``mvd docs export``, ``mvd files check`` and
``mvd operator service|role|connect``.
Messages come from the i18n catalogues; the language follows ``MVD_LANG``,
then ``LC_ALL``, ``LC_MESSAGES`` and ``LANG``.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from mvd import __version__, cli_operator, cli_password, cli_rights
from mvd.core import audit, i18n
from mvd.core.paths import InsecurePathError
from mvd.core.storage import StorageError

log = logging.getLogger(__name__)

EXIT_OK = 0
EXIT_PROBLEMS = 1
EXIT_UNREADABLE = 2
COMPAT_START_SECONDS = 10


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

    _backup_parsers(commands, t)

    init = commands.add_parser("init", help=t("cli.help.init"))
    init.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    init.add_argument("--admin", required=True, help=t("cli.help.admin"))
    init.add_argument("--top-up", action="store_true", help=t("cli.help.init_top_up"))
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
        "--consent-origin",
        metavar="URL",
        help=t("cli.help.consent_origin"),
    )
    serve.add_argument(
        "--public-origin",
        action="append",
        default=[],
        metavar="URL",
        help=t("cli.help.public_origin"),
    )
    serve.add_argument(
        "--local-origin",
        action="append",
        default=[],
        metavar="URL",
        help=t("cli.help.local_origin"),
    )
    serve.add_argument(
        "--public-listen",
        metavar="HOST:PORT",
        help=t("cli.help.public_listen"),
    )
    serve.add_argument(
        "--trusted-proxy",
        action="append",
        default=[],
        metavar="ADDRESS",
        help=t("cli.help.trusted_proxy"),
    )
    serve.add_argument(
        "--monitoring-registry",
        type=Path,
        metavar="FILE",
        help=t("cli.help.monitoring_registry"),
    )
    serve.add_argument(
        "--system-caddy",
        type=Path,
        metavar="PATH",
        help=t("cli.help.serve_system_caddy"),
    )
    serve.add_argument(
        "--system-tailscale",
        type=Path,
        metavar="PATH",
        help=t("cli.help.system_tailscale"),
    )
    serve.add_argument(
        "--vault-compat",
        metavar="127.0.0.1:PORT",
        help=t("cli.help.serve_vault_compat"),
    )
    serve.add_argument(
        "--vault-compat-host",
        action="append",
        default=[],
        metavar="NAME:PORT",
        help=t("cli.help.serve_vault_compat_host"),
    )
    serve.add_argument(
        "--vault-compat-devices",
        type=Path,
        metavar="PATH",
        help=t("cli.help.serve_vault_compat_devices"),
    )
    serve.add_argument(
        "--hub-compat",
        metavar="HOST:PORT",
        help=t("cli.help.serve_hub_compat"),
    )
    serve.set_defaults(func=_serve)

    _monitoring_parsers(commands, t)
    _system_parsers(commands, t)
    wake = commands.add_parser("wake", help=t("cli.help.wake"))
    wake_commands = wake.add_subparsers(dest="wake_command", required=True)
    send = wake_commands.add_parser("send", help=t("cli.help.wake_send"))
    send.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    send.set_defaults(func=_wake_send)
    _security_parsers(commands, t)
    _hub_parsers(commands, t)
    _tasks_parsers(commands, t)
    _docs_parsers(commands, t)
    _files_parsers(commands, t)
    cli_operator.add_parsers(commands, t)

    link = commands.add_parser("link", help=t("cli.help.link"))
    link.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    link.add_argument("--origin", metavar="URL", help=t("cli.help.link_origin"))
    link.add_argument("name", help=t("cli.help.link_name"))
    link.set_defaults(func=_link)
    cli_password.add_parser(commands, t)
    cli_rights.add_parser(commands, t)
    return parser


def _backup_parsers(commands: Any, t: Callable[[str], str]) -> None:
    group = commands.add_parser("backup", help=t("cli.help.backup"))
    sub = group.add_subparsers(dest="backup_command", metavar="COMMAND", required=True)
    verify = sub.add_parser("verify", help=t("cli.help.backup_verify"))
    verify.add_argument("--database", type=Path, metavar="COPY", help=t("cli.help.backup_database"))
    verify.add_argument("--vault", type=Path, metavar="COPY", help=t("cli.help.backup_vault"))
    verify.add_argument("--key-file", type=Path, metavar="FILE", help=t("cli.help.backup_key_file"))
    verify.set_defaults(func=_backup_verify)


def _security_parsers(commands: Any, t: Callable[[str], str]) -> None:
    group = commands.add_parser("security", help=t("cli.help.security"))
    sub = group.add_subparsers(dest="security_command", metavar="COMMAND")
    imp = sub.add_parser("import", help=t("cli.help.security_import"))
    imp.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    imp.add_argument("--apply", action="store_true", help=t("cli.help.security_import_apply"))
    imp.set_defaults(func=_security_import)
    reads = sub.add_parser("reads", help=t("cli.help.security_reads"))
    reads.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    reads.add_argument("--name", required=True, help=t("cli.help.security_reads_name"))
    reads.set_defaults(func=_security_reads)


def _tasks_parsers(commands: Any, t: Callable[[str], str]) -> None:
    group = commands.add_parser("tasks", help=t("cli.help.tasks"))
    sub = group.add_subparsers(dest="tasks_command", metavar="COMMAND")
    imp = sub.add_parser("import", help=t("cli.help.tasks_import"))
    imp.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    imp.add_argument(
        "--waiting-owner", required=True, metavar="NAME", help=t("cli.help.tasks_waiting_owner")
    )
    imp.add_argument("--apply", action="store_true", help=t("cli.help.tasks_import_apply"))
    imp.set_defaults(func=_tasks_import)


def _hub_parsers(commands: Any, t: Callable[[str], str]) -> None:
    group = commands.add_parser("hub", help=t("cli.help.hub"))
    sub = group.add_subparsers(dest="hub_command", metavar="COMMAND")
    imp = sub.add_parser("import", help=t("cli.help.hub_import"))
    imp.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    imp.add_argument(
        "--hub-db", type=Path, required=True, metavar="FILE", help=t("cli.help.hub_db")
    )
    imp.add_argument("--apply", action="store_true", help=t("cli.help.hub_import_apply"))
    imp.set_defaults(func=_hub_import)
    token = sub.add_parser("token", help=t("cli.help.hub_token"))
    token_sub = token.add_subparsers(dest="hub_token_command", metavar="COMMAND")
    revoke = token_sub.add_parser("revoke", help=t("cli.help.hub_token_revoke"))
    revoke.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    revoke.add_argument("--id", required=True, metavar="ID", help=t("cli.help.hub_token_id"))
    revoke.set_defaults(func=_hub_token_revoke)


def _docs_parsers(commands: Any, t: Callable[[str], str]) -> None:
    group = commands.add_parser("docs", help=t("cli.help.docs"))
    sub = group.add_subparsers(dest="docs_command", metavar="COMMAND")
    export = sub.add_parser("export", help=t("cli.help.docs_export"))
    export.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    export.add_argument(
        "--out", type=Path, required=True, metavar="DIR", help=t("cli.help.docs_export_out")
    )
    export.add_argument("--no-values", action="store_true", help=t("cli.help.docs_no_values"))
    export.set_defaults(func=_docs_export)


def _files_parsers(commands: Any, t: Callable[[str], str]) -> None:
    group = commands.add_parser("files", help=t("cli.help.files"))
    sub = group.add_subparsers(dest="files_command", metavar="COMMAND", required=True)
    check = sub.add_parser("check", help=t("cli.help.files_check"))
    check.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    check.add_argument(
        "--decrypt", type=int, default=0, metavar="N", help=t("cli.help.files_decrypt")
    )
    check.set_defaults(func=_files_check)


def _monitoring_parsers(commands: Any, t: Callable[[str], str]) -> None:
    group = commands.add_parser("monitoring", help=t("cli.help.monitoring"))
    sub = group.add_subparsers(dest="monitoring_command", metavar="COMMAND")

    def common(parser: argparse.ArgumentParser, *, data: bool = True) -> None:
        if data:
            parser.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
        parser.add_argument(
            "--registry", type=Path, help=t("cli.help.monitoring_registry"), metavar="FILE"
        )

    validate = sub.add_parser("validate", help=t("cli.help.monitoring_validate"))
    common(validate, data=False)
    validate.set_defaults(func=_monitoring_validate)
    run = sub.add_parser("run", help=t("cli.help.monitoring_run"))
    common(run)
    run.add_argument("check", nargs="?", help=t("cli.help.monitoring_run_check"))
    run.set_defaults(func=_monitoring_run)
    status = sub.add_parser("status", help=t("cli.help.monitoring_status"))
    common(status)
    status.set_defaults(func=_monitoring_status)
    record = sub.add_parser("record", help=t("cli.help.monitoring_record"))
    common(record)
    record.add_argument("check", help=t("cli.help.monitoring_record_check"))
    record.set_defaults(func=_monitoring_record)
    imp = sub.add_parser("import", help=t("cli.help.monitoring_import"))
    common(imp)
    imp.add_argument(
        "--argos-db",
        type=Path,
        required=True,
        metavar="FILE",
        help=t("cli.help.monitoring_argos_db"),
    )
    imp.add_argument("--apply", action="store_true", help=t("cli.help.monitoring_import_apply"))
    imp.set_defaults(func=_monitoring_import)
    move = sub.add_parser("import-registry", help=t("cli.help.monitoring_import_registry"))
    common(move)
    move.add_argument("--apply", action="store_true", help=t("cli.help.monitoring_import_apply"))
    move.set_defaults(func=_monitoring_import_registry)
    merge = sub.add_parser("merge", help=t("cli.help.monitoring_merge"))
    common(merge)
    merge.add_argument("file", type=Path, help=t("cli.help.monitoring_merge_file"))
    merge.add_argument("--apply", action="store_true", help=t("cli.help.monitoring_import_apply"))
    merge.set_defaults(func=_monitoring_merge)
    export = sub.add_parser("export", help=t("cli.help.monitoring_export"))
    common(export)
    export.set_defaults(func=_monitoring_export)


def _system_parsers(commands: Any, t: Callable[[str], str]) -> None:
    group = commands.add_parser("system", help=t("cli.help.system"))
    sub = group.add_subparsers(dest="system_command", metavar="COMMAND")

    def common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
        parser.add_argument("--caddy", type=Path, metavar="PATH", help=t("cli.help.system_caddy"))
        parser.add_argument(
            "--tailscale", type=Path, metavar="PATH", help=t("cli.help.system_tailscale")
        )

    def route(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--remove", metavar="ID", help=t("cli.help.system_remove"))
        parser.add_argument("--id", metavar="ID", help=t("cli.help.system_id"))
        parser.add_argument("--domain", help=t("cli.help.system_domain"))
        parser.add_argument("--path", help=t("cli.help.system_path"))
        parser.add_argument("--port", type=int, help=t("cli.help.system_port"))
        parser.add_argument("--transport", help=t("cli.help.system_transport"))
        parser.add_argument("--access", help=t("cli.help.system_access"))
        parser.add_argument("--edge-port", type=int, help=t("cli.help.system_edge_port"))

    routes = sub.add_parser("routes", help=t("cli.help.system_routes"))
    common(routes)
    routes.set_defaults(func=_system_routes)
    preview = sub.add_parser("preview", help=t("cli.help.system_preview"))
    common(preview)
    route(preview)
    preview.set_defaults(func=_system_preview)
    apply = sub.add_parser("apply", help=t("cli.help.system_apply"))
    common(apply)
    route(apply)
    apply.add_argument("--confirm-public", action="store_true", help=t("cli.help.system_confirm"))
    apply.set_defaults(func=_system_apply)
    rollback = sub.add_parser("rollback", help=t("cli.help.system_rollback"))
    common(rollback)
    rollback.add_argument(
        "--preview", action="store_true", help=t("cli.help.system_rollback_preview")
    )
    rollback.add_argument(
        "--confirm-public", action="store_true", help=t("cli.help.system_confirm")
    )
    rollback.set_defaults(func=_system_rollback)
    status = sub.add_parser("status", help=t("cli.help.system_status"))
    common(status)
    status.set_defaults(func=_system_status)
    recheck = sub.add_parser("recheck", help=t("cli.help.system_recheck"))
    common(recheck)
    recheck.set_defaults(func=_system_recheck)
    abandon = sub.add_parser("abandon", help=t("cli.help.system_abandon"))
    common(abandon)
    abandon.add_argument("intent", type=int, metavar="INTENT_ID", help=t("cli.help.system_intent"))
    abandon.add_argument(
        "--confirm", action="store_true", help=t("cli.help.system_abandon_confirm")
    )
    abandon.set_defaults(func=_system_abandon)
    export = sub.add_parser("export", help=t("cli.help.system_export"))
    export.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    export.add_argument(
        "--out", type=Path, required=True, metavar="DIR", help=t("cli.help.system_export_out")
    )
    export.set_defaults(func=_system_export)
    watch = sub.add_parser("watch", help=t("cli.help.system_watch"))
    watch.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
    watch.set_defaults(func=_system_watch)


def _system_export(args: argparse.Namespace, lang: str) -> int:
    from mvd.app import build_core, system_export

    core = build_core(args.data)
    try:
        try:
            done = system_export(core, args.out)
        except OSError as exc:
            print(
                i18n.translate("cli.system.export.failed", lang, reason=exc.strerror or exc),
                file=sys.stderr,
            )
            return EXIT_UNREADABLE
    finally:
        core.store.close()
    print(i18n.translate("cli.system.export.done", lang, **done))
    return EXIT_OK


def _docs_export(args: argparse.Namespace, lang: str) -> int:
    """Render the wiki to plain files for the daily copy; counts only."""
    from mvd.app import DOCS_EXPORT_ERRORS, build_core, docs_export

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    core = build_core(args.data)
    try:
        done = docs_export(core, args.out, with_values=not args.no_values, lang=lang)
    except DOCS_EXPORT_ERRORS as exc:
        print(t("cli.docs.export.failed", reason=exc), file=sys.stderr)
        return EXIT_PROBLEMS
    except OSError as exc:
        print(t("cli.docs.export.failed", reason=exc.strerror or exc), file=sys.stderr)
        return EXIT_UNREADABLE
    finally:
        core.store.close()
    shown = ("pages", "registers", "log", "filled", "changed", "removed")
    print(t("cli.docs.export.done", **{key: done[key] for key in shown}))
    if done["withheld"] or done["missing"]:
        print(t("cli.docs.export.left", withheld=done["withheld"], missing=done["missing"]))
    return EXIT_OK


def _files_check(args: argparse.Namespace, lang: str) -> int:
    """Compare the files on disk with the database, also of a restored copy; counts only."""
    from mvd.app import FILES_CHECK_ERRORS, files_check

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    try:
        found = files_check(args.data, decrypt=max(0, args.decrypt))
    except FILES_CHECK_ERRORS:
        print(t("cli.files.no_key"), file=sys.stderr)
        return EXIT_UNREADABLE
    except (OSError, sqlite3.Error):
        print(t("cli.files.unreadable"), file=sys.stderr)
        return EXIT_UNREADABLE
    if found["unnamed"]:
        print(t("cli.files.unnamed", count=found["unnamed"]))
    if found["problems"]:
        shown = {key: found[key] for key in ("missing", "wrong_size", "damaged")}
        print(t("cli.files.problems", **shown), file=sys.stderr)
        return EXIT_PROBLEMS
    print(t("cli.files.ok", files=found["files"], decrypted=found["decrypted"]))
    return EXIT_OK


def _wake_send(args: argparse.Namespace, lang: str) -> int:
    from mvd.app import build_core, wake_send

    core = build_core(args.data)
    try:
        sent = wake_send(core)
    finally:
        core.store.close()
    print(i18n.translate("cli.wake.sent", lang, count=sent))
    return EXIT_OK


def _system_watch(args: argparse.Namespace, lang: str) -> int:
    from mvd.app import build_core, system_watch

    core = build_core(args.data)
    try:
        done = system_watch(core)
    finally:
        core.store.close()
    print(i18n.translate("cli.system.watch.done", lang, **done))
    return EXIT_OK


def _system_change(args: argparse.Namespace) -> Any:
    """The change the route options describe; None when they describe nothing."""
    from mvd.app import system_change

    return system_change(args)


def _system_with(args: argparse.Namespace, lang: str, work: Callable[[Any], int]) -> int:
    """Open the store, build the service from flags and environment, run ``work``."""
    from mvd.app import SYSTEM_ERRORS, build_core, system_service, system_settings_from

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    def problem(exc: Exception) -> int:
        code = getattr(exc, "code", None)
        reason = t(f"system.error.{code}") if code else str(exc)
        print(t("cli.system.error", reason=reason), file=sys.stderr)
        return EXIT_UNREADABLE

    try:
        settings = system_settings_from(args.caddy, args.tailscale)
    except SYSTEM_ERRORS as exc:
        return problem(exc)
    core = build_core(args.data)
    try:
        try:
            return work(system_service(core, settings))
        except SYSTEM_ERRORS as exc:
            return problem(exc)
    finally:
        core.store.close()


def _system_routes(args: argparse.Namespace, lang: str) -> int:
    def work(service: Any) -> int:
        def t(key: str, **params: object) -> str:
            return i18n.translate(key, lang, **params)

        report = service.routes()
        if not service.status()["configured"]:
            print(t("cli.system.read_only"), file=sys.stderr)
        if not report["routes"]:
            print(t("cli.system.routes.none"))
        for route in report["routes"]:
            print(
                t(
                    "cli.system.routes.line",
                    id=route["id"],
                    access=t(f"system.access.{route['access']}"),
                    address=route["address"],
                    target=f"{route['transport']}://127.0.0.1:{route['port']}",
                )
            )
        return EXIT_OK

    return _system_with(args, lang, work)


def _print_plan(plan: dict[str, Any], lang: str) -> None:
    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    print(
        t(
            "cli.system.plan",
            changed=len(plan["changed"]),
            removed=len(plan["removed"]),
            revision=plan["revision"],
            new=plan["new_revision"],
        )
    )
    for note in plan["notes"]:
        print("- " + t(f"system.note.{note}"))
    print(plan["diff"], end="")


def _system_preview(args: argparse.Namespace, lang: str) -> int:
    change = _system_change(args)

    def work(service: Any) -> int:
        if change is None:
            print(i18n.translate("cli.system.no_change", lang), file=sys.stderr)
            return EXIT_UNREADABLE
        _print_plan(service.plan(change, service.revision()).to_json(), lang)
        return EXIT_OK

    return _system_with(args, lang, work)


def _system_apply_with(args: argparse.Namespace, lang: str, change: Any) -> int:
    def work(service: Any) -> int:
        if change is None:
            print(i18n.translate("cli.system.no_change", lang), file=sys.stderr)
            return EXIT_UNREADABLE
        done = service.apply_as_operator(change, acknowledge=args.confirm_public)
        print(
            i18n.translate("cli.system.applied", lang, revision=done.revision, routes=done.routes)
        )
        return EXIT_OK

    return _system_with(args, lang, work)


def _system_apply(args: argparse.Namespace, lang: str) -> int:
    return _system_apply_with(args, lang, _system_change(args))


def _system_rollback(args: argparse.Namespace, lang: str) -> int:
    from mvd.app import system_rollback

    if not args.preview:
        return _system_apply_with(args, lang, system_rollback())

    def work(service: Any) -> int:
        _print_plan(service.plan(system_rollback(), service.revision()).to_json(), lang)
        return EXIT_OK

    return _system_with(args, lang, work)


def _system_status(args: argparse.Namespace, lang: str) -> int:
    def work(service: Any) -> int:
        def t(key: str, **params: object) -> str:
            return i18n.translate(key, lang, **params)

        report = service.status()
        print(
            t(
                "cli.system.status.line",
                runtime=t(f"system.runtime.{report['runtime']}"),
                revision=report["revision"],
                routes=report["routes"],
            )
        )
        paused = report["paused"]
        print(t("cli.system.status.paused", reason=paused) if paused else t("cli.system.status.ok"))
        for item in report["pending"]:
            print(
                t(
                    "cli.system.status.intent",
                    id=item["id"],
                    summary=item["summary"],
                    added=",".join(map(str, item["added_ports"])) or "-",
                    removed=",".join(map(str, item["removed_ports"])) or "-",
                )
            )
        return EXIT_OK

    return _system_with(args, lang, work)


def _system_recheck(args: argparse.Namespace, lang: str) -> int:
    def work(service: Any) -> int:
        done = service.recheck_as_operator()
        if done["paused"]:
            print(i18n.translate("cli.system.recheck.paused", lang, reason=done["paused"]))
        else:
            print(i18n.translate("cli.system.recheck.ok", lang))
        return EXIT_OK

    return _system_with(args, lang, work)


def _system_abandon(args: argparse.Namespace, lang: str) -> int:
    def work(service: Any) -> int:
        if not args.confirm:
            print(i18n.translate("cli.system.abandon.confirm", lang), file=sys.stderr)
            return EXIT_UNREADABLE
        done = service.abandon_as_operator(args.intent)
        if done["paused"]:
            text = i18n.translate(
                "cli.system.abandon.paused", lang, id=done["id"], reason=done["paused"]
            )
        else:
            text = i18n.translate("cli.system.abandon.ok", lang, id=done["id"])
        print(text)
        return EXIT_OK

    return _system_with(args, lang, work)


def _monitoring_registry_path(args: argparse.Namespace) -> Path | None:
    if args.registry:
        return Path(args.registry)
    value = os.environ.get("MVD_MONITORING_REGISTRY")
    return Path(value) if value else None


def _monitoring_validate(args: argparse.Namespace, lang: str) -> int:
    from mvd.app import MONITORING_ERRORS, load_monitoring_registry

    path = _monitoring_registry_path(args)
    if path is None:
        print(i18n.translate("cli.monitoring.no_registry", lang), file=sys.stderr)
        return EXIT_UNREADABLE
    try:
        registry = load_monitoring_registry(path)
    except MONITORING_ERRORS as exc:
        print(i18n.translate("cli.monitoring.error", lang, reason=exc), file=sys.stderr)
        return EXIT_UNREADABLE
    print(
        i18n.translate(
            "cli.monitoring.valid", lang, systems=len(registry.systems), checks=len(registry.checks)
        )
    )
    return EXIT_OK


def _monitoring_import_registry(args: argparse.Namespace, lang: str) -> int:
    """Move the registry file into the database, once (a dry run unless --apply)."""
    from mvd.app import MONITORING_ERRORS, build_core, monitoring_service

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    path = _monitoring_registry_path(args)
    if path is None:
        print(t("cli.monitoring.no_registry"), file=sys.stderr)
        return EXIT_UNREADABLE
    core = build_core(args.data)
    try:
        service = monitoring_service(core, path)
        try:
            if args.apply:
                with core.store.atomic():
                    report = service.import_registry("operator:cli")
                    core.audit.append(
                        "operator:cli",
                        "monitoring.registry.manage",
                        f"monitoring import systems={report.systems} checks={report.checks}",
                        "ok",
                    )
            else:
                report = service.preview_import()
        except MONITORING_ERRORS as exc:
            if args.apply:
                core.audit.append(
                    "operator:cli", "monitoring.registry.manage", "monitoring import", "failed"
                )
            print(t("cli.monitoring.error", reason=exc), file=sys.stderr)
            return EXIT_PROBLEMS
    finally:
        core.store.close()
    key = "cli.monitoring.registry_moved" if report.applied else "cli.monitoring.registry_dry_run"
    print(t(key, systems=report.systems, checks=report.checks))
    if not report.same_as_last_run:
        print(t("cli.monitoring.registry_other_list"))
        return EXIT_PROBLEMS
    return EXIT_OK


def _monitoring_merge(args: argparse.Namespace, lang: str) -> int:
    """Add or replace systems and checks from a file (a dry run unless --apply)."""
    from mvd.app import MONITORING_ERRORS, build_core, monitoring_service

    core = build_core(args.data)
    try:
        service = monitoring_service(core, _monitoring_registry_path(args))
        try:
            with core.store.atomic():
                done = service.merge_file(args.file, "operator:cli", apply=args.apply)
                if args.apply:
                    core.audit.append(
                        "operator:cli",
                        "monitoring.registry.manage",
                        "monitoring merge"
                        f" added={','.join(done.added)} changed={','.join(done.changed)}",
                        "ok",
                    )
        except MONITORING_ERRORS as exc:
            if args.apply:
                core.audit.append(
                    "operator:cli", "monitoring.registry.manage", "monitoring merge", "failed"
                )
            print(i18n.translate("cli.monitoring.error", lang, reason=exc), file=sys.stderr)
            return EXIT_PROBLEMS
    finally:
        core.store.close()
    key = "cli.monitoring.merged" if args.apply else "cli.monitoring.merge_dry_run"
    none = i18n.translate("cli.monitoring.merge_none", lang)
    print(
        i18n.translate(
            key,
            lang,
            added=", ".join(done.added) or none,
            changed=", ".join(done.changed) or none,
        )
    )
    for new, first in done.twins:
        print(i18n.translate("cli.monitoring.merge_twin", lang, new=new, first=first))
    return EXIT_OK


def _monitoring_export(args: argparse.Namespace, lang: str) -> int:
    """Print what is watched in the registry file format."""
    from mvd.app import MONITORING_ERRORS, build_core, monitoring_dump, monitoring_service

    core = build_core(args.data)
    try:
        try:
            service = monitoring_service(core, _monitoring_registry_path(args))
            text = monitoring_dump(service.require_registry())
        except MONITORING_ERRORS as exc:
            print(i18n.translate("cli.monitoring.error", lang, reason=exc), file=sys.stderr)
            return EXIT_UNREADABLE
    finally:
        core.store.close()
    print(text, end="")
    return EXIT_OK


def _monitoring_run(args: argparse.Namespace, lang: str) -> int:
    """Run the checks that are due (or one check now); meant for a systemd timer."""
    from mvd.app import MONITORING_ERRORS, build_core, monitoring_service

    core = build_core(args.data)
    try:
        service = monitoring_service(core, _monitoring_registry_path(args))
        try:
            outcomes, delivery = service.run(args.check)
        except MONITORING_ERRORS as exc:
            print(i18n.translate("cli.monitoring.error", lang, reason=exc), file=sys.stderr)
            return EXIT_UNREADABLE
    finally:
        core.store.close()
    for o in outcomes:
        print(
            json.dumps(
                {
                    "check": o.check.id,
                    "status": o.observation.status.value,
                    "summary": o.observation.summary_en,
                    "events": [e.value for e in o.events],
                    "notify": o.notify,
                }
            )
        )
    if delivery.mail == "failed":
        print(
            i18n.translate("cli.monitoring.mail_failed", lang, reason=delivery.error),
            file=sys.stderr,
        )
        return EXIT_PROBLEMS
    return EXIT_OK


def _monitoring_status(args: argparse.Namespace, lang: str) -> int:
    from mvd.app import MONITORING_ERRORS, build_core, monitoring_local_text, monitoring_service

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    core = build_core(args.data)
    try:
        try:
            service = monitoring_service(core, _monitoring_registry_path(args))
            zone = service.policy().timezone
            report = service.status()
        except MONITORING_ERRORS as exc:
            print(t("cli.monitoring.error", reason=exc), file=sys.stderr)
            return EXIT_UNREADABLE
    finally:
        core.store.close()
    if not report["configured"]:
        print(t("cli.monitoring.no_registry"), file=sys.stderr)
        return EXIT_UNREADABLE

    def show(nodes: list[dict[str, Any]], depth: int) -> None:
        for node in nodes:
            total = sum(node["counts"].values())
            bad = total - node["counts"]["healthy"]
            print(
                "  " * depth
                + t(
                    "cli.monitoring.status.node",
                    status=node["status"],
                    id=node["id"],
                    bad=bad,
                    total=total,
                )
            )
            show(node["children"], depth + 1)

    show(report["tree"], 0)
    for incident in report["incidents"]:
        print(
            t(
                "cli.monitoring.status.incident",
                id=incident["id"],
                check=incident["check"],
                status=incident["status"],
                since=monitoring_local_text(datetime.fromisoformat(incident["opened_at"]), zone),
            )
        )
    return EXIT_OK


def _monitoring_record(args: argparse.Namespace, lang: str) -> int:
    """Record one observation (JSON on standard input) for a push check."""
    from mvd.app import MONITORING_ERRORS, MONITORING_MAX_BODY, build_core, monitoring_service

    try:
        text = sys.stdin.read(MONITORING_MAX_BODY + 1)
        if len(text) > MONITORING_MAX_BODY:
            raise ValueError(f"more than {MONITORING_MAX_BODY} bytes")
        body = json.loads(text)
        if not isinstance(body, dict):
            raise ValueError("not an object")
    except ValueError as exc:
        print(i18n.translate("cli.monitoring.bad_input", lang, reason=exc), file=sys.stderr)
        return EXIT_UNREADABLE
    core = build_core(args.data)
    try:
        service = monitoring_service(core, _monitoring_registry_path(args))
        try:
            service.check_environment()
            try:
                with core.store.atomic():
                    registry, outcome = service.record(args.check, body)
                    core.audit.append(
                        "operator:cli",
                        "monitoring.observation.record",
                        f"check:{args.check} status={outcome.observation.status.value}",
                        "ok",
                    )
            except Exception:
                # A refused or failed report is an attempt too, as for the API.
                core.audit.append(
                    "operator:cli", "monitoring.observation.record", f"check:{args.check}", "failed"
                )
                raise
            service.deliver(registry, [outcome], "operator:cli")
        except MONITORING_ERRORS as exc:
            print(i18n.translate("cli.monitoring.error", lang, reason=exc), file=sys.stderr)
            return EXIT_UNREADABLE
    finally:
        core.store.close()
    print(json.dumps({"events": [e.value for e in outcome.events], "notify": outcome.notify}))
    return EXIT_OK


def _risky(core: Any) -> list[str]:
    """Every registered risky action, of core and of every domain, by name."""
    from mvd.core.actions import Risk

    return sorted(a.name for a in core.actions if a.risk is Risk.RISKY)


def _first_admin(core: Any, name: str) -> Any:
    """The first administrator: the person named ``name`` whose ``admin`` grant it gave
    itself. Only ``mvd init`` can make such a grant (nobody grants rights to themselves)."""
    from mvd.core.identity import Kind

    who = core.identities.by_name(name)
    if who is None or who.kind is not Kind.PERSON or not who.active:
        return None
    with core.store.reading() as conn:
        row = conn.execute(
            "SELECT 1 FROM grant_entry WHERE principal = ? AND role = 'admin'"
            " AND scope IS NULL AND granted_by = ?",
            (who.id, who.actor),
        ).fetchone()
    return who if row is not None else None


def _top_up(core: Any, args: argparse.Namespace, lang: str) -> int:
    """Give the first administrator, by name, the risky actions added since ``init``
    (a new version can add one; a template or wildcard never covers it). Audited;
    idempotent; on the operator's command on the machine only."""
    from mvd.core.given import Way, giving

    admin = _first_admin(core, args.admin)
    if admin is None:
        print(i18n.translate("cli.init.not_first_admin", lang, name=args.admin), file=sys.stderr)
        return EXIT_PROBLEMS
    held = {g.pattern for g in core.permissions.grants(admin) if g.pattern and g.scope is None}
    target = f"principal:{admin.id}"
    added = []
    for name in _risky(core):
        if name in held:
            continue
        with core.store.atomic(), giving(Way.SERVER, admin.id):
            grant = core.permissions.grant(admin, by=admin, pattern=name, bootstrap=True)
            core.audit.append(
                "operator:cli",
                "core.grant.manage",
                f"{target} pattern={name} grant={grant.id} top-up",
                "ok",
            )
        added.append(name)
    print(i18n.translate("cli.init.topped_up", lang, name=admin.name, count=len(added)))
    for name in added:
        print(name)
    return EXIT_OK


def _init(args: argparse.Namespace, lang: str) -> int:
    """Create the first administrator and print its token once; with ``--top-up``, give
    the existing first administrator the risky actions added since."""
    from mvd.app import build_core
    from mvd.core.given import Way, giving
    from mvd.core.identity import NAME, Kind

    if not NAME.fullmatch(args.admin):
        print(i18n.translate("cli.init.bad_name", lang, name=repr(args.admin)), file=sys.stderr)
        return EXIT_PROBLEMS
    core = build_core(args.data)
    try:
        if args.top_up:
            return _top_up(core, args, lang)
        if core.identities.all():
            print(i18n.translate("cli.init.exists", lang), file=sys.stderr)
            return EXIT_PROBLEMS
        admin = core.identities.add(args.admin, Kind.PERSON)
        # The first administrator is the one grant nobody else could give.
        # Risky actions are never in a template or wildcard: grant them by name.
        with giving(Way.SERVER, admin.id):
            grants = [core.permissions.grant(admin, by=admin, role="admin", bootstrap=True)]
            grants += [
                core.permissions.grant(admin, by=admin, pattern=name, bootstrap=True)
                for name in _risky(core)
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


@contextlib.contextmanager
def _clean_up_on_sigterm() -> Iterator[None]:
    """Let SIGTERM unwind the stack, so that ``finally`` blocks run.

    Uvicorn stops on SIGTERM and then raises it again with the handler from before; by default
    that ends the process at once and leaves the managed Caddy behind.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def leave(signum: int, frame: object) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a second one does not cut the clean-up
        raise SystemExit(EXIT_OK)

    before = signal.signal(signal.SIGTERM, leave)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


def _serve(args: argparse.Namespace, lang: str) -> int:
    with _clean_up_on_sigterm():
        return _serve_until_stopped(args, lang)


def _serve_until_stopped(args: argparse.Namespace, lang: str) -> int:
    import uvicorn

    from mvd.app import (
        MONITORING_ERRORS,
        SYSTEM_ERRORS,
        build_core,
        check_monitoring_environment,
        check_service_tools,
        create_app,
        security_compat_gateway,
        security_compat_listen,
        start_system,
        system_settings_from,
    )
    from mvd.core.mcp import log_config as mcp_log_config
    from mvd.core.passkeys import OriginError
    from mvd.core.service_tools import ServiceToolsError

    compat_port = None
    if args.vault_compat:
        try:
            _, compat_port = security_compat_listen(args.vault_compat)
        except ValueError:
            print(
                i18n.translate("cli.serve.bad_vault_compat", lang, address=args.vault_compat),
                file=sys.stderr,
            )
            return EXIT_UNREADABLE
    gateway = None
    if args.vault_compat_host or args.vault_compat_devices is not None:
        try:
            if not args.vault_compat:
                raise ValueError("need_compat")
            gateway = security_compat_gateway(args.vault_compat_host, args.vault_compat_devices)
        except ValueError as exc:
            code = getattr(exc, "code", "need_compat")
            reason = i18n.translate(f"cli.serve.gateway.{code}", lang)
            print(
                i18n.translate("cli.serve.bad_vault_compat_gateway", lang, reason=reason),
                file=sys.stderr,
            )
            return EXIT_UNREADABLE
    hub_listen = None
    if args.hub_compat:
        hub_listen = _host_port(args.hub_compat)
        if hub_listen is None:
            print(
                i18n.translate("cli.serve.bad_hub_compat", lang, address=args.hub_compat),
                file=sys.stderr,
            )
            return EXIT_UNREADABLE
    public_listen = None
    if args.public_origin or args.public_listen:
        # A public entrance has its own listener: what makes a request public is the port it
        # came in on, never a Host header the caller chooses (ADR 0013 A).
        public_listen = _host_port(args.public_listen or "")
        if public_listen is None or not args.public_origin:
            print(i18n.translate("cli.serve.bad_public_listen", lang), file=sys.stderr)
            return EXIT_UNREADABLE
    try:
        check_monitoring_environment()
    except MONITORING_ERRORS as exc:
        print(i18n.translate("cli.monitoring.error", lang, reason=exc), file=sys.stderr)
        return EXIT_UNREADABLE

    try:
        system = system_settings_from(args.system_caddy, args.system_tailscale)
    except SYSTEM_ERRORS as exc:
        reason = i18n.translate(f"system.error.{getattr(exc, 'code', '')}", lang)
        print(i18n.translate("cli.system.error", lang, reason=reason), file=sys.stderr)
        return EXIT_UNREADABLE
    try:
        core = build_core(
            args.data,
            origins=args.origin,
            consent_origin=args.consent_origin,
            public_origins=args.public_origin,
            local_origins=args.local_origin,
            monitoring_registry=args.monitoring_registry,
            system_settings=system,
        )
    except OriginError as exc:
        print(i18n.translate("cli.serve.bad_origin", lang, origin=exc), file=sys.stderr)
        return EXIT_UNREADABLE
    try:
        check_service_tools(core)
    except ServiceToolsError as exc:
        print(i18n.translate("cli.serve.bad_service_tools", lang, reason=exc), file=sys.stderr)
        core.store.close()
        return EXIT_UNREADABLE
    runtime = None
    compat: Any = None
    compat_thread: Any = None
    public_server: Any = None
    public_thread: Any = None
    hub_server: Any = None
    hub_thread: Any = None
    try:
        # The server must come up even when Caddy does not: sign-in may sit behind it.
        try:
            runtime = start_system(core, system)
        except SYSTEM_ERRORS as exc:
            reason = i18n.translate(f"system.error.{getattr(exc, 'code', '')}", lang)
            print(i18n.translate("cli.system.error", lang, reason=reason), file=sys.stderr)
        except (OSError, InsecurePathError) as exc:
            # A directory with the wrong owner or mode, a socket that cannot be used: the
            # domain then reports the runtime as down; the rest of the server still starts.
            log.warning("the system runtime did not start (%s)", type(exc).__name__)
            reason = i18n.translate("system.error.runtime_down", lang)
            print(i18n.translate("cli.system.error", lang, reason=reason), file=sys.stderr)
        trusted = ",".join(args.trusted_proxy)
        if compat_port is not None:
            try:
                compat, compat_thread = _start_vault_compat(
                    core, args.vault_compat, compat_port, gateway
                )
            except OSError:
                print(
                    i18n.translate("cli.serve.vault_compat_down", lang, address=args.vault_compat),
                    file=sys.stderr,
                )
                return EXIT_UNREADABLE
        if hub_listen is not None:
            from mvd.app import hub_compat_app

            try:
                # The hub's /v0 on its old address (ADR 0013 decision 12); the client
                # address for its limits comes from a proxy on this machine only.
                hub_server, hub_thread = _start_listener(
                    hub_compat_app(core), hub_listen, "", "hub-compat"
                )
            except OSError:
                print(
                    i18n.translate("cli.serve.hub_compat_down", lang, address=args.hub_compat),
                    file=sys.stderr,
                )
                return EXIT_UNREADABLE
        if public_listen is not None:
            try:
                public_server, public_thread = _start_listener(
                    create_app(core, public_listener=True),
                    public_listen,
                    trusted,
                    "public-entrance",
                )
            except OSError:
                print(i18n.translate("cli.serve.public_listen_down", lang), file=sys.stderr)
                return EXIT_UNREADABLE
        uvicorn.run(
            create_app(core),
            host=args.host,
            port=args.port,
            # Only a proxy named here may tell us the client address (for throttling).
            proxy_headers=bool(trusted),
            forwarded_allow_ips=trusted or None,
            # Secret MCP addresses never reach the access log.
            log_config=mcp_log_config(),
        )
    finally:
        if hub_server is not None:
            hub_server.should_exit = True
            if hub_thread is not None:
                hub_thread.join(timeout=10)
        if public_server is not None:
            public_server.should_exit = True
            if public_thread is not None:
                public_thread.join(timeout=10)
        if compat is not None:
            compat.should_exit = True
            if compat_thread is not None:
                compat_thread.join(timeout=10)
        if runtime is not None:
            runtime.stop()
        core.store.close()
    return EXIT_OK


def _host_port(value: str) -> tuple[str, int] | None:
    """``HOST:PORT`` (IPv6 in brackets) or None."""
    host, sep, port = value.rpartition(":")
    host = host.strip("[]")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        return None
    return host, int(port)


def _start_listener(app: Any, listen: tuple[str, int], trusted: str, name: str) -> tuple[Any, Any]:
    """Serve ``app`` on a second address in a thread (the public entrance's listener); the
    main server keeps the signals and stops it on the way out."""
    import threading

    import uvicorn

    from mvd.core.mcp import log_config as mcp_log_config

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=listen[0],
            port=listen[1],
            proxy_headers=bool(trusted),
            forwarded_allow_ips=trusted or None,
            log_config=mcp_log_config(),
        )
    )

    def run() -> None:
        with contextlib.suppress(SystemExit):
            server.run()

    thread = threading.Thread(target=run, name=name, daemon=True)
    thread.start()
    deadline = time.monotonic() + COMPAT_START_SECONDS
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=5)
        raise OSError(f"the {name} listener did not start")
    return server, thread


def _start_vault_compat(core: Any, listen: str, port: int, gateway: Any = None) -> tuple[Any, Any]:
    """Serve the Secrets Service ``/api/v1`` on its old loopback address in a thread; the
    main server keeps the signals and stops it on the way out."""
    import threading

    import uvicorn

    from mvd.app import security_compat_app
    from mvd.core.mcp import log_config as mcp_log_config

    server = uvicorn.Server(
        uvicorn.Config(
            security_compat_app(core, listen, gateway),
            host="127.0.0.1",
            port=port,
            proxy_headers=False,
            log_config=mcp_log_config(),
        )
    )

    def run() -> None:
        # Uvicorn exits its thread with SystemExit when it cannot bind; the wait below
        # reports that, so it ends quietly here.
        with contextlib.suppress(SystemExit):
            server.run()

    thread = threading.Thread(target=run, name="vault-compat", daemon=True)
    thread.start()
    # Wait until it listens: a port still held (the old service not stopped) must stop
    # the start, not leave old callers unserved behind a running dashboard.
    deadline = time.monotonic() + COMPAT_START_SECONDS
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=5)
        raise OSError("the compatibility listener did not start")
    return server, thread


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


def _backup_verify(args: argparse.Namespace, lang: str) -> int:
    """Check that copies of the database and the vault can be used: counts only, nothing
    written, no server; exit code 1 when anything is wrong with either."""

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    if (args.vault is None) != (args.key_file is None):
        print(t("cli.backup.vault_needs_key"), file=sys.stderr)
        return EXIT_UNREADABLE
    if args.database is None and args.vault is None:
        print(t("cli.backup.nothing"), file=sys.stderr)
        return EXIT_UNREADABLE
    good = True
    if args.database is not None:
        good = _verify_database(args.database, t)
    if args.vault is not None:
        good = _verify_vault(args.vault, args.key_file, t) and good
    return EXIT_OK if good else EXIT_PROBLEMS


def _verify_database(path: Path, t: Callable[..., str]) -> bool:
    from mvd.app import verify_database_copy
    from mvd.core.backup import CopyError

    try:
        report = verify_database_copy(path)
    except CopyError as exc:
        reason = t(f"cli.backup.problem.{exc.code}")
        print(t("cli.backup.database.failed", reason=reason), file=sys.stderr)
        return False
    if not report.audit.ok:
        for problem in report.audit.problems:
            print(t(f"audit.problem.{problem.kind}", seq=problem.seq), file=sys.stderr)
        reason = t("cli.audit.verify.failed", problems=len(report.audit.problems))
        print(t("cli.backup.database.failed", reason=reason), file=sys.stderr)
        return False
    print(
        t(
            "cli.backup.database.ok",
            schemas=report.schemas,
            tables=report.tables,
            rows=report.rows,
            entries=report.audit.count,
            digest=report.audit.head.digest,
        )
    )
    if report.behind:
        print(t("cli.backup.database.behind", count=report.behind))
    return True


def _verify_vault(path: Path, key_file: Path, t: Callable[..., str]) -> bool:
    from mvd.app import verify_vault_copy
    from mvd.core.backup import CopyError

    try:
        report = verify_vault_copy(path, key_file)
    except CopyError as exc:
        reason = t(f"cli.backup.problem.{exc.code}")
        print(t("cli.backup.vault.failed", reason=reason), file=sys.stderr)
        return False
    counts = {"folders": report.folders, "items": report.items, "tokens": report.tokens}
    if report.damaged:
        print(t("cli.backup.vault.damaged", damaged=report.damaged, **counts), file=sys.stderr)
        return False
    print(t("cli.backup.vault.ok", **counts))
    return True


def _monitoring_import(args: argparse.Namespace, lang: str) -> int:
    """Import a copy of the Argos database (dry run unless --apply)."""
    from mvd.app import (
        MONITORING_ERRORS,
        MONITORING_IMPORT_ERRORS,
        build_core,
        load_monitoring_registry,
        monitoring_import,
    )

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    path = _monitoring_registry_path(args)
    if path is None:
        print(t("cli.monitoring.no_registry"), file=sys.stderr)
        return EXIT_UNREADABLE
    try:
        registry = load_monitoring_registry(path)
    except MONITORING_ERRORS as exc:
        print(t("cli.monitoring.error", reason=exc), file=sys.stderr)
        return EXIT_UNREADABLE
    core = build_core(args.data)
    try:
        report = monitoring_import(core, registry, args.argos_db, apply=args.apply)
    except MONITORING_IMPORT_ERRORS as exc:
        print(t("cli.monitoring.error", reason=exc), file=sys.stderr)
        return EXIT_PROBLEMS
    finally:
        core.store.close()
    key = "cli.monitoring.imported" if report.applied else "cli.monitoring.import_dry_run"
    print(
        t(
            key,
            observations=report.observations,
            days=report.days,
            states=report.states,
            incidents=report.incidents,
            open=report.open_incidents,
        )
    )
    if report.unreadable:
        print(t("cli.monitoring.import_unreadable", count=report.unreadable))
    if report.skipped_checks:
        print(t("cli.monitoring.import_skipped", checks=", ".join(report.skipped_checks)))
    return EXIT_OK


def _tasks_import(args: argparse.Namespace, lang: str) -> int:
    """Make tasks of the hub's tasks and open points (dry run unless --apply); counts only."""
    from mvd.app import TASKS_IMPORT_ERRORS, build_core, tasks_import

    core = build_core(args.data)
    try:
        report = tasks_import(core, args.waiting_owner, apply=args.apply)
    except TASKS_IMPORT_ERRORS as exc:
        print(i18n.translate("cli.tasks.error", lang, reason=exc), file=sys.stderr)
        return EXIT_PROBLEMS
    finally:
        core.store.close()
    print(
        i18n.translate(
            "cli.tasks.imported" if report.applied else "cli.tasks.import_dry_run",
            lang,
            messages=report.messages,
            open=report.open_messages,
            waiting=report.waiting,
            skipped=report.skipped,
        )
    )
    return EXIT_OK


def _hub_import(args: argparse.Namespace, lang: str) -> int:
    """Import a copy of the hub database (dry run unless --apply); counts only."""
    from mvd.app import HUB_IMPORT_ERRORS, build_core, hub_import
    from mvd.core.identity import Kind

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    core = build_core(args.data)
    try:
        report = hub_import(core, args.hub_db, apply=args.apply)
    except HUB_IMPORT_ERRORS as exc:
        print(t("cli.hub.error", reason=exc), file=sys.stderr)
        return EXIT_PROBLEMS
    finally:
        core.store.close()
    hb, cv, people = report.handbook, report.conversations, report.people
    tokens = t(
        "cli.hub.import_tokens",
        tokens=cv.tokens,
        revoked=cv.tokens_revoked,
        expired=cv.tokens_expired,
        left_out=cv.tokens_left_out,
    )
    print(
        t(
            "cli.hub.imported" if report.applied else "cli.hub.import_dry_run",
            pages=hb.pages,
            versions=hb.versions,
            owners=hb.owners,
            registers=hb.registers,
            entries=hb.entries,
            entry_versions=hb.entry_versions,
            retired=hb.retired,
            values=hb.values,
            log=hb.log,
            conversations=cv.conversations,
            spaces=cv.spaces,
            members=cv.members,
            messages=cv.messages,
            tasks=cv.tasks,
            open=cv.open_tasks,
            markers=cv.read_markers,
        )
    )
    print(
        t(
            "cli.hub.import_people",
            reused=people.reused,
            people=people.new(Kind.PERSON),
            agents=people.new(Kind.AGENT),
            inactive=people.new_inactive,
        )
    )
    print(tokens)
    if cv.public_to_circle:
        print(
            t(
                "cli.hub.import_public",
                count=cv.public_to_circle,
                unread=cv.public_unread,
            )
        )
    if hb.unnamed:
        print(t("cli.hub.import_unnamed", count=hb.unnamed))
    if hb.operator:
        print(t("cli.hub.import_operator", count=hb.operator))
    if hb.flagged:
        print(t("cli.hub.import_flagged", count=hb.flagged))
    left = (hb.proposals, cv.archived, cv.moves, cv.markers_of_non_members, cv.private_to_circle)
    if any(left):
        print(
            t(
                "cli.hub.import_left_out",
                proposals=hb.proposals,
                archived=cv.archived,
                moves=cv.moves,
                markers=cv.markers_of_non_members,
                circles=cv.private_to_circle,
            )
        )
    return EXIT_OK


def _hub_token_revoke(args: argparse.Namespace, lang: str) -> int:
    """End one imported hub token on the /v0 compatibility listener."""
    from mvd.app import build_core, hub_token_revoke

    core = build_core(args.data)
    try:
        done = hub_token_revoke(core, args.id)
    finally:
        core.store.close()
    if not done:
        print(i18n.translate("cli.hub.token_unknown", lang), file=sys.stderr)
        return EXIT_PROBLEMS
    print(i18n.translate("cli.hub.token_revoked", lang))
    return EXIT_OK


def _security_import(args: argparse.Namespace, lang: str) -> int:
    """Import the Secrets Service tokens of the configured vault (dry run unless --apply)."""
    from mvd.app import SECURITY_ERRORS, SecurityNotConfigured, build_core, security_import

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    core = build_core(args.data)
    try:
        try:
            report = security_import(core, apply=args.apply)
        except SecurityNotConfigured:
            print(t("cli.security.not_configured"), file=sys.stderr)
            return EXIT_UNREADABLE
        except SECURITY_ERRORS as exc:
            print(t("cli.security.error", reason=str(exc)), file=sys.stderr)
            return EXIT_PROBLEMS
    finally:
        core.store.close()
    kinds = ", ".join(f"{kind} {count}" for kind, count in sorted(report.tokens.items()))
    key = "cli.security.imported" if report.applied else "cli.security.dry_run"
    print(
        t(
            key,
            tokens=sum(report.tokens.values()),
            kinds=kinds or "-",
            live=report.live,
            grants=report.grants,
        )
    )
    return EXIT_OK


def _security_reads(args: argparse.Namespace, lang: str) -> int:
    """Which vault items an agent read lately, by name (never a value)."""
    from mvd.app import SECURITY_ERRORS, SecurityNotConfigured, build_core, vault_reads

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, lang, **params)

    core = build_core(args.data)
    try:
        found = vault_reads(core, args.name)
    except SecurityNotConfigured:
        print(t("cli.security.not_configured"), file=sys.stderr)
        return EXIT_UNREADABLE
    except SECURITY_ERRORS as exc:
        print(t("cli.security.error", reason=str(exc)), file=sys.stderr)
        return EXIT_PROBLEMS
    finally:
        core.store.close()
    if found is None:
        print(t("cli.security.reads.unknown", name=args.name), file=sys.stderr)
        return EXIT_PROBLEMS
    if not found:
        print(t("cli.security.reads.none"))
    for day, folder, name, count in found:
        # Dates in the house style, dd-mm-yyyy.
        shown = "-".join(reversed(day.split("-")))
        if folder:
            item = f"{folder}/{name}"
        elif name:
            item = t("cli.security.reads.gone", mark=name)
        else:
            item = t("cli.security.reads.miss")
        print(t("cli.security.reads.line", day=shown, item=item, count=count))
    return EXIT_OK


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
