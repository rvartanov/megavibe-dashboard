"""Cases: what the Concierge watches on the estate (ADR 0009 decisions 1, 2, 7 and 8).

Other domains publish events; :func:`listen` turns the ones that may need attention into a
**case** per kind and subject (``monitoring.incident`` / ``check:web-a``). One open case per
kind and subject: a new signal is added to it. A case closes by itself when its signal clears,
or when a person or the Concierge closes it with a note. Signals carry our own texts and names
only; they grant nothing. Without AI, cases open and close all the same.

The handlers run in whatever process publishes the event (the server, or ``mvd monitoring
run`` from a timer); they join the publisher's transaction when there is one.
"""

from __future__ import annotations

import json
import re
import secrets
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.core.care import Act, Care, name_of
from mvd.core.events import Event
from mvd.core.i18n import DEFAULT_LANGUAGE, LANGUAGES, translate
from mvd.core.identity import Principal
from mvd.core.storage import Migration, Store, utc_now

CASE_READ = "concierge.case.read"
CASE_CLOSE = "concierge.case.close"
CASE_NOTE = "concierge.case.note"
# A role granted this (by name, not through a wildcard) is woken on every new or cleared
# case, next to whoever fills the Concierge role (issue #100).
CASE_WATCH = "concierge.case.watch"
ACTOR = "concierge:cases"

MAX_OPEN = 200
# How long a new signal waits before it wakes an agent: most pass, or are cleared, by then.
SETTLE = timedelta(minutes=5)
# An event is told once. What a round of the watch finds otherwise than the cases say was missed
# (the process stopped, the database was busy), unless it is this young: then it is under way.
UNDER_WAY = timedelta(minutes=10)
MAX_NOTE = 4000
OVERFLOW = ("concierge.overflow", "estate:all")
# What a note may say about who is on it. WORKING: whoever writes it is. PERSON: only a person can
# go on, and the note says what they have to do.
WORKING, PERSON = "working", "person"
STATES = (WORKING, PERSON)
CASE_ID = re.compile(r"cs_[0-9a-f]{16}")
# kind:name, with host names up to 253 characters and "@machine" for one per machine
_SUBJECT = re.compile(r"[a-z]+:[A-Za-z0-9._@-]{1,320}")

MIGRATION = Migration(
    2,
    "cases the Concierge watches",
    (
        """CREATE TABLE concierge_case (
            id         TEXT PRIMARY KEY,
            kind       TEXT NOT NULL,
            subject    TEXT NOT NULL,
            opened_at  TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            closed_at  TEXT,
            closed_by  TEXT
        ) STRICT""",
        "CREATE UNIQUE INDEX concierge_case_open ON concierge_case (kind, subject)"
        " WHERE closed_at IS NULL",
        """CREATE TABLE concierge_case_entry (
            case_id TEXT NOT NULL REFERENCES concierge_case(id),
            seq     INTEGER NOT NULL,
            at      TEXT NOT NULL,
            source  TEXT NOT NULL CHECK (source IN ('signal', 'clear', 'note')),
            author  TEXT NOT NULL,
            body    TEXT NOT NULL,
            PRIMARY KEY (case_id, seq)
        ) STRICT""",
    ),
)


_OPEN_CASE = "SELECT id FROM concierge_case WHERE kind = ? AND subject = ? AND closed_at IS NULL"


def subject_name(subject: str) -> str:
    """What a case is about as people read it: ``server-a`` for ``machine:server-a``, and
    nothing for a case about everything. The same as ``subjectName`` of the page."""
    kind, _, name = subject.partition(":")
    if not name:
        return subject
    if subject == OVERFLOW[1]:
        return ""
    if kind == "host":  # a certificate: the name and the machine it is on
        host, at, machine = name.rpartition("@")
        return f"{host} ({machine})" if at else name
    if kind == "register":  # a date: the register, the entry and the field
        return name.replace(".", " / ")
    return name


def case_title(kind: str, about: str, language: str = DEFAULT_LANGUAGE) -> str:
    """The name of a case: what is wrong, with what (``about``, from :func:`subject_name`)."""
    wrong = translate(f"case.kind.{kind}", language)
    return f"{wrong}: {about}" if about else wrong


class CaseError(ValueError):
    """A request about a case that cannot be done as asked."""


class CaseNotFound(LookupError):
    """No such case."""


@dataclass(frozen=True)
class Entry:
    seq: int
    at: str
    source: str
    author: str
    body: dict[str, Any]

    def to_json(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "at": self.at,
            "source": self.source,
            "author": self.author,
            **self.body,
        }


@dataclass(frozen=True)
class Case:
    id: str
    kind: str
    subject: str
    opened_at: str
    updated_at: str
    closed_at: str | None
    closed_by: str | None
    entries: int
    last: Entry | None
    # The monitoring problem it is about, by its newest signal; None for another kind.
    incident: int | None = None
    # When someone last wrote on it what they do about it, and who.
    noted_at: str | None = None
    noted_by: str | None = None
    # When what it is about ends or is due (a certificate, a token, a date in a register), by its
    # newest signal: a moment or a day.
    ends_at: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "subject": self.subject,
            "title": case_title(self.kind, subject_name(self.subject)),
            "opened_at": self.opened_at,
            "updated_at": self.updated_at,
            "closed": self.closed_at is not None,
            "closed_at": self.closed_at,
            "closed_by": self.closed_by,
            "entries": self.entries,
            "last": self.last.to_json() if self.last else None,
            "incident": self.incident,
            "noted_at": self.noted_at,
            "noted_by": self.noted_by,
            "ends_at": self.ends_at,
        }


