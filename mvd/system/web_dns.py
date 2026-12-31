"""DNS in MVD (ADR 0006 decision 6, ADR 0008): an overview for people, changes by the Concierge.

The page only reads:

- ``GET /api/system/dns``: every record of the zones (``system.dns.read``).
- ``GET /api/system/dns/managed``: the records MVD manages and their revision.

There is no DNS editor. A record changes when someone asks the Concierge, which uses the MCP
tools below:

- ``dns_records``: the zones as the provider has them, and the managed records with their
  revision (``system.dns.read``).
- ``dns_change_preview``: what a change does to the zone now, with a ``plan_id``
  (``system.dns.manage``; a public change also needs ``system.dns.publish``).
- ``dns_change_apply``: the previewed change, written, read back and audited. The rights, the
  approval and the revision are settled first in one transaction, then the provider is asked
  with none open, then the outcome is recorded. A public change
  is recorded under ``system.dns.publish`` with the stricter mode of both actions (a risky
  action: it waits for a person's approval) and must be acknowledged
  (``acknowledge_public``). Audit entries carry counts and the revision, never names or
  addresses.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import Any

from fastapi import APIRouter

from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.permissions import Mode, strictest
from mvd.core.tools import Tool, ToolError
from mvd.core.web import CallerDep, perform
from mvd.system import actions
from mvd.system.dns import Dns, SharedDns
from mvd.system.dns_changes import TTLS, TYPES, Change, DnsChanges, change_from
from mvd.system.errors import StateError

Errors = Callable[[], AbstractContextManager[None]]

_RECORD = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 253},
        "type": {"type": "string", "enum": list(TYPES)},
        "content": {"type": "string", "minLength": 1, "maxLength": 1024},
        "ttl": {"type": "integer", "enum": list(TTLS)},
    },
    "required": ["name", "type", "content"],
    "additionalProperties": False,
}
_CHANGE = {
    "action": {"type": "string", "enum": ["add", "remove", "replace"]},
    "zone": {"type": "string", "minLength": 1, "maxLength": 253},
    "record": _RECORD,
    "old": _RECORD,
    "revision": {"type": "integer", "minimum": 0},
}


def _changes(core: Core, reader: Dns) -> DnsChanges:
    if reader.problem is not None:
        raise reader.problem
    if reader.client is None:
        raise StateError("dns_not_configured")
    return DnsChanges(core.store, reader.client)


def routes(api: APIRouter, core: Core, errors: Errors, shared: SharedDns) -> None:
    @api.get("/dns")
    def read_dns(who: CallerDep, fresh: bool = False) -> dict[str, Any]:
        """Every record of the zones at the provider, each marked public or private."""
        with errors():
            reader = shared.get(core)
            return perform(core, who, actions.DNS_READ, lambda: reader.read(fresh=fresh))

    @api.get("/dns/managed")
    def read_managed(who: CallerDep) -> dict[str, Any]:
        with errors():
            reader = shared.get(core)
            if reader.client is None:
                return perform(core, who, actions.DNS_READ, lambda: {"revision": 0, "zones": {}})
            flow = _changes(core, reader)
            return perform(core, who, actions.DNS_READ, flow.managed_json)


def _parsed(args: Mapping[str, Any]) -> tuple[Change, int]:
    revision = args.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
        raise ToolError("revision is the managed records' revision from the preview")
    values = {k: args[k] for k in ("action", "zone", "record", "old") if k in args}
    return change_from(values), revision


def tools(core: Core, errors: Errors, shared: SharedDns) -> list[Tool]:
    def refuse_unless(who: Principal, action: str) -> None:
        if not core.permissions.allowed(who, action):
            # Refused and audited before the provider is asked anything.
            perform(core, who, action, lambda: None)

    def records(who: Principal, args: Mapping[str, Any]) -> dict[str, Any]:
        fresh = args.get("fresh") is True
        with errors():
            reader = shared.get(core)

            def run() -> dict[str, Any]:
                found = dict(reader.read(fresh=fresh))
                if reader.client is not None:
                    # The managed records and their revision, which a change must name.
                    found["managed"] = _changes(core, reader).managed_json()
                return found

            return perform(core, who, actions.DNS_READ, run)

    def preview(who: Principal, args: Mapping[str, Any]) -> dict[str, Any]:
        with errors():
            refuse_unless(who, actions.DNS_MANAGE)
            change, revision = _parsed(args)
            found = _changes(core, shared.get(core)).plan(change, revision)
            if found["public"]:
                refuse_unless(who, actions.DNS_PUBLISH)
            return found

    def apply(who: Principal, args: Mapping[str, Any]) -> dict[str, Any]:
        plan_id = args.get("plan_id")
        if not isinstance(plan_id, str) or not 1 <= len(plan_id) <= 64:
            raise ToolError("plan_id is the plan_id of the preview")
        with errors():
            refuse_unless(who, actions.DNS_MANAGE)
            reader = shared.get(core)
            flow = _changes(core, reader)
            change, revision = _parsed(args)
            with flow.lock():
                return _applied(who, args, reader, flow, change, revision, plan_id)

    def _applied(
        who: Principal,
        args: Mapping[str, Any],
        reader: Dns,
        flow: DnsChanges,
        change: Change,
        revision: int,
        plan_id: str,
    ) -> dict[str, Any]:
        found = flow.plan(change, revision)
        action, floor = actions.DNS_MANAGE, Mode.FREE
        if found["public"]:
            if args.get("acknowledge_public") is not True:
                raise StateError("dns_plan_changed", "acknowledge_public")
            # One change, one decision: recorded under publish with the stricter mode of
            # both, so one approval by someone who holds publish covers it.
            action = actions.DNS_PUBLISH
            refuse_unless(who, action)
            modes = (core.permissions.mode(who, m) for m in (actions.DNS_MANAGE, action))
            floor = strictest([m for m in modes if m is not None])
        if found["plan_id"] != plan_id:  # before an approval is asked or used for it
            raise StateError("dns_plan_changed", "the zone changed since the preview")
        # Step 1, one transaction: the rights, the approval (used up), the revision (taken) and
        # the audit entry. A crash after this leaves "started" without an outcome.
        perform(
            core,
            who,
            action,
            lambda: flow.claim(revision),
            at_least=floor,
            detail=(
                f"dns revision={revision} add={len(found['add'])}"
                f" remove={len(found['remove'])} take-over={len(found['take_over'])}"
                f" forget={len(found['forget'])} started"
            ),
        )
        target = f"system dns revision={revision + 1}"
        try:
            # Step 2, outside any transaction: the provider, which may take long.
            done = flow.carry_out(change, revision, plan_id)
            # Step 3, one transaction: the result with its audit entry. No second check of the
            # rights: what happened is recorded, also when a right was withdrawn meanwhile.
            with core.store.unit():
                flow.record(change, done, who.actor)
                complete = done.result["complete"]
                core.audit.append(
                    who.actor,
                    action,
                    f"{target} complete={complete}".lower() + (" unknown" if done.unknown else ""),
                    "ok" if complete else "failed",
                )
        except StateError as exc:  # before anything was written
            core.audit.append(who.actor, action, f"{target} {exc.code}", "failed")
            raise
        except Exception:
            core.audit.append(who.actor, action, f"{target} unknown", "failed")
            raise
        finally:
            reader.forget()
        if done.unknown:
            raise StateError("dns_outcome_unknown")
        if not done.result["complete"]:
            raise StateError("dns_apply_incomplete")
        return done.result

    return [
        Tool(
            "dns_records",
            "Every DNS record of the estate's zones, each marked public or private, and the"
            " records MVD manages with their revision (a change names that revision).",
            records,
            action=actions.DNS_READ,
            schema={
                "type": "object",
                "properties": {"fresh": {"type": "boolean"}},
                "additionalProperties": False,
            },
        ),
        Tool(
            "dns_change_preview",
            "Preview a DNS change someone asked for: add, remove or replace one record MVD"
            " manages. Answers what will be added, removed and taken over, whether it is"
            " public, and a plan_id for dns_change_apply. Changes nothing.",
            preview,
            action=actions.DNS_MANAGE,
            schema={
                "type": "object",
                "properties": _CHANGE,
                "required": ["action", "zone", "revision"],
                "additionalProperties": False,
            },
        ),
        Tool(
            "dns_change_apply",
            "Apply a previewed DNS change with its plan_id; a public change needs"
            " acknowledge_public and a person's approval. Reads the zone back and reports"
            " whether the change is complete.",
            apply,
            action=actions.DNS_MANAGE,
            read_only=False,
            schema={
                "type": "object",
                "properties": {
                    **_CHANGE,
                    "plan_id": {"type": "string", "minLength": 1, "maxLength": 64},
                    "acknowledge_public": {"type": "boolean"},
                },
                "required": ["action", "zone", "revision", "plan_id"],
                "additionalProperties": False,
            },
        ),
    ]
