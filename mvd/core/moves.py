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
        until = _ends(perms, was, old, actions, rules)
        until_adding = _ends(perms, was_adding, old, actions, rules)
        today = datetime.now(UTC)  # once: a second later a right with the same rule seems longer
        unused = _unused(perms, was, old, actions, rules, today)
        unused_adding = _unused(perms, was_adding, old, actions, rules, today)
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
                (before, until, unused),
                (adding, until_adding, unused_adding),
            )
        now = _reach(perms, _adding(perms), new, actions)
        there = _ends(perms, _adding(perms), new, actions, _rules(conn), now)
        kept += _give_missing(conn, adding, now, new, by, until_adding, there, adds=True)
        there = _unused(perms, _adding(perms), new, actions, _rules(conn), today)
        kept += _give_unused(conn, adding, new, by, unused_adding, there, today, adds=True)
        now = reach(perms, new, actions)
        there = _ends(perms, _all_grants(perms), new, actions, _rules(conn), now)
        kept += _give_missing(conn, before, now, new, by, until, there, adds=False)
        there = _unused(perms, _all_grants(perms), new, actions, _rules(conn), today)
        kept += _give_unused(conn, before, new, by, unused, there, today, adds=False)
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

    def outlasts(self, other: _Span) -> bool:
        """Whether it can go on for longer; with the same last moment, when it takes more days
        without use to stop, or does not stop for that at all."""
        if self.most != other.most:
            return ends.outlasts(self.most, other.most)
        if self.rule is None or other.rule is None:
            return self.rule is None and other.rule is not None
        return self.rule.days > other.rule.days

    def unused(self, today: datetime) -> str | None:
        """When it stops if nobody uses it from ``today`` on. Not from the last use: that differs
        for two rights with the same rule, and tells nothing about what somebody was given."""
        if self.rule is None:
            return self.now
        stops = (today + timedelta(days=self.rule.days)).isoformat(timespec="seconds")
        return stops if ends.outlasts(self.rule.last, stops) else self.rule.last

    def lasts_unused(self, other: _Span, today: datetime) -> bool:
        """Whether it goes on for longer than ``other`` when nobody uses either."""
        return ends.outlasts(self.unused(today), other.unused(today))


FOREVER = _Span(None)
Rules = Mapping[str, idle.Idle]
Until = dict[tuple[str, str], _Span]


def _rules(conn: sqlite3.Connection) -> dict[str, idle.Idle]:
    """What stops without use, of every single right."""
    rows = conn.execute("SELECT subject, days, last FROM idle WHERE kind = 'right'").fetchall()
    return {str(r[0]): idle.Idle(int(r[1]), None if r[2] is None else str(r[2])) for r in rows}


def _span(grant: Grant | HolderGrant, rules: Rules) -> _Span:
    return _Span(getattr(grant, "ends_at", None), rules.get(grant.id))


def _ends(
    perms: Permissions,
    everybody: Mapping[str, Sequence[Grant | HolderGrant]],
    scope: str,
    actions: Sequence[str],
    rules: Rules,
    held: Reach | None = None,
) -> Until:
    """``(holder, action)`` with how long it goes on at ``scope``, for what stops there. With
    ``held``, how long the mode it has there goes on, whatever else does."""
    found: Until = {}
    for holder, grants in everybody.items():
        if all(getattr(g, "ends_at", None) is None for g in grants):
            continue
        for action in actions:
            mode = held.get(holder, {}).get(action) if held is not None else None
            longest: _Span | None = None
            for g in grants:
                gives = perms.grants_mode([g], action, scope)
                if gives is None or (held is not None and gives is not mode):
                    continue
                one = _span(g, rules)
                if (
                    longest is None
                    or one.outlasts(longest)
                    or (not longest.outlasts(one) and ends.outlasts(one.now, longest.now))
                ):
                    longest = one
            if longest is not None and longest != FOREVER:
                found[holder, action] = longest
    return found


def _unused(
    perms: Permissions,
    everybody: Mapping[str, Sequence[Grant | HolderGrant]],
    scope: str,
    actions: Sequence[str],
    rules: Rules,
    today: datetime,
) -> Until:
    """``(holder, action)`` with the right for it at ``scope`` that stops last if nobody uses
    any. Another one than use can keep for longest."""
    found: Until = {}
    for holder, grants in everybody.items():
        for action in actions:
            for grant in grants:
                if perms.grants_mode([grant], action, scope) is None:
                    continue
                span, key = _span(grant, rules), (holder, action)
                if key not in found or span.lasts_unused(found[key], today):
                    found[key] = span
    return found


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
    back unused, since a free right for more actions can go on by the use of another one."""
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
    return found


def _give_missing(
    conn: sqlite3.Connection,
    before: Reach,
    now: Reach,
    new: str,
    by: str,
    until: Until,
    there: Until,
    *,
    adds: bool,
) -> int:
    """What a holder had and does not have at ``new``, or looser or for a shorter time (``there``)
    than until ``until``, as a right on it alone."""
    count = 0
    for holder, held in before.items():
        for action, mode in held.items():
            at_new = now.get(holder, {}).get(action)
            key = (holder, action)
            was, now_there = until.get(key, FOREVER), there.get(key, FOREVER)
            sooner = was.outlasts(now_there) or ends.outlasts(was.now, now_there.now)
            if at_new is None or stricter(mode, at_new) or sooner:
                _give(conn, holder, action, new, mode, by, was, adds=adds)
                count += 1
    return count


def _give_unused(
    conn: sqlite3.Connection,
    before: Reach,
    new: str,
    by: str,
    until: Until,
    there: Until,
    today: datetime,
    *,
    adds: bool,
) -> int:
    """What a holder kept at the old place without using it, and would lose sooner at ``new``, as
    a second right on it alone: what use keeps for longest can stop first when nobody uses it."""
    count = 0
    for holder, held in before.items():
        for action, mode in held.items():
            key = (holder, action)
            if until[key].lasts_unused(there[key], today):
                _give(conn, holder, action, new, mode, by, until[key], adds=adds)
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
    before: tuple[Reach, Until, Until],
    adding: tuple[Reach, Until, Until],
) -> tuple[str, ...]:
    """An exception for the object in every grant that would hand out more than before, or for
    longer. What the same grant gave rightly comes back as a grant on the object alone."""
    done = []
    adds = {grant.id for grants in _adding(perms).values() for grant in grants}
    for holder, grants in _all_grants(perms).items():
        for grant in grants:
            held, until, unused = adding if grant.id in adds else before
            had, last = held.get(holder, {}), _span(grant, rules)
            gives = [a for a in actions if perms.grants_mode([grant], a, new)]
            if not any(
                a not in had
                or last.outlasts(was := until.get((holder, a), FOREVER))
                # Longer when nobody uses it, though use could keep the other one for longer.
                or last.lasts_unused(unused[holder, a], today)
                # Freer than what held it back there and can stop for not being used.
                or (was.rule is not None and stricter(had[a], grant.mode))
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
