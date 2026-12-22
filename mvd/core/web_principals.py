"""The people and agents API under ``/api/core/principals`` (design plan step 7): who there
is with their roles and when they were last seen, one of them in detail, the OAuth
connections of the agents, and a one-time sign-in link for another person.

A sign-in link signs its reader in as that person, so making one for someone else is as far
as a maintainer can go for another account. It is recovery, with these limits: a person in a
fresh browser session of a strong sign-in, holding ``core.principal.link`` and every right the
other person has (nobody gains rights through it); the link works once, for a short time; it
is audited, and the other person gets the same notice as for a change to their sign-in.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, status

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.sessions import LINK_MINUTES, SessionError
from mvd.core.web import (
    LINK_FOR,
    BrowserDep,
    CallerDep,
    _principal_json,
    method_notice,
    perform,
)
from mvd.core.web_settings import strong_session

READ = "core.principal.read"
REVOKE = "core.token.revoke"


def _view(core: Core, p: Principal, times: dict[str, tuple[str, str | None]]) -> dict[str, Any]:
    created, seen = times.get(p.id, (None, None))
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
            }
            for a, role in core.roles.live_roles(p)
        ],
    }


def routes(api: APIRouter, core: Core) -> None:
    def target_of(principal_id: str) -> Principal:
        """The principal a route acts on; 404 only after the permission check."""
        found = core.identities.get(principal_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown principal")
        return found

    @api.get("/principals")
    def principals(who: CallerDep) -> list[dict[str, Any]]:
        def run() -> list[dict[str, Any]]:
            times = core.identities.times()
            return [_view(core, p, times) for p in core.identities.all()]

        return perform(core, who, READ, run)

    @api.get("/principals/{principal_id}")
    def principal(principal_id: str, who: CallerDep) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            target = target_of(principal_id)
            maker = core.identities.created_by(target.id)
            named = core.identities.get(maker) if maker else None
            answer = {
                **_view(core, target, core.identities.times()),
                "created_by": named.name if named else None,
            }
            if target.kind is Kind.PERSON:
                answer["methods"] = core.credentials.methods(target.id)
            return answer

        return perform(core, who, READ, run, scope=f"principal:{principal_id}")

    @api.post("/principals/{principal_id}/link", status_code=201)
    def sign_in_link(
        principal_id: str, who: BrowserDep, request: Request, background: BackgroundTasks
    ) -> dict[str, Any]:
        """A one-time sign-in link for another person, shown once."""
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
            try:
                return core.sessions.new_link(target.id)
            except SessionError as exc:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None

        secret = perform(core, who, LINK_FOR, run, scope=f"principal:{principal_id}")
        method_notice(core, target_of(principal_id), "core.session.link", background)
        # In the fragment: it never reaches a server log or a Referer header.
        return {"path": f"/#link={secret}", "minutes": LINK_MINUTES}

    @api.get("/oauth/connections")
    def connections(who: CallerDep, principal: str | None = None) -> list[dict[str, Any]]:
        """The AI services a person connected with their own sign-in, never a token."""

        def run() -> list[dict[str, Any]]:
            names = {p.id: p.name for p in core.identities.all()}
            found = []
            for c in core.oauth.connections(principal):
                assignment = core.roles.assignment(c.assignment)
                role = core.roles.role(assignment.role) if assignment else None
                found.append(
                    {
                        **c.__dict__,
                        "principal_name": names.get(c.principal),
                        "role": role.name if role else None,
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
