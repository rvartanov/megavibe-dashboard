"""Proposed changes to wiki pages, and their review (issue #157, ADR 0013 decision 10).

A proposal is a new text for one page, built on a version of it, with a reason. Its steps
are kept forever: every text, comment and decision with who and when. A proposal is data and
grants nothing: proposing and commenting is ``docs.page.propose``, and a decision is
``docs.page.write`` on that page, both through :meth:`Core.perform` (:mod:`mvd.docs.review`).
Accepting saves the text with :meth:`Pages.write`, so a proposal on an older version never
overwrites a newer text. See ``docs/design/wiki-proposals.md``.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from dataclasses import dataclass
from typing import Any

from mvd.core.identity import Identities, Principal
from mvd.core.storage import Store, utc_now
from mvd.docs.pages import (
    MAX_NOTE,
    Conflict,
    PageError,
    PageNotFound,
    Pages,
    check_path,
    check_text,
    clean,
    diff_text,
    title_of,
)
from mvd.docs.privacy import findings

PAGE_PROPOSE = "docs.page.propose"

OPEN, CHANGES = "open", "changes"
STATUSES = (OPEN, CHANGES, "accepted", "rejected", "withdrawn")
LIVE = (OPEN, CHANGES)
# What a reviewer or the proposer can do with a live proposal, and the status it leads to.
DECISIONS = {
    "accept": "accepted",
    "reject": "rejected",
    "changes": CHANGES,
    "comment": None,
    "withdraw": "withdrawn",
}
PROPOSAL_ID = re.compile(r"wp_[0-9a-f]{16}")
MAX_LIVE = 20  # live proposals per proposer
MAX_STEPS = 200
LIST_LIMIT = 200


class ProposalNotFound(PageNotFound):
    """No such proposal."""


class NotYours(Exception):
    """The proposer decides on nothing of their own, and only they revise or withdraw."""


@dataclass(frozen=True)
class Step:
    seq: int
    kind: str
    note: str
    author: str
    author_name: str
    created_at: str

    def to_json(self) -> dict[str, object]:
        return {
            "seq": self.seq,
            "kind": self.kind,
            "note": self.note,
            "author": self.author,
            "author_name": self.author_name,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class Proposal:
    id: str
    path: str
    status: str
    author: str
    author_name: str
    title: str
    body: str
    base_version: int
    revision: int
    reason: str
    page_version: int
    version: int | None
    created_at: str
    updated_at: str

    @property
    def outdated(self) -> bool:
        """The page moved on since the version the text builds on."""
        return self.status in LIVE and self.page_version != self.base_version

    def to_json(self) -> dict[str, object]:
        return {
            "id": self.id,
            "path": self.path,
            "title": self.title,
            "status": self.status,
            "author": self.author,
            "author_name": self.author_name,
            "reason": self.reason,
            "base_version": self.base_version,
            "revision": self.revision,
            "page_version": self.page_version,
            "outdated": self.outdated,
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


# The newest text of each proposal, with the page's current version (0: no such page yet).
_SELECT = """SELECT d.id, d.path, d.status, d.author, p.name, s.body, s.base_version,
        (SELECT COUNT(*) FROM docs_proposal_step c WHERE c.proposal = d.id
            AND c.body IS NOT NULL),
        s.note, COALESCE(g.version, 0), d.version, d.created_at, d.updated_at
    FROM docs_proposal d
    JOIN principal p ON p.id = d.author
    JOIN docs_proposal_step s ON s.proposal = d.id AND s.seq = (SELECT MAX(x.seq)
        FROM docs_proposal_step x WHERE x.proposal = d.id AND x.body IS NOT NULL)
    LEFT JOIN docs_page g ON g.path = d.path"""


def _proposal(row: Any) -> Proposal:
    return Proposal(
        id=str(row[0]),
        path=str(row[1]),
        status=str(row[2]),
        author=str(row[3]),
        author_name=str(row[4]),
        title=title_of(str(row[1]), str(row[5])),
        body=str(row[5]),
        base_version=int(row[6]),
        revision=int(row[7]),
        reason=str(row[8]),
        page_version=int(row[9]),
        version=None if row[10] is None else int(row[10]),
        created_at=str(row[11]),
        updated_at=str(row[12]),
    )


def check_note(note: object, *, required: bool = False) -> str:
    """A reviewer's or proposer's note, cleaned; refuses private data."""
    text = clean(note, MAX_NOTE, "note").strip()
    if required and not text:
        raise PageError("say what in note", "note")
    found = findings(text)
    if found:
        raise PageError("the note seems to hold " + ", ".join(sorted(set(found))), "private")
    return text


class Proposals:
    """Proposals and their steps in the core store."""

    def __init__(self, store: Store) -> None:
        self._store = store
        self._pages = Pages(store)
        self._identities = Identities(store)

    # -- reading ----------------------------------------------------------

    def get(self, proposal_id: str) -> Proposal:
        if not PROPOSAL_ID.fullmatch(proposal_id):
            raise ProposalNotFound("no such proposal")
        with self._store.reading() as conn:
            row = conn.execute(_SELECT + " WHERE d.id = ?", (proposal_id,)).fetchone()
        if row is None:
            raise ProposalNotFound("no such proposal")
        return _proposal(row)

    def all(self, statuses: tuple[str, ...], path: str | None = None) -> list[Proposal]:
        """Proposals in one of ``statuses``, the last changed first."""
        marks = ", ".join("?" for _ in statuses)
        with self._store.reading() as conn:
            rows = conn.execute(
                _SELECT + f" WHERE d.status IN ({marks}) AND (? IS NULL OR d.path = ?)"
                " ORDER BY d.updated_at DESC, d.id LIMIT ?",
                (*statuses, path, path, LIST_LIMIT),
            ).fetchall()
        return [_proposal(r) for r in rows]

    def steps(self, proposal_id: str) -> list[Step]:
        """What happened to a proposal, oldest first."""
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT s.seq, s.kind, s.note, s.author, p.name, s.created_at"
                " FROM docs_proposal_step s JOIN principal p ON p.id = s.author"
                " WHERE s.proposal = ? ORDER BY s.seq",
                (proposal_id,),
            ).fetchall()
        return [
            Step(int(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]), str(r[5])) for r in rows
        ]

    def diff(self, proposal: Proposal) -> str:
        """The lines the proposal changes, against the version it builds on."""
        base = proposal.base_version
        old = self._pages.version(proposal.path, base).body if base else ""
        return diff_text(old, proposal.body, f"{proposal.path} v{base}", "proposal")

    def page_diff(self, proposal: Proposal) -> str:
        """What changed on the page since the version the proposal builds on."""
        base = proposal.base_version
        old = self._pages.version(proposal.path, base).body if base else ""
        new = self._pages.version(proposal.path)
        return diff_text(
            old, new.body, f"{proposal.path} v{base}", f"{proposal.path} v{new.version}"
        )

    # -- proposing --------------------------------------------------------

    def _check(self, path: str, body: str, base_version: int) -> None:
        """A proposal builds on the page as it is now, and changes it."""
        try:
            page = self._pages.version(path)
        except PageNotFound:
            page = None
        current = page.version if page else 0
        if base_version != current:
            raise Conflict(f"the page is at version {current}, not {base_version}; read it again")
        if page is not None and page.body == body:
            raise PageError("nothing changed", "unchanged")

    def propose(
        self, who: Principal, path: str, body: str, base_version: int, reason: str = ""
    ) -> Proposal:
        check_path(path)
        body, reason, _ = check_text(body, reason)
        proposal_id = f"wp_{secrets.token_hex(8)}"
        now = utc_now()
        with self._store.unit() as conn:
            self._check(path, body, base_version)
            live = conn.execute(
                "SELECT COUNT(*) FROM docs_proposal WHERE author = ? AND status IN (?, ?)",
                (who.id, *LIVE),
            ).fetchone()[0]
            if live >= MAX_LIVE:
                raise PageError(
                    f"you have {live} open proposals; withdraw or finish one first", "too_many"
                )
            conn.execute(
                "INSERT INTO docs_proposal (id, path, author, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (proposal_id, path, who.id, OPEN, now, now),
            )
            self._step(conn, who, proposal_id, "proposed", reason, body, base_version)
        return self.get(proposal_id)

    def revise(
        self, who: Principal, proposal_id: str, body: str, base_version: int, reason: str = ""
    ) -> Proposal:
        """A new text on a live proposal: it waits for a decision again."""
        body, reason, _ = check_text(body, reason)
        with self._store.unit() as conn:
            found = self._live(proposal_id)
            if found.author != who.id:
                raise NotYours("only its proposer revises a proposal")
            self._check(found.path, body, base_version)
            if (found.body, found.base_version) == (body, base_version):
                raise PageError("nothing changed", "unchanged")
            self._step(conn, who, proposal_id, "revised", reason, body, base_version)
            self._set(conn, proposal_id, OPEN)
        return self.get(proposal_id)

    # -- deciding ---------------------------------------------------------

    def act(
        self,
        who: Principal,
        proposal_id: str,
        decision: str,
        note: str = "",
        revision: int | None = None,
    ) -> Proposal:
        """One step of ``DECISIONS`` on a live proposal. Accepting saves the text as the next
        version of the page, by its proposer; the audit actor of that version is ``who``."""
        with self._store.unit() as conn:
            found = self._live(proposal_id)
            mine = found.author == who.id
            if decision == "withdraw" and not mine:
                raise NotYours("only its proposer withdraws a proposal")
            if decision in ("accept", "reject", "changes") and mine:
                raise NotYours("someone else decides on your proposal")
            if revision is None and decision == "accept" and found.revision > 1:
                raise PageError("the text was revised: name the revision you read", "revision")
            if revision is not None and revision != found.revision:
                raise Conflict(
                    f"the proposal is at revision {found.revision}, not {revision}; read it again"
                )
            version = None
            if decision == "accept":
                author = self._identities.get(found.author)
                if author is None:  # principals are never deleted
                    raise ProposalNotFound("the proposer is gone")
                version = self._pages.write(
                    author,
                    found.path,
                    found.body,
                    found.base_version,
                    reason=found.reason,
                    source=f"proposal {found.id}, accepted by {who.name}"[:MAX_NOTE],
                    actor=who.actor,
                ).version
            status = DECISIONS[decision]
            self._step(conn, who, proposal_id, status or decision, note)
            self._set(conn, proposal_id, status or found.status, version)
        return self.get(proposal_id)

    def withdraw_all(self, author: Principal, by: Principal, note: str) -> int:
        """Take back what this proposer still has open, for when ``by`` removes them: nobody could
        revise it, and accepting would make them answer for a page. The texts stay readable."""
        with self._store.unit() as conn:
            rows = conn.execute(
                "SELECT id FROM docs_proposal WHERE author = ? AND status IN (?, ?)",
                (author.id, *LIVE),
            ).fetchall()
            for row in rows:
                self._step(conn, by, str(row[0]), "withdrawn", note)
                self._set(conn, str(row[0]), "withdrawn")
        return len(rows)

    def _live(self, proposal_id: str) -> Proposal:
        found = self.get(proposal_id)
        if found.status not in LIVE:
            raise Conflict(f"the proposal is already {found.status}")
        return found

    @staticmethod
    def _step(
        conn: sqlite3.Connection,
        who: Principal,
        proposal_id: str,
        kind: str,
        note: str,
        body: str | None = None,
        base_version: int | None = None,
    ) -> None:
        seq = conn.execute(
            "SELECT COUNT(*) + 1 FROM docs_proposal_step WHERE proposal = ?", (proposal_id,)
        ).fetchone()[0]
        if seq > MAX_STEPS and kind not in ("accepted", "rejected", "withdrawn"):
            raise PageError("this proposal is long enough: decide on it", "too_many")
        conn.execute(
            "INSERT INTO docs_proposal_step (proposal, seq, kind, note, body, base_version,"
            " author, actor, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (proposal_id, seq, kind, note, body, base_version, who.id, who.actor[:900], utc_now()),
        )

    @staticmethod
    def _set(
        conn: sqlite3.Connection, proposal_id: str, status: str, version: int | None = None
    ) -> None:
        conn.execute(
            "UPDATE docs_proposal SET status = ?, version = ?, updated_at = ? WHERE id = ?",
            (status, version, utc_now(), proposal_id),
        )
