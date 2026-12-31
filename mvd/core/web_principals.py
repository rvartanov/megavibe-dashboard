"""The people and agents API under ``/api/core/principals`` (design plan step 7): who there
is with their roles and when they were last seen, one of them in detail, the OAuth
connections of the agents, and a first sign-in link for another person.

A sign-in link signs its reader in as that person, and what the reader sets up then stays.
So making one for someone else is only for a person who cannot sign in yet: they set up no
passkey, password, authenticator or mail address of their own. For a person with an account
it would let a maintainer act as them (decide their own requests, read what is theirs);
recovery is then the person's own link by mail, or ``mvd link`` on the server. The maker is
a person in a fresh browser session of a strong sign-in, holding ``core.principal.link`` and
every right the other person has. The link works once, for a short time, and ends earlier
links and sessions of the person; it is audited and the person is told.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, status
from pydantic import BaseModel

from mvd.core import ends, idle, removal
from mvd.core.connecting import way_in_mode
from mvd.core.context import Core
from mvd.core.ends import End
from mvd.core.identity import MACHINE, IdentityError, Kind, Principal, Sort, key_end, lifetime
from mvd.core.may import overview, reach
from mvd.core.oauth import OAuthError
from mvd.core.permissions import SCOPE, GrantError, Mode
from mvd.core.roles import RoleError
from mvd.core.sessions import LINK_MINUTES, SessionError
from mvd.core.web import (
    LINK_FOR,
    BrowserDep,
    CallerDep,
    _principal_json,
    bad_request,
    method_notice,
    perform,
    person_strong,
)
from mvd.core.web_roles import DisplayName, Renewal, credential
from mvd.core.web_settings import strong_session

READ = "core.principal.read"
ROLES = "core.role.read"
MANAGE = "core.principal.manage"
REVOKE = "core.token.revoke"
ISSUE = "core.token.issue"
GIVE = "core.role.manage"


def _works_as(core: Core, p: Principal) -> bool:
    """Whether MVD itself works as this agent now: it needs no key, but it does need its role."""
    return removal.works_in(core, p.id) is not None


def _sort(core: Core, p: Principal, said: Sort | None, app: bool) -> str | None:
    """Where somebody stands on the page (ADR 0028 decision 1): person, machine, ai or program.
    None: nobody said yet whether this is an AI or a program. An app that signs in through MCP,
    and who MVD itself works as, is an AI."""
    if p.kind is Kind.PERSON:
        return "person"
    if p.name.startswith(MACHINE):
        return "machine"
    if said is not None:
        return said.value
    return Sort.AI.value if app or _works_as(core, p) else None


def _view(
    core: Core,
    who: Principal,
    p: Principal,
    times: dict[str, tuple[str, str | None]],
    shown: dict[str, str],
    sort: str | None,
) -> dict[str, Any]:
    created, seen = times.get(p.id, (None, None))
    rules = core.identities.unused(p.id)
    return {
        **_principal_json(p),
        "created_at": created,
        "last_seen_at": seen,
        "roles": [
            {
                "id": role.id,
                "name": role.name,
                "assignment": a.id,
                # The role comes through a group: ended on the group, not here.
                "group": a.group,
                "ends_at": a.ends_at,
                **idle.shown(rules, a.id),
            }
            for a, role in core.roles.live_roles(p)
        ]
        # Who fills which role is for whoever may read the roles.
        if core.permissions.allowed(who, ROLES)
        else None,
        # What ended by itself, to be extended or taken away.
        "expired_roles": [
            {"id": role.id, "name": role.name, "assignment": a.id, "ends_at": a.ends_at}
            for a, role in core.roles.expired(p)
        ]
        if core.permissions.allowed(who, ROLES)
        else [],
        # What people read instead of the name (decision 20).
        "display_name": shown.get(p.id),
        "sort": sort,
    }


class SortOf(BaseModel):
    sort: Sort


def _sign_in(core: Core, p: Principal) -> dict[str, Any]:
    """How a person signs in. ``has_sign_in`` also counts a way that does not work now, such
    as a revoked passkey: then no first link is made for them."""
    return {
        "methods": core.credentials.methods(p.id),
        "has_sign_in": core.credentials.has_own(p.id),
    }


def _named(p: Principal) -> str:
    return f"name={p.name}"


def routes(api: APIRouter, core: Core) -> None:
    def target_of(principal_id: str) -> Principal:
        """The principal a route acts on; 404 only after the permission check."""
        found = core.identities.present(principal_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown principal")
        return found

    def one(who: Principal, p: Principal) -> dict[str, Any]:
        names = core.identities
        sort = _sort(core, p, names.sorts().get(p.id), bool(core.oauth.connections(p.id)))
        return _view(core, who, p, names.times(), names.display_names(), sort)

    @api.get("/display-names")
    def display_names(who: CallerDep) -> dict[str, dict[str, str]]:
        """``{name: display name}`` of the agents and of the roles, for a page that has the
        names from somewhere else, such as the log. Each only for whoever may read that list;
        without the right it is empty, and the page shows the name."""
        found: dict[str, dict[str, str]] = {"agents": {}, "roles": {}}
        if core.permissions.allowed(who, READ):
            shown = core.identities.display_names()
            found["agents"] = {p.name: shown[p.id] for p in core.identities.all() if p.id in shown}
        if core.permissions.allowed(who, ROLES):
            found["roles"] = {r.name: r.display_name for r in core.roles.roles() if r.display_name}
        return found

    @api.put("/principals/{principal_id}/display-name")
    def display_name(
        principal_id: str, body: DisplayName, who: BrowserDep, request: Request
    ) -> dict[str, Any]:
        """What people read instead of an agent's name; keys, scopes and the record keep the
        name. People go by it, so only a person sets it, in a strong sign-in; no agent does,
        for itself or another."""
        scope = f"principal:{principal_id}"
        person_strong(request, who, MANAGE, scope)

        def run() -> dict[str, Any]:
            target = target_of(principal_id)
            try:
                core.identities.set_display_name(target.id, body.display_name)
            except IdentityError as exc:
                raise bad_request(exc) from None
            return one(who, target)

        return perform(
            core, who, MANAGE, run, scope=scope, detail=f"display_name={body.display_name!r}"
        )

    @api.get("/principals")
    def principals(who: CallerDep) -> list[dict[str, Any]]:
        def run() -> list[dict[str, Any]]:
            times = core.identities.times()
            shown = core.identities.display_names()
            tokens = core.identities.token_kinds()
            sorts = core.identities.sorts()
            apps = core.oauth.connections()
            app_of = {c.principal for c in apps}
            clients = {c.principal for c in apps if c.live}
            return [
                _view(
                    core,
                    who,
                    p,
                    times,
                    shown,
                    _sort(core, p, sorts.get(p.id), p.id in app_of),
                )
                | (
                    # How an agent connects: with a person's own sign-in, a key, a secret URL,
                    # or not at all, because MVD itself works as this one.
                    {
                        "connects": (["oauth"] if p.id in clients else [])
                        + sorted(tokens.get(p.id, ()))
                        + (["builtin"] if _works_as(core, p) else [])
                    }
                    if p.kind is Kind.AGENT
                    else _sign_in(core, p)
                    # Nobody gives a role to a person they added themselves.
                    | {"added_by_you": core.identities.created_by(p.id) == who.id}
                    if p.kind is Kind.PERSON
                    else {}
                )
                for p in core.identities.all()
            ]

        return perform(core, who, READ, run)

    @api.get("/principals/{principal_id}")
    def principal(principal_id: str, who: CallerDep) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            target = target_of(principal_id)
            maker = core.identities.created_by(target.id)
            named = core.identities.get(maker) if maker else None
            answer = {
                **one(who, target),
                "created_by": named.name if named else None,
            }
            if target.kind is Kind.PERSON:
                answer |= _sign_in(core, target)
            return answer

        return perform(core, who, READ, run, scope=f"principal:{principal_id}")

    @api.get("/principals/{principal_id}/may")
    def may(principal_id: str, who: CallerDep) -> dict[str, Any]:
        """What one person or agent may do, in words, and through what (:mod:`mvd.core.may`).
        For whoever may read people and agents, and roles."""

        def run() -> dict[str, Any]:
            if not core.permissions.allowed(who, ROLES):
                raise HTTPException(status.HTTP_403_FORBIDDEN, "not allowed")
            return overview(core, target_of(principal_id))

        return perform(core, who, READ, run, scope=f"principal:{principal_id}")

    @api.get("/reach")
    def reaches(
        who: CallerDep, place: str = Query(min_length=3, max_length=400)
    ) -> list[dict[str, Any]]:
        """Who can do something on one place, what and through what. For whoever may read all
        people and agents, and roles."""

        def run() -> list[dict[str, Any]]:
            if not core.permissions.allowed(who, ROLES):
                raise HTTPException(status.HTTP_403_FORBIDDEN, "not allowed")
            found = reach(core, place) if SCOPE.fullmatch(place) else None
            if found is None:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "unknown kind of place")
            return found

        return perform(core, who, READ, run)

    @api.put("/principals/{principal_id}/sort")
    def sort_of(
        principal_id: str, body: SortOf, who: BrowserDep, request: Request
    ) -> dict[str, Any]:
        """Say whether this is an AI or a program. It changes where it stands on the page, never
        what it may do."""
        scope = f"principal:{principal_id}"
        person_strong(request, who, MANAGE, scope)

        def run() -> dict[str, Any]:
            target = target_of(principal_id)
            try:
                core.identities.set_sort(target.id, body.sort)
            except IdentityError as exc:
                raise bad_request(exc) from None
            return one(who, target)

        return perform(core, who, MANAGE, run, scope=scope, detail=f"sort={body.sort.value}")

    @api.get("/principals/{principal_id}/removal")
    def removal_overview(principal_id: str, who: CallerDep) -> dict[str, Any]:
        """What goes and what stays when this agent is removed, and why it cannot be."""
        scope = f"principal:{principal_id}"

        def run() -> dict[str, Any]:
            if core.permissions.mode(who, MANAGE, scope) is None:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "not allowed")
            return removal.overview(core, target_of(principal_id)).to_json()

        return perform(core, who, READ, run, scope=scope)

    @api.delete("/principals/{principal_id}")
    def remove(principal_id: str, who: BrowserDep, request: Request) -> dict[str, Any]:
        """Remove a paused agent for good (:mod:`mvd.core.removal`). It cannot be undone, so
        only a person does it, in a fresh and strong sign-in; no agent does, for itself or
        another."""
        scope = f"principal:{principal_id}"
        person_strong(request, who, MANAGE, scope)

        def run() -> Principal:
            target_of(principal_id)
            try:
                return removal.remove(core, principal_id, who)
            except removal.RemovalError as exc:
                raise HTTPException(
                    status.HTTP_409_CONFLICT, {"code": exc.code, "message": str(exc)}
                ) from None

        gone = perform(core, who, MANAGE, run, scope=scope, detail="remove", outcome_detail=_named)
        return {"id": gone.id, "name": gone.name, "removed": True}

    @api.post("/principals/{principal_id}/link", status_code=201)
    def sign_in_link(
        principal_id: str, who: BrowserDep, request: Request, background: BackgroundTasks
    ) -> dict[str, Any]:
        """A first sign-in link for another person, shown once."""
        strong_session(core, request, who, f"principal:{principal_id}", LINK_FOR)

        def run() -> str:
            target = target_of(principal_id)
            if target.id == who.id:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, "a sign-in link is for someone else"
                )
            if target.kind is Kind.PERSON and not core.permissions.covers_all(who, target):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    {
                        "code": "more_rights",
                        "message": "a sign-in link is only for a person with no more rights"
                        " than you",
                    },
                )
            if core.credentials.has_own(target.id):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    {
                        "code": "has_sign_in",
                        "message": "this person can already sign in; they get back in with a"
                        " link by mail, or with mvd link on the server",
                    },
                )
            try:
                return core.sessions.new_link(target.id, only=True)
            except SessionError as exc:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None

        secret = perform(core, who, LINK_FOR, run, scope=f"principal:{principal_id}")
        method_notice(
            core, target_of(principal_id), LINK_FOR, background, what="mail.notice.link_for_you"
        )
        # In the fragment: it never reaches a server log or a Referer header.
        return {"path": f"/#link={secret}", "minutes": LINK_MINUTES}

    @api.post("/tokens/{token_id}/replace", status_code=201)
    def replace_token(
        token_id: str, body: Renewal, who: BrowserDep, request: Request
    ) -> dict[str, str]:
        """A new key in the place of one without a role (ADR 0028 decision 8): the same agent
        and reach, shown once. By the rule for issuing one: an agent with no more rights than
        you. The key of a role is renewed at that role, and a machine is enrolled again."""
        owner = core.identities.token_owner(token_id) or "unknown"
        scope = f"principal:{owner}"
        person_strong(request, who, ISSUE, scope)

        def run() -> tuple[str, str]:
            target = target_of(owner)
            if (
                target.kind is not Kind.AGENT
                or target.name.startswith(MACHINE)
                or core.identities.token_assignment(token_id) is not None
            ):
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "this key is not replaced here: make a new one"
                )
            if (
                who.assignment is not None
                or who.restriction is not None
                or who.standing
                or not core.permissions.covers_all(who, target)
            ):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "a token can only be issued for yourself "
                    "or for an agent with no more rights than you",
                )
            via = core.identities.token_via(token_id)
            try:
                core.roles.check_way_in(target, by=who)
                if via == "url":
                    core.permissions.check_address(target.id)
                new_id, token, _ = core.identities.rotate_token(
                    token_id,
                    grace=timedelta(hours=body.grace_hours),
                    days=body.over(lifetime(None, via)),
                    without_role=True,
                )
            except (IdentityError, GrantError, RoleError) as exc:
                raise bad_request(exc) from None
            return new_id, token

        new_id, token = perform(
            core,
            who,
            ISSUE,
            run,
            scope=scope,
            detail=f"replace token={token_id} end={body} grace={body.grace_hours}h",
            outcome_detail=lambda r: f"token={r[0]}",
        )
        return {"id": new_id, **credential(token, core.identities.token_via(new_id))}

    @api.put("/tokens/{token_id}/end")
    def end_of_key(
        token_id: str, body: End, who: BrowserDep, request: Request
    ) -> dict[str, str | None]:
        """Let a key or a secret address end at another moment, also after it ended (ADR 0028
        decision 29). By the rule for a new one; longer only for who may give it now."""
        owner = core.identities.token_owner(token_id) or "unknown"
        said = f"end token={token_id} end={body}"
        person_strong(request, who, ISSUE, f"principal:{owner} {said}")
        target = target_of(owner)
        action, strict = ISSUE, Mode.FREE
        scope: str | None = f"principal:{owner}"
        if core.identities.token_assignment(token_id) is not None:
            action, (scope, strict) = GIVE, way_in_mode(core, who, target, said)
        end = End(ends_at=body.moment(), unused_days=body.unused_days)

        def run() -> str | None:
            if (
                (target.kind is Kind.PERSON and target.id != who.id)
                or target.name.startswith(MACHINE)
                or core.passkeys.owns_token(token_id)
            ):
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "the end of this key does not change here"
                )
            now = core.identities.token_info(token_id) or {}
            rules = core.identities.unused(target.id)
            via = core.identities.token_via(token_id)
            try:
                key_end(end, via or "")
                if target.id != who.id and idle.longer(
                    now.get("expires_at"), rules.get(token_id), end.until(), end.unused_days
                ):
                    core.roles.check_way_in(target, by=who, whole=action == ISSUE)
                    if via == "url":
                        core.permissions.check_address(target.id)
                until = core.identities.set_token_end(token_id, end)
            except (IdentityError, GrantError, RoleError) as exc:
                raise bad_request(exc) from None
            return ends.stored(until)

        until = perform(core, who, action, run, scope=scope, detail=said, at_least=strict)
        return {"ends_at": until}

    @api.put("/oauth/connections/{connection_id}/end")
    def end_of_connection(
        connection_id: str, body: End, who: BrowserDep, request: Request
    ) -> dict[str, str | None]:
        """As :func:`end_of_key`, for the sign-in of an app."""
        said = f"end connection={connection_id} end={body}"
        person_strong(request, who, GIVE, said)
        target = target_of(core.oauth.connection_owner(connection_id) or "unknown")
        scope, strict = way_in_mode(core, who, target, said)
        end = End(ends_at=body.moment(), unused_days=body.unused_days)

        def run() -> str | None:
            now = {c.id: c for c in core.oauth.connections(target.id, ended=True)}
            rules = core.identities.unused(target.id)
            try:
                key_end(end, "")
                found = now.get(connection_id)
                if found is not None and idle.longer(
                    found.expires_at, rules.get(connection_id), end.until(), end.unused_days
                ):
                    core.roles.check_way_in(target, by=who, whole=not found.assignment)
                return core.oauth.set_end(connection_id, end)
            except (IdentityError, RoleError, GrantError) as exc:
                raise bad_request(exc) from None
            except OAuthError as exc:
                raise HTTPException(exc.status, exc.description) from None

        until = perform(core, who, GIVE, run, scope=scope, detail=said, at_least=strict)
        return {"ends_at": until}

    @api.get("/oauth/connections")
    def connections(who: CallerDep, principal: str | None = None) -> list[dict[str, Any]]:
        """The AI services a person connected with their own sign-in, never a token."""

        def run() -> list[dict[str, Any]]:
            names = {p.id: p.name for p in core.identities.all()}
            roles = core.permissions.allowed(who, ROLES)
            found = []
            for c in core.oauth.connections(principal, ended=True):
                assignment = core.roles.assignment(c.assignment)
                role = core.roles.role(assignment.role) if assignment else None
                found.append(
                    {
                        **c.__dict__,
                        "principal_name": names.get(c.principal),
                        "role": role.name if role and roles else None,
                        **idle.shown(core.identities.unused(c.principal), c.id),
                    }
                )
            return found

        scope = f"principal:{principal}" if principal else None
        return perform(core, who, READ, run, scope=scope)

    @api.delete("/oauth/connections/{connection_id}")
    def end_connection(connection_id: str, who: CallerDep) -> dict[str, bool]:
        """End a connection: like revoking a token, it takes a credential away."""
        owner = core.oauth.connection_owner(connection_id) or "unknown"
        ended = perform(
            core,
            who,
            REVOKE,
            lambda: core.oauth.end_connection(connection_id),
            scope=f"principal:{owner}",
            detail=f"connection={connection_id}",
        )
        if not ended:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no open connection")
        return {"ended": True}
