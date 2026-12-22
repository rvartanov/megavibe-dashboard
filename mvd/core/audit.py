"""The audit chain: an append-only, hash-chained log in SQLite.

Each entry holds ``seq``, ``time``, ``actor``, ``action``, ``target``,
``outcome``, ``prev_hash`` and ``hash``. The hash is SHA-256 over a canonical
JSON form of every other field, so changing, removing or reordering an entry
breaks the chain. Triggers refuse UPDATE and DELETE on the table; that guards
against mistakes, not against someone who can write the file.

A hash chain alone cannot show that its tail was cut off or that it was
rewritten whole. :meth:`AuditChain.head` therefore returns a
:class:`Checkpoint` (a count and a digest, nothing else) to be kept elsewhere,
and :func:`verify_entries` checks the chain against earlier checkpoints.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mvd.core.storage import (
    Migration,
    Schema,
    Store,
    check_not_newer,
    open_read_only,
    utc_now,
)

GENESIS = "0" * 64
FORMAT = "mvd-audit-1"

SCHEMA = Schema(
    "audit",
    (
        Migration(
            1,
            "create audit_log",
            (
                """CREATE TABLE audit_log (
                    seq INTEGER PRIMARY KEY,
                    time TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    hash TEXT NOT NULL
                ) STRICT""",
                """CREATE TRIGGER audit_log_no_update BEFORE UPDATE ON audit_log
                   BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END""",
                """CREATE TRIGGER audit_log_no_delete BEFORE DELETE ON audit_log
                   BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END""",
            ),
        ),
    ),
)

_FIELDS = ("seq", "time", "actor", "action", "target", "outcome", "prev_hash", "hash")


@dataclass(frozen=True)
class Entry:
    seq: int
    time: str
    actor: str
    action: str
    target: str
    outcome: str
    prev_hash: str
    hash: str


@dataclass(frozen=True)
class Checkpoint:
    """The head of a chain: how many entries, and the hash of the last one."""

    count: int
    digest: str

    def to_json(self) -> dict[str, Any]:
        return {"count": self.count, "digest": self.digest}

    @classmethod
    def from_json(cls, data: object) -> Checkpoint:
        if not isinstance(data, dict) or set(data) != {"count", "digest"}:
            raise ValueError("a checkpoint is an object with exactly count and digest")
        count, digest = data["count"], data["digest"]
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise ValueError("checkpoint count must be a non-negative integer")
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError("checkpoint digest must be 64 hexadecimal characters")
        int(digest, 16)
        return cls(count, digest.lower())


@dataclass(frozen=True)
class Problem:
    """One thing wrong with a chain. ``kind`` is a stable code."""

    kind: str  # hash_mismatch | missing_entry | broken_link | truncated | checkpoint_mismatch
    seq: int


@dataclass(frozen=True)
class VerifyResult:
    count: int
    head: Checkpoint
    problems: tuple[Problem, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return not self.problems


def entry_hash(
    seq: int, time: str, actor: str, action: str, target: str, outcome: str, prev_hash: str
) -> str:
    """SHA-256 over the canonical JSON form of one entry."""
    canonical = json.dumps(
        {
            "format": FORMAT,
            "seq": seq,
            "time": time,
            "actor": actor,
            "action": action,
            "target": target,
            "outcome": outcome,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _check_text(name: str, value: str) -> None:
    if not isinstance(value, str) or not value or len(value) > 1000:
        raise ValueError(f"audit {name} must be a non-empty text of at most 1000 characters")


def verify_entries(
    entries: Iterable[Entry], checkpoints: Sequence[Checkpoint] = ()
) -> VerifyResult:
    """Check a chain, and check it against earlier checkpoints.

    Detects a changed entry (its hash no longer matches), a removed entry (a
    gap in ``seq``), a broken link (``prev_hash`` is not the hash before it),
    a cut-off tail (a checkpoint saw more entries than there are now) and a
    rewritten chain (the entry a checkpoint saw has another hash now).
    """
    problems: list[Problem] = []
    hash_at: dict[int, str] = {0: GENESIS}
    prev_hash = GENESIS
    expected_seq = 1
    count = 0
    for entry in entries:
        count += 1
        if entry.seq != expected_seq:
            problems.append(Problem("missing_entry", expected_seq))
        computed = entry_hash(
            entry.seq,
            entry.time,
            entry.actor,
            entry.action,
            entry.target,
            entry.outcome,
            entry.prev_hash,
        )
        if computed != entry.hash:
            problems.append(Problem("hash_mismatch", entry.seq))
        if entry.prev_hash != prev_hash:
            problems.append(Problem("broken_link", entry.seq))
        hash_at[entry.seq] = entry.hash
        prev_hash = entry.hash
        expected_seq = entry.seq + 1
    last_seq = expected_seq - 1
    for checkpoint in checkpoints:
        if checkpoint.count > last_seq:
            problems.append(Problem("truncated", checkpoint.count))
        elif hash_at.get(checkpoint.count) != checkpoint.digest:
            problems.append(Problem("checkpoint_mismatch", checkpoint.count))
    head = Checkpoint(count, prev_hash)
    return VerifyResult(count, head, tuple(problems))


def read_entries(conn: sqlite3.Connection) -> Iterable[Entry]:
    rows = conn.execute(f"SELECT {', '.join(_FIELDS)} FROM audit_log ORDER BY seq")  # noqa: S608
    for row in rows:
        yield Entry(int(row[0]), *(str(v) for v in row[1:]))


class AuditChain:
    """The audit log of one store."""

    def __init__(self, store: Store, clock: Callable[[], str] = utc_now) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the audit schema")
        self._store = store
        self._clock = clock

    def append(self, actor: str, action: str, target: str, outcome: str) -> Entry:
        for name, value in (
            ("actor", actor),
            ("action", action),
            ("target", target),
            ("outcome", outcome),
        ):
            _check_text(name, value)
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            seq, prev_hash = (int(row[0]) + 1, str(row[1])) if row else (1, GENESIS)
            time = self._clock()
            digest = entry_hash(seq, time, actor, action, target, outcome, prev_hash)
            conn.execute(
                f"INSERT INTO audit_log ({', '.join(_FIELDS)}) "  # noqa: S608
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (seq, time, actor, action, target, outcome, prev_hash, digest),
            )
        return Entry(seq, time, actor, action, target, outcome, prev_hash, digest)

    def head(self) -> Checkpoint:
        """The checkpoint payload: the entry count and the last hash."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT COUNT(*), (SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1) "
                "FROM audit_log"
            ).fetchone()
        return Checkpoint(int(row[0]), str(row[1]) if row[1] else GENESIS)

    def entries(self) -> list[Entry]:
        with self._store.reading() as conn:
            return list(read_entries(conn))

    def recent(self, limit: int, actor: str | None = None) -> list[Entry]:
        """The newest ``limit`` entries, newest first. With ``actor`` (``agent:<name>``,
        ``person:<name>`` or ``role:<name>``) only those that name it as acting, also when it
        acted as a role or for someone."""
        only = (
            "WHERE instr(' ' || replace(actor, ',', ' ') || ' ', ' ' || ? || ' ') > 0 "
            if actor
            else ""
        )
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(_FIELDS)} FROM audit_log {only}ORDER BY seq DESC LIMIT ?",  # noqa: S608
                (actor, limit) if actor else (limit,),
            ).fetchall()
        return [Entry(int(r[0]), *(str(v) for v in r[1:])) for r in rows]

    def search(
        self,
        limit: int,
        *,
        before: int | None = None,
        actor: str | None = None,
        action: str | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> list[Entry]:
        """Up to ``limit`` entries, newest first, filtered.

        ``before`` pages back (entries with a lower ``seq``), ``actor`` matches part of the
        actor case-insensitively, or with a kind (``agent:<name>``) that whole name and no longer
        one, ``action`` is a prefix, and ``since``/``until`` bound the
        time (``since`` inclusive, ``until`` exclusive; UTC ISO 8601 as written here).
        """
        where: list[str] = []
        params: list[Any] = []
        if before is not None:
            where.append("seq < ?")
            params.append(before)
        if actor:
            if ":" in actor:
                where.append("instr(' ' || replace(actor, ',', ' ') || ' ', ' ' || ? || ' ') > 0")
            else:
                where.append("instr(lower(actor), lower(?)) > 0")
            params.append(actor)
        if action:
            where.append("substr(action, 1, ?) = ?")
            params.extend((len(action), action))
        if since:
            where.append("time >= ?")
            params.append(since)
        if until:
            where.append("time < ?")
            params.append(until)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        params.append(limit)
        with self._store.reading() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(_FIELDS)} FROM audit_log{clause}"  # noqa: S608 (constant parts)
                " ORDER BY seq DESC LIMIT ?",
                params,
            ).fetchall()
        return [Entry(int(r[0]), *(str(v) for v in r[1:])) for r in rows]

    def verify(self, checkpoints: Sequence[Checkpoint] = ()) -> VerifyResult:
        with self._store.reading() as conn:
            return verify_entries(read_entries(conn), checkpoints)


def verify_file(path: Path, checkpoints: Sequence[Checkpoint] = ()) -> VerifyResult:
    """Verify the audit chain in a database file, opened read-only."""
    conn = open_read_only(path)
    try:
        check_not_newer(conn, (SCHEMA,))
        conn.execute("BEGIN")
        return verify_entries(read_entries(conn), checkpoints)
    finally:
        conn.close()
