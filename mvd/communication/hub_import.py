"""Import the hub's participants and conversations (ADR 0013 decision 13).

Part of ``mvd hub import --hub-db COPY [--apply]``; the wiki part is
:mod:`mvd.docs.hub_import`, and :mod:`mvd.app` runs both in one transaction. Reads a copy of
the hub database (schema version :data:`HUB_SCHEMA`), read-only, and carries over:

- each **participant** as a principal, found by name: an MVD principal with the same name
  (in MVD's spelling: lower case, spaces as ``-``) and kind is reused, otherwise a new one is
  made, inactive when the hub had the participant inactive. A new principal has no token,
  password or passkey, so it cannot sign in until the operator gives it a way in;
- **conversations** with their space (the hub's domain), title, creator and time; a hub id
  ``c_<hex>`` becomes ``cv_<hex>``, so the same conversation keeps the same hex part;
  ``private`` stays private only with exactly two members, as MVD requires. MVD has no
  ``public``: such a conversation, which has no members in the hub, becomes a circle of
  exactly the participants who could read it there (:func:`public_readers`);
- **members** with who added them and when, and their **read marker**: the higher of the
  hub's marker for that conversation and the member's "seen up to" of the inbox;
- **messages** with their ``seq`` (so the order and the read markers stay), id, author,
  time, kind, text, ``reply_to``, ``@mentions`` and, for a task, its assignee and status.

- the hub's **bearer tokens** as it kept them: the SHA-256 of each token (never a token),
  its label, times and revoked mark, for the ``/v0`` compatibility listener
  (:mod:`mvd.communication.hub_compat`), and each participant's hub id. Only tokens handed
  out to a participant come along: OAuth access tokens (a row with a parent) and the rows
  behind passkeys and MVD links are left out and counted.

Not imported here: OAuth clients, web sessions, passkeys, OAuth clients and codes, wake routes,
webhook secrets, beacons, MVD links, profiles, "later" marks, domain rights, the hub's audit
log, the archive mark of a conversation, the log of moved messages and the hub's
member/admin/trusted level of a message's author (MVD keeps the role a message was written
as, which the hub did not have). Text is never printed or audited, only counted.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mvd.communication.conversations import CONVERSATION_ID, KINDS, MESSAGE_ID, SPACE, STATUSES
from mvd.core.identity import NAME, Identities, Kind

HUB_SCHEMA = 18
TABLES = (
    "comm_conversation",
    "comm_member",
    "comm_message",
    "comm_hub_token",
    "comm_hub_participant",
)
_TOKEN_HASH = re.compile(r"[0-9a-f]{64}")
_HUB_CONVERSATION = re.compile(r"c_([0-9a-f]{16})")
_HUB_KIND = {"human": Kind.PERSON, "agent": Kind.AGENT}


class HubImportError(ValueError):
    """The hub database or the MVD side is not fit for the import; nothing was written.
    The message names tables and counts, never content."""


def open_hub(source: Path) -> sqlite3.Connection:
    """The hub database at ``source``, read-only, after checking its schema version."""
    if not source.is_file():
        raise HubImportError("the hub database file does not exist")
    try:
        conn = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.Error as exc:
        raise HubImportError(f"the hub database cannot be read: {exc}") from None
    if version != HUB_SCHEMA:
        conn.close()
        raise HubImportError(
            f"the hub database has schema version {version}; this import reads {HUB_SCHEMA}"
        )
    return conn


def utc_time(value: object) -> str:
    """A hub time (``...Z``) as MVD writes times: the same moment, ISO 8601 in UTC."""
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        raise HubImportError("the hub database holds a time that is not ISO 8601") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def mvd_name(name: str) -> str:
    """A hub name in MVD's spelling: lower case, spaces as ``-``, other signs left out."""
    spelled = re.sub(r"\s+", "-", name.strip().casefold())
    spelled = re.sub(r"[^a-z0-9._-]", "", spelled)
    return spelled.lstrip("._-")[:48]


# -- participants ---------------------------------------------------------


@dataclass(frozen=True)
class Participant:
    hub_id: str
    name: str  # in MVD's spelling
    kind: Kind
    active: bool
    existing: str | None  # the id of the MVD principal that is reused, if any

    @property
    def actor(self) -> str:
        """How imported history names who wrote it in its ``actor`` column."""
        return f"{self.kind.value}:{self.name} (hub)"


