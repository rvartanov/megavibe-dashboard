"""The wiki's registers, values and decision log (ADR 0013 decision 10), over the store, the
API and the hub-named MCP tools, all through core permissions. Synthetic data only; the
tests are rewritten from the hub's register and log tests."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.permissions import Mode
from mvd.docs.log import Log
from mvd.docs.pages import PageError
from mvd.docs.registers import EntryConflict, RegisterError, RegisterNotFound, Registers
from mvd.docs.values import ValueNotFound, ValueProblem, Values

ORIGIN = "https://mvd.example.test"
API = "/api/docs"
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}
ACCESS_FIELDS = [
    {"name": "holder", "type": "participant", "required": True},
    {"name": "to", "type": "component", "required": True},
    {"name": "kind", "type": "enum", "options": ["account", "ssh", "token"], "required": True},
    {"name": "secret_ref", "type": "text"},
    {"name": "review_by", "type": "date", "due": True},
]
COMPONENT_FIELDS = [
    {"name": "purpose", "type": "text", "required": True},
    {"name": "depends_on", "type": "list", "of": "component"},
    {"name": "manual", "type": "page"},
    {"name": "status", "type": "enum", "options": ["present", "missing", "broken"]},
    {"name": "owner", "type": "participant"},
    {"name": "checked_at", "type": "date", "max_age_days": 30},
]
PEOPLE_FIELD = {"name": "helpers", "type": "list", "of": "participant"}
TODAY = date.fromisoformat("2026-06-15")
# Built from parts so the repository holds no real-looking identifier.
DOC_IP = ".".join(["203", "0", "113", "7"])
OTHER_IP = ".".join(["198", "51", "100", "9"])
TAILNET = "server-a.tail0000" + ".ts" + ".net"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[ORIGIN], mail_sender=None)
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=ORIGIN) as running:
        yield running


def _holder(core: Core, name: str, *grants: dict[str, Any], kind: Kind = Kind.PERSON) -> str:
    who = core.identities.add(name, kind)
    boss = core.identities.by_name("boss") or core.identities.add("boss", Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=boss, bootstrap=True, **grant)
    return core.identities.issue_token(who.id, "t")[1]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


READER = {"role": "docs-reader"}
EDITOR = {"role": "docs-editor"}
KEEPER = {"role": "docs-keeper"}


# -- registers in the store -------------------------------------------------------


def test_entries_keep_every_version_and_a_stale_base_is_a_conflict(core: Core) -> None:
    book = Registers(core.store)
    who = core.identities.add("keeper-a", Kind.PERSON)
    book.define(who, "components", "Components", COMPONENT_FIELDS)
    book.define(who, "access", "Access", ACCESS_FIELDS, "Where a secret lives, never its value.")
    book.put(who, "components", "backup-disk", {"purpose": "copies"}, 0)
    data = {"holder": "keeper-a", "to": "backup-disk", "kind": "ssh", "secret_ref": "vault"}
    first = book.put(who, "access", "keeper-disk", data, 0, reason="first")
    assert (first.version, first.data["holder"]) == (1, who.id)
    with pytest.raises(EntryConflict):
        book.put(who, "access", "keeper-disk", data, 0)
    with pytest.raises(RegisterError, match="nothing changed"):
        book.put(who, "access", "keeper-disk", data, 1)
    retired = book.put(who, "access", "keeper-disk", data, 1, retired=True)
    assert retired.retired
    assert retired.version == 2
    assert book.entries("access") == []
    assert [e.key for e in book.entries("access", retired=True)] == ["keeper-disk"]
    assert [e.version for e in book.history("access", "keeper-disk")] == [2, 1]
    assert {r["name"]: r["entries"] for r in book.registers()} == {"access": 0, "components": 1}
    for statement in ("UPDATE docs_entry SET data = '{}'", "DELETE FROM docs_entry"):
        with pytest.raises(sqlite3.DatabaseError), core.store.transaction() as conn:
            conn.execute(statement)


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        ({"to": "x", "kind": "ssh"}, "holder is required"),
        ({"holder": "keeper-a", "to": "x", "kind": "telnet"}, "one of"),
        ({"holder": "nobody-x", "to": "x", "kind": "ssh"}, "not a known principal"),
        ({"holder": "keeper-a", "to": "X Y", "kind": "ssh"}, "component key"),
        ({"holder": "keeper-a", "to": "x", "kind": "ssh", "colour": "red"}, "unknown fields"),
        ({"holder": "keeper-a", "to": "x", "kind": "ssh", "review_by": "soon"}, "a date"),
        ({"holder": "keeper-a", "to": "x", "kind": "ssh", "secret_ref": "a\nb"}, "one line"),
        (
            {"holder": "keeper-a", "to": "x", "kind": "ssh", "secret_ref": DOC_IP},
            "an IP address",
        ),
    ],
)
def test_entry_data_is_checked_against_the_fields(core: Core, data: Any, problem: str) -> None:
    book = Registers(core.store)
    who = core.identities.add("keeper-a", Kind.PERSON)
    book.define(who, "access", "Access", ACCESS_FIELDS)
    with pytest.raises(RegisterError, match=problem):
        book.put(who, "access", "an-entry", data, 0)


@pytest.mark.parametrize(
    "fields",
    [
        [],
        [{"name": "a", "type": "colour"}],
        [{"name": "a", "type": "text"}, {"name": "a", "type": "text"}],
        [{"name": "Bad Name", "type": "text"}],
        [{"name": "a", "type": "enum"}],
        [{"name": "a", "type": "list", "of": "url"}],
    ],
)
def test_bad_field_definitions_are_refused(core: Core, fields: Any) -> None:
    with pytest.raises(RegisterError):
        Registers(core.store).define(core.identities.add("k", Kind.PERSON), "x", "X", fields)


def test_unknown_registers_and_names(core: Core) -> None:
    book = Registers(core.store)
    with pytest.raises(RegisterNotFound):
        book.entries("nothing")
    with pytest.raises(RegisterError):
        book.define(core.identities.add("k", Kind.PERSON), "checks", "Checks", ACCESS_FIELDS)
    assert book.order() == []
    assert book.checks(TODAY) == []


def test_checks_show_what_needs_attention_and_order_follows_dependencies(core: Core) -> None:
    book = Registers(core.store)
    who = core.identities.add("keeper-a", Kind.PERSON)
    gone = core.identities.add("left-a", Kind.PERSON)
    book.define(who, "components", "Components", COMPONENT_FIELDS)
    book.define(who, "access", "Access", ACCESS_FIELDS)
    old = (TODAY - timedelta(days=40)).isoformat()
    book.put(who, "components", "store", {"purpose": "disk", "owner": "keeper-a"}, 0)
    book.put(
        who,
        "components",
        "backup",
        {
            "purpose": "copies",
            "depends_on": ["store", "ghost"],
            "manual": "runbooks/backup",
            "status": "broken",
            "checked_at": old,
        },
        0,
    )
    book.put(
        who,
        "access",
        "left-store",
        {"holder": "left-a", "to": "store", "kind": "ssh", "review_by": "2026-01-01"},
        0,
    )
    core.identities.set_active(gone.id, False)
    problems = {(c["register"], c["key"], c["problem"]) for c in book.checks(TODAY, names=True)}
    assert ("access", "left-store", "holder: left-a is not active") in problems
    assert ("access", "left-store", "review_by passed (2026-01-01)") in problems
    assert ("components", "backup", "depends_on: no component ghost") in problems
    assert ("components", "backup", "manual: no page runbooks/backup") in problems
    assert ("components", "backup", "status broken") in problems
    assert ("components", "backup", "no owner") in problems
    assert ("components", "backup", f"checked_at older than 30 days ({old})") in problems
    assert ("components", "store", "no manual path (works without AI)") in problems
    # The interface words each check from the catalogues: a code and its arguments.
    coded = {
        (c["key"], c["code"], tuple(sorted(c["args"].items())))
        for c in book.checks(TODAY, names=True)
    }
    assert ("left-store", "passed", (("day", "2026-01-01"), ("field", "review_by"))) in coded
    assert ("backup", "status", (("status", "broken"),)) in coded
    assert book.order() == ["store", "backup"]
    book.put(who, "components", "store", {"purpose": "disk", "depends_on": ["backup"]}, 1)
    with pytest.raises(RegisterError, match="circle"):
        book.order()


# -- values in the store -------------------------------------------------------------


def test_values_keep_their_history_and_never_show_a_private_value(core: Core) -> None:
    book = Values(core.store)
    who = core.identities.add("keeper-a", Kind.PERSON)
    book.set(who, "backup.keep", "30 days")
    book.set(who, "backup.keep", "60 days", reason="more room")
    book.set(who, "host", OTHER_IP)
    shown = {v.key: v.to_json() for v in book.values()}
    assert shown["backup.keep"]["value"] == "60 days"
    assert shown["host"]["value"] is None
    assert shown["host"]["hidden"] is True
    assert shown["host"]["looks_like"] == ["an IP address"]
    assert shown["host"]["looks_like_codes"] == ["ip"]
    assert [v.version for v in book.history("backup.keep")] == [2, 1]
    removed = book.set(who, "backup.keep", None)
    assert removed.version == 3
    assert removed.value is None
    assert [v.key for v in book.values()] == ["host"]
    with pytest.raises(ValueProblem, match="nothing changed"):
        book.set(who, "backup.keep", None)
    with pytest.raises(ValueProblem, match="no such value"):
        book.set(who, "never-set", None)
    with pytest.raises(ValueNotFound):
        book.history("never-set")
    for statement in ("UPDATE docs_value SET value = 'x'", "DELETE FROM docs_value"):
        with pytest.raises(sqlite3.DatabaseError), core.store.transaction() as conn:
            conn.execute(statement)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("api.key", "plain"),
        ("db-password", "plain"),
        ("thing", "-----BEGIN OPENSSH " + "PRIVATE KEY-----"),
        ("thing", "mvd_" + "a" * 30),
        ("thing", "two\nlines"),
        ("bad key", "x"),
        ("thing", "   "),
    ],
)
def test_secrets_are_never_values(core: Core, key: str, value: str) -> None:
    with pytest.raises(ValueProblem):
        Values(core.store).set(core.identities.add("k", Kind.PERSON), key, value)


# -- the log in the store --------------------------------------------------------------


def test_the_log_only_grows_and_reads_newest_first_with_filters(core: Core) -> None:
    book = Log(core.store)
    a = core.identities.add("keeper-a", Kind.PERSON)
    b = core.identities.add("agent-b", Kind.AGENT)
    first = book.add(a, "decision", "Backups stay 30 days.", source="the decider, in a chat")
    assert first.day == first.created_at[:10]
    book.add(b, "change", "Moved the backup job.", page="services/backups", day="2026-03-04")
    book.add(b, "note", "Looked at the disk.")
    lines = book.lines()
    assert [line.kind for line in lines] == ["note", "change", "decision"]
    assert [line.kind for line in book.lines(author="agent-b")] == ["note", "change"]
    assert [line.text for line in book.lines(kind="decision")] == ["Backups stay 30 days."]
    assert [line.day for line in book.lines(page="services/backups")] == ["2026-03-04"]
    assert [line.seq for line in book.lines(before=lines[0].seq, limit=1)] == [lines[1].seq]
    assert book.lines(author="nobody-x") == []
    for statement in ("UPDATE docs_log SET text = 'x'", "DELETE FROM docs_log"):
        with pytest.raises(sqlite3.DatabaseError), core.store.transaction() as conn:
            conn.execute(statement)


@pytest.mark.parametrize(
    ("kind", "text", "more"),
    [
        ("rumour", "x", {}),
        ("note", "   ", {}),
        ("note", "x", {"day": "04-03-2026"}),
        ("note", "x", {"page": "Bad Page"}),
        ("note", "mail x" + "@" + "private-mail.test", {}),
        ("note", "x", {"source": "from " + OTHER_IP}),
    ],
)
def test_bad_lines_are_refused(core: Core, kind: str, text: str, more: Any) -> None:
    with pytest.raises(PageError):
        Log(core.store).add(core.identities.add("k", Kind.PERSON), kind, text, **more)


# -- the API ---------------------------------------------------------------------------


def _define(client: TestClient, token: str, name: str, fields: Any) -> Any:
    return client.put(
        f"{API}/registers/{name}",
        json={"title": name.title(), "fields": fields},
        headers=_auth(token),
    )


def test_registers_over_the_api_follow_the_grants(core: Core, client: TestClient) -> None:
    keeper = _holder(core, "keeper-a", KEEPER)
    editor = _holder(core, "editor-a", EDITOR)
    reader = _holder(core, "reader-a", READER)
    assert _define(client, editor, "components", COMPONENT_FIELDS).status_code == 403
    done = _define(client, keeper, "components", COMPONENT_FIELDS)
    assert done.status_code == 200, done.text
    entry = {"data": {"purpose": "disk"}, "base_version": 0, "reason": "new"}
    url = f"{API}/registers/components/entries/store"
    assert client.put(url, json=entry, headers=_auth(reader)).status_code == 403
    saved = client.put(url, json=entry, headers=_auth(editor))
    assert saved.json() == {
        "register": "components",
        "key": "store",
        "version": 1,
        "retired": False,
    }
    assert client.put(url, json=entry, headers=_auth(editor)).status_code == 409
    got = client.get(f"{API}/registers/components", headers=_auth(reader)).json()
    assert got["may_edit"] is False
    assert [e["key"] for e in got["entries"]] == ["store"]
    assert client.get(f"{API}/registers/components", headers=_auth(editor)).json()["may_edit"]
    listed = client.get(f"{API}/registers", headers=_auth(reader)).json()["registers"]
    assert [(r["name"], r["entries"]) for r in listed] == [("components", 1)]
    history = client.get(url, headers=_auth(reader)).json()
    assert [v["version"] for v in history["versions"]] == [1]
    checks = client.get(f"{API}/registers/checks", headers=_auth(reader)).json()["checks"]
    assert {
        "register": "components",
        "key": "store",
        "problem": "no owner",
        "code": "no_owner",
        "args": {},
    } in checks
    order = client.get(f"{API}/registers/components/order", headers=_auth(reader)).json()
    assert order == {"order": ["store"]}
    assert client.get(f"{API}/registers/nothing", headers=_auth(reader)).status_code == 404
    nobody = _holder(core, "nobody")
    assert client.get(f"{API}/registers", headers=_auth(nobody)).status_code == 403


def test_names_of_people_in_a_register_follow_the_right_to_see_people(
    core: Core, client: TestClient
) -> None:
    keeper = _holder(core, "keeper-a", KEEPER, {"pattern": "core.principal.read"})
    reader = _holder(core, "reader-a", READER)
    _define(client, keeper, "components", [*COMPONENT_FIELDS, PEOPLE_FIELD])
    data = {"purpose": "disk", "owner": "keeper-a", "helpers": ["reader-a", "keeper-a"]}
    put = {"data": data, "base_version": 0}
    url = f"{API}/registers/components"
    assert client.put(f"{url}/entries/store", json=put, headers=_auth(keeper)).status_code == 200
    got = client.get(url, headers=_auth(keeper)).json()
    ids = got["entries"][0]["data"]
    assert got["names"] == {ids["helpers"][0]: "reader-a", ids["owner"]: "keeper-a"}
    assert client.get(url, headers=_auth(reader)).json()["names"] == {}


def test_the_checks_name_people_only_for_who_may_see_them(core: Core, client: TestClient) -> None:
    boss = _holder(core, "boss", {"pattern": "docs.*"})
    seer = _holder(
        core, "seer", {"pattern": "docs.register.read"}, {"pattern": "core.principal.read"}
    )
    reader = _holder(core, "reader", {"pattern": "docs.register.read"})
    gone = core.identities.add("gone-agent", Kind.AGENT)
    fields = [{"name": "holder", "type": "participant"}]
    assert _define(client, boss, "access", fields).status_code == 200
    body = {"data": {"holder": gone.id}, "base_version": 0}
    entry = f"{API}/registers/access/entries/one"
    assert client.put(entry, json=body, headers=_auth(boss)).status_code == 200
    core.identities.set_active(gone.id, False)
    for token, label in ((seer, "gone-agent"), (reader, gone.id)):
        found = client.get(f"{API}/registers/checks", headers=_auth(token)).json()["checks"]
        assert [c["args"]["name"] for c in found] == [label]
        assert label in found[0]["problem"]


def test_a_grant_on_one_register_covers_only_that_register(core: Core, client: TestClient) -> None:
    keeper = _holder(core, "keeper-a", KEEPER)
    _define(client, keeper, "components", COMPONENT_FIELDS)
    _define(client, keeper, "roles", [{"name": "role", "type": "text", "required": True}])
    one = _holder(
        core, "one-a", READER, {"pattern": "docs.register.write", "scope": "register:roles"}
    )
    put = {"data": {"role": "lead"}, "base_version": 0}
    assert (
        client.put(f"{API}/registers/roles/entries/a", json=put, headers=_auth(one)).status_code
        == 200
    )
    other = {"data": {"purpose": "x"}, "base_version": 0}
    assert (
        client.put(
            f"{API}/registers/components/entries/a", json=other, headers=_auth(one)
        ).status_code
        == 403
    )


def test_a_change_is_audited_without_its_data(core: Core, client: TestClient) -> None:
    keeper = _holder(core, "keeper-a", KEEPER)
    _define(client, keeper, "components", COMPONENT_FIELDS)
    client.put(
        f"{API}/registers/components/entries/store",
        json={"data": {"purpose": "the quiet disk"}, "base_version": 0, "reason": "why not"},
        headers=_auth(keeper),
    )
    entry = core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("docs.register.write", "ok")
    assert "register:components" in entry.target
    assert "v1" in entry.target
    assert "quiet disk" not in entry.target
    assert "why not" not in entry.target
    client.put(
        f"{API}/values", json={"key": "backup.keep", "value": "30 days"}, headers=_auth(keeper)
    )
    entry = core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("docs.value.write", "ok")
    assert "backup.keep" in entry.target
    assert "30 days" not in entry.target
    client.post(f"{API}/log", json={"text": "A secretless note."}, headers=_auth(keeper))
    entry = core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("docs.log.write", "ok")
    assert "secretless" not in entry.target
    assert core.audit.verify().ok


def test_bad_input_is_refused_before_the_action(core: Core, client: TestClient) -> None:
    keeper = _holder(core, "keeper-a", KEEPER)
    _define(client, keeper, "components", COMPONENT_FIELDS)
    before = len(core.audit.entries())
    bad = client.put(
        f"{API}/registers/components/entries/store",
        json={"data": {"purpose": "on " + DOC_IP}, "base_version": 0},
        headers=_auth(keeper),
    )
    assert bad.status_code == 400
    assert "IP address" in bad.json()["detail"]["message"]
    # A refusal names its reason and field for the interface's catalogues.
    wrong = client.put(
        f"{API}/registers/components/entries/store",
        json={"data": {"purpose": "x", "status": "gone"}, "base_version": 0},
        headers=_auth(keeper),
    )
    assert wrong.status_code == 400
    assert (wrong.json()["detail"]["code"], wrong.json()["detail"]["field"]) == ("field", "status")
    missing = client.put(
        f"{API}/registers/components/entries/store",
        json={"data": {"status": "present"}, "base_version": 0},
        headers=_auth(keeper),
    )
    assert (missing.json()["detail"]["code"], missing.json()["detail"]["field"]) == (
        "required",
        "purpose",
    )
    spaces = client.put(
        f"{API}/registers/components/entries/store",
        json={"data": {"purpose": "   "}, "base_version": 0},
        headers=_auth(keeper),
    )
    assert spaces.json()["detail"]["code"] == "required"
    assert (
        client.put(
            f"{API}/values", json={"key": "token", "value": "x"}, headers=_auth(keeper)
        ).status_code
        == 400
    )
    assert (
        client.post(
            f"{API}/log", json={"kind": "rumour", "text": "x"}, headers=_auth(keeper)
        ).status_code
        == 400
    )
    assert len(core.audit.entries()) == before


def test_values_over_the_api(core: Core, client: TestClient) -> None:
    keeper = _holder(core, "keeper-a", KEEPER)
    editor = _holder(core, "editor-a", EDITOR)
    viewer = _holder(core, "viewer-a", {"role": "viewer"})
    put = {"key": "backup.keep", "value": "30 days"}
    assert client.put(f"{API}/values", json=put, headers=_auth(editor)).status_code == 403
    assert client.put(f"{API}/values", json=put, headers=_auth(keeper)).json() == {
        "key": "backup.keep",
        "version": 1,
        "set": True,
    }
    client.put(f"{API}/values", json={"key": "host", "value": TAILNET}, headers=_auth(keeper))
    shown = client.get(f"{API}/values", headers=_auth(viewer)).json()["values"]
    assert [(v["key"], v["value"], v["hidden"]) for v in shown] == [
        ("backup.keep", "30 days", False),
        ("host", None, True),
    ]
    assert TAILNET not in str(shown)
    history = client.get(f"{API}/values", params={"key": "host"}, headers=_auth(viewer)).json()
    assert history["versions"][0]["value"] is None
    gone = client.put(
        f"{API}/values", json={"key": "backup.keep", "value": None}, headers=_auth(keeper)
    )
    assert gone.json()["set"] is False
    missing = client.get(f"{API}/values", params={"key": "nope"}, headers=_auth(viewer))
    assert missing.status_code == 404


def test_a_decision_is_its_own_action(core: Core, client: TestClient) -> None:
    editor = _holder(core, "editor-a", EDITOR)
    keeper = _holder(core, "keeper-a", KEEPER)
    note = client.post(
        f"{API}/log", json={"kind": "change", "text": "Moved a job."}, headers=_auth(editor)
    )
    assert note.status_code == 200
    assert note.json()["kind"] == "change"
    refused = client.post(
        f"{API}/log", json={"kind": "decision", "text": "Keep 30 days."}, headers=_auth(editor)
    )
    assert refused.status_code == 403
    assert (core.audit.entries()[-1].action, core.audit.entries()[-1].outcome) == (
        "docs.log.decide",
        "denied",
    )
    decided = client.post(
        f"{API}/log",
        json={
            "kind": "decision",
            "text": "Keep 30 days.",
            "source": "the decider's own words, in a meeting",
            "date": "2026-03-04",
            "page": "services/backups",
        },
        headers=_auth(keeper),
    )
    assert decided.json()["date"] == "2026-03-04"
    lines = client.get(f"{API}/log", params={"kind": "decision"}, headers=_auth(editor)).json()
    assert [(line["text"], line["author_name"]) for line in lines["lines"]] == [
        ("Keep 30 days.", "keeper-a")
    ]
    by_page = client.get(f"{API}/log", params={"page": "services/backups"}, headers=_auth(editor))
    assert len(by_page.json()["lines"]) == 1
    everything = client.get(f"{API}/log", params={"limit": 1}, headers=_auth(editor)).json()
    assert len(everything["lines"]) == 1


def test_an_entry_in_approve_mode_waits(core: Core, client: TestClient) -> None:
    keeper = _holder(core, "keeper-a", KEEPER)
    _define(client, keeper, "components", COMPONENT_FIELDS)
    token = _holder(
        core,
        "agent-a",
        READER,
        {"pattern": "docs.register.write", "mode": Mode.APPROVE},
        kind=Kind.AGENT,
    )
    waiting = client.put(
        f"{API}/registers/components/entries/store",
        json={"data": {"purpose": "disk"}, "base_version": 0},
        headers=_auth(token),
    )
    assert waiting.status_code == 202
    assert Registers(core.store).entries("components") == []


# -- MCP --------------------------------------------------------------------------------


def _rpc(client: TestClient, token: str, method: str, params: dict[str, Any] | None = None) -> Any:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    answer = client.post("/mcp", json=body, headers={**MCP_HEADERS, **_auth(token)})
    assert answer.status_code == 200, answer.text
    return answer.json()["result"]


def _call(client: TestClient, token: str, tool: str, **arguments: Any) -> Any:
    return _rpc(client, token, "tools/call", {"name": tool, "arguments": arguments})


def _tools(client: TestClient, token: str) -> set[str]:
    return {t["name"] for t in _rpc(client, token, "tools/list")["tools"]}


READ_TOOLS = {"reg_list", "reg_history", "hb_log_read", "hb_values"}
EDIT_TOOLS = {"reg_write", "hb_log"}
KEEP_TOOLS = {"reg_define", "hb_value"}


def test_the_tools_follow_the_grants(core: Core, client: TestClient) -> None:
    reader = _holder(core, "reader-a", READER, kind=Kind.AGENT)
    editor = _holder(core, "editor-a", EDITOR, kind=Kind.AGENT)
    keeper = _holder(core, "keeper-a", KEEPER, kind=Kind.AGENT)
    names = _tools(client, reader)
    assert names >= READ_TOOLS
    assert not (EDIT_TOOLS | KEEP_TOOLS) & names
    names = _tools(client, editor)
    assert names >= READ_TOOLS | EDIT_TOOLS
    assert not KEEP_TOOLS & names
    assert _tools(client, keeper) >= READ_TOOLS | EDIT_TOOLS | KEEP_TOOLS
    refused = _call(client, reader, "hb_log", text="x")
    assert refused["isError"] is True
    assert "hb_decide" not in _tools(client, editor)
    # Only the right to record decisions: the decision tool is shown and works.
    decider = _holder(core, "decider-a", READER, {"pattern": "docs.log.decide"}, kind=Kind.AGENT)
    assert {"hb_decide"} <= _tools(client, decider)
    assert "hb_log" not in _tools(client, decider)
    made = _call(client, decider, "hb_decide", text="Keep the store.", source="chat")
    assert made["structuredContent"]["kind"] == "decision"
    assert _call(client, editor, "hb_decide", text="x")["isError"] is True


def test_an_agent_keeps_its_register_and_log_calls(core: Core, client: TestClient) -> None:
    token = _holder(core, "agent-a", KEEPER, kind=Kind.AGENT)
    defined = _call(
        client,
        token,
        "reg_define",
        name="components",
        title="Components",
        fields=COMPONENT_FIELDS,
        **{"class": "shared"},
    )
    assert defined["structuredContent"]["register"]["name"] == "components"
    first = _call(
        client,
        token,
        "reg_write",
        name="components",
        key="store",
        data={"purpose": "disk"},
        base_version=0,
    )
    assert first["structuredContent"]["version"] == 1
    stale = _call(
        client,
        token,
        "reg_write",
        name="components",
        key="store",
        data={"purpose": "x"},
        base_version=0,
    )
    assert stale["isError"] is True
    assert "version 1" in str(stale["content"])
    listed = _call(client, token, "reg_list")["structuredContent"]["registers"]
    assert [r["name"] for r in listed] == ["components"]
    one = _call(client, token, "reg_list", name="components")["structuredContent"]
    assert [e["key"] for e in one["entries"]] == ["store"]
    checks = _call(client, token, "reg_list", checks=True)["structuredContent"]["checks"]
    assert any(c["problem"] == "no owner" for c in checks)
    assert _call(client, token, "reg_list", order=True)["structuredContent"] == {"order": ["store"]}
    history = _call(client, token, "reg_history", name="components", key="store")
    assert [v["version"] for v in history["structuredContent"]["versions"]] == [1]
    logged = _call(
        client, token, "hb_log", kind="change", text="Added the store.", page="services/store"
    )
    assert logged["structuredContent"]["kind"] == "change"
    _call(client, token, "hb_log", text="A plain note.")
    lines = _call(client, token, "hb_log_read", kind="change")["structuredContent"]["lines"]
    assert [line["text"] for line in lines] == ["Added the store."]
    page = _call(client, token, "hb_log_read", limit=1)["structuredContent"]["lines"]
    older = _call(client, token, "hb_log_read", before=page[0]["seq"])["structuredContent"]
    assert [line["kind"] for line in older["lines"]] == ["change"]
    assert _call(client, token, "hb_value", key="backup.keep", value="30 days")[
        "structuredContent"
    ] == {"key": "backup.keep", "version": 1, "set": True}
    values = _call(client, token, "hb_values")["structuredContent"]["values"]
    assert [(v["key"], v["value"]) for v in values] == [("backup.keep", "30 days")]
    versions = _call(client, token, "hb_values", key="backup.keep")["structuredContent"]
    assert [v["version"] for v in versions["versions"]] == [1]
    removed = _call(client, token, "hb_value", key="backup.keep", value=None)
    assert removed["structuredContent"]["set"] is False
    secret = _call(client, token, "hb_value", key="thing", value="ghp_" + "a" * 30)
    assert secret["isError"] is True
