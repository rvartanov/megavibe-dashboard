"""What the system domain tells whoever watches the estate (ADR 0009 decision 2).

``mvd system watch`` runs from a timer. For every enrolled machine it publishes whether the
agent has gone silent or is back, and for every certificate in the agent's last report whether
it expires soon or not. For every active agent it publishes whether its tokens run out within
a week (issue #101), so nobody has to look at token expiry, and for every order to a machine
that it never came back (ADR 0016). The Concierge's cases follow these events; publishing the same
state again changes nothing there. No secrets and no report text beyond host names and dates.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.system.orders import Orders

ACTOR = "operator:cli"
SILENT_AFTER = timedelta(minutes=15)
EXPIRES_WITHIN = timedelta(days=14)
TOKEN_WITHIN = timedelta(days=7)


def _when(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def watch(core: Core, now: datetime | None = None) -> dict[str, int]:
    """Publish the machine and certificate events; how many of each kind went out."""
    now = now or datetime.now(UTC)
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT name, last_seen, report FROM system_machine"
            " WHERE enrolled_at IS NOT NULL ORDER BY name"
        ).fetchall()
    counts = {"machines": 0, "silent": 0, "expiring": 0}
    for name, last_seen, body in rows:
        counts["machines"] += 1
        seen = _when(last_seen)
        if seen is None or now - seen > SILENT_AFTER:
            counts["silent"] += 1
            core.events.publish(
                "system.machine.silent", ACTOR, {"machine": name, "last_seen": last_seen}
            )
        else:
            core.events.publish("system.machine.back", ACTOR, {"machine": name})
        try:
            report: dict[str, Any] = json.loads(body) if body else {}
        except ValueError:
            report = {}
        for cert in report.get("certificates") or []:
            if not isinstance(cert, dict) or not isinstance(cert.get("host"), str):
                continue
            after = _when(cert.get("not_after"))
            data = {"machine": name, "host": cert["host"]}
            if after is not None and after - now <= EXPIRES_WITHIN:
                counts["expiring"] += 1
                days = max(0, (after - now).days)
                core.events.publish(
                    "system.certificate.expiring",
                    ACTOR,
                    {**data, "not_after": cert["not_after"], "days": days},
                )
            elif after is not None:
                core.events.publish("system.certificate.renewed", ACTOR, data)
    # Orders for machines (ADR 0016): end what nobody fetched, tell what never came back.
    lost = Orders(core, now=lambda: now).tidy()
    counts["orders_lost"] = len(lost)
    for order in lost:
        core.events.publish("system.order.lost", ACTOR, order)
    counts["tokens_ending"] = 0
    ends_of = core.identities.agent_token_ends()
    watched = {agent for _, agent, _ in ends_of}
    # An agent no longer watched (blocked, or its last token revoked) has nothing to
    # renew: clear a case that may still be open for it.
    for principal in core.identities.all():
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
    return counts
