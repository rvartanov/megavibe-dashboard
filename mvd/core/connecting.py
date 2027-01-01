"""Connecting an AI or a program (ADR 0028 decision 7): a new who with one way in, its roles and
its single rights, in one step. The same for an app that signs in (:mod:`mvd.core.web_oauth`), a key
and a secret address (:mod:`mvd.core.web_roles`)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Annotated

from fastapi import HTTPException, status
from pydantic import BaseModel, BeforeValidator, Field, StringConstraints

from mvd.core import choices
from mvd.core.agent_tokens import role_scope
from mvd.core.context import Core
from mvd.core.ends import End
from mvd.core.identity import Principal, Sort
from mvd.core.mcp import tools_of
from mvd.core.oidc import service_scope
from mvd.core.permissions import Grant, GrantError, Mode, strictest
from mvd.core.roles import RoleError
from mvd.core.web import bad_request, perform

MANAGE, GRANT = "core.role.manage", "core.grant.manage"
MAX_SINGLE = 30


class SingleRight(BaseModel):
    """One right to give: a package (``package:tasks.work``), a permission template or an action."""

    role: str | None = None
    pattern: str | None = None
    scope: str | None = None
    mode: Mode = Mode.FREE

    def __str__(self) -> str:
        return f"{self.role or self.pattern}@{self.scope or '*'}:{self.mode.value}"

    def risky(self, core: Core) -> bool:
        return core.permissions.risky(
            Grant("", "", self.role, self.pattern, self.scope, self.mode, ())
        )


# None as well: that is what a program from before single rights may send.
Singles = Annotated[list[SingleRight], BeforeValidator(lambda v: v or [])]


Place = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Modules = Annotated[list[Place], Field(max_length=choices.MAX_PLACES)]
# None: everything its rights give, as for a connection nobody chose for.
Places = Annotated[list[Place], Field(max_length=choices.MAX_OWN)] | None


def known(core: Core) -> set[str]:
    """Every place there is to choose in MVD itself."""
    found = {service_scope(s.name) for s in core.oidc.services()}
    found |= {role_scope(r.name) for r in core.roles.roles() if r.active}
    for tool in tools_of(core).values():
        found |= {tool.place, tool.place.partition("/")[0]}
    return found


def checked(
    core: Core, places: Iterable[str] | None, before: frozenset[str] | None
) -> frozenset[str] | None:
    """The places as they are kept; one that is not there is refused, unless it was chosen
    before (a service that went, say), so the rest can still be changed."""
    if places is None:
        return None
    wanted = frozenset(places)
    if not wanted - (before or frozenset()) <= known(core):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "one of these parts of MVD is unknown")
    return wanted


def said(places: frozenset[str] | None) -> str:
    """For the audit log, which has room for a part of a long list."""
    return "sees=all" if places is None else f"sees={len(places)}: {' '.join(sorted(places))}"[:400]


def _others(
    core: Core, who: Principal, wanted: frozenset[str]
) -> tuple[Callable[[str], None], ...]:
    """What another domain shows a connection; nobody can choose it when no domain has it."""
    if not wanted:
        return ()
    found = tuple(d.sees(core, who, wanted) for d in core.domains if d.sees is not None)
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "one of these parts of MVD is unknown")
    return found


@dataclass(frozen=True)
class Made:
    principal: Principal
    assignment: str  # of the first role; empty without one
    answer: str | None  # the key, or what ``finish`` returned
    more: tuple[str, ...] = ()


def connect_new(
    core: Core,
    who: Principal,
    name: str,
    roles: list[str],
    grants: list[SingleRight],
    *,
    days: End,
    gets_end: End,
    via: str | None,
    sort: Sort | None = None,
    finish: Callable[[Principal, str], str] | None = None,
    places: Iterable[str] | None = None,
    modules: Iterable[str] = (),
) -> Made:
    """Make the who, give it everything and make its way in; all of it or nothing. ``via=None``:
    ``finish(principal, assignment)`` makes the way in, in the same transaction. ``days`` is
    about the way in, ``gets_end`` about everything it gets. ``places``: what that way in sees
    of MVD itself (ADR 0027 decision 34); None: all that its rights give. ``modules``: the
    modules it sees, by their own rule."""
    sees = checked(core, places, None)
    others = _others(core, who, frozenset(modules))
    wanted = list(dict.fromkeys(roles))
    if not wanted and not grants:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "choose at least one role or one single right"
        )
    first = wanted[0] if wanted else None
    also, strict = further_roles(core, who, name, wanted)
    if grants:
        strict = strictest([strict, _may_give_rights(core, who, name, first)])

    def run() -> Made:
        gets = End(ends_at=gets_end.moment(), unused_days=gets_end.unused_days)
        until, unused = gets.ends_at, gets.unused_days
        try:
            if first is None:
                entity, key = core.roles.connect_alone(name, by=who, days=days, via=via, sort=sort)
                assignment = ""
            else:
                entity, given, key = core.roles.connect(
                    first,
                    name,
                    by=who,
                    days=days,
                    via=via,
                    sort=sort,
                    role_ends_at=until,
                    role_unused_days=unused,
                )
                assignment = given.id
            more = [
                core.roles.assign(r, by=who, principal=entity, ends_at=until, unused_days=unused).id
                for r in also
            ]
            for one in grants:
                right = core.permissions.grant(
                    entity,
                    by=who,
                    role=one.role,
                    pattern=one.pattern,
                    scope=one.scope,
                    mode=one.mode,
                    ends_at=until.isoformat() if until else None,
                )
                if unused is not None:
                    core.permissions.stop_unused(right, unused)
                # One entry each: together they do not fit in the line of the connection.
                core.audit.append(
                    who.actor, GRANT, f"principal:{entity.id} grant={right.id} {one}"[:900], "ok"
                )
        except (RoleError, GrantError) as exc:
            raise bad_request(exc) from None
        answer = finish(entity, assignment) if finish is not None else key
        if sees is not None or others:
            # It is new, so this is the one way in it has.
            [way] = [str(t["id"]) for t in core.identities.tokens(entity.id)] + [
                c.id for c in core.oauth.connections(entity.id)
            ]
            with core.store.unit() as conn:
                choices.put_own(conn, way, sees)
            if sees is not None:
                core.audit.append(
                    who.actor, MANAGE, f"principal:{entity.id} connection={way} {said(sees)}", "ok"
                )
            for choose in others:
                choose(way)
        return Made(entity, assignment, answer, tuple(more))

    line = f"connect name={name} via={via or 'oauth'} end={days} gets_end={gets_end}"
    if sees is not None:
        line += f" sees={len(sees)}"
    if also:
        line += f" also={' '.join(also)}"
    if grants:
        # Risky ones first: a long list is cut off here, and complete in the log.
        line += f" rights={len(grants)}: "
        line += " ".join(str(one) for one in sorted(grants, key=lambda g: not g.risky(core)))
    return perform(
        core,
        who,
        MANAGE,
        run,
        scope=f"role:{first}" if first else None,
        detail=line[:600],
        outcome_detail=lambda made: (
            f"principal={made.principal.id} assignment="
            + (" ".join([made.assignment, *made.more]).strip() or "none")
        ),
        at_least=strict,
    )


def further_roles(
    core: Core, who: Principal, name: str, roles: list[str]
) -> tuple[list[str], Mode]:
    """The roles beside the first one that somebody gets while connecting, and the strictest mode
    in which ``who`` may give them. Each is a change of its own: it is held like the first, and
    when any of them, the first included, needs an approval the combined change is refused (one
    approval records one action), so the person connects with fewer roles."""
    if len(roles) < 2:
        return [], Mode.FREE
    more = roles[1:]
    for extra in more:
        found = core.roles.role(extra)
        if found is None or not found.active:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "one of these roles is unknown")
    modes = [core.permissions.mode(who, MANAGE, f"role:{r}") for r in roles]
    for wrong, code, said in (
        (None, "role_not_allowed", "you may not give one of these roles"),
        (
            Mode.APPROVE,
            "roles_need_approval",
            "one of these roles needs an approval here; connect with fewer",
        ),
    ):
        if wrong in modes:
            detail = f"connect name={name} role={roles[modes.index(wrong)]}"
            core.audit.append(who.actor, MANAGE, detail, "denied")
            raise HTTPException(status.HTTP_403_FORBIDDEN, {"code": code, "message": said})
    return more, strictest([*(m for m in modes if m is not None), Mode.FREE])


def way_in_mode(core: Core, who: Principal, agent: Principal, said: str) -> tuple[str | None, Mode]:
    """The first place and the strictest mode in which ``who`` gives this agent another way in,
    or a longer one. It acts as all its roles at once, so each is held like the first."""
    roles = core.roles.live_roles_direct(agent)
    scopes: list[str | None] = [f"role:{role}" for _, role, _ in roles] or [None]
    modes = [core.permissions.mode(who, MANAGE, scope) for scope in scopes]
    if None in modes or Mode.APPROVE in modes:
        core.audit.append(who.actor, MANAGE, said, "denied")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "role_not_allowed", "message": "you may not give one of these roles"}
            if None in modes
            else {
                "code": "roles_need_approval",
                "message": "one of these roles needs an approval here; connect with fewer",
            },
        )
    return scopes[0], strictest([m for m in modes if m is not None] + [Mode.FREE])


def _may_give_rights(core: Core, who: Principal, name: str, first: str | None) -> Mode:
    """The mode in which ``who`` gives single rights while connecting. Connecting and giving
    rights are two actions in one change. An approval records one action and who may decide it,
    so when either needs one, separate rights are refused and a role is the way."""
    grant_mode = core.permissions.mode(who, GRANT, None)
    if grant_mode is None:
        perform(core, who, GRANT, lambda: None)  # records the refusal, 403
    role_mode = core.permissions.mode(who, MANAGE, f"role:{first}" if first else None)
    if Mode.APPROVE in (grant_mode, role_mode):
        core.audit.append(who.actor, GRANT, f"connect name={name}", "denied")
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {
                "code": "rights_need_approval",
                "message": "giving separate rights needs an approval here; connect with a role",
            },
        )
    return grant_mode or Mode.FREE
