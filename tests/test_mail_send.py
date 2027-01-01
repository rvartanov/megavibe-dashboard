"""Mail from an agent or a person to a person (core.mail.send): the rights, the confirmed
address, quiet hours, the limit, retries and what the mail says. Synthetic data only."""

from __future__ import annotations

import json
import smtplib
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core import choices, mail, mcp, push
from mvd.core import web as core_web
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.outbox import KEEP, LEASE, MAX_SUBJECT, MAX_TEXT, MAX_TRIES, PER_HOUR, MailRefused
from mvd.core.permissions import Mode

MVD = "https://mvd.example.test"
NOON = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
NIGHT = datetime(2026, 6, 1, 23, 30, tzinfo=UTC)
MORNING = datetime(2026, 6, 2, 8, 1, tzinfo=UTC)
ADDRESS = "person-a@example.test"
URL = "/api/core/mail/send"


class Smtp:
    """A mail server: records what it got, or fails while ``down``."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.down = False
        self.tries = 0

    def __call__(self, to: str, subject: str, text: str) -> None:
        self.tries += 1
        if self.down:
            raise mail.MailError("sending failed")
        self.sent.append((to, subject, text))


@pytest.fixture
def smtp() -> Smtp:
    return Smtp()


@pytest.fixture
def core(tmp_path: Path, smtp: Smtp) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD], mail_sender=smtp)
    yield built
    built.store.close()


def person(core: Core, name: str = "person-a", address: str | None = ADDRESS) -> Principal:
    who = core.identities.add(name, Kind.PERSON)
    if address:
        _, code = core.credentials.email_begin(who, address)
        core.credentials.email_confirm(who, code)
    return who


def agent(core: Core, **grants: str) -> Principal:
    """agent-a with core.mail.send (``send``) and core.push.urgent (``urgent``) in a mode."""
    who = core.identities.add("agent-a", Kind.AGENT)
    maker = core.identities.add("maker", Kind.PERSON)
    names = {"send": "core.mail.send", "urgent": "core.push.urgent"}
    for key, mode in grants.items():
        core.permissions.grant(who, by=maker, bootstrap=True, pattern=names[key], mode=Mode(mode))
    return who


def boss(core: Core) -> Principal:
    who = core.identities.add("boss", Kind.PERSON)
    for pattern in ("core.mail.*", "core.push.*"):
        core.permissions.grant(who, by=who, bootstrap=True, pattern=pattern)
    return who


class Api:
    def __init__(self, core: Core, who: Principal) -> None:
        self.client = TestClient(create_app(core), base_url=MVD)
        self.token = core.identities.issue_token(who.id, "test")[1]

    def send(self, approval: str | None = None, **fields: Any) -> Any:
        headers = {"Authorization": f"Bearer {self.token}"}
        if approval:
            headers["MVD-Approval"] = approval
        body = {"to": "person-a", "subject": "Report", "text": "It is ready.", **fields}
        return self.client.post(URL, json=body, headers=headers)


def rows(core: Core) -> list[dict[str, Any]]:
    with core.store.reading() as conn:
        found = conn.execute("SELECT * FROM mail_message ORDER BY created_at")
        names = [c[0] for c in found.description]
        return [dict(zip(names, r, strict=True)) for r in found.fetchall()]


# -- the right ----------------------------------------------------------------------------


def test_without_the_right_nothing_is_queued(core: Core) -> None:
    person(core)
    assert Api(core, agent(core)).send().status_code == 403
    assert rows(core) == []


def test_the_right_can_be_limited_to_one_person(core: Core) -> None:
    who = person(core)
    person(core, "person-b", "person-b@example.test")
    sender = agent(core)
    core.permissions.grant(
        sender, by=who, bootstrap=True, pattern="core.mail.send", scope=f"principal:{who.id}"
    )
    api = Api(core, sender)
    assert api.send().status_code == 202
    assert api.send(to="person-b").status_code == 403


def test_the_mail_goes_to_the_confirmed_address_and_names_the_sender(
    core: Core, smtp: Smtp
) -> None:
    person(core)
    answer = Api(core, agent(core, send="free", urgent="free")).send(
        text="It is ready.\nLook.", link="https://example.test/report?a=1", urgent=True
    )
    assert answer.status_code == 202, answer.text
    assert answer.json()["outcome"] == "queued"
    smtp.sent.clear()  # the address code
    assert core.outbox.deliver_due() == 1
    [(to, subject, text)] = smtp.sent
    assert to == ADDRESS
    assert subject == "agent:agent-a via MVD: Report"
    intro, _, written = text.partition("\n---\n")
    assert intro.count("agent:agent-a") >= 2  # Dutch and English
    assert "door agent:agent-a" in intro
    assert "by agent:agent-a" in intro
    # Everything below the line is the sender's; MVD adds nothing there.
    assert written.strip() == "It is ready.\nLook.\n\nhttps://example.test/report?a=1"
    assert core.outbox.deliver_due() == 0  # sent once


def test_a_mail_on_someone_s_instruction_names_who_acts(core: Core, smtp: Smtp) -> None:
    person(core)
    agent(core)
    owner = person(core, "person-b", "person-b@example.test")
    core.permissions.grant(owner, by=owner, bootstrap=True, pattern="core.mail.send")
    acting = core.on_behalf(owner.id, "agent:agent-a instruction=concierge:th_1#1")
    assert acting is not None
    core.outbox.send(acting, core.push.recipient("person-a"), "s", "t", now=NOON)
    core.outbox.deliver_due(now=NOON)
    _, subject, text = smtp.sent[-1]
    assert subject.startswith("agent:agent-a via MVD: ")
    assert "on behalf of person:person-b" in text


def test_only_people_get_mail_never_a_free_address(core: Core) -> None:
    person(core)
    sender = agent(core, send="free")
    api = Api(core, sender)
    for to in ("agent-a", ADDRESS, "someone@example.test"):
        assert api.send(to=to).status_code == 422


# -- approval -----------------------------------------------------------------------------


def test_an_approval_shows_the_full_text(core: Core) -> None:
    who = person(core)
    decider = boss(core)
    api = Api(core, agent(core, send="approve"))
    mail_ = {"subject": "A subject", "text": "x" * 4000 + " the end", "link": "https://a.test/"}
    asked = api.send(**mail_)
    assert asked.status_code == 202
    assert asked.json()["detail"]["action"] == "core.mail.send"
    approval = asked.json()["detail"]["approval"]
    [request] = core.approvals.pending_for(decider)
    assert request.scope == f"principal:{who.id}"
    for part in mail_.values():
        assert part in request.summary
    assert rows(core) == []
    core.approvals.decide(approval, decider, approve=True)
    assert api.send(approval, **{**mail_, "text": "other"}).status_code == 403
    assert api.send(approval, **mail_).json()["outcome"] == "queued"


@pytest.mark.parametrize(("send", "urgent"), [("approve", "free"), ("free", "approve")])
def test_urgent_takes_the_stricter_mode_and_one_approval(
    core: Core, send: str, urgent: str
) -> None:
    person(core)
    decider = boss(core)
    api = Api(core, agent(core, send=send, urgent=urgent))
    asked = api.send(urgent=True)
    assert asked.json()["detail"]["action"] == "core.push.urgent"
    approval = asked.json()["detail"]["approval"]
    core.approvals.decide(approval, decider, approve=True)
    assert api.send(approval, urgent=True).json()["outcome"] == "queued"


@pytest.mark.parametrize("grants", [{"send": "free"}, {"urgent": "free"}])
def test_urgent_needs_both_rights(core: Core, grants: dict[str, str]) -> None:
    person(core)
    assert Api(core, agent(core, **grants)).send(urgent=True).status_code == 403


def test_no_approval_is_asked_for_a_mail_that_cannot_go(core: Core) -> None:
    person(core, address=None)
    decider = boss(core)
    api = Api(core, agent(core, send="approve"))
    assert api.send().status_code == 422
    assert core.approvals.pending_for(decider) == []


# -- the address --------------------------------------------------------------------------


def test_without_a_confirmed_address_the_sender_hears_so(core: Core) -> None:
    who = person(core, address=None)
    api = Api(core, agent(core, send="free"))
    assert "no confirmed mail address" in api.send().json()["detail"]
    core.credentials.email_begin(who, ADDRESS)  # still waits for its code
    refused = api.send()
    assert refused.status_code == 422
    assert ADDRESS not in refused.text
    assert rows(core) == []


def test_without_the_right_nobody_learns_whether_there_is_an_address(core: Core) -> None:
    person(core, address=None)
    assert Api(core, agent(core)).send().status_code == 403


def test_without_a_mail_server_the_sender_hears_so(core: Core) -> None:
    person(core)
    core.credentials.sender = None
    refused = Api(core, agent(core, send="free")).send()
    assert refused.status_code == 422
    assert "does not send mail" in refused.json()["detail"]


def _queue(core: Core, now: datetime = NOON, **more: Any) -> tuple[Principal, Principal]:
    who, sender = person(core), agent(core, send="free", urgent="free")
    core.outbox.send(sender, who, "Report", "It is ready.", "https://a.test/", now=now, **more)
    return who, sender


def test_the_address_is_looked_up_again_at_delivery(core: Core, smtp: Smtp) -> None:
    who, _ = _queue(core)
    _, code = core.credentials.email_begin(who, "new@example.test")
    core.credentials.email_confirm(who, code)
    core.outbox.deliver_due(now=NOON)
    assert smtp.sent[-1][0] == "new@example.test"


@pytest.mark.parametrize("change", ["address removed", "person disabled"])
def test_a_person_who_can_no_longer_get_it_does_not(core: Core, smtp: Smtp, change: str) -> None:
    who, _ = _queue(core)
    if change == "address removed":
        with core.store.transaction() as conn:
            conn.execute("UPDATE person_email SET confirmed_at = NULL")
    else:
        core.identities.set_active(who.id, False)
    smtp.sent.clear()
    assert core.outbox.deliver_due(now=NOON) == 0
    assert smtp.sent == []
    assert rows(core)[0]["state"] == "dropped"
    assert (rows(core)[0]["subject"], rows(core)[0]["body"], rows(core)[0]["link"]) == ("",) * 3


@pytest.mark.parametrize(("places", "sent"), [(["part:tasks"], 0), (["part:core"], 1)])
def test_what_was_taken_from_the_connection_stops_its_mail(
    core: Core, smtp: Smtp, places: list[str], sent: int
) -> None:
    who, sender = person(core), agent(core, send="free")
    key, token = core.identities.issue_token(sender.id, "t")
    came_in = core.identities.authenticate(token)
    assert came_in is not None
    core.outbox.send(came_in, who, "Report", "It is ready.", "", now=NOON)
    with core.store.unit() as conn:
        choices.put_own(conn, key, places)
    assert core.outbox.deliver_due(now=NOON) == sent


# -- what a mail may contain --------------------------------------------------------------


def test_a_subject_cannot_add_headers(core: Core, smtp: Smtp) -> None:
    who, sender = person(core), agent(core, send="free", urgent="free")
    core.outbox.send(sender, who, "Hi\r\nBcc: x@example.test\n\nbody end", "text", now=NOON)
    core.outbox.deliver_due(now=NOON)
    to, subject, text = smtp.sent[-1]
    assert subject == "agent:agent-a via MVD: Hi Bcc: x@example.test body end"
    message = EmailMessage()  # as mail.smtp_sender builds it
    message["Subject"] = subject
    message["To"] = to
    message.set_content(text)
    assert message.keys().count("Bcc") == 0


@pytest.mark.parametrize(
    "link",
    [
        "http://example.test/",
        "javascript:alert(1)",
        "//example.test/",
        "#/cases",
        "https://",
        "https://user:pw@example.test/",
        "https://example.test/a b",
        "https://example.test/\nBcc:x",
        "https://example.test\\@other.test/",
        "https://example.test:99999/",
        "https://example.test/" + "a" * 500,
    ],
)
def test_a_link_is_a_plain_https_link(core: Core, link: str) -> None:
    person(core)
    assert Api(core, agent(core, send="free")).send(link=link).status_code == 422


@pytest.mark.parametrize(
    "fields",
    [
        {"subject": " \n "},
        {"text": "\x00\n"},
        {"subject": "x" * (MAX_SUBJECT + 1)},
        {"text": "x" * (MAX_TEXT + 1)},
        {"text": "looks \u202egnorw"},  # reorders what a decider reads
        {"text": "half \ud800"},
        {"text": "colour \x1b[31m"},
        {"text": "line\u2028end"},
    ],
)
def test_a_mail_that_cannot_be_sent_as_written_is_refused(
    core: Core, fields: dict[str, str]
) -> None:
    who, sender = person(core), agent(core, send="free", urgent="free")
    with pytest.raises(MailRefused):
        core.outbox.send(sender, who, fields.get("subject", "s"), fields.get("text", "t"))


# -- quiet hours, the limit and retries ---------------------------------------------------


def test_a_mail_waits_for_the_end_of_the_quiet_hours(core: Core) -> None:
    _, sender = _queue(core, now=NIGHT)
    assert core.outbox.deliver_due(now=NIGHT) == 0
    core.outbox.send(sender, core.push.recipient("person-a"), "s", "t", urgent=True, now=NIGHT)
    assert core.outbox.deliver_due(now=NIGHT) == 1  # the urgent one
    assert core.outbox.deliver_due(now=MORNING) == 1


def test_a_retry_in_the_quiet_hours_waits_for_their_end(core: Core, smtp: Smtp) -> None:
    before = datetime(2026, 6, 1, 22, 59, tzinfo=UTC)
    _queue(core, now=before)
    smtp.down = True
    assert core.outbox.deliver_due(now=before) == 0
    smtp.down = False
    assert core.outbox.deliver_due(now=NIGHT) == 0
    assert rows(core)[0]["tries"] == 1  # waiting is not a try
    assert core.outbox.deliver_due(now=MORNING) == 1


def test_past_the_limit_the_sender_is_refused(core: Core) -> None:
    person(core)
    person(core, "person-b", "person-b@example.test")
    sender = agent(core, send="free")
    api = Api(core, sender)
    assert [api.send().status_code for _ in range(PER_HOUR + 2)] == [202] * PER_HOUR + [429] * 2
    assert len(rows(core)) == PER_HOUR
    assert api.send(to="person-b").status_code == 202  # per person
    later = datetime.now(UTC) + timedelta(hours=1, minutes=1)
    core.outbox.send(sender, core.push.recipient("person-a"), "s", "t", now=later)


def test_a_failed_mail_is_tried_again_a_bounded_number_of_times(core: Core, smtp: Smtp) -> None:
    _queue(core)
    smtp.down, smtp.tries = True, 0
    moment = datetime(2026, 6, 1, 9, 0, tzinfo=UTC) + timedelta(days=1)
    assert core.outbox.deliver_due(now=moment) == 0
    assert core.outbox.deliver_due(now=moment) == 0  # not due again yet
    assert smtp.tries == 1
    for _ in range(MAX_TRIES + 2):
        moment += timedelta(hours=1)
        core.outbox.deliver_due(now=moment)
    assert smtp.tries == MAX_TRIES
    row = rows(core)[0]
    assert (row["state"], row["subject"], row["body"], row["link"]) == ("dropped", "", "", "")


def test_a_mail_server_that_is_down_does_not_hold_up_the_round(core: Core, smtp: Smtp) -> None:
    who, sender = _queue(core)
    core.outbox.send(sender, who, "s", "t", now=NOON)
    smtp.down, smtp.tries = True, 0
    core.outbox.deliver_due(now=NOON)
    assert smtp.tries == 1  # the rest waits for the next round


def test_mail_turned_off_meanwhile_is_tried_again(core: Core, smtp: Smtp) -> None:
    _queue(core)
    core.credentials.sender = None
    assert core.outbox.deliver_due(now=NOON) == 0
    core.credentials.sender = smtp
    assert core.outbox.deliver_due(now=NOON + timedelta(hours=1)) == 1


def test_two_rounds_never_send_the_same_mail_and_smtp_holds_no_transaction(
    core: Core, tmp_path: Path
) -> None:
    _queue(core)
    seen: list[str] = []

    def slow(to: str, subject: str, text: str) -> None:
        seen.append(subject)
        # Another process can write while the mail server is talked to.
        other = sqlite3.connect(core.store.path, timeout=0)
        other.execute("BEGIN IMMEDIATE")
        other.execute("ROLLBACK")
        other.close()
        assert core.outbox.deliver_due(now=NOON) == 0  # a second round meanwhile

    core.credentials.sender = slow
    assert core.outbox.deliver_due(now=NOON) == 1
    assert len(seen) == 1


def test_a_mail_a_stopped_server_was_sending_is_taken_over_after_the_lease(
    core: Core, smtp: Smtp
) -> None:
    _queue(core)

    def stopped(*_: str) -> None:
        raise KeyboardInterrupt

    core.credentials.sender = stopped
    with pytest.raises(KeyboardInterrupt):
        core.outbox.deliver_due(now=NOON)
    core.credentials.sender = smtp
    assert core.outbox.deliver_due(now=NOON + LEASE) == 0
    assert core.outbox.deliver_due(now=NOON + LEASE + timedelta(seconds=1)) == 1


def test_a_mail_that_stops_the_server_each_time_is_given_up(core: Core) -> None:
    _queue(core)
    stops = 0

    def stopped(*_: str) -> None:
        nonlocal stops
        stops += 1
        raise KeyboardInterrupt

    core.credentials.sender = stopped
    moment = NOON - LEASE
    for _ in range(MAX_TRIES):
        moment += LEASE + timedelta(seconds=1)
        with pytest.raises(KeyboardInterrupt):
            core.outbox.deliver_due(now=moment)
    assert core.outbox.deliver_due(now=moment + LEASE + timedelta(seconds=1)) == 0
    assert stops == MAX_TRIES
    assert (rows(core)[0]["state"], rows(core)[0]["body"]) == ("dropped", "")


def test_a_sent_mail_is_blanked(core: Core) -> None:
    _queue(core)
    core.outbox.deliver_due(now=NOON)
    row = rows(core)[0]
    assert (row["state"], row["subject"], row["body"], row["link"]) == ("sent", "", "", "")


# -- the audit and the tool ---------------------------------------------------------------


def test_the_audit_has_ids_and_the_length_only(core: Core) -> None:
    who = person(core)
    answer = Api(core, agent(core, send="free")).send(
        subject="Private subject", text="Private text", link="https://private.test/"
    )
    entry = next(e for e in core.audit.recent(10) if e.action == "core.mail.send")
    assert entry.target == (
        f"principal:{who.id} mail urgent=0 length=12 message={answer.json()['id']}"
    )
    everything = json.dumps([e.__dict__ for e in core.audit.recent(100)])
    for private in ("Private", "private.test", ADDRESS):
        assert private not in everything


def test_the_mcp_tool_mails_as_the_agent(core: Core) -> None:
    person(core)
    decider = boss(core)
    sender = agent(core, send="approve")
    tool = next(t for t in core_web.tools(core) if t.name == "mail_person")
    assert tool.action == "core.mail.send"
    assert not tool.read_only
    args = {"to": "person-a", "subject": "Report", "text": "It is ready."}
    asked = mcp.run_tool(core, sender, tool, args)
    approval = asked.structured_content["approval"]
    assert "It is ready." in core.approvals.pending_for(decider)[0].summary
    core.approvals.decide(approval, decider, approve=True)
    done = mcp.run_tool(core, sender, tool, {**args, "mvd_approval": approval})
    assert done.structured_content["outcome"] == "queued"
    refused = mcp.run_tool(core, sender, tool, {**args, "link": "http://example.test/"})
    assert refused.is_error
    assert "https" in refused.content[0].text
    long = mcp.run_tool(core, sender, tool, {**args, "text": "private " * MAX_TEXT})
    assert long.content[0].text.startswith("text: ")
    assert "private" not in long.content[0].text


def test_no_role_template_gains_the_right(core: Core) -> None:
    named = {p for r in core.permissions.roles() for p in r.patterns}
    assert "core.mail.send" not in named


# -- review: the clock change, and a sender that is stopped --------------------------------


def test_quiet_hours_end_in_the_repeated_hour(core: Core, smtp: Smtp) -> None:
    """02:30 comes twice on 25-10-2026 in Amsterdam; the end is never in the past."""
    who, _ = _queue(core, now=datetime(2026, 10, 24, 12, 0, tzinfo=UTC))
    core.push.set_quiet(who, "23:00", "02:30", "Europe/Amsterdam")
    second = datetime(2026, 10, 25, 1, 10, tzinfo=UTC)  # 02:10, the second time
    end = push.quiet_end(second, "23:00", "02:30", "Europe/Amsterdam")
    assert end == datetime(2026, 10, 25, 1, 30, tzinfo=UTC)
    smtp.sent.clear()
    assert core.outbox.deliver_due(now=second) == 0
    assert core.outbox.deliver_due(now=end) == 1


@pytest.mark.parametrize("change", ["blocked", "right taken", "urgent right taken"])
def test_mail_of_a_stopped_sender_is_dropped(core: Core, smtp: Smtp, change: str) -> None:
    _, sender = _queue(core, urgent=change.startswith("urgent"))
    smtp.sent.clear()
    if change == "blocked":
        core.identities.set_active(sender.id, False)
    else:
        lost = "core.push.urgent" if change.startswith("urgent") else "core.mail.send"
        with core.store.transaction() as conn:
            conn.execute(
                "DELETE FROM grant_entry WHERE principal = ? AND pattern = ?", (sender.id, lost)
            )
    assert core.outbox.deliver_due(now=NOON) == 0
    assert smtp.sent == []
    assert rows(core)[0]["state"] == "dropped"


@pytest.mark.parametrize("stopped", [False, True])
def test_a_role_s_mail_goes_only_while_it_holds_the_role(
    core: Core, smtp: Smtp, stopped: bool
) -> None:
    who, maker = person(core), boss(core)
    core.permissions.grant(maker, by=maker, bootstrap=True, role="admin")
    entity = core.identities.add("agent-r", Kind.AGENT)
    role = core.roles.create_role("mailer", by=maker)
    core.permissions.grant_holder(role.holder, by=maker, pattern="core.mail.send")
    given = core.roles.assign(role.id, principal=entity, by=maker)
    token = core.identities.issue_token(entity.id, "t", assignment=given.id)[1]
    acting = core.identities.authenticate(token)
    assert acting is not None
    core.outbox.send(acting, who, "s", "t", now=NOON)
    smtp.sent.clear()
    if stopped:
        core.roles.end_assignment(given.id, by=maker)
    assert core.outbox.deliver_due(now=NOON) == (0 if stopped else 1)


def test_mail_on_an_instruction_stops_with_the_agent(core: Core, smtp: Smtp) -> None:
    who, acting_agent = person(core), agent(core)
    owner = person(core, "person-b", "person-b@example.test")
    core.permissions.grant(owner, by=owner, bootstrap=True, pattern="core.mail.send")
    acting = core.on_behalf(owner.id, "role:one via agent:agent-a instruction=concierge:th_1#1")
    assert acting is not None
    core.outbox.send(acting, who, "s", "t", now=NOON)
    core.identities.set_active(acting_agent.id, False)
    smtp.sent.clear()
    assert core.outbox.deliver_due(now=NOON) == 0
    assert rows(core)[0]["state"] == "dropped"


def test_closed_mails_are_forgotten(core: Core) -> None:
    _queue(core)
    core.outbox.deliver_due(now=NOON)
    core.outbox.deliver_due(now=datetime.now(UTC) + KEEP + timedelta(days=1))
    assert rows(core) == []


@pytest.mark.parametrize("blocked", [False, True])
def test_mail_under_an_approved_proposal_goes_out(core: Core, smtp: Smtp, blocked: bool) -> None:
    person(core)
    admin = boss(core)
    core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    core.permissions.grant(admin, by=admin, bootstrap=True, pattern="core.role.manage")
    role = core.roles.create_role("concierge", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.mail.send")
    keeper = core.identities.add("concierge-ai", Kind.AGENT)
    given = core.roles.assign(role.id, principal=keeper, by=admin)
    decider = core.identities.issue_token(keeper.id, "t", assignment=given.id)[1]
    sender = core.identities.add("agent-p", Kind.AGENT)
    token = core.identities.issue_token(sender.id, "t")[1]
    client = TestClient(create_app(core), base_url=MVD)
    body = {"to": "person-a", "subject": "Report", "text": "It is ready.", "urgent": False}

    def ask(**more: str) -> Any:
        return client.post(URL, json=body, headers={"Authorization": f"Bearer {token}", **more})

    proposal = ask(**{"MVD-Propose": "1"}).json()["detail"]["proposal"]
    decided = client.post(
        f"/api/core/proposals/{proposal}/concierge-decision",
        json={"decision": "approve", "reason": ""},
        headers={"Authorization": f"Bearer {decider}"},
    )
    assert decided.status_code == 200
    assert ask(**{"MVD-Proposal": proposal}).status_code == 202
    if blocked:
        core.identities.set_active(sender.id, False)
    smtp.sent.clear()
    noon = datetime.now(UTC).replace(hour=12) + timedelta(days=1)
    assert core.outbox.deliver_due(now=noon) == (0 if blocked else 1)


def test_a_dropped_mail_is_in_the_audit(core: Core) -> None:
    _, sender = _queue(core)
    core.identities.set_active(sender.id, False)
    core.outbox.deliver_due(now=NOON)
    last = core.audit.entries()[-1]
    assert (last.actor, last.action, last.outcome) == ("agent:agent-a", "core.mail.send", "failed")
    assert rows(core)[0]["id"] in last.target
    assert "Report" not in last.target


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_a_mail_the_server_took_counts_as_sent_when_the_goodbye_fails(
    monkeypatch: pytest.MonkeyPatch, security: str
) -> None:
    taken: list[str] = []
    refuse = False

    class Server(smtplib.SMTP):
        def __init__(self, *_: Any, **__: Any) -> None:
            pass

        def starttls(self, *_: Any, **__: Any) -> tuple[int, bytes]:
            return 220, b"go on"

        def login(self, *_: Any, **__: Any) -> Any:
            pass

        def send_message(self, msg: Any, *_: Any, **__: Any) -> Any:
            if refuse:
                raise smtplib.SMTPDataError(451, b"later")
            taken.append(msg["Subject"])

        def docmd(self, *_: Any) -> tuple[int, bytes]:
            return 421, b"closing"  # the answer to QUIT

        def close(self) -> None:
            pass

    monkeypatch.setattr(smtplib, "SMTP", Server)
    monkeypatch.setattr(smtplib, "SMTP_SSL", Server)
    send = mail.smtp_sender(
        mail.MailSettings(
            host="mail.example.test",
            port=587,
            user="u",
            sender="mvd@example.test",
            password_file=None,
            security=security,
            password_reader=lambda: "x",
        )
    )
    send(ADDRESS, "once", "text")
    assert taken == ["once"]
    refuse = True
    with pytest.raises(mail.MailError):  # not taken, so it still counts as failed
        send(ADDRESS, "refused", "text")