def _text(value: object) -> dict[str, str] | None:
    """A text in both languages from our own domains, or nothing."""
    if not isinstance(value, Mapping):
        return None
    en, nl = value.get("en"), value.get("nl")
    if not isinstance(en, str) or not isinstance(nl, str):
        return None
    return {"en": en[:500], "nl": nl[:500]}


def _ends(facts: Mapping[str, Any]) -> str | None:
    """When what a signal is about ends: a moment, or a day as year-month-day."""
    found = facts.get("ends_at") or facts.get("not_after") or facts.get("day")
    if not isinstance(found, str):
        return None
    shown = re.fullmatch(r"(\d\d)-(\d\d)-(\d{4})", found)  # as a notice says it to people
    return f"{shown[3]}-{shown[2]}-{shown[1]}" if shown else found


def _plain(data: Mapping[str, Any]) -> dict[str, Any]:
    """Only short plain values from an event go into a case."""
    kept: dict[str, Any] = {}
    for key, value in data.items():
        if isinstance(value, bool | int | float) or value is None:
            kept[key] = value
        elif isinstance(value, str):
            kept[key] = value[:200]
    return kept


class Cases:
    """Cases on the core store. Opening and clearing follow from events and are recorded as
    the case's own entries; closing by hand runs inside ``perform`` and is audited there."""

    def __init__(
        self,
        store: Store,
        on_signal: Callable[[str], None] | None = None,
        on_open: Callable[[str, str], None] | None = None,
    ) -> None:
        self._store = store
        # Called with the kind and subject of a new case, not on news: pushes to people (ADR 0014).
        self._on_open = on_open
        # Called after a new signal (a new case, or news on an open one): wakes the
        # Concierge (ADR 0009 decision 5). The same state told again calls nothing. It gets the
        # id of the case.
        self._on_signal = on_signal

    # -- signals from other domains -------------------------------------------------------

    def signal(
        self,
        kind: str,
        subject: str,
        *,
        key: str,
        text: dict[str, str] | None = None,
        data: Mapping[str, Any] | None = None,
        reopen: bool = True,
        once: bool = False,
    ) -> str | None:
        """Open the case for ``kind`` and ``subject``, or add the signal to the open one.
        ``key`` names the catalogue text of the signal; ``text`` is an own text in NL and EN.
        With ``reopen`` false, a case someone closed by hand stays closed (None) until the
        signal says something else than it did then. With ``once``, what the latest case, open
        or closed, has already is not told again: for something that happened one time and may
        be published twice (a restart just before it was marked as told)."""
        if not _SUBJECT.fullmatch(subject):
            raise CaseError("subject")
        body: dict[str, Any] = {"key": key, "data": _plain(data or {})}
        if text:
            body["text"] = text
        with self._store.unit() as conn:
            if once and self._heard(conn, (kind, subject), body):
                return None
            row = conn.execute(
                _OPEN_CASE,
                (kind, subject),
            ).fetchone()
            if row is None and not reopen and self._settled(conn, kind, subject, body):
                return None
            if row is None:
                count = conn.execute(
                    "SELECT count(*) FROM concierge_case WHERE closed_at IS NULL"
                ).fetchone()[0]
                if count >= MAX_OPEN and (kind, subject) != OVERFLOW:
                    key = "case.signal.overflow"
                    about = subject_name(subject)
                    told = {
                        lang: translate(
                            key, lang, kind=translate(f"case.kind.{kind}", lang), subject=about
                        )
                        for lang in LANGUAGES
                    }
                    names = _plain({**(data or {}), "kind": kind, "subject": subject})
                    # A round tells the same every time: that it does not fit is told once.
                    full = {"key": key, "data": names, "text": told}
                    if not reopen and self._heard(conn, OVERFLOW, full):
                        return None
                    return self.signal(*OVERFLOW, key=key, text=told, data=names)
                case_id = f"cs_{secrets.token_hex(8)}"
                now = utc_now()
                conn.execute(
                    "INSERT INTO concierge_case (id, kind, subject, opened_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (case_id, kind, subject, now, now),
                )
            else:
                case_id = str(row[0])
                newest = conn.execute(
                    "SELECT body FROM concierge_case_entry WHERE case_id = ? AND source = 'signal'"
                    " ORDER BY seq DESC LIMIT 1",
                    (case_id,),
                ).fetchone()
                if newest is not None and json.loads(newest[0]) == body:
                    return case_id  # the same state told again (a timer): nothing new
            self._add(conn, case_id, "signal", ACTOR, body)
        if self._on_signal is not None:
            self._on_signal(case_id)
        if row is None and self._on_open is not None:
            self._on_open(kind, subject)
        return case_id

    def told_revision(self, kind: str, subject: str, revision: object) -> bool:
        """Whether the latest case about this, open or closed, has a signal of this revision."""
        with self._store.reading() as conn:
            found = conn.execute(
                "SELECT 1 FROM concierge_case_entry WHERE source = 'signal'"
                " AND json_extract(body, '$.data.revision') = ? AND case_id ="
                " (SELECT id FROM concierge_case WHERE kind = ? AND subject = ?"
                " ORDER BY rowid DESC LIMIT 1)",
                (revision, kind, subject),
            ).fetchone()
        return found is not None

    @staticmethod
    def _heard(conn: Any, case: tuple[str, str], body: dict[str, Any]) -> bool:
        """Whether the latest case about this, open or closed, has this very signal."""
        found = conn.execute(
            "SELECT 1 FROM concierge_case_entry WHERE source = 'signal' AND body = ? AND case_id ="
            " (SELECT id FROM concierge_case WHERE kind = ? AND subject = ?"
            " ORDER BY rowid DESC LIMIT 1)",
            (json.dumps(body, sort_keys=True), *case),
        ).fetchone()
        return found is not None

    @staticmethod
    def _settled(conn: Any, kind: str, subject: str, body: dict[str, Any]) -> bool:
        """Whether the latest case was closed by hand on this very signal."""
        last = conn.execute(
            "SELECT id, closed_by FROM concierge_case WHERE kind = ? AND subject = ?"
            " ORDER BY rowid DESC LIMIT 1",
            (kind, subject),
        ).fetchone()
        if last is None or last[1] == ACTOR:
            return False
        newest = conn.execute(
            "SELECT body FROM concierge_case_entry WHERE case_id = ? AND source = 'signal'"
            " ORDER BY seq DESC LIMIT 1",
            (last[0],),
        ).fetchone()
        return newest is not None and json.loads(newest[0]) == body

    def clear(
        self,
        kind: str,
        subject: str,
        *,
        key: str,
        data: Mapping[str, Any] | None = None,
        revision: int | None = None,
    ) -> str | None:
        """The signal cleared: close the open case, if there is one. With ``revision``, only
        when the case's newest signal is about that revision or an older one (a late success
        for an older revision does not clear a newer failure). It wakes nobody."""
        with self._store.unit() as conn:
            row = conn.execute(
                _OPEN_CASE,
                (kind, subject),
            ).fetchone()
            if row is None:
                return None
            case_id = str(row[0])
            if revision is not None:
                newest = conn.execute(
                    "SELECT body FROM concierge_case_entry WHERE case_id = ? AND source = 'signal'"
                    " ORDER BY seq DESC LIMIT 1",
                    (case_id,),
                ).fetchone()
                failed = json.loads(newest[0]).get("data", {}).get("revision") if newest else None
                if isinstance(failed, int) and revision < failed:
                    return None
            self._add(conn, case_id, "clear", ACTOR, {"key": key, "data": _plain(data or {})})
            conn.execute(
                "UPDATE concierge_case SET closed_at = updated_at, closed_by = ? WHERE id = ?",
                (ACTOR, case_id),
            )
        return case_id

    # -- people and the Concierge ---------------------------------------------------------

    def close(self, who: Principal, case_id: str, note: str) -> Case:
        """Close an open case with a note (runs inside the caller's ``perform``)."""
        note = note.strip()
        if not note or len(note) > MAX_NOTE:
            raise CaseError("note")
        with self._store.unit() as conn:
            found = self.get(case_id)
            if found.closed_at is not None:
                raise CaseError("closed")
            self._add(conn, case_id, "note", who.actor, {"note": note, "final": True})
            conn.execute(
                "UPDATE concierge_case SET closed_at = updated_at, closed_by = ? WHERE id = ?",
                (who.actor, case_id),
            )
        return self.get(case_id)

    def reopen(self, who: Principal, case_id: str, note: str) -> Case:
        """Open a closed case again with a note (runs inside the caller's ``perform``). It stays
        open until someone closes it, or its signal comes and clears again."""
        note = note.strip()
        if not note or len(note) > MAX_NOTE:
            raise CaseError("note")
        with self._store.unit() as conn:
            found = self.get(case_id)
            if found.closed_at is None:
                raise CaseError("open")
            if conn.execute(_OPEN_CASE, (found.kind, found.subject)).fetchone() is not None:
                raise CaseError("newer")  # a newer case is about the same thing
            (count,) = conn.execute(
                "SELECT count(*) FROM concierge_case WHERE closed_at IS NULL"
            ).fetchone()
            if count >= MAX_OPEN:
                raise CaseError("too many")
            self._add(conn, case_id, "note", who.actor, {"note": note, "again": True})
            conn.execute(
                "UPDATE concierge_case SET closed_at = NULL, closed_by = NULL WHERE id = ?",
                (case_id,),
            )
        return self.get(case_id)

    def report(
        self,
        who: Principal,
        case_id: str,
        note: str,
        *,
        state: str | None = None,
        did: bool = False,
        automatic: bool = False,
    ) -> Entry:
        """As :meth:`note`, for what the AI of the Concierge did: also when the case closed
        meanwhile, or nobody would read there what it changed. A look alone is no work on it:
        ``did`` says that it changed something. ``automatic``: a fixed text of MVD."""
        body: dict[str, Any] = {"note": note[:MAX_NOTE], "look": True}
        body |= {"did": True} if did else {}
        body |= {"automatic": True} if automatic else {}
        body |= {"state": state} if state else {}
        with self._store.unit() as conn:
            self.get(case_id)
            self._add(conn, case_id, "note", who.actor, body)
        return self.entries(case_id)[-1]

    def note(self, who: Principal, case_id: str, note: str, state: str | None = None) -> Entry:
        """Add a note to an open case (what was looked at, what is proposed), with one of
        :data:`STATES` when it says who is on it. A case that closed because its signal cleared
        takes a last note too: what the cause was is often written down right after."""
        note = note.strip()
        if not note or len(note) > MAX_NOTE:
            raise CaseError("note")
        if state is not None and state not in STATES:
            raise CaseError("state")
        with self._store.unit() as conn:
            found = self.get(case_id)
            over = found.closed_at is not None
            if over and (found.closed_by != ACTOR or state is not None):
                raise CaseError("closed")
            body: dict[str, Any] = {"note": note}
            body |= {"state": state} if state else {}
            body |= {"final": True} if over else {}
            self._add(conn, case_id, "note", who.actor, body)
        return self.entries(case_id)[-1]

    def of_incident(self, incident: int) -> list[str]:
        """The cases that have a signal of this monitoring problem, the oldest first."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id FROM concierge_case c WHERE kind = ? AND EXISTS (SELECT 1 FROM"
                " concierge_case_entry e WHERE e.case_id = c.id AND e.source = 'signal'"
                " AND e.body ->> '$.data.incident' = ?) ORDER BY rowid",
                (INCIDENT, incident),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def incidents(self) -> set[int]:
        """The numbers of every monitoring problem that has a case, open or closed."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT DISTINCT e.body ->> '$.data.incident' FROM concierge_case_entry e"
                " JOIN concierge_case c ON c.id = e.case_id"
                " WHERE c.kind = ? AND e.source = 'signal'",
                (INCIDENT,),
            ).fetchall()
        return {r[0] for r in rows if isinstance(r[0], int)}

    def care(self, case_id: str, *, words: bool = True) -> Care:
        """Who is on a case, by its notes (:mod:`mvd.core.care`). Only a note that says so counts
        as taking it up: a signal, a fixed text of MVD or a first look does not. ``words``: with
        what the notes say, for who may read cases."""
        taken = left = again = None
        signals: list[datetime] = []
        needs: Act | None = None
        acts: list[Act] = []
        for entry in self.entries(case_id):
            body, at = entry.body, datetime.fromisoformat(entry.at)
            if entry.source == "signal":
                signals.append(at)
            if entry.source != "note" or body.get("automatic"):
                continue
            state, look, final = body.get("state"), body.get("look"), body.get("final") is True
            did = body.get("did") is True if look else state != PERSON
            if body.get("again") is True:
                again, did = at, False  # why it is open again is no work on it
            text = str(body.get("note", "")) if words else ""
            act = Act(at, name_of(entry.author), text, did=did, final=final)
            acts.append(act)
            if state == PERSON:
                needs, taken, left = act, None, at
            elif state == WORKING:
                needs, taken = None, at
            elif final:
                needs, taken, left = None, None, at
            elif taken is not None and not look:
                taken = at
        return Care(
            taken_at=taken,
            left_at=left,
            needs=needs,
            acts=tuple(acts),
            signals=tuple(signals),
            again=again,
        )

    def all(self, *, open_only: bool) -> list[Case]:
        where = "WHERE closed_at IS NULL" if open_only else ""
        with self._store.reading() as conn:
            ids = [
                str(r[0])
                for r in conn.execute(
                    f"SELECT id FROM concierge_case {where}"  # noqa: S608 (constant)
                    " ORDER BY closed_at IS NOT NULL, updated_at DESC LIMIT 500"
                ).fetchall()
            ]
        return [self.get(i) for i in ids]

    def closed_since(self, moment: datetime) -> list[Case]:
        with self._store.reading() as conn:
            ids = conn.execute(
                "SELECT id FROM concierge_case WHERE closed_at >= ?",
                (moment.isoformat(timespec="microseconds"),),
            ).fetchall()
        return [self.get(str(i[0])) for i in ids]

    def earlier(self, case: Case, most: int) -> list[dict[str, Any]]:
        """The newest closed cases on the same thing, each with its last note."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT c.id, c.opened_at, c.closed_at, c.closed_by,"
                " (SELECT body FROM concierge_case_entry e WHERE e.case_id = c.id"
                " AND e.source = 'note' ORDER BY seq DESC LIMIT 1)"
                " FROM concierge_case c WHERE c.kind = ? AND c.subject = ?"
                " AND c.closed_at IS NOT NULL ORDER BY c.closed_at DESC LIMIT ?",
                (case.kind, case.subject, most),
            ).fetchall()
        return [
            {
                "case": str(r[0]),
                "opened_at": str(r[1]),
                "closed_at": str(r[2]),
                "closed_by": r[3],
                "note": json.loads(r[4]).get("note") if r[4] else None,
            }
            for r in rows
        ]

    def open_subjects(self, kind: str) -> list[str]:
        """The subjects of the open cases of one kind."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT subject FROM concierge_case WHERE kind = ? AND closed_at IS NULL"
                " ORDER BY subject",
                (kind,),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def quiet_subjects(self, kind: str) -> list[str]:
        """As :meth:`open_subjects`, of those with no signal in the last ten minutes. Not what
        someone opened again by hand: that stays open until they close it."""
        before = (datetime.now(UTC) - UNDER_WAY).isoformat(timespec="microseconds")
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT subject FROM concierge_case c WHERE kind = ? AND closed_at IS NULL"
                " AND NOT EXISTS (SELECT 1 FROM concierge_case_entry e WHERE e.case_id = c.id"
                " AND ((e.source = 'signal' AND e.at > ?)"
                " OR (e.source = 'note' AND e.body ->> '$.again' = 1))) ORDER BY subject",
                (kind, before),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def get(self, case_id: str) -> Case:
        if not CASE_ID.fullmatch(case_id):
            raise CaseNotFound(case_id)
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, kind, subject, opened_at, updated_at, closed_at, closed_by"
                " FROM concierge_case WHERE id = ?",
                (case_id,),
            ).fetchone()
            if row is None:
                raise CaseNotFound(case_id)
            count = conn.execute(
                "SELECT count(*) FROM concierge_case_entry WHERE case_id = ?", (case_id,)
            ).fetchone()[0]
            last = conn.execute(
                "SELECT seq, at, source, author, body FROM concierge_case_entry"
                " WHERE case_id = ? ORDER BY seq DESC LIMIT 1",
                (case_id,),
            ).fetchone()
            signal = conn.execute(
                "SELECT body FROM concierge_case_entry WHERE case_id = ? AND source = 'signal'"
                " ORDER BY seq DESC LIMIT 1",
                (case_id,),
            ).fetchone()
            noted = conn.execute(
                "SELECT at, author FROM concierge_case_entry WHERE case_id = ?"
                " AND source = 'note' ORDER BY seq DESC LIMIT 1",
                (case_id,),
            ).fetchone()
        facts = json.loads(signal[0]).get("data", {}) if signal else {}
        incident = facts.get("incident")
        return Case(
            id=str(row[0]),
            kind=str(row[1]),
            subject=str(row[2]),
            opened_at=str(row[3]),
            updated_at=str(row[4]),
            closed_at=row[5],
            closed_by=row[6],
            entries=int(count),
            last=_entry(last) if last else None,
            incident=incident if row[1] == INCIDENT and type(incident) is int else None,
            noted_at=str(noted[0]) if noted else None,
            noted_by=str(noted[1]) if noted else None,
            ends_at=_ends(facts),
        )

    def needs_somebody(self, case_id: str, now: datetime) -> bool | None:
        """Whether an agent has to be woken for a case: not when it is closed or when somebody
        wrote on it after the last signal. None in its first minutes, unless it is severity 1:
        who caused it is often still at work and clears it."""
        with self._store.reading() as conn:
            case = conn.execute(
                "SELECT closed_at FROM concierge_case WHERE id = ?", (case_id,)
            ).fetchone()
            # The news since the last note, the oldest first.
            news = conn.execute(
                "SELECT at, body FROM concierge_case_entry WHERE case_id = ?1"
                " AND source = 'signal' AND seq > COALESCE((SELECT MAX(seq) FROM"
                " concierge_case_entry WHERE case_id = ?1 AND source = 'note'), -1) ORDER BY seq",
                (case_id,),
            ).fetchall()
        if case is None or case[0] is not None or not news:
            return False
        if json.loads(news[-1][1]).get("data", {}).get("severity") == 1:
            return True
        young = now - datetime.fromisoformat(str(news[0][0])) < SETTLE
        return None if young else True

    def entries(self, case_id: str) -> list[Entry]:
        self.get(case_id)
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT seq, at, source, author, body FROM concierge_case_entry"
                " WHERE case_id = ? ORDER BY seq",
                (case_id,),
            ).fetchall()
        return [_entry(r) for r in rows]

    def _add(self, conn: Any, case_id: str, source: str, author: str, body: dict[str, Any]) -> None:
        now = utc_now()
        seq = conn.execute(
            "SELECT coalesce(max(seq), 0) + 1 FROM concierge_case_entry WHERE case_id = ?",
            (case_id,),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO concierge_case_entry (case_id, seq, at, source, author, body)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (case_id, seq, now, source, author, json.dumps(body, sort_keys=True)),
        )
        conn.execute("UPDATE concierge_case SET updated_at = ? WHERE id = ?", (now, case_id))