@dataclass
class People:
    participants: dict[str, Participant] = field(default_factory=dict)

    @property
    def reused(self) -> int:
        return sum(1 for p in self.participants.values() if p.existing)

    def new(self, kind: Kind) -> int:
        return sum(1 for p in self.participants.values() if not p.existing and p.kind is kind)

    @property
    def new_inactive(self) -> int:
        return sum(1 for p in self.participants.values() if not p.existing and not p.active)

    def actors(self) -> dict[str, str]:
        return {hub_id: p.actor for hub_id, p in self.participants.items()}

    def create(self, identities: Identities) -> dict[str, str]:
        """Make the principals that do not exist yet (inside the caller's transaction);
        the hub id of every participant mapped to its MVD principal id."""
        ids: dict[str, str] = {}
        for hub_id, p in self.participants.items():
            if p.existing:
                ids[hub_id] = p.existing
                continue
            principal = identities.add(p.name, p.kind, beside_role=True)
            if not p.active:
                identities.set_active(principal.id, False)
            ids[hub_id] = principal.id
        return ids


def read_people(conn: sqlite3.Connection, identities: Identities) -> People:
    """Every hub participant mapped to an MVD principal by name, without writing."""
    people = People()
    seen: dict[str, str] = {}
    unusable = clashes = other_kind = gone = 0
    for hub_id, name, kind, active in conn.execute(
        "SELECT id, name, kind, active FROM participant ORDER BY created_at, id"
    ):
        spelled = mvd_name(str(name))
        if not NAME.fullmatch(spelled) or kind not in _HUB_KIND:
            unusable += 1
            continue
        if spelled in seen:
            clashes += 1
            continue
        seen[spelled] = str(hub_id)
        mvd_kind = _HUB_KIND[str(kind)]
        found = identities.by_name(spelled)
        if found is not None and found.kind is not mvd_kind:
            other_kind += 1
            continue
        if found is not None and identities.present(found.id) is None:
            gone += 1
            continue
        people.participants[str(hub_id)] = Participant(
            hub_id=str(hub_id),
            name=spelled,
            kind=mvd_kind,
            active=bool(active),
            existing=found.id if found else None,
        )
    problems = []
    if unusable:
        problems.append(f"{unusable} participant names cannot be written as an MVD name")
    if clashes:
        problems.append(f"{clashes} participant names are the same in MVD's spelling")
    if other_kind:
        problems.append(
            f"{other_kind} participant names belong to an MVD principal of the other kind"
        )
    if gone:
        problems.append(f"{gone} participant names belong to an agent that was removed from MVD")
    if problems:
        raise HubImportError("; ".join(problems))
    return people


# -- conversations --------------------------------------------------------


@dataclass
class Report:
    spaces: int = 0
    conversations: int = 0
    private: int = 0
    members: int = 0
    messages: int = 0
    tasks: int = 0
    open_tasks: int = 0
    read_markers: int = 0
    # Read, but not part of MVD's conversations: counted so the operator knows.
    private_to_circle: int = 0
    # Public conversations that became circles, and how many of them nobody could read in
    # the hub: the first administrator is their only member.
    public_to_circle: int = 0
    public_unread: int = 0
    archived: int = 0
    moves: int = 0
    markers_of_non_members: int = 0
    # Hub tokens: imported (of which revoked or expired now), and rows left out.
    tokens: int = 0
    tokens_revoked: int = 0
    tokens_expired: int = 0
    tokens_left_out: int = 0


@dataclass
class Rows:
    conversations: list[tuple[Any, ...]] = field(default_factory=list)
    members: list[list[Any]] = field(default_factory=list)
    messages: list[tuple[Any, ...]] = field(default_factory=list)
    tokens: list[tuple[Any, ...]] = field(default_factory=list)


def conversation_id(hub_id: object) -> str:
    """The MVD id of a hub conversation: ``c_<hex>`` becomes ``cv_<hex>``."""
    match = _HUB_CONVERSATION.fullmatch(str(hub_id))
    if match is None:
        raise HubImportError("the hub database holds a conversation id of another form")
    new = f"cv_{match.group(1)}"
    if not CONVERSATION_ID.fullmatch(new):  # pragma: no cover - the two forms agree
        raise HubImportError("a conversation id does not fit MVD")
    return new


def public_readers(conn: sqlite3.Connection) -> tuple[set[str], dict[str, set[str]]]:
    """Who could read a public conversation in the hub, by its own rule (``policy.can_read``):
    the active participants with the platform role ``trusted``, in every domain, and per
    domain the active ones with at least the layer "view" (1)."""
    trusted = {
        str(r[0])
        for r in conn.execute("SELECT id FROM participant WHERE active = 1 AND role = 'trusted'")
    }
    by_space: dict[str, set[str]] = {}
    for space, participant in conn.execute(
        "SELECT a.domain, a.participant FROM domain_access a"
        " JOIN participant p ON p.id = a.participant WHERE p.active = 1 AND a.layer >= 1"
    ):
        by_space.setdefault(str(space), set()).add(str(participant))
    return trusted, by_space


