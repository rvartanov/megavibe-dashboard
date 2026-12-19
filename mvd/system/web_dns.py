"""DNS under ``/api/system/dns`` (ADR 0006 decision 6): read, and change managed records.

- ``GET /dns``: every record of the zones (``system.dns.read``).
- ``GET /dns/managed``: the records MVD manages and their revision (``system.dns.read``).
- ``POST /dns/preview``: what a change does to the zone now, with a ``plan_id``
  (``system.dns.manage``; a public change also needs ``system.dns.publish``).
- ``POST /dns/apply``: the previewed change, written, read back and audited. A public change
  is recorded under ``system.dns.publish`` with the stricter mode of both actions, and must be
  acknowledged (``acknowledge_public``), as for routes. Audit entries carry counts and the
  revision, never names or addresses.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.permissions import Mode, strictest
from mvd.core.web import CallerDep, perform
from mvd.system import actions
from mvd.system.dns import Dns
from mvd.system.dns_changes import DnsChanges, change_from
from mvd.system.errors import StateError


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RecordBody(Strict):
    name: str = Field(min_length=1, max_length=253)
    type: str = Field(min_length=1, max_length=8)
    content: str = Field(min_length=1, max_length=1024)
    ttl: StrictInt = 300


class DnsChange(Strict):
    action: Literal["add", "remove", "replace"]
    zone: str = Field(min_length=1, max_length=253)
    record: RecordBody | None = None
    old: RecordBody | None = None
    revision: StrictInt = Field(ge=0)


class DnsApply(DnsChange):
    plan_id: str = Field(min_length=1, max_length=64)
    acknowledge_public: bool = False


def routes(
    api: APIRouter,
    core: Core,
    errors: Callable[[], AbstractContextManager[None]],
    reader: Dns,
) -> None:
    def changes() -> DnsChanges:
        if reader.problem is not None:
            raise reader.problem
        if reader.client is None:
            raise StateError("dns_not_configured")
        return DnsChanges(core.store, reader.client)

    def parsed(body: DnsChange) -> Any:
        return change_from(body.model_dump(exclude={"revision", "plan_id", "acknowledge_public"}))

    @api.get("/dns")
    def read_dns(who: CallerDep, fresh: bool = False) -> dict[str, Any]:
        """Every record of the zones at the provider, each marked public or private."""
        with errors():
            return perform(core, who, actions.DNS_READ, lambda: reader.read(fresh=fresh))

    @api.get("/dns/managed")
    def read_managed(who: CallerDep) -> dict[str, Any]:
        with errors():
            if reader.client is None:
                return perform(core, who, actions.DNS_READ, lambda: {"revision": 0, "zones": {}})
            return perform(core, who, actions.DNS_READ, lambda: changes().managed_json())

    def refuse_unless(who: Principal, action: str) -> None:
        if not core.permissions.allowed(who, action):
            # Refused and audited before the provider is asked anything.
            perform(core, who, action, lambda: None)

    @api.post("/dns/preview")
    def preview(body: DnsChange, who: CallerDep) -> dict[str, Any]:
        with errors():
            refuse_unless(who, actions.DNS_MANAGE)
            found = changes().plan(parsed(body), body.revision)
            if found["public"]:
                refuse_unless(who, actions.DNS_PUBLISH)
            return found

    @api.post("/dns/apply")
    def apply(body: DnsApply, who: CallerDep) -> dict[str, Any]:
        with errors():
            refuse_unless(who, actions.DNS_MANAGE)
            flow = changes()
            change = parsed(body)
            found = flow.plan(change, body.revision)
            action, floor = actions.DNS_MANAGE, Mode.FREE
            if found["public"]:
                if not body.acknowledge_public:
                    raise StateError("dns_plan_changed", "acknowledge_public")
                # One change, one decision: recorded under publish with the stricter mode of
                # both, so one approval by someone who holds publish covers it.
                action = actions.DNS_PUBLISH
                modes = (core.permissions.mode(who, m) for m in (actions.DNS_MANAGE, action))
                floor = strictest([m for m in modes if m is not None])
            done = perform(
                core,
                who,
                action,
                lambda: flow.apply(change, body.revision, body.plan_id, who.actor),
                at_least=floor,
                detail=(
                    f"dns revision={body.revision} add={len(found['add'])}"
                    f" remove={len(found['remove'])} take-over={len(found['take_over'])}"
                    f" forget={len(found['forget'])}"
                ),
                outcome_detail=lambda r: (
                    f"revision={r['revision']} complete={r['complete']}".lower()
                ),
            )
            reader.forget()
            if not done["complete"]:
                core.audit.append(
                    who.actor,
                    action,
                    f"system dns revision={done['revision']} incomplete",
                    "failed",
                )
                raise StateError("dns_apply_incomplete")
            return done