def _entry(row: Any) -> Entry:
    return Entry(int(row[0]), str(row[1]), str(row[2]), str(row[3]), json.loads(row[4]))


# -- the signals (ADR 0009 decision 2) -----------------------------------------------------

INCIDENT = "monitoring.incident"
APPLY = "system.apply"
SILENT = "system.silent"
CERTIFICATE = "system.certificate"
INVENTORY = "system.inventory"
ERRORS = "system.errors"
ORDER_LOST = "system.order_lost"
ORDERS_DIFFER = "system.orders_differ"
ORDERS_NOT_COMPARED = "system.orders_not_compared"
ENDING = "core.ending"
TOKEN = "core.token"  # noqa: S105 (a case kind, not a secret)
DATE = "docs.date"
DROPBOX = "files.dropbox"
MISSED = "communication.missed"
WRITTEN_KEY = "communication.secret"
VAULT_READS = "security.vault_reads"
VAULT_REMOVED = "security.vault_removed"


def _date_subject(data: object) -> str | None:
    """One case per date field of a register entry; none of the names can hold a dot."""
    if not isinstance(data, Mapping):
        return None
    names = [data.get(k) for k in ("register", "key", "field")]
    return "register:" + ".".join(map(str, names)) if all(names) else None


def _host_subject(host: str, machine: str) -> str:
    """The case of one host name on one machine. A name in other letters as its DNS name, each
    letter as it is: the codec ``idna`` would take two names (ß and ss) for one."""
    labels = unicodedata.normalize("NFC", host.lower() if not host.isascii() else host).split(".")
    plain = (x if x.isascii() else f"xn--{x.encode('punycode').decode()}" for x in labels)
    return f"host:{'.'.join(plain)}@{machine}"