def read(conn: sqlite3.Connection, people: People) -> tuple[Rows, Report]:
    """The conversations, members and messages to write, and their counts."""
    rows, report = Rows(), Report()
    known = people.participants
    member_count: Counter[str] = Counter(
        str(r[0]) for r in conn.execute("SELECT conversation FROM conversation_member")
    )
    trusted, readers = public_readers(conn)
    public: list[tuple[str, str, set[str], str]] = []
    spaces: set[str] = set()
    for cid, space, visibility, title, created_by, created_at, archived_at in conn.execute(
        "SELECT id, domain, visibility, title, created_by, created_at, archived_at"
        " FROM conversation ORDER BY created_at, id"
    ):
        if not SPACE.fullmatch(str(space)):
            raise HubImportError("a hub domain does not fit MVD's spelling of a space")
        private = visibility == "private" and member_count[str(cid)] == 2
        if visibility == "private" and not private:
            report.private_to_circle += 1
        report.private += int(private)
        report.archived += int(archived_at is not None)
        if visibility == "public":
            who = trusted | readers.get(str(space), set())
            report.public_to_circle += 1
            report.public_unread += int(not who)
            public.append((str(cid), str(created_by), who, utc_time(created_at)))
        spaces.add(str(space))
        rows.conversations.append(
            (
                conversation_id(cid),
                str(space),
                str(title),
                int(private),
                str(created_by),
                utc_time(created_at),
            )
        )
    creators = {str(r[0]): str(r[4]) for r in rows.conversations}
    by_hub = {str(r[0]): conversation_id(r[0]) for r in conn.execute("SELECT id FROM conversation")}
    report.spaces = len(spaces)
    report.conversations = len(rows.conversations)

    last_seq = {
        str(c): int(s)
        for c, s in conn.execute("SELECT conversation, max(seq) FROM message GROUP BY conversation")
    }
    inbox = {str(p): int(s) for p, s in conn.execute("SELECT participant, seq FROM inbox_seen")}
    marks = {
        (str(p), str(c)): int(s)
        for p, c, s in conn.execute("SELECT participant, conversation, seq FROM conv_read")
    }
    members: set[tuple[str, str]] = set()

    def join(cid: str, participant: str, adder: str, added_at: str) -> None:
        members.add((participant, cid))
        upto = max(marks.get((participant, cid), 0), inbox.get(participant, 0))
        upto = min(upto, last_seq.get(cid, 0))
        rows.members.append([by_hub[cid], participant, adder, added_at, upto])

    for cid, participant, added_by, added_at in conn.execute(
        "SELECT conversation, participant, added_by, added_at FROM conversation_member"
        " ORDER BY added_at, conversation, participant"
    ):
        adder = str(added_by) if str(added_by) in known else creators[by_hub[str(cid)]]
        join(str(cid), str(participant), adder, utc_time(added_at))
    for cid, creator, who, created in public:
        for participant in sorted(who):
            if (participant, cid) not in members:
                join(cid, participant, creator, created)
        if not who:
            # Nobody: the first administrator, named by None until the write.
            rows.members.append([by_hub[cid], None, creator, created, 0])
    report.members = len(rows.members)
    report.read_markers = sum(1 for m in rows.members if m[4])
    report.markers_of_non_members = sum(1 for key in marks if key not in members)

    earlier: set[str] = set()

    for (
        seq,
        mid,
        cid,
        sender,
        kind,
        text,
        reply_to,
        mentions,
        assignee,
        status,
        created_at,
    ) in conn.execute(
        "SELECT seq, id, conversation, sender, kind, text, reply_to, mentions, assignee,"
        " status, created_at FROM message ORDER BY seq"
    ):
        if not MESSAGE_ID.fullmatch(str(mid)) or kind not in KINDS:
            raise HubImportError("the hub database holds a message of another form")
        if str(cid) not in by_hub:
            raise HubImportError("a message is in an unknown conversation")
        if reply_to is not None and str(reply_to) not in earlier:
            raise HubImportError("a message answers one that is not before it")
        earlier.add(str(mid))
        is_task = kind == "task"
        if is_task != (assignee is not None) or is_task != (status is not None):
            raise HubImportError("the hub database holds a task without assignee or status")
        if status is not None and status not in STATUSES:
            raise HubImportError("the hub database holds a task with an unknown status")
        try:
            named = json.loads(str(mentions))
        except ValueError:
            raise HubImportError("the hub database holds mentions that are not JSON") from None
        if not isinstance(named, list) or not all(isinstance(n, str) for n in named):
            raise HubImportError("the hub database holds mentions that are not a list")
        report.tasks += int(is_task)
        report.open_tasks += int(status in ("open", "accepted"))
        rows.messages.append(
            (
                int(seq),
                str(mid),
                by_hub[str(cid)],
                str(sender),
                str(kind),
                str(text),
                None if reply_to is None else str(reply_to),
                named,
                None if assignee is None else str(assignee),
                None if status is None else str(status),
                utc_time(created_at),
            )
        )
    report.messages = len(rows.messages)
    report.moves = int(conn.execute("SELECT count(*) FROM message_move").fetchone()[0])
    read_tokens(conn, rows, report, people)
    return rows, report


