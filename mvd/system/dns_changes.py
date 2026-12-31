"""DNS changes at the provider (ADR 0006 decision 6, step 5).

MVD changes only records it manages: the ones it added itself, or an existing record taken
over on purpose (adding a record that is already there exactly, shown as "take over" in the
preview). Every other record is shown and left alone. A change is one of:

- ``add``: a new record. An exact copy that is already there and unmanaged is taken over
  without a write. A record of the same name and type that MVD does not manage, or any other
  record next to a ``CNAME``, is refused: the zone stays clean of half-managed names.
- ``remove``: one managed record.
- ``replace``: one managed record for a new one (the new one is added first, then the old one
  removed, so the name never resolves to nothing).

A change is previewed against the zone as the provider has it now, with a ``plan_id`` that
covers the revision, the change and that zone. Applying it reads the zone again and refuses when
anything moved, takes the revision (once, in a short store transaction), and then writes and
reads the zone back with no transaction open. A second short transaction records what is really
there. A slow provider so holds up nobody else. A change that
touches a record resolving for the public (anything but an address record into a private
range) needs ``system.dns.publish`` as well as ``system.dns.manage``; the web layer decides
that from ``public`` in the plan.
"""

from __future__ import annotations

import fcntl
import hashlib
import ipaddress
import json
import logging
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from mvd.core.paths import InsecurePathError, ensure_private_file
from mvd.core.storage import Store, utc_now
from mvd.system.dns import Record, reach
from mvd.system.errors import StateError

log = logging.getLogger(__name__)

TYPES = ("A", "AAAA", "CNAME", "TXT", "MX", "CAA", "SRV")
TTLS = (60, 300, 3600, 86400)
NAME = re.compile(
    r"@|(\*\.)?([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)*"
)
MAX_CONTENT = 1024
ACTIONS = ("add", "remove", "replace")
LOCK_FILE = "dns.lock"


class Provider(Protocol):
    """What a change needs from the provider client (:class:`mvd.system.dns.TransIP`)."""

    def zones(self) -> list[str]: ...
    def records(self, zone: str) -> list[Record]: ...
    def write_token(self) -> str: ...
    def add(self, zone: str, record: Record, token: str) -> None: ...
    def remove(self, zone: str, record: Record, token: str) -> None: ...


@dataclass(frozen=True)
class Change:
    action: str
    zone: str
    record: Record | None = None  # the new record (add, replace)
    old: Record | None = None  # the managed record that goes (remove, replace)


@dataclass(frozen=True)
class Plan:
    """What a change does to the zone as it was read, with the records as they are (a record
    read from the provider keeps its TTL, even one MVD would not choose itself)."""

    shown: dict[str, Any]  # for the caller
    add: list[Record]
    remove: list[Record]
    take_over: list[Record]
    forget: list[Record]


@dataclass(frozen=True)
class Done:
    """What came of a change at the provider."""

    result: dict[str, Any]  # for the caller
    unknown: bool  # the provider was asked to write, and the zone could not be read back
    managed: list[Record]
    unmanaged: list[Record]


def _key(r: Record) -> tuple[str, str, str, int]:
    return (r.name, r.type, r.content, r.ttl)


def _id(r: Record) -> tuple[str, str, str]:
    """Who a record is, without its TTL: MVD manages a record whatever TTL it has now."""
    return (r.name, r.type, r.content)


def _json(r: Record) -> dict[str, Any]:
    return r.to_json()


def record_from(values: dict[str, Any]) -> Record:
    """A checked record from request values; ``reach`` is worked out, never taken."""
    name = str(values.get("name", "")).strip().lower()
    kind = str(values.get("type", "")).strip().upper()
    content = str(values.get("content", "")).strip()
    ttl = values.get("ttl", 300)
    if not NAME.fullmatch(name) or len(name) > 253:
        raise StateError("dns_invalid_record", "name")
    if kind not in TYPES:
        raise StateError("dns_invalid_record", "type")
    if not content or len(content) > MAX_CONTENT or any(c in content for c in "\r\n\0"):
        raise StateError("dns_invalid_record", "content")
    if not isinstance(ttl, int) or isinstance(ttl, bool) or ttl not in TTLS:
        raise StateError("dns_invalid_record", "ttl")
    if kind in ("A", "AAAA"):
        try:
            address = ipaddress.ip_address(content)
        except ValueError:
            raise StateError("dns_invalid_record", "content") from None
        if (address.version == 4) != (kind == "A"):
            raise StateError("dns_invalid_record", "content")
        content = str(address)
    if kind == "CNAME" and name == "@":
        raise StateError("dns_invalid_record", "name")
    return Record(name, kind, content, ttl, reach(kind, content))


