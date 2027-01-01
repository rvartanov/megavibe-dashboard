"""Modules under ``/api/modules``. Everything that changes one is for a person, in a fresh browser
session from a strong sign-in; only turning one off and taking one from a connection go without."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from mvd.core import choices
from mvd.core.actions import Risk
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.oidc import service_scope
from mvd.core.permissions import GrantError
from mvd.core.roles import RoleError
from mvd.core.web import CallerDep, audit_refusal, bad_request, perform, person_strong, require
from mvd.core.web_oauth import issuer_of
from mvd.modules.manifest import Manifest, ManifestError
from mvd.modules.service import MANAGE, MAX_TOOLS, Service
from mvd.modules.store import Module, ModuleError, scope_of

T = TypeVar("T")
SEE = "core.service.read"
SERVICES = "core.service.manage"
ROLES = "core.role.manage"
AGENTS = "core.principal.read"


class Look(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: str = Field(min_length=1, max_length=300)


class Approve(BaseModel):
    """The yes: to the text with exactly this SHA-256, at this address."""

    model_config = ConfigDict(extra="forbid")

    address: str = Field(min_length=1, max_length=300)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    # Actions that count as riskier than the module says.
    raised: dict[str, Risk] = Field(default_factory=dict, max_length=250)
    # The role the module itself acts as, if it has one: it goes off and on with the module.
    role: str | None = Field(default=None, max_length=100)


class Chosen(BaseModel):
    model_config = ConfigDict(extra="forbid")

    places: list[str] = Field(max_length=choices.MAX_PLACES)


def _said(call: Callable[[], T]) -> T:
    try:
        return call()
    except ManifestError as exc:
        raise bad_request(ModuleError(f"the manifest is not right: {exc}")) from None
    except (ModuleError, GrantError, RoleError) as exc:
        raise bad_request(exc) from None


def router(core: Core) -> APIRouter:
    api = APIRouter()
    service = Service(core)
    modules = service.modules

    def person(request: Request, who: Principal, target: str, *, strong: bool = True) -> None:
        plain = not (who.assignment or who.restriction or who.via or who.standing or who.within)
        if who.kind is not Kind.PERSON or not plain:
            audit_refusal(core, who, MANAGE, target)
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                {"code": "person_only", "message": "this is for a person in the browser"},
            )
        if strong:
            person_strong(request, who, MANAGE, target)

    def reach(who: Principal, address: str) -> None:
        """Before anything is fetched. A new module or a new address takes the right on all of
        them; who manages one only gets to the address that one already has."""
        theirs = (scope_of(m.name) for m in modules.all() if m.address == address)
        if core.permissions.allowed(who, MANAGE) or not any(
            core.permissions.allowed(who, MANAGE, place) for place in theirs
        ):
            require(core, who, MANAGE)

    def this(who: Principal, manifest: Manifest) -> None:
        """That address can say it is another one by now. Only the refusal: a mode that asks
        first is for the change itself."""
        if not core.permissions.allowed(who, MANAGE, place := scope_of(manifest.name)):
            require(core, who, MANAGE, place)

    def one(name: str) -> Module:
        found = modules.get(name)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown module")
        return found

    def told(manifest: Manifest, module: Module | None) -> dict[str, Any]:
        whole = manifest.whole
        return {
            "name": manifest.name,
            "version": manifest.version,
            "sha256": manifest.digest,
            "actions": [
                {
                    "name": a.name,
                    "risk": (module.risk(a) if module is not None else a.risk).value,
                    "said": a.risk.value,
                    "label": a.label,
                    "text": a.text,
                    "input": a.input,
                }
                for a in manifest.actions
            ],
            "asks": {k: whole[k] for k in ("secrets", "search", "workspace", "wiki") if k in whole},
            "unknown": list(manifest.unknown),
        }

    def shown(module: Module) -> dict[str, Any]:
        role = core.roles.role(module.role) if module.role is not None else None
        return {
            **told(module.manifest, module),
            "address": module.address,
            "on": service.open(module),
            "disabled": module.disabled_at is not None,
            "role": role.name if role is not None else None,
            "approved_by": module.approved_by,
            "approved_at": module.approved_at,
        }

    @api.get("")
    def listed(who: CallerDep) -> list[dict[str, Any]]:
        return perform(core, who, SEE, lambda: [shown(m) for m in modules.all()])

    @api.post("/look")
    def look(body: Look, who: CallerDep, request: Request) -> dict[str, Any]:
        """What the module at this address says now. A newer version number is taken over;
        nothing else changes before a yes."""
        person(request, who, "look")
        address = _said(lambda: service.address(body.address))
        reach(who, address)
        manifest = _said(lambda: service.fetch(address))
        this(who, manifest)
        _said(lambda: service.check_new(manifest))
        now = modules.get(manifest.name)
        same = now is not None and now.address == address
        if (
            now is not None
            and same
            and now.digest != manifest.digest
            and now.manifest.same_but_version(manifest)
        ):
            old = now
            perform(
                core,
                who,
                MANAGE,
                lambda: modules.new_version(old, manifest),
                scope=scope_of(now.name),
                detail=f"version sha256={manifest.digest[:16]}",
            )
            now = one(now.name)
        raised = None
        if now is not None:
            raised = {k: v.value for k, v in now.raised.items()}
        return {
            **told(manifest, None),
            "address": address,
            "known": now is not None,
            "changed": now is not None and not (same and now.digest == manifest.digest),
            "before": told(now.manifest, now) if now is not None else None,
            "raised": raised or {},
        }

    @api.post("", status_code=201)
    def approve(body: Approve, who: CallerDep, request: Request) -> dict[str, Any]:
        person(request, who, "approve")
        address = _said(lambda: service.address(body.address))
        reach(who, address)
        manifest = _said(lambda: service.fetch(address))
        this(who, manifest)
        if manifest.digest != body.sha256:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {"code": "module_changed", "message": "the module says something else now: look"},
            )
        # Its address gets who calls it, and turning the module off turns the service off.
        require(core, who, SERVICES, service_scope(manifest.name))
        role = core.roles.role_by_name(body.role) if body.role else None
        if body.role and role is None:
            raise bad_request(ModuleError("unknown role"))
        if role is not None:
            # Turning the module off turns this role off.
            require(core, who, ROLES, f"role:{role.id}")
        issuer = issuer_of(core, request)
        if issuer is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "sign-in is not set up for this address")

        def run() -> Module:
            service.check_new(manifest)
            modules.approve(
                manifest,
                address=address,
                issuer=issuer,
                raised=service.raised(manifest, body.raised),
                role=role.id if role is not None else None,
                by=who.name,
            )
            return one(manifest.name)

        made = perform(
            core,
            who,
            MANAGE,
            lambda: _said(run),
            scope=scope_of(manifest.name),
            detail=f"approve sha256={manifest.digest[:16]} address={address}"
            f" role={role.id if role is not None else '-'}",
            outcome_detail=lambda m: f"raised={len(m.raised)}",
        )
        return shown(made)

    @api.post("/{name}/disable")
    def disable(name: str, who: CallerDep, request: Request) -> dict[str, Any]:
        person(request, who, f"disable {name}", strong=False)
        role_too = perform(
            core,
            who,
            MANAGE,
            lambda: service.turn(one(name), False, by=who),
            scope=scope_of(name),
            detail="disable",
            outcome_detail=lambda off: "" if off else "its role stays on",
        )
        return {**shown(one(name)), "role_off": role_too}

    @api.post("/{name}/enable")
    def enable(name: str, who: CallerDep, request: Request) -> dict[str, Any]:
        person(request, who, f"enable {name}")
        # Its sign-in and its role come back too, so that takes those rights as well.
        require(core, who, SERVICES, service_scope(name))
        if (role := one(name).role) is not None:
            require(core, who, ROLES, f"role:{role}")
        perform(
            core,
            who,
            MANAGE,
            lambda: _said(lambda: service.turn(one(name), True, by=who)),
            scope=scope_of(name),
            detail="enable",
        )
        return shown(one(name))

    @api.delete("/{name}")
    def remove(name: str, who: CallerDep, request: Request) -> dict[str, int]:
        person(request, who, f"remove {name}")
        gone = perform(
            core,
            who,
            MANAGE,
            lambda: service.remove(one(name), by=who),
            scope=scope_of(name),
            detail="remove",
            outcome_detail=lambda n: f"rights={n}",
        )
        return {"rights_ended": gone}

    # -- which connection sees what ---------------------------------------

    def connections(principal: str) -> set[str]:
        keys = {str(k["id"]) for k in core.identities.tokens(principal)}
        return keys | {c.id for c in core.oauth.connections(principal, ended=True)}

    @api.get("/choices/{principal}")
    def chosen(principal: str, who: CallerDep) -> dict[str, list[str]]:
        """What each connection of this agent was given to see; only those with something."""

        def run() -> dict[str, list[str]]:
            found = {c: sorted(choices.modules_of(core.store, c)) for c in connections(principal)}
            return {c: places for c, places in found.items() if places}

        return perform(core, who, AGENTS, run, scope=f"principal:{principal}")

    @api.put("/choices/{principal}/{connection}")
    def choose(
        principal: str, connection: str, body: Chosen, who: CallerDep, request: Request
    ) -> dict[str, list[str]]:
        """Exactly these modules or actions from the next call on. It gives no right."""
        wanted = frozenset(body.places)
        before = choices.modules_of(core.store, connection)
        new = wanted - before
        person(request, who, f"choose {connection}", strong=bool(new))
        if connection not in connections(principal):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown connection")
        owner = core.identities.present(principal)
        if new:
            there_are(service, new)
            if owner is None or owner.kind is not Kind.AGENT:
                raise _only_agents()
            not_too_many(service, wanted)
        for place in sorted(wanted ^ before):
            require(core, who, MANAGE, place)

        def run() -> None:
            with core.store.unit() as conn:
                choices.put_modules(conn, connection, wanted)
                for old in core.identities.replaced_by(connection):  # it can work a day longer
                    had = choices.modules_of(core.store, old)
                    choices.put_modules(conn, old, choices.common(had, wanted) or ())
                for place in changed[1:]:
                    core.audit.append(who.actor, MANAGE, f"{place} {said(place)}", "ok")

        def said(place: str) -> str:
            return f"{'choose' if place in new else 'unchoose'} connection={connection}"

        changed = sorted(wanted ^ before)
        if changed:  # one entry for each, in one step
            perform(core, who, MANAGE, run, scope=changed[0], detail=said(changed[0]))
        return {"places": sorted(wanted)}

    return api


def there_are(service: Service, wanted: frozenset[str]) -> None:
    modules = service.modules.all()
    there = {scope_of(m.name) for m in modules}
    there |= {scope_of(m.name, a.name) for m in modules for a in m.manifest.actions}
    if not wanted <= there:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown module or action")


def not_too_many(service: Service, wanted: frozenset[str]) -> None:
    if service.count(wanted) > MAX_TOOLS:
        raise bad_request(ModuleError(f"a connection shows at most {MAX_TOOLS} tools of modules"))


def sees(core: Core, who: Principal, wanted: frozenset[str]) -> Callable[[str], None]:
    """The same choice as on the page of an agent, for a connection that is being made. The route
    that connects asked for a person with a strong sign-in."""
    service = Service(core)
    there_are(service, wanted)
    not_too_many(service, wanted)
    for place in sorted(wanted):
        require(core, who, MANAGE, place)

    def choose(connection: str) -> None:
        with core.store.unit() as conn:
            choices.put_modules(conn, connection, wanted)
        for place in sorted(wanted):
            core.audit.append(who.actor, MANAGE, f"{place} choose connection={connection}", "ok")

    return choose


def _only_agents() -> HTTPException:
    return bad_request(ModuleError("modules are for agents only, for now"))
