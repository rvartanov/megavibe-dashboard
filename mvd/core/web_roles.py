"""The roles API under ``/api/core/estate`` (ADR 0003 decisions 1 to 5 and 9).

Roles here are the estate's jobs (``director``, ``concierge``...), filled by entities through
assignments; ``/api/core/roles`` lists the permission templates. Every change goes
through :meth:`Core.perform` and the checks in :mod:`mvd.core.roles` and
:mod:`mvd.core.permissions`; this module only translates HTTP.

Connecting an AI service as a role (decision 9) makes a new agent entity, assigns it
the role and gives one credential: a bearer token, or a secret MCP address for
clients that take only a URL. Only a person in a fresh browser session does it, and the
credential is shown once.
"""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from mvd.core.connecting import MAX_SINGLE, Modules, Places, Singles, connect_new
from mvd.core.context import Core
from mvd.core.ends import End, KeyEnd
from mvd.core.identity import (
    IdentityError,
    Kind,
    Principal,
    Sort,
    lifetime,
)
from mvd.core.may import of_role
from mvd.core.mcp import URL_PATH
from mvd.core.permissions import GrantError, Mode
from mvd.core.roles import BRIEFING_LENGTH, Role, RoleError
from mvd.core.web import (
    BrowserDep,
    CallerDep,
    audit_refusal,
    bad_request,
    browser_session,
    perform,
    person_strong,
    require_strong,
)

READ = "core.role.read"
MANAGE = "core.role.manage"
BRIEF = "core.role.brief"
ROLE_ID = re.compile(r"r_[0-9a-f]{16}")


def writes_briefings(who: Principal) -> bool:
    """Whether the tool ``core_role_tell`` is for this caller at all, apart from the right: a
    person has the page, and a narrowed key or a standing order never writes a briefing."""
    return who.kind is not Kind.PERSON and who.restriction is None and who.standing is None


# What a preset gives a new role, as ``(template, mode)``.
PRESETS: dict[str, tuple[tuple[str, Mode], ...]] = {
    "viewer": (("viewer", Mode.FREE),),
}


class NewRole(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)
    preset: Literal["viewer"] | None = None


class RoleNames(BaseModel):
    name: str = Field(min_length=1, max_length=48)
    alias: str | None = Field(default=None, max_length=48)
    description: str = Field(default="", max_length=500)


class DisplayName(BaseModel):
    # Empty or null: people read the name itself.
    display_name: str | None = Field(default=None, max_length=200)


class RoleBriefing(BaseModel):
    briefing: str = Field(default="", max_length=BRIEFING_LENGTH)


class ToldBriefing(BaseModel):
    """What an agent sends: a forgotten or misspelt field never clears a briefing."""

    model_config = ConfigDict(extra="forbid")
    briefing: str = Field(max_length=BRIEFING_LENGTH)


class RoleActive(BaseModel):
    active: bool


class NewRoleGrant(BaseModel):
    role: str | None = None
    pattern: str | None = None
    scope: str | None = None
    mode: Mode = Mode.FREE


class NewAssignment(End):
    principal: str


class NewConnection(KeyEnd):
    """A new AI or program with a key or a secret address."""

    name: str = Field(min_length=1, max_length=64)
    via: Literal["bearer", "url"] = "bearer"
    # More roles beside the one in the address: their rights add up (plan step 0c).
    also: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]] = Field(
        default_factory=list, max_length=4
    )
    # Single rights beside the roles, or instead of them (ADR 0028 decisions 3 and 7).
    grants: Singles = Field(default_factory=list, max_length=MAX_SINGLE)
    sort: Sort | None = None
    # The end is that of the key or address; not said: 90 days for a key, 30 for a secret
    # address (ADR 0028 decision 9). This one is of all the roles and single rights it gets.
    gets_end: End = End()
    # What it sees of MVD itself (ADR 0027 decision 34); then it works only over MCP.
    places: Places = None
    modules: Modules = Field(default_factory=list)


class NewWho(NewConnection):
    role: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,64}$")


