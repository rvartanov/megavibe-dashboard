"""``mvd hub import``: a copy of the hub's database moves into the wiki and conversations.

The hub database is made from the hub's own schema (``fixtures/hub_schema_v18.sql``, its
migrations 1 to 18 copied as SQL), filled with made-up data only.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from mvd import cli
from mvd.app import HUB_IMPORT_ERRORS, build_core, hub_import
from mvd.communication import hub_import as communication_hub
from mvd.communication.conversations import Conversations
from mvd.core.identity import Kind
from mvd.docs.pages import Pages

EN = {"MVD_LANG": "en"}
SCHEMA = (Path(__file__).parent / "fixtures" / "hub_schema_v18.sql").read_text()

ALEX, BOT, OLD = "p_00000000000000a1", "p_00000000000000b2", "p_00000000000000c3"
CIRCLE, PRIVATE = "c_00000000000000c1", "c_00000000000000c2"
# Strings that must never reach the output or MVD: secrets the hub keeps for other steps.
SECRETS = (
    "hub_tokenhashAAAAAAAAAAAAAAAAAAAAAAAA",
    "wakeroutesecretBBBBBBBBBBBBBBBB",
    "oauthsecrethashCCCCCCCCCCCCCCCC",
    "passkeycredentialDDDDDDDDDDDD",
)
MESSAGE_TEXT = "the backup of server-a finished"
T0 = "2026-11-01T08:00:00.000000Z"


def at(day: int, hour: int = 8) -> str:
    return f"2026-11-{day:02d}T{hour:02d}:00:00.123456Z"


def hub_db(path: Path) -> Path:
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.executemany(
        "INSERT INTO participant (id, name, kind, role, active, created_at) VALUES (?,?,?,?,?,?)",
        [
            (ALEX, "Alex Example", "human", "admin", 1, T0),
            (BOT, "Ops Bot", "agent", "member", 1, T0),
            (OLD, "Old Helper", "agent", "member", 0, T0),
        ],
    )
    db.executemany("INSERT INTO domain VALUES (?, ?)", [("ops", T0), ("general", T0)])
    db.execute("INSERT INTO domain_access VALUES ('ops', ?, 2, ?, ?)", (BOT, ALEX, T0))
    # Secrets and sign-in material of the hub: never imported in this step.
    db.execute(
        "INSERT INTO token (id, participant, hash, label, created_at) VALUES (?,?,?,?,?)",
        ("t_1", BOT, SECRETS[0], "agent token", T0),
    )
    db.execute(
        "INSERT INTO wake_route (id, participant, kind, url, secret, created_by, created_at,"
        " updated_at) VALUES ('wr_1', ?, 'webhook', 'https://wake.example.test/x', ?, ?, ?, ?)",
        (BOT, SECRETS[1], ALEX, T0, T0),
    )
    db.execute(
        "INSERT INTO oauth_client (id, name, redirect_uris, created_at, secret_hash)"
        " VALUES ('oc_1', 'client', '[]', ?, ?)",
        (T0, SECRETS[2]),
    )
    db.execute(
        "INSERT INTO passkey (id, participant, credential_id, public_key, name, token,"
        " created_at) VALUES ('pk_1', ?, ?, x'00', 'laptop', 't_1', ?)",
        (ALEX, SECRETS[3], T0),
    )

    # The handbook: a page with three versions (the third restores the first), and one
    # whose old version holds an address the privacy check refuses today.
    db.executemany(
        "INSERT INTO hb_page (path, version, created_at, class, owner) VALUES (?,?,?,?,?)",
        [("services/backups", 3, at(2), "shared", BOT), ("rules", 2, at(3), "rules", None)],
    )
    db.executemany(
        "INSERT INTO hb_version (path, version, title, body, reason, author, token,"
        " restored_from, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (
                "services/backups",
                1,
                "Backups",
                "# Backups\nNightly.",
                "start",
                BOT,
                "t_1",
                None,
                at(2),
            ),
            (
                "services/backups",
                2,
                "Backups",
                "# Backups\nHourly.",
                "more",
                ALEX,
                None,
                None,
                at(4),
            ),
            ("services/backups", 3, "Backups", "# Backups\nNightly.", "back", ALEX, None, 1, at(5)),
            ("rules", 1, "Rules", "# Rules\nThe box is 10.1.2.3 now.", "", ALEX, None, None, at(3)),
            (
                "rules",
                2,
                "Rules",
                "# Rules\nThe box is {{box}}.",
                "placeholder",
                ALEX,
                None,
                None,
                at(6),
            ),
        ],
    )
    fields = [
        {"name": "owner", "type": "participant"},
        {"name": "status", "type": "enum", "options": ["ok", "broken"]},
        {"name": "helpers", "type": "list", "of": "participant"},
    ]
    db.execute(
        "INSERT INTO hb_register (name, title, about, fields, class, updated_by, updated_at)"
        " VALUES ('components', 'Components', 'What runs', ?, 'shared', ?, ?)",
        (json.dumps(fields), ALEX, at(7)),
    )
    db.executemany(
        "INSERT INTO hb_entry (register, key, version, data, retired, reason, author, token,"
        " created_at) VALUES ('components',?,?,?,?,?,?,NULL,?)",
        [
            ("web", 1, json.dumps({"owner": BOT, "status": "ok"}), 0, "new", BOT, at(3)),
            (
                "web",
                2,
                json.dumps({"owner": ALEX, "status": "broken", "helpers": [BOT, OLD]}),
                0,
                "",
                ALEX,
                at(4),
            ),
            ("old", 1, json.dumps({"status": "ok"}), 0, "", OLD, at(3)),
            ("old", 2, json.dumps({"status": "ok"}), 1, "gone", ALEX, at(8)),
        ],
    )
    db.execute("INSERT INTO hb_value VALUES ('box', 'server-a.example.test', ?, ?)", (ALEX, at(5)))
    db.executemany(
        "INSERT INTO hb_log (seq, author, token, kind, text, page, created_at)"
        " VALUES (?,?,NULL,?,?,?,?)",
        [
            (1, ALEX, "note", "Started the handbook", None, at(1, 23)),
            (2, BOT, "change", "Moved the backups", "services/backups", at(4)),
            (5, ALEX, "decision", "Backups stay nightly", "services/backups", at(5)),
        ],
    )
    db.execute(
        "INSERT INTO hb_proposal (id, path, base_version, body, reason, author, created_at)"
        " VALUES ('pr_1', 'rules', 2, 'x', 'y', ?, ?)",
        (BOT, at(9)),
    )

    # Conversations: a circle of three in "ops" (archived later) and a private pair.
    db.executemany(
        "INSERT INTO conversation (id, domain, visibility, title, created_by, created_at,"
        " archived_at) VALUES (?,?,?,?,?,?,?)",
        [
            (CIRCLE, "ops", "circle", "Backups", ALEX, at(10), at(20)),
            (PRIVATE, "general", "private", "Alex and the bot", ALEX, at(11), None),
        ],
    )
    db.executemany(
        "INSERT INTO conversation_member VALUES (?,?,?,?)",
        [
            (CIRCLE, ALEX, ALEX, at(10)),
            (CIRCLE, BOT, ALEX, at(10)),
            (CIRCLE, OLD, "migration", at(12)),
            (PRIVATE, ALEX, ALEX, at(11)),
            (PRIVATE, BOT, ALEX, at(11)),
        ],
    )
    message = (
        "INSERT INTO message (seq, id, conversation, sender, sender_layer, sender_role, kind,"
        " text, reply_to, assignee, status, created_at, mentions)"
        " VALUES (?,?,?,?,1,'member',?,?,?,?,?,?,?)"
    )
    db.executemany(
        message,
        [
            (
                1,
                "m_0000000000000001",
                CIRCLE,
                ALEX,
                "normal",
                "@OpsBot please check",
                None,
                None,
                None,
                at(10, 9),
                json.dumps([BOT]),
            ),
            (
                2,
                "m_0000000000000002",
                CIRCLE,
                BOT,
                "normal",
                MESSAGE_TEXT,
                "m_0000000000000001",
                None,
                None,
                at(10, 10),
                "[]",
            ),
            (
                4,
                "m_0000000000000004",
                PRIVATE,
                ALEX,
                "task",
                "Rotate the keys",
                None,
                BOT,
                "accepted",
                at(11, 9),
                "[]",
            ),
            (
                7,
                "m_0000000000000007",
                CIRCLE,
                ALEX,
                "question",
                "Done?",
                None,
                None,
                None,
                at(12, 9),
                json.dumps([BOT, OLD]),
            ),
        ],
    )
    db.executemany(
        "INSERT INTO conv_read VALUES (?,?,?)",
        [(ALEX, CIRCLE, 2), (ALEX, PRIVATE, 4), (OLD, PRIVATE, 4)],
    )
    db.execute("INSERT INTO inbox_seen VALUES (?, 7)", (BOT,))
    db.commit()
    db.close()
    return path


def default_registers(source: Path) -> None:
    """The registers a real hub makes by itself (hub ``registers._ensure_defaults``): named by
    nobody, so without ``updated_by`` or owner, and without entries."""
    db = sqlite3.connect(source)
    db.executemany(
        "INSERT INTO hb_register (name, title, about, fields, class, updated_at)"
        " VALUES (?, ?, '', ?, 'shared', ?)",
        [
            (name, name.title(), json.dumps([{"name": "what", "type": "text"}]), at(2))
            for name in ("access", "roles", "repos", "waiting")
        ],
    )
    db.commit()
    db.close()


@pytest.fixture
def setup(tmp_path: Path) -> tuple[Path, Path]:
    data = tmp_path / "data"
    core = build_core(data)
    # Alex already has a principal in MVD: the import reuses it by name.
    core.identities.add("alex-example", Kind.PERSON)
    core.store.close()
    return data, hub_db(tmp_path / "hub.db")


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    code = cli.main(["hub", "import", *args], env=EN)
    out = capsys.readouterr()
    return code, out.out + out.err


def counts(data: Path) -> dict[str, int]:
    core = build_core(data)
    try:
        with core.store.reading() as db:
            tables = (
                "principal",
                "docs_page",
                "docs_version",
                "docs_entry",
                "docs_log",
                "comm_conversation",
                "comm_message",
                "audit_log",
            )
            return {t: int(db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]) for t in tables}
    finally:
        core.store.close()


def same_moment(mvd: str, hub: str) -> bool:
    return datetime.fromisoformat(mvd) == datetime.fromisoformat(hub)


def test_a_dry_run_prints_counts_and_writes_nothing(
    setup: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    data, source = setup
    before = counts(data)
    code, out = run(capsys, "--data", str(data), "--hub-db", str(source))
    assert code == 0
    assert out.startswith(
        "Dry run: 2 pages with 5 versions (1 with an owner), 1 registers with 2 entries in"
        " 4 versions (1 retired), 1 values, 3 log lines; 2 conversations in 2 spaces,"
        " 5 members, 4 messages, 1 tasks (1 open), 4 read markers."
    )
    assert "Participants: 1 matched to an existing principal by name, 0 new people and" in out
    assert "2 new agents (1 of them inactive)" in out
    assert "1 kept versions hold text the privacy check would refuse" in out
    assert "1 handbook proposals, 1 archive marks, 0 records of moved messages," in out
    assert "1 read markers of non-members" in out
    assert counts(data) == before


def test_apply_carries_the_handbook_with_every_version(
    setup: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    data, source = setup
    code, out = run(capsys, "--data", str(data), "--hub-db", str(source), "--apply")
    assert code == 0, out
    assert out.startswith("Imported 2 pages with 5 versions")
    core = build_core(data)
    alex = core.identities.by_name("alex-example")
    bot = core.identities.by_name("ops-bot")
    old = core.identities.by_name("old-helper")
    assert alex
    assert bot
    assert old
    assert (bot.kind, bot.active, old.kind, old.active) == (Kind.AGENT, True, Kind.AGENT, False)
    with core.store.reading() as db:
        versions = db.execute(
            "SELECT version, author, actor, reason, source, restored_from, created_at"
            " FROM docs_version WHERE path = 'services/backups' ORDER BY version"
        ).fetchall()
        page = db.execute(
            "SELECT version, owner, created_at, updated_at FROM docs_page"
            " WHERE path = 'services/backups'"
        ).fetchone()
        rules_v1 = db.execute(
            "SELECT body FROM docs_version WHERE path = 'rules' AND version = 1"
        ).fetchone()[0]
        register = db.execute(
            "SELECT fields, updated_by, created_at, updated_at FROM docs_register"
        ).fetchone()
        entries = db.execute(
            "SELECT key, version, data, retired, author FROM docs_entry ORDER BY key, version"
        ).fetchall()
        value = db.execute("SELECT key, version, value, author FROM docs_value").fetchone()
        log = db.execute(
            "SELECT seq, kind, day, page, author, created_at FROM docs_log ORDER BY seq"
        ).fetchall()
    assert [(v[0], v[1], v[3], v[4], v[5]) for v in versions] == [
        (1, bot.id, "start", "", None),
        (2, alex.id, "more", "", None),
        (3, alex.id, "back", "", 1),
    ]
    assert versions[0][2] == "agent:ops-bot (hub)"
    assert same_moment(versions[1][6], at(4))
    assert versions[1][6].endswith("+00:00")
    assert (page[0], page[1]) == (3, bot.id)
    assert same_moment(page[2], at(2))
    assert same_moment(page[3], at(5))
    # History is kept as it was, also what the privacy check would refuse now.
    assert "10.1.2.3" in rules_v1
    assert Pages(core.store).count() == 2
    assert [f["name"] for f in json.loads(register[0])] == ["owner", "status", "helpers"]
    assert register[1] == alex.id
    assert same_moment(register[2], at(3))
    assert same_moment(register[3], at(7))
    assert [(e[0], e[1], e[3], e[4]) for e in entries] == [
        ("old", 1, 0, old.id),
        ("old", 2, 1, alex.id),
        ("web", 1, 0, bot.id),
        ("web", 2, 0, alex.id),
    ]
    assert json.loads(entries[3][2]) == {
        "owner": alex.id,
        "status": "broken",
        "helpers": [bot.id, old.id],
    }
    assert tuple(value) == ("box", 1, "server-a.example.test", alex.id)
    assert [(r[0], r[1], r[2], r[3], r[4]) for r in log] == [
        (1, "note", "2026-11-01", None, alex.id),
        (2, "change", "2026-11-04", "services/backups", bot.id),
        (5, "decision", "2026-11-05", "services/backups", alex.id),
    ]
    assert same_moment(log[0][5], at(1, 23))
    core.store.close()


def test_registers_the_hub_made_itself_go_to_the_first_administrator(
    setup: tuple[Path, Path], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _, source = setup
    default_registers(source)
    data = tmp_path / "fresh"
    # Without an administrator nobody can stand in: refused, also in the dry run.
    for args in ((), ("--apply",)):
        code, out = run(capsys, "--data", str(data), "--hub-db", str(source), *args)
        assert code == 1
        assert "mvd init" in out
    assert counts(data)["principal"] == 0
    assert cli.main(["init", "--data", str(data), "--admin", "admin-a"], env=EN) == 0
    capsys.readouterr()
    for args in ((), ("--apply",)):
        code, out = run(capsys, "--data", str(data), "--hub-db", str(source), *args)
        assert code == 0, out
        assert "4 registers name nobody who changed them" in out
    core = build_core(data)
    admin = core.identities.by_name("admin-a")
    alex = core.identities.by_name("alex-example")
    assert admin
    assert alex
    with core.store.reading() as db:
        by = dict(db.execute("SELECT name, updated_by FROM docs_register").fetchall())
    core.store.close()
    # A register that names who changed it keeps that name.
    assert by.pop("components") == alex.id
    assert by == dict.fromkeys(("access", "roles", "repos", "waiting"), admin.id)


def test_apply_carries_conversations_members_messages_and_markers(
    setup: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    data, source = setup
    assert run(capsys, "--data", str(data), "--hub-db", str(source), "--apply")[0] == 0
    core = build_core(data)
    alex = core.identities.by_name("alex-example")
    bot = core.identities.by_name("ops-bot")
    old = core.identities.by_name("old-helper")
    assert alex
    assert bot
    assert old
    conversations = Conversations(core.store)
    circle = conversations.visible(alex, "cv_00000000000000c1")
    private = conversations.visible(bot, "cv_00000000000000c2")
    assert (circle.space, circle.title, circle.private) == ("ops", "Backups", False)
    assert {m.principal for m in circle.members} == {alex.id, bot.id, old.id}
    assert (private.space, private.private, len(private.members)) == ("general", True, 2)
    messages = conversations.messages(circle.id)
    assert [(m.seq, m.id, m.author, m.kind) for m in messages] == [
        (1, "m_0000000000000001", alex.id, "normal"),
        (2, "m_0000000000000002", bot.id, "normal"),
        (7, "m_0000000000000007", alex.id, "question"),
    ]
    assert messages[1].reply_to == "m_0000000000000001"
    assert messages[0].mentions == (bot.id,)
    assert messages[2].mentions == (bot.id, old.id)
    assert same_moment(messages[1].created_at, at(10, 10))
    task = conversations.message("m_0000000000000004")
    assert (task.assignee, task.status, task.conversation) == (bot.id, "accepted", private.id)
    with core.store.reading() as db:
        marks = {
            (str(c), str(p)): int(s)
            for c, p, s in db.execute("SELECT conversation, principal, read_upto FROM comm_member")
        }
        added_by = db.execute(
            "SELECT added_by FROM comm_member WHERE principal = ?", (old.id,)
        ).fetchone()[0]
        audit = db.execute(
            "SELECT actor, action, target, outcome FROM audit_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        hub_entries = db.execute(
            "SELECT count(*) FROM audit_log WHERE action = 'hub.import'"
        ).fetchone()[0]
    # The hub's own marker, or the inbox "seen up to" (capped at the conversation's last).
    assert marks[(circle.id, alex.id)] == 2
    assert marks[(private.id, alex.id)] == 4
    assert marks[(circle.id, bot.id)] == 7
    assert marks[(private.id, bot.id)] == 4
    assert marks[(circle.id, old.id)] == 0
    # A member added by someone the hub did not name as a participant: the creator.
    assert added_by == alex.id
    assert hub_entries == 1
    assert (audit[0], audit[1], audit[3]) == ("operator:cli", "hub.import", "ok")
    assert "pages=2 versions=5" in audit[2]
    assert "messages=4" in audit[2]
    assert MESSAGE_TEXT not in audit[2]
    assert [len(u[1]) for u in conversations.unread(bot, [circle])] == [0]
    core.store.close()


PUBLIC, LONELY = "c_00000000000000d1", "c_00000000000000d2"
CARL, TRUSTED = "p_00000000000000e5", "p_00000000000000f6"


def public_conversations(source: Path) -> None:
    """Two public conversations, which have no members in the hub: one in "ops", and one in
    "lab" where nobody has access any more, not even its creator."""
    db = sqlite3.connect(source)
    db.executemany(
        "INSERT INTO participant (id, name, kind, role, active, created_at) VALUES (?,?,?,?,?,?)",
        [
            (CARL, "Carl Outside", "human", "admin", 1, T0),
            (TRUSTED, "Tess Trusted", "human", "trusted", 1, T0),
        ],
    )
    db.execute("INSERT INTO domain VALUES ('lab', ?)", (T0,))
    # The switched-off helper still has a layer in the domain; Alex and Carl have none (the
    # role "admin" alone reads nothing in the hub).
    db.execute("INSERT INTO domain_access VALUES ('ops', ?, 1, ?, ?)", (OLD, ALEX, T0))
    db.executemany(
        "INSERT INTO conversation (id, domain, visibility, title, created_by, created_at)"
        " VALUES (?, ?, 'public', ?, ?, ?)",
        [(PUBLIC, "ops", "News", ALEX, at(13)), (LONELY, "lab", "Lab", ALEX, at(14))],
    )
    db.execute(
        "INSERT INTO message (seq, id, conversation, sender, sender_layer, sender_role, kind,"
        " text, created_at, mentions) VALUES (9, 'm_0000000000000009', ?, ?, 3, 'admin',"
        " 'normal', 'maintenance on Friday', ?, '[]')",
        (PUBLIC, ALEX, at(13, 9)),
    )
    db.execute("INSERT INTO conv_read VALUES (?, ?, 9)", (BOT, PUBLIC))
    db.commit()
    db.close()


def test_a_public_conversation_becomes_a_circle_of_who_could_read_it(
    setup: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    data, source = setup
    public_conversations(source)
    db = sqlite3.connect(source)
    db.execute("DELETE FROM conversation WHERE id = ?", (LONELY,))
    db.commit()
    db.close()
    for args in ((), ("--apply",)):
        code, out = run(capsys, "--data", str(data), "--hub-db", str(source), *args)
        assert code == 0, out
        assert "1 public conversations became circles" in out
        assert "7 members" in out
    core = build_core(data)
    bot = core.identities.by_name("ops-bot")
    tess = core.identities.by_name("tess-trusted")
    alex = core.identities.by_name("alex-example")
    assert bot
    assert tess
    assert alex
    conversations = Conversations(core.store)
    circle = conversations.visible(bot, "cv_00000000000000d1")
    # The bot has a layer in the domain and Tess read everything. Not in: the creator, who has
    # no layer there, an admin without a layer and one that was switched off.
    assert {m.principal for m in circle.members} == {bot.id, tess.id}
    assert circle.private is False
    assert circle.created_by == alex.id
    assert [m.text for m in conversations.messages(circle.id)] == ["maintenance on Friday"]
    # The hub's read marker comes along, though the reader was no member there.
    assert [len(u[1]) for u in conversations.unread(bot, [circle])] == [0]
    assert [len(u[1]) for u in conversations.unread(tess, [circle])] == [1]
    core.store.close()


def test_a_public_conversation_nobody_could_read_goes_to_the_first_administrator(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data, source = tmp_path / "data", hub_db(tmp_path / "hub.db")
    public_conversations(source)
    db = sqlite3.connect(source)
    db.execute("UPDATE participant SET role = 'member' WHERE id = ?", (TRUSTED,))
    db.commit()
    db.close()
    code, out = run(capsys, "--data", str(data), "--hub-db", str(source))
    assert code == 1
    assert "mvd init" in out
    assert cli.main(["init", "--data", str(data), "--admin", "admin-a"], env=EN) == 0
    capsys.readouterr()
    for args in ((), ("--apply",)):
        code, out = run(capsys, "--data", str(data), "--hub-db", str(source), *args)
        assert code == 0, out
        assert "2 public conversations became circles" in out
        assert "(1 of them nobody could read" in out
    core = build_core(data)
    admin = core.identities.by_name("admin-a")
    assert admin
    lonely = Conversations(core.store).visible(admin, "cv_00000000000000d2")
    core.store.close()
    assert [m.principal for m in lonely.members] == [admin.id]


def test_nothing_secret_or_written_by_people_is_printed_or_imported(
    setup: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    data, source = setup
    _, dry = run(capsys, "--data", str(data), "--hub-db", str(source))
    _, applied = run(capsys, "--data", str(data), "--hub-db", str(source), "--apply")
    for out in (dry, applied):
        for text in (*SECRETS, MESSAGE_TEXT, "Backups", "server-a", "10.1.2.3", ALEX, "Ops Bot"):
            assert text not in out
    core = build_core(data)
    with core.store.reading() as db:
        tokens = db.execute("SELECT count(*) FROM token").fetchone()[0]
        dump = "\n".join(db.iterdump())
    core.store.close()
    assert tokens == 0
    for secret in SECRETS:
        assert secret not in dump


def test_it_runs_once_and_refuses_tables_that_hold_data(
    setup: tuple[Path, Path], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    data, source = setup
    assert run(capsys, "--data", str(data), "--hub-db", str(source), "--apply")[0] == 0
    before = counts(data)
    code, out = run(capsys, "--data", str(data), "--hub-db", str(source), "--apply")
    assert code == 1
    assert "already hold data (docs_page, docs_version" in out
    assert "comm_message" in out
    assert counts(data) == before

    # A fresh install with one log line of its own is refused too, naming that table.
    other = tmp_path / "other"
    core = build_core(other)
    person = core.identities.add("someone", Kind.PERSON)
    with core.store.atomic() as db:
        db.execute(
            "INSERT INTO docs_log (kind, day, text, author, actor, created_at)"
            " VALUES ('note', '2026-12-01', 'x', ?, 'person:someone', '2026-12-01T00:00:00')",
            (person.id,),
        )
    with pytest.raises(HUB_IMPORT_ERRORS, match=r"already hold data \(docs_log\)"):
        hub_import(core, source, apply=True)
    core.store.close()


def test_a_failure_while_writing_leaves_nothing_behind(
    setup: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, source = setup
    before = counts(data)

    def broken(*args: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(communication_hub, "write", broken)
    core = build_core(data)
    with pytest.raises(RuntimeError):
        hub_import(core, source, apply=True)
    core.store.close()
    assert counts(data) == before


@pytest.mark.parametrize("answers", ["m_00000000000000ff", "m_00000000000000aa"])
def test_an_answer_to_a_message_that_is_not_there_is_said_in_the_dry_run(
    setup: tuple[Path, Path], capsys: pytest.CaptureFixture[str], answers: str
) -> None:
    data, source = setup
    db = sqlite3.connect(source)
    db.execute(
        "INSERT INTO message (seq, id, conversation, sender, sender_layer, sender_role, kind,"
        " text, reply_to, created_at, mentions)"
        " VALUES (900, 'm_00000000000000aa', ?, ?, 1, 'member', 'normal', 'x', ?, ?, '[]')",
        (CIRCLE, ALEX, answers, T0),
    )
    db.commit()
    db.close()
    before = counts(data)
    for more in ([], ["--apply"]):
        code, out = run(capsys, "--data", str(data), "--hub-db", str(source), *more)
        assert code == 1
        assert "answers one that is not before it" in out
    assert counts(data) == before


def test_what_the_database_refuses_is_said_without_a_traceback(
    setup: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, source = setup
    before = counts(data)

    def refused(db: sqlite3.Connection, *args: object) -> None:
        db.execute("INSERT INTO comm_member (conversation, principal) VALUES ('x', 'y')")

    monkeypatch.setattr(communication_hub, "write", refused)
    code, out = run(capsys, "--data", str(data), "--hub-db", str(source), "--apply")
    assert (code, "MVD cannot take this database" in out) == (1, True)
    assert counts(data) == before


def test_another_schema_a_missing_file_or_a_name_clash_is_refused(
    setup: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data, source = setup
    code, out = run(capsys, "--data", str(data), "--hub-db", str(tmp_path / "missing.db"))
    assert (code, "does not exist" in out) == (1, True)

    db = sqlite3.connect(source)
    db.execute(
        "INSERT INTO participant VALUES (?, 'ops  bot', 'agent', 'member', 1, ?)",
        ("p_00000000000000d4", T0),
    )
    db.commit()
    code, out = run(capsys, "--data", str(data), "--hub-db", str(source))
    assert code == 1
    assert "1 participant names are the same in MVD's spelling" in out
    db.execute("DELETE FROM participant WHERE id = 'p_00000000000000d4'")
    # An MVD agent named like the hub's person: not reused as someone else.
    db.execute("UPDATE participant SET kind = 'agent' WHERE id = ?", (ALEX,))
    db.commit()
    code, out = run(capsys, "--data", str(data), "--hub-db", str(source))
    assert code == 1
    assert "of the other kind" in out
    db.execute("PRAGMA user_version = 17")
    db.commit()
    db.close()
    code, out = run(capsys, "--data", str(data), "--hub-db", str(source))
    assert code == 1
    assert "schema version 17" in out


def test_mvd_name_follows_mvds_spelling() -> None:
    assert communication_hub.mvd_name("Ops Bot") == "ops-bot"
    assert communication_hub.mvd_name("  Ünïcode.Agent_1 ") == "ncode.agent_1"
    assert communication_hub.mvd_name("--x") == "x"


def test_rows_from_the_hub_command_line_go_to_the_first_administrator(
    setup: tuple[Path, Path], capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A value set with the hub's command line names its ``local-operator``, a participant
    the hub keeps out of its participant table (hub ``service.LOCAL_OPERATOR``)."""
    _, source = setup
    db = sqlite3.connect(source)
    db.execute(
        "INSERT INTO hb_value VALUES ('cli.box', 'server-b.example.test', ?, ?)",
        ("local-operator", at(6)),
    )
    db.commit()
    db.close()
    data = tmp_path / "fresh"
    for args in ((), ("--apply",)):
        code, out = run(capsys, "--data", str(data), "--hub-db", str(source), *args)
        assert code == 1
        assert "mvd init" in out
    assert cli.main(["init", "--data", str(data), "--admin", "admin-a"], env=EN) == 0
    capsys.readouterr()
    for args in ((), ("--apply",)):
        code, out = run(capsys, "--data", str(data), "--hub-db", str(source), *args)
        assert code == 0, out
        assert "1 handbook rows were written with the hub's command line" in out
    core = build_core(data)
    admin = core.identities.by_name("admin-a")
    assert admin
    with core.store.reading() as db2:
        row = db2.execute("SELECT author, actor FROM docs_value WHERE key = 'cli.box'").fetchone()
    core.store.close()
    assert row == (admin.id, "operator:hub-cli (hub)")
