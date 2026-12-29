"""Devices at home: what is on the network and has no agent (issue #382).

A device is **found** when a machine's agent saw it, and nothing more happens with it. A person,
or an agent with the right for it, can make it **added**: then that machine asks it for a sign of
life, and the list says whether it answers and since when. Only with ``alert`` on is it a check
like any other, with incidents and mail (type ``device``).

Of a phone or another personal device only the last time it was seen is kept, also when it is
added: since when it is there would say when somebody came home. So it has no ``since`` and no
check, and a device whose kind nobody told yet is treated the same.

When a device turns out to be personal, everything its checks ever measured is erased, so the
list keeps which checks those were. Its incidents never leave monitoring: they make no case.

A hardware address is one line in the list, whatever its network address. A device that makes up
a new hardware address now and then cannot be recognised; the list says so and a person can merge
two lines. What was not added and stays away is forgotten after :data:`FORGET_DAYS`.

A line belongs to the machine that saw it first. Another machine only takes it over after
:data:`TAKE_OVER` of silence, and never while the line has a check, so one agent cannot change
what another one reports.
"""

from __future__ import annotations

import ipaddress
import re
import secrets
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from mvd.core.storage import Store
from mvd.monitoring.editor import EditError, Editor
from mvd.monitoring.store import Ledger, ts

TYPE = "device"
KINDS = ("router", "network", "computer", "printer", "media", "home", "phone", "personal", "other")
PERSONAL = frozenset({"phone", "personal"})
ALERTED = "router"  # the kind for which mail is on unless somebody says otherwise
DEVICE_ID = re.compile(r"hd_[0-9a-f]{12}")
MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")
AWAY_AFTER = timedelta(minutes=20)  # the agent looks every five minutes
FORGET_DAYS = 30
TAKE_OVER = timedelta(days=1)
MOST = 300  # lines per machine that were only found
EVERY = 300
MAX_AGO = 7 * 86400
_FIELDS = "id, machine, address, heard, name, kind, added, last_seen, since"
# A check that somebody removed on the page of monitoring is gone for the device too.
_COLUMNS = (
    f"{_FIELDS}, (SELECT c.id FROM monitoring_check AS c"  # noqa: S608 - fixed text
    " WHERE c.id = monitoring_device.check_id) AS check_id"
)
_NAMES = (*_FIELDS.split(", "), "check_id")


class UnknownDevice(KeyError):
    """There is no device with this id."""


def made_up(mac: str) -> bool:
    """Whether the device made up this hardware address itself, as phones do."""
    return bool(int(mac[:2], 16) & 2)


def history(kind: str | None) -> bool:
    """Whether more than the last time may be kept."""
    return kind is not None and kind not in PERSONAL