def listen(cases: Cases, subscribe: Any) -> None:
    """Subscribe the case handlers; ``subscribe`` is ``core.events.subscribe``."""

    def incident_opened(event: Event, *, reopen: bool = True) -> None:
        check = event.data.get("check")
        if isinstance(check, str):
            cases.signal(
                INCIDENT,
                f"check:{check}",
                key="case.signal.incident_opened",
                text=_text(event.data.get("summary")),
                data={k: event.data.get(k) for k in ("incident", "severity", "status", "system")},
                reopen=reopen,
            )

    def incident_closed(event: Event) -> None:
        check = event.data.get("check")
        if isinstance(check, str):
            cases.clear(
                INCIDENT,
                f"check:{check}",
                key="case.signal.incident_closed",
                data={"how": event.data.get("how")},
            )

    def incidents_checked(event: Event) -> None:
        """Every problem that is open now, for one that began or ended unheard. ``checks`` are
        all checks with an open problem, also of one that gets no case."""
        listed, checks = event.data.get("open"), event.data.get("checks")
        if not isinstance(listed, list) or not isinstance(checks, list):
            return
        before = (datetime.now(UTC) - UNDER_WAY).isoformat(timespec="microseconds")
        late = [one for one in listed if one["opened_at"] < before]
        known = cases.incidents() if late else set()
        for one in late:
            if one["incident"] not in known:
                incident_opened(Event(event.name, event.actor, one), reopen=False)
        for subject in cases.quiet_subjects(INCIDENT):
            if subject.removeprefix("check:") not in checks:
                cases.clear(INCIDENT, subject, key="case.signal.incident_over")

    def apply_failed(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            cases.signal(
                APPLY,
                f"machine:{machine}",
                key="case.signal.apply_failed",
                data={k: event.data.get(k) for k in ("revision", "code")},
            )

    def apply_cleared(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            revision = event.data.get("revision")
            if event.name.endswith("resumed"):
                # A person looked at the machine and lifted the pause.
                cases.clear(APPLY, f"machine:{machine}", key="case.signal.resumed")
            elif isinstance(revision, int):
                cases.clear(
                    APPLY,
                    f"machine:{machine}",
                    key="case.signal.applied",
                    data={"revision": revision},
                    revision=revision,
                )

    def machine_silent(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            cases.signal(
                SILENT,
                f"machine:{machine}",
                key="case.signal.silent",
                data={"last_seen": event.data.get("last_seen")},
            )

    def machine_back(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            cases.clear(SILENT, f"machine:{machine}", key="case.signal.back")

    # A machine that was removed, or a host name it no longer serves, never tells that it is well
    # again. What was wrong with orders stays: that is for a person or the Concierge to judge.
    def machines_checked(event: Event) -> None:
        machines, hosts = event.data.get("machines"), event.data.get("hosts")
        if not isinstance(machines, list) or not isinstance(hosts, Mapping):
            return
        for kind in (APPLY, SILENT, INVENTORY, ERRORS, ORDERS_NOT_COMPARED):
            for subject in cases.open_subjects(kind):
                if subject.removeprefix("machine:") not in machines:
                    cases.clear(kind, subject, key="case.signal.machine_removed")
        for subject in cases.open_subjects(CERTIFICATE):
            host, _, machine = subject.removeprefix("host:").rpartition("@")
            if machine not in machines:
                cases.clear(CERTIFICATE, subject, key="case.signal.machine_removed")
            elif machine in hosts:
                served = {_host_subject(str(h), machine) for h in hosts[machine]}
                wild = _host_subject(f"*.{host.partition('.')[2]}", machine)
                if not {subject, wild} & served:
                    cases.clear(CERTIFICATE, subject, key="case.signal.host_gone")
        routes_checked(event.data.get("routes"))
        for topic, kind in (("inventory", INVENTORY), ("errors", ERRORS)):
            nothing_new = event.data.get(topic)
            if not isinstance(nothing_new, list):
                continue
            for subject in cases.quiet_subjects(kind):
                if subject.removeprefix("machine:") in nothing_new:
                    cases.clear(kind, subject, key=f"case.signal.{topic}_settled")

    def routes_checked(machines: object) -> None:
        """What each machine says of its routes, for a failure or a repair that was missed."""
        if not isinstance(machines, list):
            return
        quiet = cases.quiet_subjects(APPLY)
        for one in machines:
            subject = f"machine:{one['machine']}"
            if one["paused"]:
                code = one["code"]
                if code is None:
                    # An older revision came through after the failure: still paused, and why
                    # is not known any more.
                    if cases.told_revision(APPLY, subject, one["revision"]):
                        continue
                    code = "apply_failed"
                data = {"revision": one["revision"], "code": code}
                # Not again what someone closed by hand.
                cases.signal(
                    APPLY, subject, key="case.signal.apply_failed", data=data, reopen=False
                )
            elif subject in quiet:
                key = "case.signal.resumed" if one["code"] else "case.signal.applied"
                data = {} if one["code"] else {"revision": one["revision"]}
                cases.clear(APPLY, subject, key=key, data=data)

    def inventory_new(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            cases.signal(
                INVENTORY,
                f"machine:{machine}",
                key="case.signal.inventory_new",
                data={k: event.data.get(k) for k in ("kind", "name", "count")},
            )

    def inventory_settled(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            cases.clear(INVENTORY, f"machine:{machine}", key="case.signal.inventory_settled")

    # One case per host and machine: one machine's renewal does not hide another's expiry.
    def certificate_expiring(event: Event) -> None:
        host, machine = event.data.get("host"), event.data.get("machine")
        if isinstance(host, str) and isinstance(machine, str):
            cases.signal(
                CERTIFICATE,
                _host_subject(host, machine),
                key="case.signal.certificate_expiring",
                data={k: event.data.get(k) for k in ("machine", "not_after", "days")},
            )

    def certificate_renewed(event: Event) -> None:
        host, machine = event.data.get("host"), event.data.get("machine")
        if isinstance(host, str) and isinstance(machine, str):
            cases.clear(
                CERTIFICATE,
                _host_subject(host, machine),
                key="case.signal.certificate_renewed",
            )

    def token_ending(event: Event) -> None:
        agent = event.data.get("agent")
        if isinstance(agent, str):
            cases.signal(
                TOKEN,
                f"agent:{agent}",
                key="case.signal.token_ending",
                data={k: event.data.get(k) for k in ("ends_at", "days")},
            )

    def token_renewed(event: Event) -> None:
        agent = event.data.get("agent")
        if isinstance(agent, str):
            cases.clear(TOKEN, f"agent:{agent}", key="case.signal.token_renewed")

    def access_ending(event: Event) -> None:
        kind, who = event.data.get("kind"), event.data.get("who")
        if kind in ("agent", "person") and isinstance(who, str):
            cases.signal(
                ENDING,
                f"{kind}:{who}",
                key="case.signal.access_ending",
                data={k: event.data.get(k) for k in ("what", "day")},
                reopen=False,  # one notice (ADR 0028 decision 30)
            )

    def access_checked(event: Event) -> None:
        still = event.data.get("ending")
        if isinstance(still, list):
            for subject in cases.open_subjects(ENDING):
                if subject not in still:
                    cases.clear(ENDING, subject, key="case.signal.access_settled")

    def date_due(event: Event) -> None:
        subject, within = _date_subject(event.data), event.data.get("within")
        if subject is not None and isinstance(within, int):
            if within == 0 and subject not in cases.open_subjects(DATE):
                return  # an old date is for the registers' own checks: only follow a warning
            key = {0: "date_passed", 1: "date_due_1"}.get(within, "date_due")
            cases.signal(
                DATE,
                subject,
                key=f"case.signal.{key}",
                data=event.data,
                # The timer tells the same date every round: whoever closed the case is told
                # again at the next warning, not five minutes later.
                reopen=False,
            )

    def dates_checked(event: Event) -> None:
        listed = event.data.get("coming")
        if not isinstance(listed, list):
            return
        still = {_date_subject(names) for names in listed}
        for subject in cases.open_subjects(DATE):
            if subject not in still:
                cases.clear(DATE, subject, key="case.signal.date_settled")

    def dropbox_waiting(event: Event) -> None:
        box = event.data.get("box")
        if isinstance(box, str):
            cases.signal(
                DROPBOX,
                f"dropbox:{box}",
                key="case.signal.dropbox_waiting",
                data=event.data,
                reopen=False,  # told every round, like a date
            )

    def dropboxes_checked(event: Event) -> None:
        still = event.data.get("waiting")
        if isinstance(still, list):
            for subject in cases.open_subjects(DROPBOX):
                if subject.removeprefix("dropbox:") not in still:
                    cases.clear(DROPBOX, subject, key="case.signal.dropbox_fetched")

    def message_missed(event: Event) -> None:
        conversation, name = event.data.get("conversation"), event.data.get("name")
        if isinstance(conversation, str) and isinstance(name, str):
            cases.signal(
                MISSED,
                f"conversation:{name}@{conversation}",
                key="case.signal.message_missed",
                data={"name": name, "since": event.data.get("since")},
                reopen=False,  # told every round, like a date
            )

    def missed_checked(event: Event) -> None:
        still = event.data.get("open")
        if isinstance(still, list):
            for subject in cases.quiet_subjects(MISSED):
                if subject.removeprefix("conversation:") not in still:
                    cases.clear(MISSED, subject, key="case.signal.message_read")

    # No clear: only who replaces the key knows that it was done.
    def message_secret(event: Event) -> None:
        conversation = event.data.get("conversation")
        if isinstance(conversation, str):
            cases.signal(
                WRITTEN_KEY,
                f"conversation:{conversation}",
                key="case.signal.message_secret",
                data={"message": event.data.get("message")},
            )

    subscribe("communication.message.missed", message_missed)
    subscribe("communication.missed.checked", missed_checked)
    subscribe("communication.message.secret", message_secret)
    subscribe("files.dropbox.waiting", dropbox_waiting)
    subscribe("files.dropboxes.checked", dropboxes_checked)
    subscribe("docs.date.due", date_due)
    subscribe("docs.dates.checked", dates_checked)

    # No clear: whether the reads were right is for a person or the Concierge to say.
    def vault_reads(event: Event) -> None:
        principal, why = event.data.get("principal"), event.data.get("why")
        if isinstance(principal, str) and why in ("limit", "items", "reads", "tokens", "made"):
            cases.signal(
                VAULT_READS,
                principal,
                key=f"case.signal.vault_reads_{why}",
                data={
                    k: event.data[k]
                    for k in ("limit", "items", "reads", "tokens", "usual")
                    if k in event.data
                },
            )

    subscribe("security.vault.reads_unusual", vault_reads)

    def vault_removed(event: Event) -> None:
        principal, folder = event.data.get("principal"), event.data.get("folder")
        if isinstance(principal, str) and isinstance(folder, str):
            cases.signal(
                VAULT_REMOVED,
                principal,
                key="case.signal.vault_removed_asked",
                data={"folder": folder},
            )

    def vault_settled(event: Event) -> None:
        principal = event.data.get("principal")
        if isinstance(principal, str):
            how = "erased" if event.data.get("how") == "erased" else "back"
            cases.clear(VAULT_REMOVED, principal, key=f"case.signal.vault_removed_{how}")

    subscribe("security.vault.removed_asked", vault_removed)
    subscribe("security.vault.removed_settled", vault_settled)
    subscribe("core.token.ending", token_ending)
    subscribe("core.token.renewed", token_renewed)
    subscribe("core.access.ending", access_ending)
    subscribe("core.access.checked", access_checked)
    subscribe("system.machine.silent", machine_silent)
    subscribe("system.machine.back", machine_back)
    subscribe("system.machines.checked", machines_checked)

    def errors_new(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            jump = event.data.get("kind") == "jump"
            cases.signal(
                ERRORS,
                f"machine:{machine}",
                key="case.signal.errors_jump" if jump else "case.signal.errors_new",
                data={k: event.data.get(k) for k in ("name", "count")},
            )

    def errors_settled(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            cases.clear(ERRORS, f"machine:{machine}", key="case.signal.errors_settled")

    # No clear: what an order did that never came back is for a person to look at.
    def order_lost(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            cases.signal(
                ORDER_LOST,
                f"machine:{machine}",
                key="case.signal.order_lost",
                data={k: event.data.get(k) for k in ("id", "action", "role")},
                once=True,
            )

    # No clear either: a next comparison that is good says nothing about this one.
    def orders_differ(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            cases.signal(
                ORDERS_DIFFER,
                f"machine:{machine}",
                key="case.signal.orders_differ",
                data={k: event.data.get(k) for k in ("unknown", "missing", "unchecked", "numbers")},
                once=True,
            )

    def orders_not_compared(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            cases.signal(
                ORDERS_NOT_COMPARED,
                f"machine:{machine}",
                key="case.signal.orders_not_compared",
            )

    def orders_compared(event: Event) -> None:
        machine = event.data.get("machine")
        if isinstance(machine, str):
            cases.clear(
                ORDERS_NOT_COMPARED,
                f"machine:{machine}",
                key="case.signal.orders_compared",
            )

    subscribe("system.order.lost", order_lost)
    subscribe("system.orders.differ", orders_differ)
    subscribe("system.orders.not_compared", orders_not_compared)
    subscribe("system.orders.compared", orders_compared)
    subscribe("system.errors.new", errors_new)
    subscribe("system.errors.settled", errors_settled)
    subscribe("system.inventory.new", inventory_new)
    subscribe("system.inventory.settled", inventory_settled)
    subscribe("system.certificate.expiring", certificate_expiring)
    subscribe("system.certificate.renewed", certificate_renewed)
    subscribe("monitoring.incident.opened", incident_opened)
    subscribe("monitoring.incident.closed", incident_closed)
    subscribe("monitoring.incidents.checked", incidents_checked)
    subscribe("system.routes.apply_failed", apply_failed)
    subscribe("system.routes.applied", apply_cleared)
    subscribe("system.routes.resumed", apply_cleared)
