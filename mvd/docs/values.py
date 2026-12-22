"""Values: named, one-line values with every version kept.

A value fills a ``{{placeholder}}`` in a page, such as how long backups are kept. Secrets
never belong here: a value that looks like a private key, a token or an API key, or a key
that names a secret, is refused; keep those in the vault. A value that looks like a private
identifier (an IP address, a tailnet name, an e-mail address) is kept but never shown: a
read gives what it looks like, not the value. Removing a value adds a version without one.

Rewritten from the hub's handbook values; this module holds no permission logic.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from mvd.core.identity import Principal
from mvd.core.storage import Store, utc_now
from mvd.docs.pages import MAX_NOTE, PageError, PageNotFound, clean
from mvd.docs.privacy import CODES, findings

VALUE_READ = "docs.value.read"
VALUE_WRITE = "docs.value.write"
SCOPE_PREFIX = "value:"

MAX_VALUE = 2000
KEY = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_SECRETS = frozenset({"a private key", "a token", "an API key"})
_SECRET_KEY = re.compile(r"pass(word|phrase)?|secret|token|api[_.-]?key|private[_.-]?key", re.I)


class ValueProblem(PageError):
    """A request about a value that cannot be done as asked."""


class ValueNotFound(PageNotFound):
    """No such value."""


def check_key(key: object) -> str:
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ValueProblem("a value key is letters, digits, '.', '-' or '_', at most 64")
    return key


def scope(key: str) -> str:
    return SCOPE_PREFIX + check_key(key)


def check_value(key: object, value: object, reason: object = "") -> tuple[str, str | None, str]:
    """A key, value (None: remove) and reason, cleaned; refuses anything secret-like."""
    key = check_key(key)
    if _SECRET_KEY.search(key):
        raise ValueProblem("this key names a secret; secrets are kept in the vault, not here")
    reason = clean(reason, MAX_NOTE, "reason").strip()
    if findings(reason):
        raise ValueProblem("the reason seems to hold private data")
    if value is None:
        return key, None, reason
    if not isinstance(value, str) or "\n" in value or len(value) > MAX_VALUE:
        raise ValueProblem(f"a value is one line of at most {MAX_VALUE} characters")
    value = clean(value, MAX_VALUE, "value").strip()
    if not value:
        raise ValueProblem("a value needs text; send null to remove it")
    if _SECRETS & set(findings(value)):
        raise ValueProblem("this looks like a secret; secrets are kept in the vault, not here")
    return key, value, reason


@dataclass(frozen=True)
class Value:
    key: str
    version: int
    value: str | None
    reason: str
    author: str
    author_name: str
    created_at: str

    def to_json(self) -> dict[str, object]:
        """The value as shown: never a value that looks private."""
        looks_like = sorted(set(findings(self.value))) if self.value else []
        return {
            "key": self.key,
            "version": self.version,
            "set": self.value is not None,
            "value": None if looks_like else self.value,
            "hidden": bool(looks_like),
            "looks_like": looks_like,
            "looks_like_codes": [CODES[label] for label in looks_like],
            "reason": self.reason,
            "author": self.author,
            "author_name": self.author_name,
            "updated_at": self.created_at,
        }


_SELECT = """SELECT v.key, v.version, v.value, v.reason, v.author, p.name, v.created_at
    FROM docs_value v JOIN principal p ON p.id = v.author"""


def _value(row: sqlite3.Row | tuple[object, ...]) -> Value:
    return Value(
        key=str(row[0]),
        version=int(str(row[1])),
        value=None if row[2] is None else str(row[2]),
        reason=str(row[3]),
        author=str(row[4]),
        author_name=str(row[5]),
        created_at=str(row[6]),
    )


class Values:
    """Values and their versions in the core store."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def values(self) -> list[Value]:
        """The current version of every value that is set, by key."""
        # Fixed text only; no caller input in the query.
        query = (
            _SELECT  # noqa: S608
            + " WHERE v.version = (SELECT MAX(x.version) FROM docs_value x"
            " WHERE x.key = v.key) AND v.value IS NOT NULL ORDER BY v.key"
        )
        with self._store.reading() as conn:
            rows = conn.execute(query).fetchall()
        return [_value(r) for r in rows]

    def history(self, key: str) -> list[Value]:
        """Every version of one value, newest first."""
        check_key(key)
        with self._store.reading() as conn:
            rows = conn.execute(
                _SELECT + " WHERE v.key = ? ORDER BY v.version DESC", (key,)
            ).fetchall()
        if not rows:
            raise ValueNotFound("no such value")
        return [_value(r) for r in rows]

    def set(self, who: Principal, key: str, value: str | None, reason: str = "") -> Value:
        """Set a value, or remove it (None), as a new version."""
        key, value, reason = check_value(key, value, reason)
        with self._store.unit() as conn:
            row = conn.execute(
                "SELECT version, value FROM docs_value WHERE key = ? ORDER BY version DESC LIMIT 1",
                (key,),
            ).fetchone()
            current = int(row[0]) if row else 0
            last = None if row is None or row[1] is None else str(row[1])
            if last == value:
                raise ValueProblem("nothing changed" if row else "no such value")
            conn.execute(
                "INSERT INTO docs_value (key, version, value, reason, author, actor, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, current + 1, value, reason, who.id, who.actor[:900], utc_now()),
            )
        return self.history(key)[0]
