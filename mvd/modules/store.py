"""The modules a person said yes to, each with exactly the text that yes was for."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property, lru_cache
from typing import Final

from mvd.core import choices
from mvd.core.actions import Risk
from mvd.core.permissions import scope_segment
from mvd.core.storage import Migration, Schema, Store, utc_now
from mvd.modules.manifest import Manifest, ModuleAction, parse, stricter

SCHEMA: Final = Schema(
    "modules",
    (
        Migration(
            1,
            "modules",
            (
                # ``name`` is that of the registered service, and stays taken after removal.
                """CREATE TABLE module (
                    name        TEXT PRIMARY KEY,
                    address     TEXT NOT NULL,
                    issuer      TEXT NOT NULL,
                    manifest    TEXT NOT NULL,
                    digest      TEXT NOT NULL,
                    raised      TEXT NOT NULL,
                    role        TEXT REFERENCES role(id),
                    approved_by TEXT NOT NULL,
                    approved_at TEXT NOT NULL,
                    disabled_at TEXT,
                    removed_at  TEXT
                ) STRICT""",
            ),
        ),
    ),
)


class ModuleError(ValueError):
    """Why a module cannot be registered or changed like this."""


@lru_cache(maxsize=32)
def _parsed(raw: str) -> Manifest:
    return parse(raw.encode("utf-8"))


def scope_of(name: str, action: str | None = None) -> str:
    whole = f"module:{scope_segment(name)}"
    return whole if action is None else f"{whole}/{scope_segment(action)}"


@dataclass(frozen=True)
class Module:
    name: str
    address: str
    issuer: str
    raw: str
    digest: str
    raised: Mapping[str, Risk]
    role: str | None
    approved_by: str
    approved_at: str
    disabled_at: str | None
    removed_at: str | None

    @cached_property
    def manifest(self) -> Manifest:
        return _parsed(self.raw)

    def risk(self, action: ModuleAction) -> Risk:
        """What the module says, or stricter when a person said so (decision 9)."""
        return stricter(action.risk, self.raised.get(action.name, action.risk))


class Modules:
    _SELECT: Final = (
        "SELECT name, address, issuer, manifest, digest, raised, role, approved_by, approved_at,"
        " disabled_at, removed_at FROM module"
    )

    def __init__(self, store: Store) -> None:
        self._store = store

    @staticmethod
    def _module(r: sqlite3.Row | tuple[object, ...]) -> Module:
        raised = {str(k): Risk(v) for k, v in json.loads(str(r[5])).items()}
        text = [None if x is None else str(x) for x in r]
        return Module(
            str(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]), raised, text[6],
            str(r[7]), str(r[8]), text[9], text[10],
        )  # fmt: skip

    def all(self) -> list[Module]:
        """Every module that was not removed."""
        with self._store.reading() as conn:
            rows = conn.execute(self._SELECT + " WHERE removed_at IS NULL ORDER BY name").fetchall()
        return [self._module(r) for r in rows]

    def get(self, name: str, *, removed: bool = False) -> Module | None:
        with self._store.reading() as conn:
            row = conn.execute(self._SELECT + " WHERE name = ?", (name,)).fetchone()
        found = self._module(row) if row is not None else None
        return None if found is not None and found.removed_at and not removed else found

    def approve(
        self,
        manifest: Manifest,
        *,
        address: str,
        issuer: str,
        raised: Mapping[str, Risk],
        role: str | None,
        by: str,
    ) -> None:
        """Add a module, or use another text for one. Whether it is on does not change."""
        known = {a.name for a in manifest.actions}
        kept = {k: v.value for k, v in sorted(raised.items()) if k in known}
        with self._store.unit() as conn:
            before = self.get(manifest.name, removed=True)
            if before is not None and before.removed_at is not None:
                raise ModuleError("a module with this name was removed: a name is used once")
            if before is not None:
                # One that comes back later with other words needs a new choice.
                for gone in {a.name for a in before.manifest.actions} - known:
                    choices.forget(conn, scope_of(manifest.name, gone))
            conn.execute(
                "INSERT INTO module (name, address, issuer, manifest, digest, raised, role,"
                " approved_by, approved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (name) DO UPDATE SET address = excluded.address,"
                " issuer = excluded.issuer, manifest = excluded.manifest,"
                " digest = excluded.digest, raised = excluded.raised, role = excluded.role,"
                " approved_by = excluded.approved_by, approved_at = excluded.approved_at",
                (
                    manifest.name, address, issuer, manifest.raw, manifest.digest,
                    json.dumps(kept), role, by, utc_now(),
                ),
            )  # fmt: skip

    def new_version(self, module: Module, manifest: Manifest) -> None:
        """Take over a text that differs in its version number alone."""
        if not module.manifest.same_but_version(manifest):
            raise ValueError("this text needs a new yes")
        with self._store.unit() as conn:
            conn.execute(
                "UPDATE module SET manifest = ?, digest = ? WHERE name = ? AND digest = ?",
                (manifest.raw, manifest.digest, module.name, module.digest),
            )

    def turn(self, name: str, on: bool) -> None:
        with self._store.unit() as conn:
            conn.execute(
                "UPDATE module SET disabled_at = ? WHERE name = ?",
                (None if on else utc_now(), name),
            )

    def remove(self, name: str) -> None:
        """The name stays taken, so an old right never lands on another program."""
        with self._store.unit() as conn:
            choices.forget(conn, scope_of(name))
            conn.execute("UPDATE module SET removed_at = ? WHERE name = ?", (utc_now(), name))
