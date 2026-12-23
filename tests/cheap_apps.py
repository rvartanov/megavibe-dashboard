"""Makes building an app cheap in the tests, without changing what it does.

Nearly every test builds one or more apps and then calls a few routes. Building one means some
hundred migrations, a slow password hash and everything FastAPI works out per route. The work
whose result is the same every time is done once per test process, or only when it is used:

- a new database is a copy of one that went through the migrations before;
- passwords are hashed with the smallest cost;
- the validator of a parameter or an answer is made at its first use. A type that has none still
  fails: at the first call, and in the test that asks for the description of the whole API;
- the signature of a function without default values is read once.

A test of one of these things itself uses the module directly: ``mvd.core.storage.Store`` and
the programs that tests start are untouched.
"""

from __future__ import annotations

import inspect
import sqlite3
from collections.abc import Callable
from functools import cached_property, partial
from types import CodeType, FunctionType
from typing import Any

import argon2
from fastapi._compat import v2
from fastapi.dependencies import utils

import mvd.app
import mvd.core.credentials
from mvd.core.storage import Schema, Store


class CopiedStore(Store):
    """A store whose new, empty database starts as a copy of a migrated one."""

    _migrated: dict[tuple[Schema, ...], sqlite3.Connection] = {}  # noqa: RUF012

    def _migrate(self) -> None:
        if self._conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            super()._migrate()
            return
        ready = self._migrated.get(self.schemas)
        if ready is None:
            super()._migrate()
            ready = sqlite3.connect(":memory:", check_same_thread=False)
            self._conn.backup(ready)
            self._migrated[self.schemas] = ready
        else:
            ready.backup(self._conn)


def _prepare_fields_later() -> None:
    prepare: Any = v2.ModelField.__post_init__

    def adapter(field: v2.ModelField) -> Any:
        prepare(field)  # sets the attribute of the same name, which is used from then on
        return field.__dict__["_type_adapter"]

    def later(field: v2.ModelField) -> None:
        """Nothing yet: ``adapter`` does it."""

    lazy = cached_property(adapter)
    lazy.__set_name__(v2.ModelField, "_type_adapter")
    field_class: Any = v2.ModelField
    field_class._type_adapter = lazy
    field_class.__post_init__ = later


def _read_signatures_once() -> None:
    read = utils._get_signature
    known: dict[CodeType, inspect.Signature] = {}

    def signature(call: Callable[..., Any]) -> inspect.Signature:
        # Routes are functions inside a function: made anew for each app from the same code.
        # Default values and annotations that are no text can differ each time, so not those.
        if (
            type(call) is not FunctionType
            or call.__defaults__
            or call.__kwdefaults__
            or call.__dict__
            or not all(isinstance(a, str) for a in call.__annotations__.values())
        ):
            return read(call)
        found = known.get(call.__code__)
        if found is None:
            found = known[call.__code__] = read(call)
        return found

    utils._get_signature = signature


def install() -> None:
    app: Any = mvd.app
    if app.Store is CopiedStore:
        return
    app.Store = CopiedStore
    credentials: Any = mvd.core.credentials
    credentials.PasswordHasher = partial(
        argon2.PasswordHasher, time_cost=1, memory_cost=8, parallelism=1
    )
    _prepare_fields_later()
    _read_signatures_once()
