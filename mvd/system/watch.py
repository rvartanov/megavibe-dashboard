"""What the system domain tells whoever watches the estate (ADR 0009 decision 2).

``mvd system watch`` runs from a timer. For every enrolled machine it publishes whether the
agent has gone silent or is back, and for every certificate in the agent's last report whether
it expires soon or not. For every machine's agent it publishes whether its token runs out within a
week (issue #101), for everybody else what stops soon (:mod:`mvd.core.ending`), so nobody has to
look at ends, and for every order to a machine that it never came back (ADR 0016). The Concierge's
cases follow these events; publishing the same state again changes nothing there.
No secrets and no report text beyond host names and dates.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from mvd.core import ending
from mvd.core.context import Core
from mvd.core.identity import MACHINE, Kind
from mvd.core.settings import TIMEZONE
from mvd.system.certificates import when
from mvd.system.inventory import Inventory
from mvd.system.orders import Orders
from mvd.system.runtime import expiry_state

ACTOR = "operator:cli"
SILENT_AFTER = timedelta(minutes=15)
TOKEN_WITHIN = timedelta(days=7)
MAX_SITES = 500  # what an agent sends at most
# An agent halves the lists of a report over 240 KiB until it fits, without saying so. What is
# left is then still far larger than this, so a smaller report is whole.
WHOLE_REPORT = 64 * 1024


def _hosts(report: dict[str, Any]) -> list[str]:
    """Every host name in a report. Empty when no certificate was read: the web server was away
    then, or the report is of another shape, and that says nothing about which names are gone.
    Nor does a full list: an agent sends the first 500 names only."""
    certificates = report.get("certificates") or []
    sites = (report.get("caddy") or {}).get("sites") or []
    if not certificates or len(sites) >= MAX_SITES:
        return []
    return sorted(
        {str(x["host"]) for x in [*certificates, *sites] if isinstance(x, dict) and "host" in x}
    )


def _failed_revision(reason: str) -> int | None:
    """``revision 7 failed``, as :meth:`MachineRoutes.applied` writes it."""
    number = reason.removeprefix("revision ").partition(" ")[0]
    return int(number) if number.isdigit() else None


def watch(core: Core, now: datetime | None = None) -> dict[str, int]:
    """Publish the machine and certificate events; how many of each kind went out."""
    now = now or datetime.now(UTC)
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT name, last_seen, report, away_days FROM system_machine"
            " WHERE enrolled_at IS NOT NULL ORDER BY name"
        ).fetchall()
    counts = {"machines": 0, "silent": 0, "expiring": 0}
    hosts: dict[str, list[str]] = {}
    for name, last_seen, body, away_days in rows:
        counts["machines"] += 1
        seen = when(last_seen)
        # A machine that may be away (a laptop that sleeps) is only told after that many days.
        if seen is None or now - seen > max(SILENT_AFTER, timedelta(days=away_days)):
            counts["silent"] += 1
            core.events.publish(
                "system.machine.silent", ACTOR, {"machine": name, "last_seen": last_seen}
            )
        elif now - seen <= SILENT_AFTER:  # allowed to be away is not the same as back
            core.events.publish("system.machine.back", ACTOR, {"machine": name})
        try:
            report: dict[str, Any] = json.loads(body) if body else {}
        except ValueError:
            report = {}
        served = _hosts(report) if body and len(body) < WHOLE_REPORT else []
        if served:
            hosts[name] = served
        for cert in report.get("certificates") or []:
            if not isinstance(cert, dict) or not isinstance(cert.get("host"), str):
                continue
            after = when(cert.get("not_after"))
            data = {"machine": name, "host": cert["host"]}
            starts = when(cert.get("not_before"))  # not sent by an older agent
            # Also of a certificate that did not verify: an expired one never does.
            if after is not None and expiry_state(after, now, starts) != "valid":
                counts["expiring"] += 1
                days = max(0, (after - now).days)
                core.events.publish(
                    "system.certificate.expiring",
                    ACTOR,
                    {**data, "not_after": after.isoformat(), "days": days},
                )
            elif after is not None:
                core.events.publish("system.certificate.renewed", ACTOR, data)
    # What is left, for whoever still waits for a machine or a host name that is gone.
    with core.store.reading() as conn:
        known = [str(r[0]) for r in conn.execute("SELECT name FROM system_machine").fetchall()]
        rows = conn.execute(
            "SELECT name, paused_reason, apply_error, applied_revision FROM system_machine"
            " ORDER BY name"
        ).fetchall()
    routes = []
    for name, reason, error, applied in rows:
        failed = _failed_revision(reason) if reason else None
        # Not any more once the machine has that revision, or a newer one, after all.
        paused = failed is not None and (applied is None or failed > applied)
        revision = failed if paused else applied
        routes.append({"machine": name, "paused": paused, "revision": revision, "code": error})
    seen_before = Inventory(core)
    left = {name: seen_before.left(name) for name in known}
    nothing_new = {
        topic: [name for name in known if not left[name][topic]]
        for topic in ("inventory", "errors")
    }
    # Also how things stand now, for whoever missed the one time it was told.
    core.events.publish(
        "system.machines.checked",
        ACTOR,
        {"machines": known, "hosts": hosts, "routes": routes, **nothing_new},
    )
    # Orders for machines (ADR 0016): end what nobody fetched, tell what never came back.
    held = Orders(core, now=lambda: now)
    held.tidy()
    counts["orders_lost"] = 0
    for order in held.lost_untold():
        # Told only when everyone who listens took it; otherwise the next round tells it again.
        if not core.events.publish("system.order.lost", ACTOR, order).failed:
            held.lost_told(order["id"])
            counts["orders_lost"] += 1
    held.tell_differences(core, ACTOR)
    # Nor may the daily comparison with the machine's journal stay away unseen.
    silent_logs = held.not_compared()
    counts["orders_not_compared"] = len(silent_logs)
    for name in silent_logs:
        core.events.publish("system.orders.not_compared", ACTOR, {"machine": name})
    counts["tokens_ending"] = 0
    ends_of = core.identities.agent_token_ends()
    ends_of = [e for e in ends_of if e[1].startswith(MACHINE)]
    watched = {agent for _, agent, _ in ends_of}
    # An agent no longer watched (blocked, or its last token revoked) has nothing to
    # renew: clear a case that may still be open for it.
    for principal in core.identities.all(removed=True):
        if principal.kind is Kind.AGENT and principal.name not in watched:
            core.events.publish("core.token.renewed", ACTOR, {"agent": principal.name})
    for _, agent, ends in ends_of:
        if ends - now <= TOKEN_WITHIN:
            counts["tokens_ending"] += 1
            core.events.publish(
                "core.token.ending",
                ACTOR,
                {
                    "agent": agent,
                    "ends_at": ends.isoformat(timespec="seconds"),
                    "days": max(0, (ends - now).days),
                },
            )
        else:
            core.events.publish("core.token.renewed", ACTOR, {"agent": agent})
    # What stops soon of everybody else: one notice, that closes when it is not near any more.
    endings = ending.soon(core.store, now)
    zone = ZoneInfo(core.settings.text(TIMEZONE) or "UTC")
    counts["ending"] = len(endings)
    for one in endings:
        core.events.publish(
            "core.access.ending",
            ACTOR,
            {
                "who": one.who,
                "kind": one.kind,
                "what": ", ".join(one.what),
                "day": datetime.fromisoformat(one.ends_at).astimezone(zone).strftime("%d-%m-%Y"),
            },
        )
    core.events.publish(
        "core.access.checked", ACTOR, {"ending": [f"{one.kind}:{one.who}" for one in endings]}
    )
    return counts
