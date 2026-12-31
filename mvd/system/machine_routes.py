"""Routes per machine, applied by the machine's agent to its local Caddy (ADR 0006 step 3).

MVD keeps, per machine, the desired routes with one rollback point (table
``system_machine_route``, slots ``current`` and ``previous``), in the same shape and under the
same field rules as the routes of the built-in runtime (:mod:`mvd.system.model`). A change is
previewed (the route diff and the exact file the agent will write), then applied with a
revision check. Applying only stores the new desired state: the agent picks it up, writes its
own import file, validates the whole Caddy configuration, reloads and reports the result
(:meth:`MachineRoutes.applied`). A failed apply on the machine pauses changes for that machine
until a person resumes them; the agent has already put the previous file back.

On a machine a route is local (``local_http``, ``local_https``), on the private network
(``tailnet_https``: only clients with a Tailscale address, HTTPS with the certificate the
machine's Caddy has for the name) or public (``public``). Routes through Tailscale Serve or
Funnel (``tailnet``, ``funnel``) are not served by a machine (``access_machine``).

The file is a Caddyfile fragment the machine's own Caddyfile imports (for example
``import mvd.d/*.caddy``). Host names and paths have passed the model's checks (letters,
digits, dots, dashes; whole path segments), so nothing in them can break out of a site block.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from mvd.core.context import Core
from mvd.core.storage import utc_now
from mvd.system import model, take_over
from mvd.system.errors import RouteError, StateError
from mvd.system.machines import machine_name
from mvd.system.take_over import CADDY_PORTS

MACHINE_ACCESS = (model.LOCAL_HTTP, model.LOCAL_HTTPS, model.TAILNET_HTTPS, model.PUBLIC)
LOOPBACK = "127.0.0.0/8 ::1"
# Tailscale's address ranges (IPv4 CGNAT block and its IPv6 ULA prefix), plus this machine.
TAILNET_CLIENTS = f"100.64.0.0/10 fd7a:115c:a1e0::/48 {LOOPBACK}"
FILE_HEADER = "# Managed by MVD: changes here are overwritten. Revision {revision}.\n"


def render_caddyfile(routes: tuple[model.Route, ...], revision: int) -> str:
    """The import file for a machine's Caddy: one site block per address, local sites only
    for clients on this machine, longest path first, and a 404 for anything else on that address."""
    model.check_state(routes)
    if any(r.access not in MACHINE_ACCESS for r in routes):
        raise RouteError("access_machine")
    if any(r.port in CADDY_PORTS for r in routes):
        raise RouteError("port_reserved")  # the machine's Caddy itself: a loop
    sites: dict[tuple[str, str], list[model.Route]] = {}
    for route in routes:
        address = f"http://{route.domain}" if route.access == model.LOCAL_HTTP else route.domain
        sites.setdefault((address, route.access), []).append(route)
    out = [FILE_HEADER.format(revision=revision)]
    number = 0
    for (address, access), members in sorted(sites.items()):
        out.append(f"\n{address} {{\n")
        allowed = {
            model.LOCAL_HTTP: LOOPBACK,
            model.LOCAL_HTTPS: LOOPBACK,
            model.TAILNET_HTTPS: TAILNET_CLIENTS,
        }.get(access)
        if allowed:
            # Local means this machine only, tailnet the machine and Tailscale clients. Not a
            # ``bind``: that makes a listener of its own, which hides every wildcard site on
            # the same port from those clients. The first handle turns away anyone else, by
            # the address of the connection itself (not a forwarded header).
            out.append(f"\t@mvd_outside not remote_ip {allowed}\n")
            out.append("\thandle @mvd_outside {\n\t\tabort\n\t}\n")
        if access == model.LOCAL_HTTPS:
            out.append("\ttls internal\n")
        # Named matchers keep the order written here, so the longest path wins.
        for route in sorted(members, key=lambda r: (-len(r.path), r.path)):
            scheme = "https://" if route.transport == "https" else ""
            if route.path == "/":
                out.append("\thandle {\n")
            else:
                number += 1
                out.append(f"\t@mvd{number} path {route.path} {route.path}/*\n")
                out.append(f"\thandle @mvd{number} {{\n")
            out.append(f"\t\treverse_proxy {scheme}127.0.0.1:{route.port}\n")
            out.append("\t}\n")
        if not any(r.path == "/" for r in members):
            out.append("\thandle {\n\t\trespond 404\n\t}\n")
        out.append("}\n")
    return "".join(out)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _state(row: tuple[Any, ...] | None) -> model.State | None:
    if row is None:
        return None
    routes = tuple(model.Route(**item) for item in json.loads(row[1]))
    return model.State(int(row[0]), routes)


class MachineRoutes:
    """Desired routes per machine on the core store."""

    def __init__(self, core: Core) -> None:
        self._store = core.store

    def _known(self, name: str) -> tuple[Any, ...]:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT name, applied_revision, applied_at, apply_error, paused_reason"
                " FROM system_machine WHERE name = ?",
                (machine_name(name),),
            ).fetchone()
        if row is None:
            raise StateError("machine_unknown")
        return tuple(row)

    def _slot(self, name: str, slot: str) -> model.State | None:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT revision, body FROM system_machine_route WHERE machine = ? AND slot = ?",
                (name, slot),
            ).fetchone()
        return _state(row)

    def state(self, name: str) -> model.State:
        row = self._known(name)
        return self._slot(str(row[0]), "current") or model.State()

    def read(self, name: str) -> dict[str, Any]:
        """The routes of a machine and where its agent stands."""
        row = self._known(name)
        current = self._slot(str(row[0]), "current") or model.State()
        previous = self._slot(str(row[0]), "previous")
        return {
            "machine": row[0],
            "revision": current.revision,
            "routes": [r.to_json() for r in current.routes],
            "applied_revision": row[1],
            "applied_at": row[2],
            "last_error": row[3],
            "paused": row[4] is not None,
            "rollback_available": previous is not None,
        }

    def plan(self, name: str, change: model.Change, revision: int) -> dict[str, Any]:
        """What a change would do: the route diff, the new file and whether it is public."""
        old = self.state(name)
        if revision != old.revision:
            raise StateError("stale")
        new = self._next(name, old, change)
        file = render_caddyfile(new.routes, new.revision)
        with self._store.reading() as conn:
            domains = {r.domain for r in new.routes}
            handwritten = take_over.handwritten(conn, machine_name(name), domains)
            wildcards = take_over.wildcards(conn, machine_name(name), domains)
        return {
            "machine": machine_name(name),
            "revision": old.revision,
            "next_revision": new.revision,
            "diff": model.diff(old, new),
            "file": file,
            "public": model.exposed(old, new),
            "handwritten": handwritten,
            "wildcards": wildcards,
            "plan_id": _digest(json.dumps([old.revision, file])),
        }

    def _next(self, name: str, old: model.State, change: model.Change) -> model.State:
        if change.action == "rollback":
            previous = self._slot(machine_name(name), "previous")
            if previous is None:
                raise StateError("no_previous")
            new = model.State(old.revision + 1, previous.routes)
        else:
            new = model.propose(old, change)

        def stored(state: model.State) -> str:
            return json.dumps(sorted((r.stored() for r in state.routes), key=lambda r: r["id"]))

        if stored(new) == stored(old):
            raise StateError("nothing_changed")
        return new

    def apply(
        self, name: str, change: model.Change, revision: int, plan_id: str, actor: str
    ) -> dict[str, Any]:
        """Store the next desired state when the reviewed plan still holds; the agent applies
        it. Runs in the caller's store unit, with its audit entry."""
        name = machine_name(name)
        with self._store.unit() as conn:
            row = self._known(name)
            if row[4] is not None:
                raise StateError("machine_paused")
            found = self.plan(name, change, revision)
            if found["plan_id"] != plan_id:
                raise StateError("plan_changed")
            old = self.state(name)
            new = self._next(name, old, change)
            now = utc_now()
            conn.execute(
                "DELETE FROM system_machine_route WHERE machine = ? AND slot = 'previous'",
                (name,),
            )
            conn.execute(
                "UPDATE system_machine_route SET slot = 'previous'"
                " WHERE machine = ? AND slot = 'current'",
                (name,),
            )
            if old.revision == 0 and not old.routes:
                # The empty start is a real rollback point too.
                conn.execute(
                    "INSERT OR IGNORE INTO system_machine_route"
                    " (machine, slot, revision, body, saved_at, saved_by)"
                    " VALUES (?, 'previous', 0, '[]', ?, ?)",
                    (name, now, actor),
                )
            conn.execute(
                "INSERT INTO system_machine_route"
                " (machine, slot, revision, body, saved_at, saved_by)"
                " VALUES (?, 'current', ?, ?, ?, ?)",
                (
                    name,
                    new.revision,
                    json.dumps([r.stored() for r in new.routes], sort_keys=True),
                    now,
                    actor,
                ),
            )
        return {"machine": name, "revision": new.revision, "public": found["public"]}

    def resume(self, name: str) -> dict[str, Any]:
        """Lift the pause after a person has looked at the machine."""
        name = machine_name(name)
        with self._store.unit() as conn:
            self._known(name)
            conn.execute("UPDATE system_machine SET paused_reason = NULL WHERE name = ?", (name,))
        return {"machine": name, "paused": False}

    # -- the agent ------------------------------------------------------------------------

    def desired(self, name: str) -> dict[str, Any]:
        """What the agent of this machine should serve: the revision and the exact file."""
        current = self.state(name)
        return {
            "machine": machine_name(name),
            "revision": current.revision,
            "file": render_caddyfile(current.routes, current.revision),
            "routes": [r.to_json() for r in current.routes],
        }

    def applied(self, name: str, revision: int, ok: bool, code: str | None) -> dict[str, Any]:
        """The agent's result for a revision. A failure pauses changes for the machine."""
        name = machine_name(name)
        error = None if ok else code or "apply_failed"
        with self._store.unit() as conn:
            current = self.state(name)
            if revision < 0 or revision > current.revision:
                raise StateError("applied_invalid")
            if ok:
                # Never step back: a late answer for an older revision changes nothing.
                changed = conn.execute(
                    "UPDATE system_machine SET applied_revision = ?, applied_at = ?,"
                    " apply_error = NULL WHERE name = ?"
                    " AND (applied_revision IS NULL OR applied_revision < ?)",
                    (revision, utc_now(), name, revision),
                ).rowcount
                if changed:
                    take_over.remember(conn, name, revision)
            else:
                reason = f"revision {revision} failed"
                # The agent may send the same result again; that is no new failure.
                changed = conn.execute(
                    "UPDATE system_machine SET apply_error = ?, paused_reason = ?"
                    " WHERE name = ? AND (applied_revision IS NULL OR applied_revision < ?)"
                    " AND (apply_error IS NOT ? OR paused_reason IS NOT ?)",
                    (error, reason, name, revision, error, reason),
                ).rowcount
        return {
            "machine": name,
            "revision": revision,
            "ok": ok,
            "code": error,
            "changed": changed > 0,
        }
