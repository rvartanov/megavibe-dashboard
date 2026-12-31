"""``mvd operator``: set up services, roles and agents on the machine itself.

For the steps an install needs before anyone can use the web interface for them, such as
connecting an estate service on a fresh production install. Every step runs as a named
person (``--admin``) through :meth:`mvd.core.context.Core.perform`: the same permission
check, approval rule and audit entry as the web interface, so the command line can do
nothing that person could not do in the browser. A secret or token never goes to the
screen: it is written once to a new file that only the operator can read (``0600``).

- ``service``: register a service for sign-in and agent tokens (``core.service.manage``), or
  give one that exists a new secret (``--new-secret``) or switch it ``--off`` and ``--on``.
  These three only say what they would do until ``--apply``.
- ``role``: create a role if missing and give it grants (``core.role.manage``,
  ``core.grant.manage``). Run again, it only adds what is missing. ``--rename`` and
  ``--alias`` change what it is called.
- ``connection``: an agent is a connection of another agent (``core.principal.manage``).
- ``connect``: a new agent with the role and one token for it (``core.role.manage``), as
  the web interface's connection flow (ADR 0003 decision 9).
- ``renew``: a new token for an agent that fills the role (``core.role.manage``): its
  current token is renewed with the same reach and ends after a grace period; with no valid
  token left, a fresh one on the same assignment (issue #101).
- ``wake``: wake an agent through a Claude Code scheduled task (``core.wake.manage``); the
  task's key is read from a private file and kept in the vault.
- ``remove``: remove paused agents for good (``core.principal.manage``;
  :mod:`mvd.core.removal`). Without ``--apply`` it only says what would go and what stays.
- ``concierge``: the emergency stop of the AI that answers as the Concierge
  (``concierge.ai.stop``), and letting it go on again (``concierge.ai.resume``; ADR 0023).
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import os
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from mvd.core import i18n

EXIT_OK = 0
EXIT_PROBLEMS = 1
VIA = "via=cli"


class Refused(Exception):
    """A step that did not happen; the message is already translated."""


def add_parsers(commands: Any, t: Callable[[str], str]) -> None:
    from mvd.core.identity import DEFAULT_TOKEN_DAYS

    group = commands.add_parser("operator", help=t("cli.help.operator"))
    sub = group.add_subparsers(dest="operator_command", metavar="COMMAND")

    def common(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--data", type=Path, required=True, help=t("cli.help.data"))
        parser.add_argument("--admin", required=True, help=t("cli.help.operator_admin"))

    service = sub.add_parser("service", help=t("cli.help.operator_service"))
    common(service)
    service.add_argument("--name", required=True, help=t("cli.help.operator_service_name"))
    service.add_argument(
        "--redirect-uri",
        action="append",
        metavar="URL",
        help=t("cli.help.operator_redirect_uri"),
    )
    kind = service.add_mutually_exclusive_group()
    kind.add_argument("--forward", action="store_true", help=t("cli.help.operator_forward"))
    kind.add_argument("--no-secret", action="store_true", help=t("cli.help.operator_no_secret"))
    kind.add_argument("--new-secret", action="store_true", help=t("cli.help.operator_new_secret"))
    kind.add_argument("--off", action="store_true", help=t("cli.help.operator_service_off"))
    kind.add_argument("--on", action="store_true", help=t("cli.help.operator_service_on"))
    service.add_argument(
        "--secret-file", type=Path, metavar="PATH", help=t("cli.help.operator_secret_file")
    )
    service.add_argument(
        "--grace-hours", type=int, metavar="HOURS", help=t("cli.help.operator_secret_grace")
    )
    service.add_argument("--apply", action="store_true", help=t("cli.help.operator_service_apply"))
    service.set_defaults(func=_service)

    role = sub.add_parser("role", help=t("cli.help.operator_role"))
    common(role)
    role.add_argument("--name", required=True, help=t("cli.help.operator_role_name"))
    role.add_argument("--description", default="", help=t("cli.help.operator_description"))
    role.add_argument(
        "--grant",
        action="append",
        default=[],
        metavar="ACTION[@SCOPE]",
        help=t("cli.help.operator_grant"),
    )
    role.add_argument("--rename", metavar="NAME", help=t("cli.help.operator_rename"))
    role.add_argument("--alias", metavar="NAME", help=t("cli.help.operator_alias"))
    role.set_defaults(func=_role)

    connection = sub.add_parser("connection", help=t("cli.help.operator_connection"))
    common(connection)
    connection.add_argument("--agent", required=True, help=t("cli.help.operator_connection_agent"))
    connection.add_argument("--of", required=True, help=t("cli.help.operator_connection_of"))
    connection.set_defaults(func=_connection)

    sort = sub.add_parser("sort", help=t("cli.help.operator_sort"))
    common(sort)
    sort.add_argument(
        "--agent",
        action="append",
        required=True,
        metavar="NAME",
        help=t("cli.help.operator_sort_agent"),
    )
    sort.add_argument(
        "--as",
        dest="sort",
        required=True,
        choices=("ai", "program"),
        help=t("cli.help.operator_sort_as"),
    )
    sort.set_defaults(func=_sort)

    remove = sub.add_parser("remove", help=t("cli.help.operator_remove"))
    common(remove)
    remove.add_argument(
        "--agent",
        action="append",
        required=True,
        metavar="NAME",
        help=t("cli.help.operator_remove_agent"),
    )
    remove.add_argument("--apply", action="store_true", help=t("cli.help.operator_remove_apply"))
    remove.set_defaults(func=_remove)

    connect = sub.add_parser("connect", help=t("cli.help.operator_connect"))
    common(connect)
    connect.add_argument("--role", required=True, help=t("cli.help.operator_connect_role"))
    connect.add_argument("--agent", required=True, help=t("cli.help.operator_agent"))
    connect.add_argument(
        "--token-file", type=Path, required=True, metavar="PATH", help=t("cli.help.operator_token")
    )
    connect.add_argument(
        "--days", type=int, default=DEFAULT_TOKEN_DAYS, help=t("cli.help.operator_days")
    )
    connect.set_defaults(func=_connect)

    renew = sub.add_parser("renew", help=t("cli.help.operator_renew"))
    common(renew)
    renew.add_argument("--role", required=True, help=t("cli.help.operator_connect_role"))
    renew.add_argument("--agent", required=True, help=t("cli.help.operator_agent"))
    renew.add_argument(
        "--token-file", type=Path, required=True, metavar="PATH", help=t("cli.help.operator_token")
    )
    renew.add_argument(
        "--days", type=int, default=DEFAULT_TOKEN_DAYS, help=t("cli.help.operator_days")
    )
    renew.add_argument(
        "--grace-hours", type=int, default=24, help=t("cli.help.operator_grace_hours")
    )
    renew.set_defaults(func=_renew)

    wake = sub.add_parser("wake", help=t("cli.help.operator_wake"))
    common(wake)
    wake.add_argument("--agent", required=True, help=t("cli.help.operator_agent"))
    wake.add_argument("--url", required=True, help=t("cli.help.operator_wake_url"))
    wake.add_argument(
        "--key-file", type=Path, required=True, metavar="PATH", help=t("cli.help.operator_wake_key")
    )
    wake.set_defaults(func=_wake)

    concierge = sub.add_parser("concierge", help=t("cli.help.operator_concierge"))
    common(concierge)
    which = concierge.add_mutually_exclusive_group(required=True)
    which.add_argument("--stop", action="store_true", help=t("cli.help.operator_concierge_stop"))
    which.add_argument(
        "--resume", action="store_true", help=t("cli.help.operator_concierge_resume")
    )
    concierge.set_defaults(func=_concierge)


# -- the steps ------------------------------------------------------------


def _service(args: argparse.Namespace, lang: str) -> int:
    if args.new_secret or args.off or args.on:
        return _service_change(args, lang)

    def step(core: Any, admin: Any) -> str:
        from mvd.core.oidc import service_scope

        if not args.redirect_uri or args.apply or args.grace_hours is not None:
            raise Refused(i18n.translate("cli.operator.service_register_args", lang))
        confidential = not (args.forward or args.no_secret)
        if confidential and args.secret_file is None:
            raise Refused(i18n.translate("cli.operator.secret_file_needed", lang))
        if not confidential and args.secret_file is not None:
            raise Refused(i18n.translate("cli.operator.no_secret_file", lang))
        found = core.oidc.service(args.name)
        if found is not None:
            if sorted(found.redirect_uris) != sorted(args.redirect_uri):
                raise Refused(i18n.translate("cli.operator.service_differs", lang, name=args.name))
            said = i18n.translate("cli.operator.service_exists", lang, name=args.name)
            return f"{said}\n{_is_off(args.name, lang)}" if found.disabled else said
        try:
            scope = service_scope(args.name)
        except ValueError as exc:
            raise Refused(str(exc)) from None
        # The file first: if it cannot be made, no secret exists that nobody holds.
        with new_private_file(args.secret_file, lang) as write:

            def register() -> Any:
                made = core.oidc.register(
                    args.name,
                    list(args.redirect_uri),
                    confidential=confidential,
                    logout_uri=None,
                    by=admin,
                    forward=args.forward,
                )
                if made[1] is not None:
                    # Inside the transaction: if the file cannot be written, nothing is kept.
                    write(made[1])
                return made

            service, _secret = _perform(
                core,
                admin,
                lang,
                "core.service.manage",
                register,
                scope=scope,
                detail=(
                    f"register uris={len(args.redirect_uri)} confidential={confidential}"
                    f" forward={args.forward} {VIA}"
                ),
                outcome_detail=lambda r: f"client={r[0].client_id}",
            )
        return i18n.translate(
            "cli.operator.service_done", lang, name=service.name, client=service.client_id
        )

    return _run(args, lang, step)


def _is_off(name: str, lang: str) -> str:
    return i18n.translate("cli.operator.service_is_off", lang, name=name)


def _service_change(args: argparse.Namespace, lang: str) -> int:
    """A new secret for a service that exists, or switching it off or on: the same step as on
    the Services page. It first says what it will do, and does it only with ``--apply``."""

    def step(core: Any, admin: Any) -> str:
        from datetime import timedelta

        from mvd.core.oidc import MAX_SECRET_GRACE, service_scope
        from mvd.core.permissions import Mode

        def say(key: str, **values: Any) -> str:
            return i18n.translate(f"cli.operator.{key}", lang, **values)

        def named(key: str, **values: Any) -> str:
            return say(key, name=args.name, **values)

        action = "core.service.manage"
        most = int(MAX_SECRET_GRACE.total_seconds() // 3600)
        hours = args.grace_hours or 0
        if args.redirect_uri or (
            not args.new_secret and (args.secret_file or args.grace_hours is not None)
        ):
            raise Refused(say("service_change_args"))
        if not 0 <= hours <= most:
            raise Refused(say("bad_secret_grace", most=most))
        try:
            scope = service_scope(args.name)
        except ValueError as exc:
            raise Refused(str(exc)) from None
        until = f" grace_hours={hours}" if hours else ""
        what = f"rotate-secret{until}" if args.new_secret else "disable" if args.off else "enable"
        detail = f"{what} {VIA}"
        # The right first: a dry run is no way to learn what a person may not see.
        mode = core.permissions.mode(admin, action, scope)
        if mode is None:
            # Through ``perform``, so that the refusal is in the audit log.
            _perform(core, admin, lang, action, lambda: None, scope=scope, detail=detail)
            raise Refused(say("forbidden", action=action))
        if mode is Mode.APPROVE and not args.apply:
            raise Refused(say("needs_approval", action=action))
        found = core.oidc.service(args.name)
        if found is None:
            raise Refused(named("no_service"))

        if args.new_secret:
            if args.secret_file is None:
                raise Refused(say("secret_file_needed"))
            if found.sign_in != "oidc":
                raise Refused(named("service_holds_no_secret"))
            if hours and not found.confidential:
                raise Refused(named("service_no_old_secret"))
            if hours and found.disabled:
                raise Refused(f"{_is_off(args.name, lang)}\n{say('service_off_no_grace')}")
            # Said before the plan; the file itself is made with O_EXCL further on.
            path, reason = args.secret_file, None
            if path.exists() or path.is_symlink():
                reason = os.strerror(errno.EEXIST)
            elif not path.parent.is_dir():
                reason = os.strerror(errno.ENOENT)
            if reason is not None:
                raise Refused(say("file_unusable", path=str(path), reason=reason))
            plan = named("secret_plan_later", hours=hours) if hours else named("secret_plan_now")
            if not found.confidential:
                plan = named("secret_plan_first")
            elif found.old_secret_until is not None:
                plan = f"{plan}\n{say('secret_plan_older')}"
            if found.disabled:
                plan = f"{plan}\n{_is_off(args.name, lang)}"
        elif found.disabled == args.off:
            return _is_off(args.name, lang) if args.off else named("service_is_on")
        elif args.off:
            plan = named("service_off_plan")
        else:
            plan = named("service_on_plan")
            if found.confidential:
                plan = f"{plan}\n{say('service_on_secret')}"
        if not args.apply:
            return f"{plan}\n{say('service_dry')}"
        print(plan, flush=True)

        if not args.new_secret:
            change = core.oidc.disable if args.off else core.oidc.enable
            _perform(
                core,
                admin,
                lang,
                action,
                lambda: change(args.name),
                scope=scope,
                detail=detail,
            )
            return named("service_off_done" if args.off else "service_on_done")

        with new_private_file(args.secret_file, lang) as write:

            def rotate() -> None:
                # Inside the transaction: if the file cannot be written, the old one stays.
                write(core.oidc.rotate_secret(args.name, grace=timedelta(hours=hours)))

            _perform(
                core,
                admin,
                lang,
                action,
                rotate,
                scope=scope,
                detail=detail,
            )
        return named("secret_done", path=str(args.secret_file))

    return _run(args, lang, step)


def _role(args: argparse.Namespace, lang: str) -> int:
    def step(core: Any, admin: Any) -> str:
        wanted = [_parse_grant(g, lang) for g in args.grant]
        changes = args.rename is not None or args.alias is not None
        role = core.roles.role_by_name(args.name)
        if role is None and changes:
            # Run again after the rename: the role is known by its new name now.
            role = core.roles.role_once_named(args.name)
            if role is None or role.name != args.rename:
                raise Refused(i18n.translate("cli.operator.no_role", lang, name=args.name))
        if role is None:
            role = _perform(
                core,
                admin,
                lang,
                "core.role.manage",
                lambda: core.roles.create_role(args.name, by=admin, description=args.description),
                detail=f"create name={args.name} {VIA}",
                outcome_detail=lambda r: f"role={r.id}",
            )
            created = True
        else:
            created = False
        if changes:
            old, name = role, args.rename or role.name
            alias = role.alias if args.alias is None else args.alias or None
            role = _perform(
                core,
                admin,
                lang,
                "core.role.manage",
                lambda: core.roles.describe_role(
                    old.id, by=admin, name=name, alias=alias, description=old.description
                ),
                scope=f"role:{old.id}",
                detail=f"was={old.name} name={name} alias={alias} {VIA}",
            )
        have = {
            (g.pattern, g.scope)
            for g in core.permissions.holder_grants(role.holder)
            if g.role is None and not g.excluded
        }
        added = 0
        for pattern, scope in wanted:
            if (pattern, scope) in have:
                continue

            def give(p: str = pattern, s: str | None = scope) -> Any:
                return core.permissions.grant_holder(role.holder, by=admin, pattern=p, scope=s)

            _perform(
                core,
                admin,
                lang,
                "core.grant.manage",
                give,
                scope=f"role:{role.id}",
                detail=f"role=None pattern={pattern} scope={scope} mode=free {VIA}",
                outcome_detail=lambda g: f"grant={g.id}",
            )
            have.add((pattern, scope))
            added += 1
        key = "cli.operator.role_created" if created else "cli.operator.role_exists"
        return i18n.translate(key, lang, name=role.name, count=added)

    return _run(args, lang, step)


def _agent(core: Any, name: str, lang: str) -> Any:
    """An agent that is there, by name."""
    from mvd.core.identity import Kind

    found = core.identities.by_name(name)
    if found is None or found.kind is not Kind.AGENT or not core.identities.present(found.id):
        raise Refused(i18n.translate("cli.operator.no_agent", lang, name=name))
    return found


def _sort(args: argparse.Namespace, lang: str) -> int:
    def step(core: Any, admin: Any) -> str:
        from mvd.core.identity import MACHINE, IdentityError, Sort

        # All of them are looked at first: one that is not there or is a machine stops the others.
        agents = [_agent(core, name, lang) for name in dict.fromkeys(args.agent)]
        for one in agents:
            if one.name.startswith(MACHINE):
                raise Refused(i18n.translate("cli.operator.sort_agent_only", lang, name=one.name))
        for one in agents:
            try:
                _perform(
                    core,
                    admin,
                    lang,
                    "core.principal.manage",
                    partial(core.identities.set_sort, one.id, Sort(args.sort)),
                    scope=f"principal:{one.id}",
                    detail=f"sort={args.sort} {VIA}",
                )
            except IdentityError as exc:
                raise Refused(str(exc)) from None
        return "\n".join(
            i18n.translate("cli.operator.linked", lang, name=one.name) for one in agents
        )

    return _run(args, lang, step)


def _connection(args: argparse.Namespace, lang: str) -> int:
    def step(core: Any, admin: Any) -> str:
        one = _agent(core, args.agent, lang)
        head = _agent(core, args.of, lang).id if args.of else None
        _perform(
            core,
            admin,
            lang,
            "core.principal.manage",
            lambda: core.identities.set_connection_of(one.id, head),
            scope=f"principal:{one.id}",
            detail=f"connection_of={head} {VIA}",
        )
        return i18n.translate("cli.operator.linked", lang, name=one.name)

    return _run(args, lang, step)


def _remove(args: argparse.Namespace, lang: str) -> int:
    def step(core: Any, admin: Any) -> str:
        from mvd.core import removal
        from mvd.core.permissions import Mode

        def say(key: str, **values: Any) -> str:
            return i18n.translate(f"cli.operator.{key}", lang, **values)

        def why(code: str) -> str:
            return i18n.translate(f"removal.refused.{code}", lang)

        def counted(kind: str, counts: dict[str, int]) -> str:
            named = (
                f"{i18n.translate(f'removal.{kind}.{k}', lang)}: {n}" for k, n in counts.items()
            )
            return ", ".join(named) or say("remove_nothing")

        # First everything is looked at: one that cannot go stops all of them.
        found, lines, refused = [], [], []
        for name in dict.fromkeys(args.agent):
            agent = core.identities.by_name(name)
            if agent is None or core.identities.present(agent.id) is None:
                refused.append(say("remove_refused", name=name, reason=why(removal.UNKNOWN)))
                continue
            seen = removal.overview(core, agent)
            mode = core.permissions.mode(admin, removal.MANAGE, f"principal:{agent.id}")
            if mode is None:
                refused.append(say("forbidden", action=removal.MANAGE))
            elif mode is Mode.APPROVE:
                refused.append(say("needs_approval", action=removal.MANAGE))
            if seen.refused is not None:
                refused.append(say("remove_refused", name=name, reason=why(seen.refused)))
            lines.append(
                say(
                    "remove_line",
                    name=name,
                    goes=counted("goes", seen.goes),
                    stays=counted("stays", seen.stays),
                )
            )
            found.append(agent)
        if refused:
            raise Refused("\n".join([*lines, *dict.fromkeys(refused), say("remove_none")]))
        if not args.apply:
            return "\n".join([*lines, say("remove_dry", count=len(found))])
        print("\n".join(lines))
        for count, agent in enumerate(found):

            def run(one: str = agent.id) -> Any:
                return removal.remove(core, one, admin)

            try:
                _perform(
                    core,
                    admin,
                    lang,
                    removal.MANAGE,
                    run,
                    scope=f"principal:{agent.id}",
                    detail=f"remove {VIA}",
                    outcome_detail=lambda p: f"name={p.name}",
                )
            except Refused as exc:
                cause = exc.__context__
                reason = why(cause.code) if isinstance(cause, removal.RemovalError) else str(exc)
                stopped = say("remove_refused", name=agent.name, reason=reason)
                raise Refused(f"{stopped}\n{say('remove_done', count=count)}") from None
        return say("remove_done", count=len(found))

    return _run(args, lang, step)


def _connect(args: argparse.Namespace, lang: str) -> int:
    def step(core: Any, admin: Any) -> str:
        from mvd.core.identity import MAX_TOKEN_DAYS

        if not 1 <= args.days <= MAX_TOKEN_DAYS:
            raise Refused(i18n.translate("cli.operator.bad_days", lang, most=MAX_TOKEN_DAYS))
        role = core.roles.role_by_name(args.role)
        if role is None:
            raise Refused(i18n.translate("cli.operator.no_role", lang, name=args.role))
        if core.identities.by_name(args.agent) is not None:
            # A second token for an existing agent is a separate, deliberate step.
            raise Refused(i18n.translate("cli.operator.agent_exists", lang, name=args.agent))
        with new_private_file(args.token_file, lang) as write:

            def connect() -> Any:
                made = core.roles.connect(role.id, args.agent, by=admin, days=args.days)
                # Inside the transaction: if the file cannot be written, nothing is kept.
                write(made[2])
                return made

            entity, _assignment, _token = _perform(
                core,
                admin,
                lang,
                "core.role.manage",
                connect,
                scope=f"role:{role.id}",
                detail=f"connect name={args.agent} via=bearer days={args.days} {VIA}",
                outcome_detail=lambda r: f"principal={r[0].id} assignment={r[1].id}",
            )
        return i18n.translate(
            "cli.operator.connected",
            lang,
            agent=entity.name,
            role=role.name,
            path=str(args.token_file),
        )

    return _run(args, lang, step)


def _renew(args: argparse.Namespace, lang: str) -> int:
    def step(core: Any, admin: Any) -> str:
        from datetime import timedelta

        from mvd.core.identity import MAX_TOKEN_DAYS, IdentityError, Kind
        from mvd.core.roles import RoleError

        if not 1 <= args.days <= MAX_TOKEN_DAYS:
            raise Refused(i18n.translate("cli.operator.bad_days", lang, most=MAX_TOKEN_DAYS))
        if not 0 <= args.grace_hours <= 24 * 7:
            raise Refused(i18n.translate("cli.operator.bad_grace", lang))
        role = core.roles.role_by_name(args.role)
        if role is None:
            raise Refused(i18n.translate("cli.operator.no_role", lang, name=args.role))
        agent = core.identities.by_name(args.agent)
        assignment = None
        if agent is not None and agent.kind is Kind.AGENT:
            # Only an assignment that gives the role now: an earlier one past its end
            # (``ends_at``) or ended does not count.
            assignment = core.roles.live_assignment_of(role.id, agent)
        if agent is None or assignment is None:
            raise Refused(
                i18n.translate("cli.operator.not_filling", lang, agent=args.agent, role=role.name)
            )
        # The newest token on this assignment that is valid and not yet renewed. When only
        # tokens in their grace period are left (their successor revoked, say), a fresh
        # token is issued instead.
        current = core.identities.renewable_token(assignment.id)
        with new_private_file(args.token_file, lang) as write:

            def renew() -> Any:
                try:
                    # The same rule as connecting the role: the person holds all of the
                    # role's grants and does not fill it.
                    core.roles.check_credential(role.id, by=admin, assignment_id=assignment.id)
                    if current is not None:
                        new_id, token, _ = core.identities.rotate_token(
                            current, grace=timedelta(hours=args.grace_hours), days=args.days
                        )
                    else:
                        new_id, token = core.identities.issue_token(
                            agent.id,
                            f"connection {role.name}",
                            args.days,
                            assignment=assignment.id,
                        )
                except (IdentityError, RoleError) as exc:
                    raise ValueError(str(exc)) from None
                # Inside the transaction: if the file cannot be written, nothing is kept.
                write(token)
                return new_id

            _perform(
                core,
                admin,
                lang,
                "core.role.manage",
                renew,
                scope=f"role:{role.id}",
                detail=(
                    f"renew principal={agent.id} assignment={assignment.id}"
                    f" old={current} days={args.days} grace_hours={args.grace_hours} {VIA}"
                ),
                outcome_detail=lambda new_id: f"token={new_id}",
            )
        return i18n.translate(
            "cli.operator.renewed",
            lang,
            agent=agent.name,
            path=str(args.token_file),
            hours=args.grace_hours if current is not None else 0,
        )

    return _run(args, lang, step)


def _wake(args: argparse.Namespace, lang: str) -> int:
    def step(core: Any, admin: Any) -> str:
        from mvd.core.identity import Kind
        from mvd.core.paths import InsecurePathError
        from mvd.core.secret_file import read_secret_file
        from mvd.core.wake import MANAGE

        agent = core.identities.by_name(args.agent)
        if agent is None or agent.kind is not Kind.AGENT:
            raise Refused(i18n.translate("cli.operator.no_agent", lang, name=args.agent))
        try:
            raw = read_secret_file(
                args.key_file, os.environ.get("CREDENTIALS_DIRECTORY"), limit=4096
            )
        except (OSError, InsecurePathError) as exc:
            reason = getattr(exc, "strerror", None) or str(exc)
            raise Refused(
                i18n.translate(
                    "cli.operator.key_unreadable", lang, path=str(args.key_file), reason=reason
                )
            ) from None
        key = raw.decode("ascii", "replace").strip()
        _perform(
            core,
            admin,
            lang,
            MANAGE,
            lambda: core.wakes.set_claude(agent.id, args.url, key, admin),
            scope=f"principal:{agent.id}",
            detail=f"kind=claude {VIA}",
        )
        return i18n.translate("cli.operator.wake_set", lang, agent=agent.name)

    return _run(args, lang, step)


def _concierge(args: argparse.Namespace, lang: str) -> int:
    def step(core: Any, admin: Any) -> str:
        from mvd.app import concierge_ai

        ai, stop, resume = concierge_ai(core)
        action, run, said = (
            (stop, ai.stop, "stopped") if args.stop else (resume, ai.resume, "resumed")
        )
        _perform(core, admin, lang, action, run, detail=f"{said} {VIA}")
        return i18n.translate(f"cli.operator.concierge_{said}", lang)

    return _run(args, lang, step)


# -- shared ---------------------------------------------------------------


def _run(args: argparse.Namespace, lang: str, step: Callable[[Any, Any], str]) -> int:
    from mvd.app import build_core
    from mvd.core.given import Way, giving
    from mvd.core.identity import Kind

    core = build_core(args.data)
    try:
        admin = core.identities.by_name(args.admin)
        if admin is None or admin.kind is not Kind.PERSON or not admin.active:
            print(i18n.translate("cli.operator.no_admin", lang, name=args.admin), file=sys.stderr)
            return EXIT_PROBLEMS
        try:
            # Whoever typed this runs as ``--admin``: what it gives is not that person's own
            # decision until they say so in MVD.
            with giving(Way.SERVER, admin.id):
                said = step(core, admin)
            print(said)
        except Refused as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_PROBLEMS
    finally:
        core.store.close()
    return EXIT_OK


def _perform(
    core: Any,
    admin: Any,
    lang: str,
    action: str,
    run: Callable[[], Any],
    **kwargs: Any,
) -> Any:
    from mvd.core.approvals import ApprovalRequired
    from mvd.core.context import Forbidden
    from mvd.core.proposals import ProposalFiled

    try:
        return core.perform(admin, action, run, **kwargs)
    except (Forbidden, ProposalFiled):
        raise Refused(i18n.translate("cli.operator.forbidden", lang, action=action)) from None
    except ApprovalRequired:
        raise Refused(i18n.translate("cli.operator.needs_approval", lang, action=action)) from None
    except OSError as exc:
        # The secret file could not be written: the step was rolled back.
        raise Refused(
            i18n.translate("cli.operator.write_failed", lang, reason=exc.strerror or str(exc))
        ) from None
    except ValueError as exc:
        # A refusal by the rules themselves (a role one fills, a name in use, ...).
        raise Refused(i18n.translate("cli.operator.refused", lang, reason=str(exc))) from None


def _parse_grant(text: str, lang: str) -> tuple[str, str | None]:
    pattern, _, scope = text.partition("@")
    if not pattern or (_ and not scope):
        raise Refused(i18n.translate("cli.operator.bad_grant", lang, grant=text))
    return pattern, scope or None


@contextlib.contextmanager
def new_private_file(path: Path | None, lang: str) -> Any:
    """Yield a writer for a new file only its owner can read; with ``path`` None, a writer
    that refuses. The file is made before the secret exists and written inside the step's
    transaction, and removed again when the step fails, so a secret is never kept that
    nobody holds."""
    if path is None:

        def nowhere(_: str) -> None:
            raise Refused(i18n.translate("cli.operator.secret_file_needed", lang))

        yield nowhere
        return
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise Refused(
            i18n.translate("cli.operator.file_unusable", lang, path=str(path), reason=exc.strerror)
        ) from None
    written = False

    def write(secret: str) -> None:
        nonlocal written
        rest = memoryview((secret + "\n").encode())
        while rest:
            # A short write (disk full, size limit) is not an error by itself: go on until
            # everything is written, and treat no progress as a failure.
            done = os.write(fd, rest)
            if done <= 0:
                raise OSError(errno.EIO, "the secret file could not be written in full")
            rest = rest[done:]
        os.fsync(fd)
        written = True

    kept = False
    try:
        yield write
        # Only a step that finished (its transaction committed) keeps the file.
        kept = written
    finally:
        os.close(fd)
        if not kept:
            with contextlib.suppress(OSError):
                os.unlink(path)