def read_tokens(conn: sqlite3.Connection, rows: Rows, report: Report, people: People) -> None:
    """The hub's handed-out bearer tokens (hashes only) and their counts. A token of a
    participant the hub had switched off comes in revoked: its MVD principal may be an
    active one reused by name, and an old credential must not wake up through it."""
    behind = {
        str(r[0])
        for r in conn.execute("SELECT token FROM passkey UNION SELECT token FROM mvd_link")
    }
    now = datetime.now(UTC).isoformat(timespec="microseconds")
    for tid, participant, digest, label, created_at, expires_at, revoked_at, parent in conn.execute(
        "SELECT id, participant, hash, label, created_at, expires_at, revoked_at, parent"
        " FROM token ORDER BY created_at, id"
    ):
        if parent is not None or str(tid) in behind:
            report.tokens_left_out += 1
            continue
        if not _TOKEN_HASH.fullmatch(str(digest)):
            raise HubImportError("the hub database holds a token hash of another form")
        expires = None if expires_at is None else utc_time(expires_at)
        revoked = None if revoked_at is None else utc_time(revoked_at)
        owner = people.participants.get(str(participant))
        if revoked is None and (owner is None or not owner.active):
            revoked = now
        report.tokens += 1
        report.tokens_revoked += int(revoked is not None)
        report.tokens_expired += int(revoked is None and expires is not None and expires <= now)
        rows.tokens.append(
            (
                str(tid),
                str(digest),
                str(participant),
                str(label)[:200],
                utc_time(created_at),
                expires,
                revoked,
            )
        )


def write(
    db: sqlite3.Connection, rows: Rows, ids: Mapping[str, str], stand_in: str | None = None
) -> None:
    """Write the rows inside the caller's transaction, hub ids turned into MVD ids.
    ``stand_in`` is the MVD principal who joins a public conversation nobody could read."""

    def pid(hub_id: str) -> str:
        try:
            return ids[hub_id]
        except KeyError:
            raise HubImportError("a message or member names an unknown participant") from None

    db.executemany(
        "INSERT INTO comm_conversation (id, space, title, private, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [(c[0], c[1], c[2], c[3], pid(c[4]), c[5]) for c in rows.conversations],
    )
    db.executemany(
        "INSERT INTO comm_member (conversation, principal, added_by, added_at, read_upto)"
        " VALUES (?, ?, ?, ?, ?)",
        [(m[0], stand_in if m[1] is None else pid(m[1]), pid(m[2]), m[3], 0) for m in rows.members],
    )
    db.executemany(
        "INSERT INTO comm_message (seq, id, conversation, author, role, kind, body, reply_to,"
        " mentions, assignee, status, created_at) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                m[0],
                m[1],
                m[2],
                pid(m[3]),
                m[4],
                m[5],
                m[6],
                json.dumps(list(dict.fromkeys(ids[n] for n in m[7] if n in ids))),
                None if m[8] is None else pid(m[8]),
                m[9],
                m[10],
            )
            for m in rows.messages
        ],
    )
    db.executemany(
        "INSERT INTO comm_hub_participant (hub_id, principal) VALUES (?, ?)",
        sorted(ids.items()),
    )
    db.executemany(
        "INSERT INTO comm_hub_token (id, hash, principal, label, created_at, expires_at,"
        " revoked_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(t[0], t[1], pid(t[2]), t[3], t[4], t[5], t[6]) for t in rows.tokens],
    )
    # The markers last: they name messages that are now there.
    db.executemany(
        "UPDATE comm_member SET read_upto = ? WHERE conversation = ? AND principal = ?",
        [(m[4], m[0], pid(m[1])) for m in rows.members if m[4]],
    )
