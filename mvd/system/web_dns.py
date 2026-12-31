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
- ``dns_change_apply``: the previewed change, written, read back and audited. The zone is read
  once more, the rights, the approval and the revision are settled in one transaction, then the
  provider is asked with none open, then the outcome is recorded. A public change
  is recorded under ``system.dns.publish`` with the stricter mode of both actions (a risky
  action: it waits for a person's approval) and must be acknowledged
  (``acknowledge_public``). Audit entries carry counts and the revision, never names or
  addresses.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import Any

from fastapi import APIRouter

from mvd.core.context import Core, Forbidden
from mvd.core.identity import Principal
from mvd.core.mcp import credential_still_valid
from mvd.core.permissions import Mode, strictest
from mvd.core.tools import Tool, ToolError
from mvd.core.web import CallerDep, perform
from mvd.system import actions
from mvd.system.dns import Dns, SharedDns
from mvd.system.dns_changes import TTLS, TYPES, Change, DnsChanges, Done, Plan, change_from
from mvd.system.errors import StateError

log = logging.getLogger(__name__)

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


def _still_has_access(core: Core, who: Principal) -> bool:
    """Whether the caller's credential still signs in, and everyone it acts for or within is
    still active. An agent that carries out a person's instruction (``via``) is the one that
    signed in, or the role in ``within``."""
    if not credential_still_valid():
        return False
    asked: Principal | None = who
    while asked is not None:
        found = core.identities.get(asked.id)
        if found is None or not found.active:
            return False
        asked = asked.within
    return True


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
                action, plan = _claimed(who, args, flow, change, revision, plan_id)
                done = _carried_out(who, action, flow, change, plan)
            # After the lock: it waits for a read of the zones that is still going.
            reader.forget()
            if done is None or done.unknown:
                raise StateError("dns_outcome_unknown")
            if not done.result["complete"]:
                raise StateError("dns_apply_incomplete")
            return done.result

    def _claimed(
        who: Principal,
        args: Mapping[str, Any],
        flow: DnsChanges,
        change: Change,
        revision: int,
        plan_id: str,
    ) -> tuple[str, Plan]:
        """Step 1: settle everything about the change before the provider is asked to make it.
        Whatever this raises, nothing was changed and the approval still counts."""
        # The last thing before the claim, so that the zone is as fresh as it can be.
        plan = flow.planned(change, revision)
        found = plan.shown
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

        def claim() -> None:
            # Reading the zone took time, and ``who`` is from before it.
            if not _still_has_access(core, who):
                raise Forbidden(action, None)
            flow.claim(revision)

        # One transaction: the rights, the approval (used up), the revision (taken) and the
        # audit entry. A crash after this leaves "started" without an outcome.
        perform(
            core,
            who,
            action,
            claim,
            at_least=floor,
            detail=(
                f"dns revision={revision} add={len(found['add'])}"
                f" remove={len(found['remove'])} take-over={len(found['take_over'])}"
                f" forget={len(found['forget'])} started"
            ),
        )
        return action, plan

    def _carried_out(
        who: Principal, action: str, flow: DnsChanges, change: Change, plan: Plan
    ) -> Done | None:
        """Steps 2 and 3: the change at the provider and its record; None when MVD failed on
        the way, so that nobody can say what came of it."""
        target = f"system dns revision={plan.shown['revision'] + 1}"
        try:
            # Outside any transaction: the provider may take long.
            done = flow.carry_out(change, plan)
            # One transaction: the result with its audit entry. No second check of the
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
            return done
        except Exception as exc:  # noqa: BLE001 (the change may be made: the caller has to know)
            log.error("a DNS change was not finished: %s", type(exc).__name__)
        try:
            core.audit.append(who.actor, action, f"{target} unknown", "failed")
        except Exception as exc:  # noqa: BLE001 (it can fail for the same reason)
            log.error("the unknown DNS change could not be audited: %s", type(exc).__name__)
        return None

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