class Renewal(KeyEnd):
    # How long the old key keeps working, so the service can switch without a gap.
    grace_hours: int = Field(default=24, ge=0, le=24 * 7)


def credential(token: str, via: str) -> dict[str, str]:
    """A credential to show once: a token for the header, or a secret MCP address."""
    if via == "url":
        return {"via": via, "path": URL_PATH.replace("{secret}", token)}
    return {"via": via, "token": token}


def _name(core: Core, principal_id: str | None) -> str | None:
    found = core.identities.get(principal_id) if principal_id else None
    return found.name if found else None


def _kind(core: Core, principal_id: str | None) -> str | None:
    found = core.identities.get(principal_id) if principal_id else None
    return found.kind.value if found else None


def _role_json(core: Core, role: Role, *, told: bool = False) -> dict[str, Any]:
    """``told``: with what the role is told. Only for who manages roles or writes this one;
    whoever fills a role reads its own in ``mvd_whoami``. It can say where things are, so a reader
    of the list (and what the Concierge may pass to its model) does not get it."""
    return {
        "id": role.id,
        "name": role.name,
        "alias": role.alias,
        "display_name": role.display_name,
        "description": role.description,
        **({"briefing": role.briefing} if told else {}),
        "active": role.active,
        # Not for a secret address (ADR 0028 decision 9).
        "risky": any(map(core.permissions.risky, core.permissions.holder_grants(role.holder))),
        "grants": [
            g.__dict__ | {"holder": None, "new": core.permissions.new_in(g)}
            for g in core.permissions.holder_grants(role.holder)
        ],
        "assignments": [
            a.__dict__
            | {
                "principal_name": _name(core, a.principal),
                "principal_kind": _kind(core, a.principal),
                "connected_by": core.identities.created_by(a.principal),
            }
            for a in core.roles.assignments(role.id)
        ],
    }