class Devices:
    def __init__(self, store: Store, now: Callable[[], datetime], editor: Callable[[], Editor]):
        self._store = store
        self._now = now
        self._editor = editor

    # -- the agent ----------------------------------------------------------------------

    def ask(self, machine: str) -> list[str]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT address FROM monitoring_device WHERE machine = ? AND added = 1"
                " ORDER BY last_seen DESC, id LIMIT 50",
                (machine,),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def target(self, device_id: str) -> dict[str, Any]:
        """What the agent needs to measure the check of a device."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT address FROM monitoring_device WHERE id = ?", (device_id,)
            ).fetchone()
            macs = _macs(conn, device_id)
        return {"address": "" if row is None else str(row[0]), "macs": macs}

    def record(self, machine: str, found: Sequence[Mapping[str, Any]]) -> int:
        now = self._now().replace(microsecond=0)  # so the times also compare as text
        stored = 0
        with self._store.unit() as conn:
            for item in found:
                mac, address = str(item["mac"]), str(item["address"])
                if not MAC.fullmatch(mac) or not _at_home(address):
                    raise ValueError("a device has a hardware address and a private address")
                seen = now - timedelta(seconds=min(max(int(item["ago"]), 0), MAX_AGO))
                known = conn.execute(
                    f"SELECT {_COLUMNS} FROM monitoring_device WHERE id ="  # noqa: S608 - fixed text
                    " (SELECT device FROM monitoring_device_mac WHERE mac = ?)",
                    (mac,),
                ).fetchone()
                if known is None:
                    if not self._room(conn, machine):
                        continue
                    device = f"hd_{secrets.token_hex(6)}"
                    conn.execute(
                        "INSERT INTO monitoring_device (id, machine, address, heard, last_seen)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (device, machine, address, item.get("name"), ts(seen)),
                    )
                    conn.execute("INSERT INTO monitoring_device_mac VALUES (?, ?)", (mac, device))
                else:
                    device_line = _device(known)
                    last = datetime.fromisoformat(device_line["last_seen"])
                    if device_line["machine"] != machine and (
                        now - last <= TAKE_OVER or device_line["check_id"] is not None
                    ):
                        continue
                    self._seen_again(conn, device_line, machine, address, item, seen)
                stored += 1
            gone = conn.execute(
                "SELECT id FROM monitoring_device WHERE added = 0 AND last_seen < ?",
                (ts(now - timedelta(days=FORGET_DAYS)),),
            ).fetchall()
            for (old,) in gone:
                self._drop(conn, str(old))
        return stored

    def _room(self, conn: sqlite3.Connection, machine: str) -> bool:
        """Whether a new line fits; the oldest found one of this machine gives way."""
        found = conn.execute(
            "SELECT id, name, kind FROM monitoring_device WHERE machine = ? AND added = 0"
            " ORDER BY last_seen, id",
            (machine,),
        ).fetchall()
        if len(found) < MOST:
            return True
        nameless = [str(r[0]) for r in found if r[1] is None and r[2] is None]
        if nameless:
            self._drop(conn, nameless[0])
        return bool(nameless)

    def _drop(self, conn: sqlite3.Connection, device_id: str) -> None:
        self._erase(device_id)
        conn.execute("DELETE FROM monitoring_device_mac WHERE device = ?", (device_id,))
        conn.execute("DELETE FROM monitoring_device WHERE id = ?", (device_id,))

    def _seen_again(
        self,
        conn: sqlite3.Connection,
        device: dict[str, Any],
        machine: str,
        address: str,
        item: Mapping[str, Any],
        seen: datetime,
    ) -> None:
        before = datetime.fromisoformat(device["last_seen"])
        if seen <= before:
            return  # another machine saw it later, or nothing is new
        since = device["since"]
        if not device["added"] or not history(device["kind"]):
            since = None
        elif since is None or seen - before > AWAY_AFTER:
            since = ts(seen)
        conn.execute(
            "UPDATE monitoring_device SET machine = ?, address = ?, heard = COALESCE(?, heard),"
            " last_seen = ?, since = ? WHERE id = ?",
            (machine, address, item.get("name"), ts(seen), since, device["id"]),
        )

    # -- the list -----------------------------------------------------------------------

    def _one(self, conn: sqlite3.Connection, device_id: str) -> dict[str, Any]:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM monitoring_device WHERE id = ?",  # noqa: S608 - fixed text
            (device_id,),
        ).fetchone()
        if row is None:
            raise UnknownDevice(device_id)
        return _device(row)

    def _json(self, conn: sqlite3.Connection, device: dict[str, Any]) -> dict[str, Any]:
        seen = datetime.fromisoformat(device["last_seen"])
        macs = _macs(conn, device["id"])
        return {
            "id": device["id"],
            "name": device["name"] or device["heard"],
            "own_name": device["name"],
            "kind": device["kind"],
            "address": device["address"],
            "hardware": macs,
            "changing": any(made_up(mac) for mac in macs),
            "machine": device["machine"],
            "added": device["added"],
            "alert": device["check_id"] is not None,
            "personal": not history(device["kind"]),
            "here": self._now() - seen <= AWAY_AFTER,
            "last_seen": device["last_seen"],
            "since": device["since"],
        }

    def listing(self) -> dict[str, Any]:
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM monitoring_device"  # noqa: S608 - fixed text
                " ORDER BY last_seen DESC, id"
            ).fetchall()
            found = [self._json(conn, _device(r)) for r in rows]
        return {
            "added": sorted(
                (d for d in found if d["added"]), key=lambda d: (d["name"] or "~").casefold()
            ),
            "found": [d for d in found if not d["added"]],
            "kinds": list(KINDS),
        }

    def get(self, device_id: str) -> dict[str, Any]:
        with self._store.reading() as conn:
            return self._json(conn, self._one(conn, device_id))

    # -- changes, inside the transaction of the caller's action ---------------------------

    def add(
        self,
        device_id: str,
        *,
        name: str | None,
        kind: str | None,
        alert: bool | None,
        by: str,
    ) -> dict[str, Any]:
        with self._store.transaction() as conn:
            device = self._one(conn, device_id)
            conn.execute("UPDATE monitoring_device SET added = 1 WHERE id = ?", (device_id,))
        kind = device["kind"] if kind is None else kind
        if alert is None:
            alert = device["check_id"] is not None or kind == ALERTED
        return self.change(device_id, name=name, kind=kind, alert=alert, by=by)

    def change(
        self,
        device_id: str,
        *,
        name: str | None = None,
        kind: str | None = None,
        alert: bool | None = None,
        by: str,
    ) -> dict[str, Any]:
        """What is None stays; an empty name goes back to the name that was heard, an empty
        kind to unknown."""
        with self._store.transaction() as conn:
            device = self._one(conn, device_id)
            if name is not None:
                device["name"] = " ".join(name.split()) or None
            if kind is not None:
                if kind and kind not in KINDS:
                    raise EditError("invalid", "there is no such kind of device", "kind")
                device["kind"] = kind or None
            wanted = device["check_id"] is not None if alert is None else alert
            if not history(device["kind"]) and alert is None:
                wanted = False  # it became a personal device
            if wanted and not history(device["kind"]):
                raise EditError(
                    "personal", "only the last time is kept of a personal device", "alert"
                )
            if wanted and not device["added"]:
                raise EditError("not_added", "add the device first", "alert")
            if not device["added"] or not history(device["kind"]):
                device["since"] = None
            conn.execute(
                "UPDATE monitoring_device SET name = ?, kind = ?, since = ? WHERE id = ?",
                (device["name"], device["kind"], device["since"], device_id),
            )
        if not history(device["kind"]):
            self._erase(device_id)
        elif wanted:
            self._watch(device, by, rename=name is not None)
        elif device["check_id"] is not None:
            self._unwatch(device["check_id"])
        return self.get(device_id)

    def take_out(self, device_id: str) -> dict[str, Any]:
        """Back to the devices that were only found, with its name and kind."""
        with self._store.transaction() as conn:
            device = self._one(conn, device_id)
            conn.execute(
                "UPDATE monitoring_device SET added = 0, since = NULL WHERE id = ?", (device_id,)
            )
        if device["check_id"] is not None:
            self._unwatch(device["check_id"])
        return self.get(device_id)

    def merge(self, device_id: str, into: str) -> dict[str, Any]:
        """``device_id`` turns out to be ``into``: one line, with the hardware addresses of both.
        When one of them is a personal device, the whole is."""
        if device_id == into:
            raise EditError("invalid", "these are the same line", "into")
        with self._store.transaction() as conn:
            gone, stays = self._one(conn, device_id), self._one(conn, into)
            if gone["check_id"] is not None:
                raise EditError("has_alert", "turn off its mail first", "alert")
            newest = max(gone, stays, key=lambda d: d["last_seen"])
            # The machine that measures its check keeps the line.
            home = stays if stays["check_id"] is not None else newest
            kinds = (stays["kind"], gone["kind"])
            kind = next((k for k in kinds if k in PERSONAL), stays["kind"] or gone["kind"])
            away = datetime.fromisoformat(newest["last_seen"]) - datetime.fromisoformat(
                stays["last_seen"]
            )
            for table in ("device_mac", "device_check"):
                conn.execute(
                    f"UPDATE monitoring_{table} SET device = ? WHERE device = ?",  # noqa: S608 - fixed names
                    (into, device_id),
                )
            conn.execute("DELETE FROM monitoring_device WHERE id = ?", (device_id,))
            conn.execute(
                "UPDATE monitoring_device SET machine = ?, address = ?, last_seen = ?,"
                " heard = COALESCE(heard, ?), name = COALESCE(name, ?), kind = ?, since = ?,"
                " added = ? WHERE id = ?",
                (
                    home["machine"],
                    newest["address"] if newest["machine"] == home["machine"] else home["address"],
                    newest["last_seen"],
                    gone["heard"],
                    gone["name"],
                    kind,
                    stays["since"] if history(kind) and away <= AWAY_AFTER else None,
                    int(gone["added"] or stays["added"]),
                    into,
                ),
            )
        if not history(kind):
            self._erase(into)
        return self.get(into)

    # -- its check ------------------------------------------------------------------------

    def _watch(self, device: dict[str, Any], by: str, *, rename: bool) -> None:
        editor = self._editor()
        # The page of monitoring shows this name, also to who may not see this list: no address.
        name = device["name"] or device["heard"] or f"Device {device['id'][-4:]}"
        registry = editor.registry()
        check = registry.checks.get(device["check_id"] or "")
        if check is not None:
            if rename and registry.systems[check.system].name != name:
                editor.change_system(check.system, {"name": name})
            return
        with self._store.transaction() as conn:
            rows = conn.execute("SELECT check_id, device, system FROM monitoring_device_check")
            had = [(str(c), str(d), str(s)) for c, d, s in rows]
        for _, one, system_id in had:
            if one == device["id"]:
                self._tidy(system_id)  # its check was removed on the page of monitoring
        system = editor.add_system(name=name, kind="network", parent=None, by=by, at=self._now())
        made = editor.add_device_check(
            system.id, device["machine"], device["id"], EVERY, {c for c, _, _ in had}
        )
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE monitoring_device SET check_id = ? WHERE id = ?", (made.id, device["id"])
            )
            conn.execute(
                "INSERT INTO monitoring_device_check VALUES (?, ?, ?)",
                (made.id, device["id"], system.id),
            )

    def _unwatch(self, check_id: str) -> None:
        editor = self._editor()
        check = editor.registry().checks.get(check_id)
        if check is not None:
            editor.remove_check(check.id)
            self._tidy(check.system)
            with self._store.transaction() as conn:
                # Somebody may use the id of that system again; it is no longer ours.
                conn.execute(
                    "UPDATE monitoring_device_check SET system = '' WHERE check_id = ?", (check_id,)
                )
        with self._store.transaction() as conn:
            conn.execute(
                "UPDATE monitoring_device SET check_id = NULL WHERE check_id = ?", (check_id,)
            )

    def _tidy(self, system_id: str) -> None:
        """The system that was made for a check goes with it, unless somebody hung more on it."""
        editor = self._editor()
        left = editor.registry()
        if (
            system_id in left.systems
            and not any(c.system == system_id for c in left.checks.values())
            and not any(s.parent == system_id for s in left.systems.values())
        ):
            editor.remove_system(system_id)

    def _erase(self, device_id: str) -> None:
        """Every check the device ever had goes, with all that it measured: also an open
        incident, which would otherwise hold it back."""
        with self._store.transaction() as conn:
            checks = conn.execute(
                "SELECT check_id, system FROM monitoring_device_check WHERE device = ?",
                (device_id,),
            ).fetchall()
            conn.execute("DELETE FROM monitoring_device_check WHERE device = ?", (device_id,))
        for check_id, system_id in checks:
            Ledger(self._store).forget(str(check_id))
            self._unwatch(str(check_id))
            self._tidy(str(system_id))


def _at_home(text: str) -> bool:
    try:
        address = ipaddress.IPv4Address(text)
    except ValueError:
        return False
    return address.is_private and not address.is_loopback and not address.is_link_local


def _macs(conn: sqlite3.Connection, device_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT mac FROM monitoring_device_mac WHERE device = ? ORDER BY mac", (device_id,)
    ).fetchall()
    return [str(r[0]) for r in rows]


def _device(row: Sequence[Any]) -> dict[str, Any]:
    found = dict(zip(_NAMES, row, strict=True))
    found["added"] = bool(found["added"])
    return found