def change_from(body: dict[str, Any]) -> Change:
    action = body.get("action")
    zone = str(body.get("zone", "")).strip().lower()
    if action not in ACTIONS or not zone:
        raise StateError("dns_invalid_record", "action")
    for part, needed in (("record", ("add", "replace")), ("old", ("remove", "replace"))):
        if action in needed and not isinstance(body.get(part), dict):
            raise StateError("dns_invalid_record", part)
    record = record_from(body["record"]) if action in ("add", "replace") else None
    old = record_from(body["old"]) if action in ("remove", "replace") else None
    if record is not None and old is not None and _key(record) == _key(old):
        raise StateError("dns_invalid_record", "unchanged")
    return Change(str(action), zone, record, old)


class DnsChanges:
    """The managed records in the store and the change flow against a provider."""

    def __init__(self, store: Store, provider: Provider) -> None:
        self._store = store
        self._provider = provider

    # -- the store ------------------------------------------------------------------------

    def revision(self) -> int:
        with self._store.reading() as conn:
            row = conn.execute("SELECT revision FROM system_dns_state WHERE id = 1").fetchone()
        return int(row[0]) if row else 0

    def managed(self, zone: str | None = None) -> list[Record]:
        query = "SELECT zone, name, type, content, ttl FROM system_dns_record"
        args: tuple[str, ...] = ()
        if zone is not None:
            query += " WHERE zone = ?"
            args = (zone,)
        with self._store.reading() as conn:
            rows = conn.execute(query + " ORDER BY zone, name, type, content", args).fetchall()
        return [
            Record(str(r[1]), str(r[2]), str(r[3]), int(r[4]), reach(str(r[2]), str(r[3])))
            for r in rows
        ]

    def managed_json(self) -> dict[str, Any]:
        """For the page: the revision and per zone the records MVD manages."""
        zones: dict[str, list[dict[str, Any]]] = {}
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT zone, name, type, content, ttl FROM system_dns_record"
                " ORDER BY zone, name, type, content"
            ).fetchall()
        for z, n, k, c, t in rows:
            zones.setdefault(str(z), []).append(
                {"name": n, "type": k, "content": c, "ttl": int(t), "reach": reach(str(k), str(c))}
            )
        return {"revision": self.revision(), "zones": zones}

    # -- the flow -------------------------------------------------------------------------

    def plan(self, change: Change, revision: int) -> dict[str, Any]:
        """What the change does to the zone as the provider has it now."""
        return self.planned(change, revision).shown

    def planned(self, change: Change, revision: int) -> Plan:
        """:meth:`plan` with what :meth:`carry_out` needs."""
        if self.revision() != revision:
            raise StateError("dns_revision_changed", "the managed records changed")
        if change.zone not in self._provider.zones():
            raise StateError("dns_unknown_zone", "not a zone of the account")
        present = self._provider.records(change.zone)
        managed = {_id(r) for r in self.managed(change.zone)}
        have = {_key(r) for r in present}
        adds: list[Record] = []
        removes: list[Record] = []
        adopt: list[Record] = []
        forget: list[Record] = []
        if change.old is not None:
            if _id(change.old) not in managed:
                raise StateError("dns_not_managed", "MVD does not manage this record")
            there = [r for r in present if _id(r) == _id(change.old)]
            if there:
                removes.extend(there)  # as the provider has it, also when its TTL was changed
            elif change.record is None:
                forget.append(change.old)  # gone already: only stop managing it, no write
            else:
                raise StateError("dns_record_gone", "the record is no longer at the provider")
        if change.record is not None:
            new = change.record
            replacing = change.old is not None and _id(change.old) == _id(new)
            if _id(new) in managed and not replacing:
                raise StateError("dns_record_exists", "MVD already manages this record")
            if replacing:  # the provider may already have the new TTL: keep that copy
                removes = [r for r in removes if _key(r) != _key(new)]
            if _key(new) in have:
                adopt.append(new)  # an exact copy is there: take it over, no write
            else:
                gone = {_key(r) for r in removes}
                for other in present:
                    if _key(other) in gone or _id(other) in managed:
                        continue
                    same_name = other.name == new.name
                    if same_name and (other.type == new.type or "CNAME" in (other.type, new.type)):
                        raise StateError("dns_unmanaged_conflict", "an unmanaged record is there")
                adds.append(new)
        public = any(r.reach == "public" for r in [*adds, *removes, *adopt])
        zone_digest = hashlib.sha256(
            json.dumps(sorted(_key(r) for r in present)).encode()
        ).hexdigest()
        plan_id = hashlib.sha256(
            json.dumps(
                [
                    revision,
                    change.zone,
                    [_key(r) for r in adds],
                    [_key(r) for r in removes],
                    [_key(r) for r in adopt],
                    [_key(r) for r in forget],
                    zone_digest,
                ]
            ).encode()
        ).hexdigest()[:32]
        shown = {
            "zone": change.zone,
            "revision": revision,
            "add": [_json(r) for r in adds],
            "remove": [_json(r) for r in removes],
            "take_over": [_json(r) for r in adopt],
            "forget": [_json(r) for r in forget],
            "public": public,
            "plan_id": plan_id,
        }
        return Plan(shown, adds, removes, adopt, forget)

    @contextmanager
    def lock(self) -> Iterator[None]:
        """One change at a time, across threads and processes: ``busy`` when another one is
        going. The provider is slow at times, so nobody waits for it here."""
        try:
            path = ensure_private_file(self._store.path.parent / LOCK_FILE)
            fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | os.O_CLOEXEC)
        except (OSError, InsecurePathError):
            log.warning("the DNS lock file cannot be used")
            raise StateError("dns_lock_unusable") from None
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StateError("busy") from None
            yield
        finally:
            os.close(fd)  # closing releases the lock, and so does a crash

    def claim(self, revision: int) -> None:
        """Take the revision of the preview, before the provider is asked to change anything.
        It works once: after a crash halfway the same call is refused, and a new preview shows
        what the provider really has."""
        with self._store.unit() as conn:
            if self.revision() != revision:
                raise StateError("dns_revision_changed", "the managed records changed")
            conn.execute(
                "INSERT INTO system_dns_state (id, revision) VALUES (1, ?)"
                " ON CONFLICT (id) DO UPDATE SET revision = excluded.revision",
                (revision + 1,),
            )

    def carry_out(self, change: Change, plan: Plan) -> Done:
        """Write a plan whose revision was claimed just now, under the same :meth:`lock`, and
        read the zone back. It asks the provider, so never call it inside a store transaction;
        :meth:`record` keeps the result.

        The zone is not read once more before the write: asking the write token already leaves
        a moment in which somebody can change it at the provider, so that read would not close
        the gap. A record is only removed exactly as it was read, and the read-back says what
        came of it.

        ``complete`` says whether the read-back shows the whole change, also when an answer to
        a write was lost. Without a read-back it is false, and after a write ``unknown`` is
        true as well."""
        adds, removes = plan.add, plan.remove
        adopt, forget = plan.take_over, plan.forget
        read_back = True
        asked = False  # whether the provider was asked to write anything
        unknown = False
        added: list[Record] = []  # what the provider acknowledged
        removed: list[Record] = []
        if adds or removes:
            try:
                token = self._provider.write_token()
                asked = True
                # Add first, then remove, so the name never goes empty; but a CNAME must be
                # alone on its name, so a removal that clashes with an addition goes first.
                clash = [
                    r
                    for r in removes
                    if any(a.name == r.name and "CNAME" in (a.type, r.type) for a in adds)
                ]
                for r in clash:
                    self._provider.remove(change.zone, r, token)
                    removed.append(r)
                for r in adds:
                    self._provider.add(change.zone, r, token)
                    added.append(r)
                for r in removes:
                    if r not in clash:
                        self._provider.remove(change.zone, r, token)
                        removed.append(r)
            except StateError:
                pass  # the read-back says what came of it
        try:
            after = {_key(r) for r in self._provider.records(change.zone)}
            recorded_adds = [r for r in [*adds, *adopt] if _key(r) in after]
            recorded_removes = [r for r in removes if _key(r) not in after]
        except StateError:
            # No read-back: keep what the provider acknowledged, so MVD never loses track of
            # a record it made. A record that is not there after all can be removed later
            # (MVD then only stops managing it).
            read_back = False
            unknown = asked
            recorded_adds = [*added, *adopt]
            recorded_removes = removed
        complete = (
            read_back
            and len(recorded_adds) == len(adds) + len(adopt)
            and len(recorded_removes) == len(removes)
        )
        return Done(
            result={
                "complete": complete,
                "revision": plan.shown["revision"] + 1,
                "added": len(adds),
                "removed": len(removes),
                "taken_over": len(adopt),
                "forgotten": len(forget),
                "public": plan.shown["public"],
            },
            unknown=unknown,
            managed=recorded_adds,
            unmanaged=[*recorded_removes, *forget],
        )

    def record(self, change: Change, done: Done, actor: str) -> None:
        """Keep what really happened to the records MVD manages (:meth:`claim` already moved
        the revision)."""
        now = utc_now()
        with self._store.unit() as conn:
            # Removals first: a replace that changes only the TTL keeps the same row key.
            for r in done.unmanaged:
                conn.execute(
                    "DELETE FROM system_dns_record"
                    " WHERE zone = ? AND name = ? AND type = ? AND content = ?",
                    (change.zone, r.name, r.type, r.content),
                )
            for r in done.managed:
                conn.execute(
                    "INSERT INTO system_dns_record"
                    " (zone, name, type, content, ttl, created_at, created_by)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (zone, name, type, content) DO UPDATE SET ttl = excluded.ttl",
                    (change.zone, r.name, r.type, r.content, r.ttl, now, actor),
                )