def routes(api: APIRouter, core: Core) -> None:
    def role_of(role_id: str) -> Role:
        found = core.roles.role(role_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown role")
        return found

    def checked(run: Any) -> Any:
        def wrapped() -> Any:
            try:
                return run()
            except (RoleError, GrantError) as exc:
                raise bad_request(exc) from None

        return wrapped

    @api.get("/estate/roles")
    def estate_roles(who: CallerDep) -> list[dict[str, Any]]:
        manages = MANAGE in core.permissions.allowed_actions(who)

        def told(role: Role) -> bool:
            # Who writes briefings reads those it can write now, not all of them.
            return manages or (
                writes_briefings(who)
                and core.permissions.mode(who, BRIEF, f"role:{role.id}") in (Mode.FREE, Mode.REPORT)
            )

        return perform(
            core, who, READ, lambda: [_role_json(core, r, told=told(r)) for r in core.roles.roles()]
        )

    @api.post("/estate/roles", status_code=201)
    def create_role(body: NewRole, who: CallerDep, request: Request) -> dict[str, Any]:
        grants = PRESETS[body.preset] if body.preset else ()
        grant_mode = Mode.FREE
        if grants:
            person_strong(request, who, "core.grant.manage", f"create name={body.name} preset")
            # Making a role and giving it rights is two actions in one change; an approval
            # records one action, so with a preset neither may need one (as for separate
            # rights on an OAuth connection).
            held = core.permissions.mode(who, "core.grant.manage", None)
            if held is None:
                perform(core, who, "core.grant.manage", lambda: None)  # records it, 403
            if Mode.APPROVE in (held, core.permissions.mode(who, MANAGE, None)):
                core.audit.append(
                    who.actor, "core.grant.manage", f"create name={body.name} preset", "denied"
                )
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    {
                        "code": "preset_needs_approval",
                        "message": "a preset needs an approval here: make an empty role and"
                        " add its rights one by one",
                    },
                )
            grant_mode = held or Mode.FREE

        def run() -> Role:
            made = core.roles.create_role(body.name, by=who, description=body.description)
            for template, mode in grants:
                given = core.permissions.grant_holder(made.holder, by=who, role=template, mode=mode)
                core.audit.append(
                    who.actor,
                    "core.grant.manage",
                    f"role:{made.id} role={template} mode={mode.value} grant={given.id}",
                    "ok",
                )
            return made

        role = perform(
            core,
            who,
            MANAGE,
            checked(run),
            detail=f"create name={body.name}" + (f" preset={body.preset}" if grants else ""),
            outcome_detail=lambda r: f"role={r.id}",
            at_least=grant_mode,
        )
        return _role_json(core, role)

    @api.get("/estate/roles/{role_id}/may")
    def role_may(role_id: str, who: CallerDep) -> dict[str, Any]:
        """What the role gives, in words (:mod:`mvd.core.may`)."""

        def run() -> dict[str, Any]:
            role = core.roles.role(role_id)
            if role is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown role")
            return of_role(core, role)

        return perform(core, who, READ, run)

    @api.put("/estate/roles/{role_id}")
    def describe_role(
        role_id: str, body: RoleNames, who: CallerDep, request: Request
    ) -> dict[str, Any]:
        """What the role is called; its rights and whoever fills it stay."""
        person_strong(request, who, MANAGE, f"role:{role_id}")
        alias = body.alias or None

        was: list[str] = []

        def run() -> Role:
            was.append(role_of(role_id).name)
            return core.roles.describe_role(
                role_of(role_id).id,
                by=who,
                name=body.name,
                alias=alias,
                description=body.description,
            )

        role = perform(
            core,
            who,
            MANAGE,
            checked(run),
            scope=f"role:{role_id}",
            detail=f"name={body.name} alias={alias}",
            outcome_detail=lambda _: f"was={was[0]}",
        )
        return _role_json(core, role)

    @api.put("/estate/roles/{role_id}/display-name")
    def role_display_name(
        role_id: str, body: DisplayName, who: BrowserDep, request: Request
    ) -> dict[str, Any]:
        """What people read instead of the role's name; everything else keeps the name. Only
        a person sets it, in a strong sign-in."""
        person_strong(request, who, MANAGE, f"role:{role_id}")
        role = perform(
            core,
            who,
            MANAGE,
            checked(
                lambda: core.roles.set_display_name(role_of(role_id).id, body.display_name, by=who)
            ),
            scope=f"role:{role_id}",
            detail=f"display_name={body.display_name!r}",
        )
        return _role_json(core, role)

    @api.put("/estate/roles/{role_id}/briefing")
    def brief_role(
        role_id: str, body: RoleBriefing, who: CallerDep, request: Request
    ) -> dict[str, Any]:
        """What the role is told about how to work; whoever fills it reads it in mvd_whoami.
        The page of a person, in a strong sign-in; an agent uses :func:`tell_role`."""
        if who.kind is not Kind.PERSON:
            audit_refusal(core, who, MANAGE, f"role:{role_id}")
            raise HTTPException(status.HTTP_403_FORBIDDEN, "an agent uses the tool core_role_tell")
        person_strong(request, who, MANAGE, f"role:{role_id}")
        return _tell(role_id, body.briefing, who, MANAGE)

    @api.post("/estate/roles/{role_id}/briefing")
    def tell_role(role_id: str, body: ToldBriefing, who: CallerDep) -> dict[str, Any]:
        """The same for an agent with the right to write briefings (the tool
        ``core_role_tell``). A person writes it on the page, where the strong sign-in is asked."""
        if who.kind is Kind.PERSON:
            audit_refusal(core, who, BRIEF, f"role:{role_id}")
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "a person writes this on the page of the role"
            )
        # Told afterwards at least: a role acts on what it reads here, so a person hears of it.
        told = _tell(role_id, body.briefing, who, BRIEF, at_least=Mode.REPORT)
        # Not who fills the role or what it may do: that takes the right to read roles.
        return {key: told[key] for key in ("id", "name", "briefing")}

    def _tell(
        role_id: str, briefing: str, who: Principal, action: str, at_least: Mode = Mode.FREE
    ) -> dict[str, Any]:
        if who.standing is not None:
            # Refused here, before it can become a request for approval.
            audit_refusal(core, who, action, f"role:{role_id}")
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "a standing order does not write what a role is told"
            )
        if not ROLE_ID.fullmatch(role_id):  # nothing else reaches the log
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown role")
        if core.permissions.mode(who, action, f"role:{role_id}") is Mode.APPROVE:
            # A request for approval would keep the text where more people read than the
            # briefing itself, so it takes someone who may do it without one.
            audit_refusal(core, who, action, f"role:{role_id}")
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "your right waits for an approval, and a briefing is never kept in a request:"
                " ask a person who may manage roles without one",
            )
        text = briefing.strip()
        mark = hashlib.sha256(text.encode()).hexdigest()[:16]
        role = perform(
            core,
            who,
            action,
            checked(lambda: core.roles.brief_role(role_of(role_id).id, by=who, briefing=text)),
            scope=f"role:{role_id}",
            # Which text, without the text: the log is read more widely than a briefing.
            detail=f"briefing length={len(text)} sha256={mark}",
            at_least=at_least,
        )
        return _role_json(core, role, told=True)

    @api.put("/estate/roles/{role_id}/active")
    def set_role_active(
        role_id: str, body: RoleActive, who: CallerDep, request: Request
    ) -> dict[str, Any]:
        if body.active:
            person_strong(request, who, MANAGE, f"role:{role_id}")
        perform(
            core,
            who,
            MANAGE,
            checked(lambda: core.roles.set_role_active(role_of(role_id).id, body.active, by=who)),
            scope=f"role:{role_id}",
            detail=f"active={body.active}",
        )
        return _role_json(core, role_of(role_id))

    @api.post("/estate/roles/{role_id}/grants", status_code=201)
    def grant_to_role(
        role_id: str, body: NewRoleGrant, who: CallerDep, request: Request
    ) -> dict[str, Any]:
        person_strong(request, who, "core.grant.manage", f"role:{role_id}")
        grant = perform(
            core,
            who,
            "core.grant.manage",
            checked(
                lambda: core.permissions.grant_holder(
                    role_of(role_id).holder,
                    by=who,
                    role=body.role,
                    pattern=body.pattern,
                    scope=body.scope,
                    mode=body.mode,
                )
            ),
            scope=f"role:{role_id}",
            detail=f"role={body.role} pattern={body.pattern} scope={body.scope} mode={body.mode}",
            outcome_detail=lambda g: f"grant={g.id}",
        )
        return {"id": grant.id, "role": role_id}

    @api.post("/estate/roles/{role_id}/assignments", status_code=201)
    def assign(
        role_id: str, body: NewAssignment, who: CallerDep, request: Request
    ) -> dict[str, Any]:
        person_strong(request, who, MANAGE, f"role:{role_id} assign={body.principal}")
        if who.standing is None and core.identities.created_by(body.principal) == who.id:
            # Another role for a connection you made yourself (plan step 0c) is a person's
            # choice in the browser, never an agent's.
            browser_session(request)

        def run() -> Any:
            target = core.identities.present(body.principal)
            if target is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown principal")
            return core.roles.assign(
                role_of(role_id).id,
                by=who,
                principal=target,
                ends_at=body.moment(),
                unused_days=body.unused_days,
            )

        made = perform(
            core,
            who,
            MANAGE,
            checked(run),
            scope=f"role:{role_id}",
            detail=f"assign principal={body.principal} end={End.__str__(body)}",
            outcome_detail=lambda a: f"assignment={a.id}",
        )
        return dict(made.__dict__)

    @api.delete("/estate/assignments/{assignment_id}")
    def end_assignment(assignment_id: str, who: CallerDep) -> dict[str, bool]:
        found = core.roles.assignment(assignment_id)
        scope = f"role:{found.role}" if found else None
        ended = perform(
            core,
            who,
            MANAGE,
            checked(lambda: core.roles.end_assignment(assignment_id, by=who)),
            scope=scope,
            detail=f"end assignment={assignment_id}",
        )
        if not ended:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no open assignment")
        return {"ended": True}

    @api.put("/estate/assignments/{assignment_id}/end")
    def end_of_role(
        assignment_id: str, body: End, who: BrowserDep, request: Request
    ) -> dict[str, str | None]:
        """Let a role that somebody has end at another moment, also after it ended."""
        detail = f"assignment={assignment_id} end={body}"
        person_strong(request, who, MANAGE, detail)
        found = core.roles.assignment(assignment_id)
        changed = perform(
            core,
            who,
            MANAGE,
            checked(
                lambda: core.roles.set_end(
                    assignment_id, body.moment(), by=who, unused_days=body.unused_days
                )
            ),
            scope=f"role:{found.role}" if found else None,
            detail=detail,
        )
        if changed is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no open assignment")
        return {"ends_at": changed.ends_at}

    @api.post("/estate/assignments/{assignment_id}/count")
    def count_role(assignment_id: str, who: BrowserDep, request: Request) -> dict[str, bool]:
        """Let a role that somebody has and that does not count yet count along."""
        person_strong(request, who, MANAGE, f"assignment={assignment_id} count")
        found = core.roles.assignment(assignment_id)
        done = perform(
            core,
            who,
            MANAGE,
            checked(lambda: core.roles.count(assignment_id, by=who)),
            scope=f"role:{found.role}" if found else None,
            detail=f"count assignment={assignment_id}",
        )
        if not done:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no open assignment")
        return {"counts": True}

    @api.post("/estate/assignments/{assignment_id}/token", status_code=201)
    def renew(
        assignment_id: str, body: Renewal, who: BrowserDep, request: Request
    ) -> dict[str, Any]:
        """Renew the key of a connection (issue #101): a new one with the same reach, shown
        once; the old one stops after ``grace_hours``. By the same rule as connecting."""
        require_strong(request, who, MANAGE, f"assignment={assignment_id} renew")
        found = core.roles.assignment(assignment_id)

        def run() -> tuple[str, str]:
            if found is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown assignment")
            core.roles.check_credential(found.role, by=who, assignment_id=found.id)
            current = core.identities.renewable_token(found.id)
            if current is None:
                raise RoleError("this connection has no valid key to renew: connect it again")
            via = core.identities.token_via(current)
            if via == "url" and found.principal is not None:
                core.permissions.check_address(found.principal)
            try:
                new_id, token, _ = core.identities.rotate_token(
                    current,
                    grace=timedelta(hours=body.grace_hours),
                    days=body.over(lifetime(None, via)),
                )
            except IdentityError as exc:
                raise RoleError(str(exc)) from None
            return new_id, token

        new_id, token = perform(
            core,
            who,
            MANAGE,
            checked(run),
            scope=f"role:{found.role}" if found else None,
            detail=f"renew assignment={assignment_id} end={body} grace={body.grace_hours}h",
            outcome_detail=lambda r: f"token={r[0]}",
        )
        return credential(token, core.identities.token_via(new_id))

    @api.post("/estate/connections", status_code=201)
    def connect(body: NewWho, who: BrowserDep, request: Request) -> dict[str, Any]:
        """Connect an AI or program, after a strong sign-in: the roles and single rights it gets
        and one key, shown once."""
        require_strong(
            request, who, MANAGE, f"role:{body.role} connect" if body.role else "connect"
        )
        made = connect_new(
            core,
            who,
            body.name,
            [r for r in (body.role, *body.also) if r],
            body.grants,
            days=body.over(lifetime(None, body.via)),
            gets_end=body.gets_end,
            via=body.via,
            sort=body.sort,
            places=body.places,
            modules=body.modules,
        )
        return {
            "principal": made.principal.id,
            "assignment": made.assignment,
            **credential(str(made.answer), body.via),
        }

    @api.post("/estate/roles/{role_id}/connections", status_code=201)
    def connect_role(
        role_id: str, body: NewConnection, who: BrowserDep, request: Request
    ) -> dict[str, Any]:
        """As ``/estate/connections``, for this role."""
        wanted = body.model_dump() | {"role": role_of(role_id).id}
        return connect(NewWho.model_validate(wanted), who, request)
