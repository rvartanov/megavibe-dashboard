"""Choosing what a connection sees of MVD itself (ADR 0027 decisions 33 and 34).

A connection is a key, a secret address or the sign-in of an app. The choice makes narrower and
gives no right, so it is made by the rule for that way in, like its end: whoever may give it may
make it smaller, and wider only as far as they may give it now. A person does it, in a strong
sign-in; an agent never does. Modules are chosen by their own rule (:mod:`mvd.modules`).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from mvd.core import choices
from mvd.core.agent_tokens import role_scope
from mvd.core.connecting import Places, checked, said, way_in_mode
from mvd.core.context import Core
from mvd.core.identity import MACHINE, Kind, Principal
from mvd.core.mcp import ALWAYS, tools_of
from mvd.core.oidc import service_scope
from mvd.core.permissions import GrantError, Mode
from mvd.core.roles import RoleError
from mvd.core.web import BrowserDep, CallerDep, bad_request, perform, person_strong

READ = "core.principal.read"
ROLES = "core.role.read"
ISSUE = "core.token.issue"
GIVE = "core.role.manage"


class Choice(BaseModel):
    places: Places


def wider(before: frozenset[str] | None, after: frozenset[str] | None) -> bool:
    if before is None:
        return False
    return after is None or any(not choices.chosen(before, place) for place in after)


def routes(api: APIRouter, core: Core) -> None:
    @api.get("/choices")
    def parts(who: CallerDep) -> dict[str, Any]:
        """What there is to choose: the parts of MVD with their tools, each with the actions that
        show it, and the services and roles a connection can get a proof for."""

        def run() -> dict[str, Any]:
            labels = {d.name: d.label for d in core.domains}
            found: dict[str, list[dict[str, Any]]] = {}
            for tool in tools_of(core).values():
                part = tool.place.partition("/")[0]
                if tool.name in ALWAYS or not part.startswith("part:"):
                    continue
                actions = [a for a in (tool.action, *tool.also) if a is not None]
                found.setdefault(part, []).append(
                    {
                        "place": tool.place,
                        "name": tool.name,
                        "read_only": tool.read_only,
                        "actions": actions,
                    }
                )
            return {
                "parts": [
                    {"place": part, "label": labels.get(part.partition(":")[2], part), "tools": t}
                    for part, t in found.items()
                ],
                "services": [
                    {"place": service_scope(s.name), "name": s.name} for s in core.oidc.services()
                ],
                "roles": [
                    {"place": role_scope(r.name), "name": r.name}
                    for r in core.roles.roles()
                    if r.active
                ],
            }

        return perform(core, who, ROLES, run)

    @api.get("/principals/{principal_id}/choices")
    def chosen(principal_id: str, who: CallerDep) -> dict[str, list[str]]:
        """What each connection of this agent sees, of those that somebody chose for."""

        def run() -> dict[str, list[str]]:
            ids = [str(t["id"]) for t in core.identities.tokens(principal_id)]
            ids += [c.id for c in core.oauth.connections(principal_id, ended=True)]
            found = {i: choices.own_of(core.store, i) for i in ids}
            return {i: sorted(places) for i, places in found.items() if places is not None}

        return perform(core, who, READ, run, scope=f"principal:{principal_id}")

    def choose(
        connection: str,
        who: Principal,
        target: Principal | None,
        body: Choice,
        *,
        whole: bool,
        via: str | None,
    ) -> dict[str, Any]:
        before = choices.own_of(core.store, connection)
        now = f"connection={connection} "
        if target is None:

            def unknown() -> None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown connection")

            perform(core, who, GIVE, unknown, detail=now.strip())
            raise AssertionError("unreachable")
        action, scope, strict = ISSUE, f"principal:{target.id}", Mode.FREE
        given: str | None = scope
        if not whole:
            action, (given, strict) = GIVE, way_in_mode(core, who, target, now.strip())

        def run() -> frozenset[str] | None:
            if (
                target.kind is not Kind.AGENT
                or target.name.startswith(MACHINE)
                or (via is not None and core.passkeys.owns_token(connection))
            ):
                raise HTTPException(
                    status.HTTP_409_CONFLICT, "only what an agent sees is chosen here"
                )
            # Once more, now that nobody else writes.
            was = choices.own_of(core.store, connection)
            after = checked(core, body.places, was)
            try:
                if wider(was, after):
                    core.roles.check_way_in(target, by=who, whole=whole)
                    if via == "url":
                        core.permissions.check_address(target.id)
            except (GrantError, RoleError) as exc:
                raise bad_request(exc) from None
            with core.store.unit() as conn:
                choices.put_own(conn, connection, after)
                # A key it took the place of can work for another day: what was taken away here
                # is gone there too, and it gets nothing.
                for old in core.identities.replaced_by(connection):
                    both = choices.common(choices.own_of(core.store, old), after)
                    choices.put_own(conn, old, both)
            return after

        asked = None if body.places is None else frozenset(body.places)
        after = perform(
            core,
            who,
            action,
            run,
            scope=given,
            detail=f"{now}{said(asked)} before={'all' if before is None else len(before)}",
            at_least=strict,
        )
        return {"places": None if after is None else sorted(after)}

    @api.put("/tokens/{token_id}/choice")
    def of_key(token_id: str, body: Choice, who: BrowserDep, request: Request) -> dict[str, Any]:
        """Exactly these parts of MVD for a key or a secret address, from its next call on. It
        then works only over MCP: the API would be a way around the choice."""
        person_strong(request, who, ISSUE, f"choice token={token_id}")
        owner = core.identities.token_owner(token_id)
        return choose(
            token_id,
            who,
            core.identities.present(owner) if owner else None,
            body,
            whole=core.identities.token_assignment(token_id) is None,
            via=core.identities.token_via(token_id) if owner else None,
        )

    @api.put("/oauth/connections/{connection_id}/choice")
    def of_app(
        connection_id: str, body: Choice, who: BrowserDep, request: Request
    ) -> dict[str, Any]:
        """As :func:`of_key`, for the sign-in of an app."""
        person_strong(request, who, GIVE, f"choice connection={connection_id}")
        owner = core.oauth.connection_owner(connection_id)
        return choose(
            connection_id,
            who,
            core.identities.present(owner) if owner else None,
            body,
            whole=False,
            via=None,
        )
