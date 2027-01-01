"""Moving one object to another scope without changing who reaches it (ADR 0012 decision 5).

Some objects (a vault item) can move from one scope to another. Grants are given on scopes,
so a move by itself would take rights away (from whoever only holds the old place) and hand
them out (to whoever holds the new one). :func:`carry` changes the grants along, inside the
caller's transaction, so that every holder has the same rights in the same mode on the
object as before:

- a holder is a principal with its own grants or a role. Whoever acts, acts with
  the grants of some of these, so what is equal for each is equal for everyone;
- who loses it at the new place gets the same action and mode there on the object alone,
  never on the place around it. The rule that nobody grants more than they hold does not
  apply: nobody gets anything they did not have;
- who would gain it is kept out with an exception (``keep_out``), or is accepted by name;
  otherwise :class:`Widens` stops the move;
- a token limited to the old place keeps the object next to its own limit. A token limited
  to the new place, on a principal that reached the object all along, would gain it too.
  A limit has no exceptions, so that one can only be accepted.

A grant that is already stricter at the new place counts as a change as well: a program that
read freely would then wait for an approval.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from mvd.core import ends, idle
from mvd.core.given import Way, giving, record
from mvd.core.identity import Restriction
from mvd.core.permissions import (
    MAX_EXCLUDED,
    Grant,
    GrantError,
    Holder,
    HolderGrant,
    Mode,
    Permissions,
    stricter,
    strictest,
)
from mvd.core.storage import Store, utc_now

# action -> mode, per holder: ``principal:<id>``, ``role:<id>``, ``token:<id>``.
Reach = Mapping[str, Mapping[str, Mode]]


@dataclass(frozen=True)
class Change:
    """What one holder would do differently: ``before`` is None for a gain."""

    holder: str
    action: str
    before: Mode | None
    after: Mode


class Widens(Exception):
    """The move changes who reaches the object, and nobody accepted that."""

    def __init__(self, changes: Sequence[Change]) -> None:
        super().__init__("the new place gives others access, or asks for an approval")
        self.changes = tuple(changes)


@dataclass(frozen=True)
class Carried:
    kept: int  # rights that got a grant or a limit of their own at the new place
    kept_out: tuple[str, ...]  # the grants that got an exception
    changes: tuple[Change, ...]  # what the caller accepted


def reach(perms: Permissions, scope: str, actions: Sequence[str]) -> dict[str, dict[str, Mode]]:
    """Every holder that reaches ``scope`` with one of ``actions``, and in what mode: the
    strictest of its own grants that cover it. A disabled principal or role counts too,
    because it can be switched on again."""
    return _reach(perms, _all_grants(perms), scope, actions)


def _reach(
    perms: Permissions,
    everybody: Mapping[str, Sequence[Grant | HolderGrant]],
    scope: str,
    actions: Sequence[str],
) -> dict[str, dict[str, Mode]]:
    found: dict[str, dict[str, Mode]] = {}
    for key, grants in everybody.items():
        held = {a: mode for a in actions if (mode := perms.grants_mode(grants, a, scope))}
        if held:
            found[key] = held
    return found


def _all_grants(perms: Permissions) -> dict[str, list[Grant | HolderGrant]]:
    with perms.store.reading() as conn:
        people = [r[0] for r in conn.execute("SELECT DISTINCT principal FROM grant_entry")]
        roles = [r[0] for r in conn.execute("SELECT DISTINCT role FROM holder_grant")]
    found: dict[str, list[Grant | HolderGrant]] = {}
    for p in people:
        found[f"principal:{p}"] = list(perms.grants_of(str(p)))
    for r in roles:
        found[f"role:{r}"] = list(perms.holder_grants(Holder("role", str(r))))
    return found


def _adding(perms: Permissions) -> dict[str, list[Grant | HolderGrant]]:
    """The single rights that also count for who signs in with a role (ADR 0028 decision 22).
    A move compares them apart: one that sleeps there must not wake up."""
    with perms.store.reading() as conn:
        people = conn.execute("SELECT DISTINCT principal FROM grant_entry WHERE adds_up = 1")
        ids = [str(row[0]) for row in people.fetchall()]
    return {f"principal:{p}": [*perms.grants_of(p, adding=True)] for p in ids}


@dataclass(frozen=True)
class _Token:
    """A token with a limit of its own, and the holders whose grants it can act with."""

    limit: Restriction
    sources: tuple[str, ...]


def _tokens(conn: sqlite3.Connection) -> dict[str, _Token]:
    """Every limited token that was not taken back and did not run out, also of someone who
    is disabled now. Its principal acts as itself or as any role it fills."""
    rows = conn.execute(
        "SELECT id, principal, patterns, scope, also FROM token WHERE patterns IS NOT NULL"
        " AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > ?)",
        (utc_now(),),
    ).fetchall()
    found = {}
    for token, principal, patterns, scope, also in rows:
        roles = conn.execute(
            "SELECT DISTINCT role FROM assignment WHERE ended_at IS NULL AND principal = ?",
            (principal,),
        ).fetchall()
        found[str(token)] = _Token(
            Restriction(tuple(json.loads(patterns)), scope, tuple(json.loads(also or "[]"))),
            (
                f"principal:{principal}",
                *(f"role:{r[0]}" for r in roles),
            ),
        )
    return found


def _keep_tokens(
    perms: Permissions,
    conn: sqlite3.Connection,
    tokens: Mapping[str, _Token],
    old: str,
    new: str,
    actions: Sequence[str],
) -> int:
    """A token limited to the old place gets the object at its new place next to its limit.
    What it had of the old place by name goes, so nothing put there later is within it."""
    count = 0
    for token, one in tokens.items():
        if any(
            perms.within_limit(one.limit, a, old) and not perms.within_limit(one.limit, a, new)
            for a in actions
        ):
            conn.execute(
                "UPDATE token SET also = ? WHERE id = ?",
                (json.dumps(sorted({*one.limit.also, new} - {old})), token),
            )
            count += 1
        elif old in one.limit.also:
            conn.execute(
                "UPDATE token SET also = ? WHERE id = ?",
                (json.dumps(sorted({*one.limit.also} - {old})), token),
            )
    return count


def _token_gains(
    perms: Permissions,
    tokens: Mapping[str, _Token],
    old: str,
    new: str,
    before: Reach,
    after: Reach,
) -> list[Change]:
    """What a limited token would do with the object from now on and could not before: a token
    limited to the new place, or one that acts for a holder that gains. ``tokens`` are as
    they were before the move."""
    found = []
    for token, one in sorted(tokens.items()):
        held: dict[str, Mode] = {}
        for source in one.sources:
            for action, mode in after.get(source, {}).items():
                held[action] = strictest([mode, held.get(action, Mode.FREE)])
        found += [
            Change(f"token:{token}", action, None, mode)
            for action, mode in sorted(held.items())
            if (
                any(action in set(after.get(s, {})) - set(before.get(s, {})) for s in one.sources)
                if perms.within_limit(one.limit, action, old)
                else perms.within_limit(one.limit, action, new)
            )
        ]
    return found


def carry(
    perms: Permissions,
    old: str,
    new: str,
    actions: Sequence[str],
    *,
    by: str,
    keep_out: bool = False,
    accept: Collection[str] = (),
) -> Carried:
    """Give every holder on ``new`` what it had on ``old``, and nobody more. ``accept`` names
    the holders whose changes are fine; any other change raises :class:`Widens`. Call it in
    the transaction that moves the object: an exception takes everything back."""
    if not perms.scope_ok(old) or not perms.scope_ok(new) or old == new:
        raise GrantError("invalid scope")
    store: Store = perms.store
    with store.unit() as conn:
        before = reach(perms, old, actions)
        adding = _reach(perms, _adding(perms), old, actions)
        was, was_adding, rules = _all_grants(perms), _adding(perms), _rules(conn)
        today = datetime.now(UTC)  # once: a second later a right with the same rule seems longer
        spans = _spans(perms, was, old, actions, rules)
        spans_adding = _spans(perms, was_adding, old, actions, rules)
        tokens = _tokens(conn)
        # A right on the object itself goes along with it.
        kept = 0
        for table in ("grant_entry", "holder_grant"):
            kept += conn.execute(
                f"UPDATE {table} SET scope = ? WHERE scope = ?",  # noqa: S608 (fixed table names)
                (new, old),
            ).rowcount
        kept_out: tuple[str, ...] = ()
        if keep_out:
            kept_out = _keep_out(
                perms,
                conn,
                new,
                actions,
                rules,
                today,
                (before, spans),
                (adding, spans_adding),
            )
        there = _spans(perms, _adding(perms), new, actions, _rules(conn))
        kept += _give_missing(conn, new, by, spans_adding, there, adds=True)
        there = _spans(perms, _all_grants(perms), new, actions, _rules(conn))
        kept += _give_missing(conn, new, by, spans, there, adds=False)
        kept += _keep_tokens(perms, conn, tokens, old, new, actions)
        after = reach(perms, new, actions)
        changes = _changes(before, after)
        told = {(c.holder, c.action): c for c in changes}
        for change in _changes(adding, _reach(perms, _adding(perms), new, actions)):
            said = told.get((change.holder, change.action))
            if said is not None and said.before is not None and change.before is None:
                # Without a role only the mode changes; signed in with one it is new.
                changes[changes.index(said)] = change
            # Stricter with a role alone takes nothing from anybody that was not said already.
            elif said is None and (change.before is None or stricter(change.before, change.after)):
                changes.append(change)
        gained = {(c.holder, c.action) for c in changes if c.before is None}
        for one, other in ((was, _all_grants(perms)), (was_adding, _adding(perms))):
            for change in _later(perms, (one, rules), (other, _rules(conn)), old, new, actions):
                if (change.holder, change.action) not in gained:
                    gained.add((change.holder, change.action))
                    changes.append(change)
        changes += _token_gains(perms, tokens, old, new, before, after)
        if any(c.holder not in accept for c in changes):
            raise Widens(changes)
        return Carried(kept, kept_out, tuple(changes))


@dataclass(frozen=True)
class _Span:
    """How long a right goes on: until ``now`` when nobody uses it, and by ``rule`` never past
    its last moment (:mod:`mvd.core.idle`)."""

    now: str | None
    rule: idle.Idle | None = None

    @property
    def most(self) -> str | None:
        return self.rule.last if self.rule is not None else self.now

    def unused(self, today: datetime) -> str | None:
        """When it stops if nobody uses it from ``today`` on. Not from the last use: that differs
        for two rights with the same rule, and tells nothing about what somebody was given."""
        if self.rule is None:
            return self.now
        stops = (today + timedelta(days=self.rule.days)).isoformat(timespec="seconds")
        return stops if ends.outlasts(self.rule.last, stops) else self.rule.last

    def covers(self, other: _Span, today: datetime) -> bool:
        """Whether this was given for at least as long as ``other``, however much or little it is
        used: what stops without use counts as used today."""
        return not ends.outlasts(other.most, self.unused(today)) or self._renews_as(other)

    def still_covers(self, other: _Span) -> bool:
        """The same from how it stands now, with the days that nobody used it."""
        return not ends.outlasts(other.most, self.now) or (
            self._renews_as(other) and not ends.outlasts(other.now, self.now)
        )

    def _renews_as(self, other: _Span) -> bool:
        """Whether use keeps it as easily, and for as long."""
        mine, its = self.rule, other.rule
        return (
            mine is not None
            and its is not None
            and mine.days >= its.days
            and not ends.outlasts(its.last, mine.last)
        )


FOREVER = _Span(None)
Rules = Mapping[str, idle.Idle]
Spans = dict[tuple[str, str], list[tuple[Mode, _Span]]]


def _rules(conn: sqlite3.Connection) -> dict[str, idle.Idle]:
    """What stops without use, of every single right."""
    rows = conn.execute("SELECT subject, days, last FROM idle WHERE kind = 'right'").fetchall()
    return {str(r[0]): idle.Idle(int(r[1]), None if r[2] is None else str(r[2])) for r in rows}


def _span(grant: Grant | HolderGrant, rules: Rules) -> _Span:
    return _Span(getattr(grant, "ends_at", None), rules.get(grant.id))


def _spans(
    perms: Permissions,
    everybody: Mapping[str, Sequence[Grant | HolderGrant]],
    scope: str,
    actions: Sequence[str],
    rules: Rules,
) -> Spans:
    """``(holder, action)`` with every right for it at ``scope``: its mode and how long it goes
    on. All of them, since none of several needs to last longest in every case."""
    found: Spans = {}
    for holder, grants in everybody.items():
        for action in actions:
            for grant in grants:
                mode = perms.grants_mode([grant], action, scope)
                if mode is not None:
                    found.setdefault((holder, action), []).append((mode, _span(grant, rules)))
    return found


def _holds(rights: Sequence[tuple[Mode, _Span]], mode: Mode, span: _Span) -> bool:
    """Whether one of ``rights`` lasts at least as long in every case and is as strict or stricter:
    the strictest that stands decides, so ``mode`` for ``span`` adds nothing to it."""
    return any(not stricter(mode, m) and one.still_covers(span) for m, one in rights)


def _needed(rights: Sequence[tuple[Mode, _Span]]) -> list[tuple[Mode, _Span]]:
    """Those that add something to the others."""
    found: list[tuple[Mode, _Span]] = []
    for one in rights:
        if not _holds(found, *one):
            found = [*(other for other in found if not _holds([one], *other)), one]
    return found


def _kept_back(rights: Sequence[tuple[Mode, _Span]], mode: Mode, span: _Span) -> bool:
    """Whether one as strict as ``mode`` stands as long as ``span`` can, whoever uses what."""
    return any(
        not stricter(mode, m) and one.rule is None and not ends.outlasts(span.most, one.now)
        for m, one in rights
    )


def _later(
    perms: Permissions,
    was: tuple[Mapping[str, Sequence[Grant | HolderGrant]], Rules],
    now: tuple[Mapping[str, Sequence[Grant | HolderGrant]], Rules],
    old: str,
    new: str,
    actions: Sequence[str],
) -> list[Change]:
    """What a holder gets at ``new`` when something ends: it has it there and had it no more at
    ``old`` by then, or only stricter. Told as a gain, though it has the same today. Looked at
    three times: with everything used all the time, with nothing used, and with only what holds
    back unused, since a free right for more actions can go on by the use of another one. And each
    right there has to be covered by one here."""
    found = []
    today = datetime.now(UTC)
    for holder, grants in now[0].items():
        had = was[0].get(holder, ())
        if all(getattr(g, "ends_at", None) is None for g in (*had, *grants)):
            continue
        for action in actions:
            for unused in ((), (Mode.FREE, Mode.REPORT, Mode.APPROVE), (Mode.REPORT, Mode.APPROVE)):
                here, there = (
                    [
                        (g, span.unused(today) if g.mode in unused else span.most)
                        for g in some
                        for span in (_span(g, rules),)
                    ]
                    for some, rules in ((had, was[1]), (grants, now[1]))
                )
                gain = next(
                    (
                        after
                        for moment in sorted({end for _, end in (*here, *there) if end})
                        for before, after in [
                            tuple(
                                perms.grants_mode(
                                    [g for g, end in some if ends.outlasts(end, moment)],
                                    action,
                                    scope,
                                )
                                for some, scope in ((here, old), (there, new))
                            )
                        ]
                        if after is not None and (before is None or stricter(before, after))
                    ),
                    None,
                )
                if gain is not None:
                    found.append(Change(holder, action, None, gain))
                    break
            else:
                # Used now and then, one can outlast all the others: then it is right by right.
                own, new_ones = (
                    [
                        (mode, _span(g, rules))
                        for g in some
                        if (mode := perms.grants_mode([g], action, scope)) is not None
                    ]
                    for some, rules, scope in ((had, was[1], old), (grants, now[1], new))
                )
                longer = [
                    mode
                    for mode, span in new_ones
                    if not any(
                        one.covers(span, today)
                        # A stricter one has to hold it back there as long, used or not.
                        and (not stricter(m, mode) or _kept_back(new_ones, m, span))
                        for m, one in own
                    )
                ]
                if longer:
                    found.append(Change(holder, action, None, strictest(longer)))
    return found


def _give_missing(
    conn: sqlite3.Connection, new: str, by: str, spans: Spans, there: Spans, *, adds: bool
) -> int:
    """What a holder had (``spans``) and does not have at ``new``, or looser, or for a shorter time
    in some case (``there``), as a right on it alone: one for each that adds something, in its own
    mode, so that what comes free when a stricter one ends does so there too."""
    count = 0
    for (holder, action), rights in spans.items():
        for mode, span in _needed(rights):
            if not _holds(there.get((holder, action), ()), mode, span):
                _give(conn, holder, action, new, mode, by, span, adds=adds)
                count += 1
    return count


def _changes(before: Reach, after: Reach) -> list[Change]:
    for holder, held in before.items():
        if set(held) - set(after.get(holder, {})):
            raise RuntimeError("a move took a right away")  # never: it was given just now
    found = []
    for holder in sorted(after):
        for action, mode in sorted(after[holder].items()):
            had = before.get(holder, {}).get(action)
            if had is not mode:
                found.append(Change(holder, action, had, mode))
    return found


def _keep_out(
    perms: Permissions,
    conn: sqlite3.Connection,
    new: str,
    actions: Sequence[str],
    rules: Rules,
    today: datetime,
    before: tuple[Reach, Spans],
    adding: tuple[Reach, Spans],
) -> tuple[str, ...]:
    """An exception for the object in every grant that would hand out more than before, or for
    longer. What the same grant gave rightly comes back as a grant on the object alone."""
    done = []
    adds = {grant.id for grants in _adding(perms).values() for grant in grants}
    for holder, grants in _all_grants(perms).items():
        for grant in grants:
            held, spans = adding if grant.id in adds else before
            had, last = held.get(holder, {}), _span(grant, rules)
            gives = [a for a in actions if perms.grants_mode([grant], a, new)]
            if not any(
                a not in had
                or not any(one.covers(last, today) for _, one in spans[holder, a])
                # Freer than what held it back there and can stop for not being used.
                or (
                    stricter(had[a], grant.mode)
                    and any(
                        one.rule is not None and stricter(m, grant.mode)
                        for m, one in _needed(spans[holder, a])
                    )
                )
                for a in gives
            ):
                continue
            table = "holder_grant" if isinstance(grant, HolderGrant) else "grant_entry"
            if grant.scope == new:
                # Left from an object that was here before; an exception is always inside.
                conn.execute(f"DELETE FROM {table} WHERE id = ?", (grant.id,))  # noqa: S608
            else:
                cut = sorted({*grant.excluded, new})
                if len(cut) > MAX_EXCLUDED:
                    raise GrantError(f"at most {MAX_EXCLUDED} exceptions in one grant")
                conn.execute(
                    f"UPDATE {table} SET excluded = ? WHERE id = ?",  # noqa: S608
                    (json.dumps(cut), grant.id),
                )
            done.append(grant.id)
    return tuple(done)


def _give(
    conn: sqlite3.Connection,
    holder: str,
    action: str,
    scope: str,
    mode: Mode,
    by: str,
    until: _Span = FOREVER,
    *,
    adds: bool,
) -> None:
    kind, _, target = holder.partition(":")
    values = (action, scope, mode.value, f"move by {by}", utc_now(), target)
    if kind == "principal":
        conn.execute(
            "INSERT INTO grant_entry (id, pattern, scope, mode, granted_by, granted_at, principal,"
            " adds_up, ends_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (grant := "g_" + secrets.token_hex(8), *values, int(adds), until.now),
        )
        if until.rule is not None:  # it goes on by use there too, from the same day
            idle.keep(conn, "right", grant, target, until.rule.last, until.rule.days)
    else:
        conn.execute(
            "INSERT INTO holder_grant (id, pattern, scope, mode, granted_by, granted_at,"
            " role) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (grant := "hg_" + secrets.token_hex(8), *values),
        )
    with giving(Way.MVD):
        record(conn, grant)


def left(perms: Permissions, scope: str) -> None:
    """The object really left ``scope``: the exceptions for it there go, so they do not pile
    up. Until then they still hide it from who may not see it."""
    with perms.store.unit() as conn:
        _drop_exceptions(conn, scope)


def _drop_exceptions(conn: sqlite3.Connection, scope: str) -> None:
    for table in ("grant_entry", "holder_grant"):
        rows = conn.execute(
            f"SELECT id, excluded FROM {table} WHERE excluded IS NOT NULL"  # noqa: S608
        ).fetchall()
        for grant, excluded in rows:
            if scope in (cut := json.loads(excluded)):
                cut.remove(scope)
                conn.execute(
                    f"UPDATE {table} SET excluded = ? WHERE id = ?",  # noqa: S608
                    (json.dumps(cut) if cut else None, grant),
                )


def forget(perms: Permissions, scope: str) -> None:
    """Nothing is at ``scope`` any more, and something else may come there: the grants on it,
    the exceptions for it, what tokens have of it by name and open approvals for it go. Only
    for the scope of one object that was moved away."""
    with perms.store.unit() as conn:
        for table in ("grant_entry", "holder_grant"):
            conn.execute(f"DELETE FROM {table} WHERE scope = ?", (scope,))  # noqa: S608
        idle.forget(conn)
        _drop_exceptions(conn, scope)
        for table in ("approval", "proposal"):
            conn.execute(
                f"UPDATE {table} SET expires_at = ? WHERE scope = ? AND expires_at > ?"  # noqa: S608
                " AND status IN ('pending', 'escalated', 'approved')",
                (utc_now(), scope, utc_now()),
            )
        rows = conn.execute("SELECT id, also FROM token WHERE also IS NOT NULL").fetchall()
        for token, also in rows:
            if scope in (left := json.loads(also)):
                left.remove(scope)
                conn.execute(
                    "UPDATE token SET also = ? WHERE id = ?",
                    (json.dumps(left) if left else None, token),
                )


__all__ = ["Carried", "Change", "Reach", "Widens", "carry", "forget", "left", "reach"]
