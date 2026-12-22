"""Proposed changes to wiki pages and their review (issue #157), over the store, the API and
the hub-named MCP tools, all through core permissions. Synthetic data only."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.permissions import Mode
from mvd.docs.pages import Pages
from mvd.docs.proposals import MAX_LIVE, Proposals

API = "/api/docs/proposals"
PATH = "services/backups"
OLD, NEW = "# Backups\n\nDaily.\n", "# Backups\n\nTwice a day.\n"
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}


class World:
    def __init__(self, core: Core, client: TestClient) -> None:
        self.core, self.client = core, client
        self.pages = Pages(core.store)
        self.auth: dict[str, dict[str, str]] = {}
        self.add("writer", Kind.PERSON, role="docs-editor")
        self.add("agent-a", Kind.AGENT, role="docs-proposer")
        self.add("agent-b", Kind.AGENT, role="docs-proposer")
        self.add("reader", Kind.PERSON, role="docs-reader")
        writer = core.identities.by_name("writer")
        assert writer is not None
        self.pages.write(writer, PATH, OLD, 0)
        self.writer = writer

    def add(self, name: str, kind: Kind, **grant: Any) -> None:
        who = self.core.identities.add(name, kind)
        self.core.permissions.grant(who, by=who, bootstrap=True, **grant)
        token = self.core.identities.issue_token(who.id, "t")[1]
        self.auth[name] = {"Authorization": f"Bearer {token}"}

    def post(self, name: str, url: str, status: int, **body: Any) -> dict[str, Any]:
        answer = self.client.post(f"{API}{url}", json=body, headers=self.auth[name])
        assert answer.status_code == status, answer.text
        result: dict[str, Any] = answer.json()
        return result

    def propose(self, name: str = "agent-a", status: int = 201, **more: Any) -> str:
        body = {"path": PATH, "body": NEW, "base_version": 1, "reason": "it changed"} | more
        return str(self.post(name, "", status, **body).get("id"))

    def decide(
        self, name: str, proposal: str, decision: str, status: int = 200, **more: Any
    ) -> dict[str, Any]:
        body = {"decision": decision, "revision": 1} | more
        return self.post(name, f"/{proposal}/decision", status, **body)

    def read(self, name: str, proposal: str) -> dict[str, Any]:
        answer = self.client.get(f"{API}/{proposal}", headers=self.auth[name])
        assert answer.status_code == 200, answer.text
        found: dict[str, Any] = answer.json()["proposal"]
        return found

    def listed(self, name: str, query: str = "") -> list[str]:
        answer = self.client.get(f"{API}?{query}", headers=self.auth[name])
        assert answer.status_code == 200, answer.text
        return [p["id"] for p in answer.json()["proposals"]]

    def tool(self, name: str, tool: str, **args: Any) -> tuple[bool, Any]:
        call = {"name": tool, "arguments": args}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}
        answer = self.client.post("/mcp", json=body, headers=self.auth[name] | MCP_HEADERS)
        result = answer.json()["result"]
        text = result["content"][0]["text"]
        return (True, json.loads(text)) if not result.get("isError") else (False, text)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    core = build_core(tmp_path / "data", mail_sender=None)
    with TestClient(create_app(core)) as client:
        yield World(core, client)
    core.store.close()


def test_a_proposal_changes_nothing_until_someone_who_may_write_accepts(world: World) -> None:
    pid = world.propose()
    assert world.pages.page(PATH).version == 1
    seen = world.read("writer", pid)
    assert (seen["may_decide"], seen["mine"], seen["outdated"]) == (True, False, False)
    assert "-Daily." in seen["diff"]
    assert "+Twice a day." in seen["diff"]
    done = world.decide("writer", pid, "accept", note="thanks")
    assert (done["status"], done["version"]) == ("accepted", 2)
    saved = world.pages.version(PATH)
    # The text is the proposer's; who let it in is in the source and the audit actor.
    assert (saved.body, saved.author_name, saved.actor) == (NEW, "agent-a", world.writer.actor)
    assert (saved.reason, saved.source) == ("it changed", f"proposal {pid}, accepted by writer")
    steps = world.read("agent-a", pid)["steps"]
    assert [(s["kind"], s["author_name"], s["note"]) for s in steps] == [
        ("proposed", "agent-a", "it changed"),
        ("accepted", "writer", "thanks"),
    ]
    world.decide("writer", pid, "reject", 409)


def test_rights_come_from_the_grants_only(world: World) -> None:
    world.propose("reader", 403)
    pid = world.propose()
    for decision in ("accept", "reject", "changes"):
        world.decide("agent-b", pid, decision, 403, note="no")
        world.decide("reader", pid, decision, 403, note="no")
    world.decide("reader", pid, "comment", 403, note="no")
    world.decide("agent-b", pid, "withdraw", 403)
    world.decide("agent-b", pid, "comment", note="looks right")
    assert world.read("agent-b", pid)["may_decide"] is False
    # A grant on one part of the wiki decides there only.
    world.add("other", Kind.PERSON, pattern="docs.page.write", scope="page:luxury")
    world.decide("other", pid, "accept", 403)
    assert world.pages.page(PATH).version == 1


def test_nobody_decides_on_their_own_proposal(world: World) -> None:
    pid = world.propose("writer")
    for decision in ("accept", "reject", "changes"):
        world.decide("writer", pid, decision, 403, note="me")
    assert world.decide("writer", pid, "withdraw")["status"] == "withdrawn"
    assert world.pages.page(PATH).version == 1


def test_a_decision_follows_the_mode_of_the_write_grant(world: World) -> None:
    world.add("agent-w", Kind.AGENT, pattern="docs.page.write", mode=Mode.APPROVE)
    agent = world.core.identities.by_name("agent-w")
    assert agent is not None
    world.core.permissions.grant(agent, by=agent, bootstrap=True, pattern="docs.page.read")
    pid = world.propose()
    world.decide("agent-w", pid, "accept", 202)
    assert world.pages.page(PATH).version == 1
    assert world.read("writer", pid)["status"] == "open"


def test_an_older_version_is_never_saved_over_a_newer_text(world: World) -> None:
    pid = world.propose()
    world.pages.write(world.writer, PATH, "# Backups\n\nWeekly.\n", 1)
    seen = world.read("agent-a", pid)
    assert seen["outdated"] is True
    assert "+Weekly." in seen["page_diff"]
    world.decide("writer", pid, "accept", 409)
    assert "Weekly." in world.pages.version(PATH).body
    # A new proposal, or a revision, on the old version is refused too.
    world.propose("agent-b", 409)
    world.post("agent-a", f"/{pid}/revise", 409, body=NEW + "x", base_version=1)
    world.post("agent-a", f"/{pid}/revise", 200, body=NEW, base_version=2)
    assert world.read("writer", pid)["outdated"] is False
    assert world.decide("writer", pid, "accept", revision=2)["version"] == 3


def test_changes_are_asked_and_a_revised_text_is_not_accepted_unseen(world: World) -> None:
    pid = world.propose()
    world.decide("writer", pid, "changes", 400)  # says what
    assert world.decide("writer", pid, "changes", note="which hours?")["status"] == "changes"
    assert world.listed("writer", "to_decide=true") == []
    world.post("agent-b", f"/{pid}/revise", 403, body=NEW + "At 02:00.\n", base_version=1)
    world.post("agent-a", f"/{pid}/revise", 200, body=NEW + "At 02:00.\n", base_version=1)
    assert world.listed("writer", "to_decide=true") == [pid]
    world.decide("writer", pid, "accept", 409)  # still about revision 1
    ok, problem = world.tool("writer", "hb_review", id=pid, decision="accept")
    assert not ok
    assert "revised" in problem
    assert world.decide("writer", pid, "accept", revision=2)["status"] == "accepted"
    kinds = [s["kind"] for s in world.read("reader", pid)["steps"]]
    assert kinds == ["proposed", "changes", "revised", "accepted"]


def test_lists_by_status_page_and_what_waits_on_you(world: World) -> None:
    first = world.propose()
    fresh = world.propose("agent-b", path="services/new", base_version=0)
    mine = world.propose("writer")
    world.decide("writer", first, "reject")
    assert set(world.listed("reader")) == {fresh, mine}
    assert world.listed("reader", "status=rejected") == [first]
    assert len(world.listed("reader", "status=all")) == 3
    assert world.listed("reader", f"path={PATH}") == [mine]
    assert world.listed("writer", "to_decide=true") == [fresh]
    assert world.listed("agent-a", "to_decide=true") == []
    bad = world.client.get(f"{API}?status=odd", headers=world.auth["reader"])
    assert bad.status_code == 400
    # A new page starts with the accepted proposal, and its proposer answers for it.
    world.decide("writer", fresh, "accept")
    assert world.pages.page("services/new").owner_name == "agent-b"


def test_a_bad_text_is_refused(world: World) -> None:
    private = ".".join(["203", "0", "113", "7"])
    world.propose(status=400, body=f"# Backups\n\n{private}\n")
    world.propose(status=400, body=OLD)
    world.propose(status=400, path="Not A Path")
    pid = world.propose()
    world.decide("writer", pid, "comment", 400, note=private)
    for n in range(MAX_LIVE - 1):
        world.propose(path=f"services/new-{n}", base_version=0)
    world.propose(status=400, path="services/new", base_version=0)


def test_without_reading_rights_nobody_learns_what_is_proposed(world: World) -> None:
    pid = world.propose()
    world.add("agent-n", Kind.AGENT, pattern="docs.page.propose")
    for proposal in (pid, "wp_" + "0" * 16):
        world.decide("agent-n", proposal, "comment", 403, note="hello")
        world.post("agent-n", f"/{proposal}/revise", 403, body=NEW, base_version=1)
    world.propose("agent-n", 403, base_version=7)
    words = "some free words " * 80
    for name in ("agent-n", "reader"):
        answer = world.client.get(f"{API}/{words}", headers=world.auth[name])
        assert answer.status_code == 404
    with world.core.store.reading() as conn:
        log = str([tuple(r) for r in conn.execute("SELECT * FROM audit_log").fetchall()])
    assert "free words" not in log


def test_steps_are_kept_and_the_audit_holds_no_text(world: World) -> None:
    pid = world.propose(reason="secret plan words")
    world.decide("writer", pid, "comment", note="more plan words")
    for statement in (
        "UPDATE docs_proposal_step SET note = ''",
        "DELETE FROM docs_proposal_step",
        "DELETE FROM docs_proposal",
    ):
        with pytest.raises(sqlite3.DatabaseError), world.core.store.transaction() as conn:
            conn.execute(statement)
    with world.core.store.reading() as conn:
        log = str([tuple(r) for r in conn.execute("SELECT * FROM audit_log").fetchall()])
    assert pid in log
    assert "plan words" not in log
    assert "Twice a day" not in log


def test_the_proposer_is_woken_and_not_the_one_who_acts(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    woken: list[set[str]] = []
    monkeypatch.setattr(world.core.wakes, "wake", lambda ids: woken.append(set(ids)))
    agent = world.core.identities.by_name("agent-a")
    assert agent is not None
    pid = world.propose()
    world.decide("writer", pid, "changes", note="which hours?")
    world.post("agent-a", f"/{pid}/revise", 200, body=NEW + "x", base_version=1)
    assert woken == [{agent.id}, {world.writer.id}]


def test_the_hub_tools_keep_their_names_and_arguments(world: World) -> None:
    ok, made = world.tool("agent-a", "hb_propose", path=PATH, body=NEW, base_version=1, reason="r")
    assert ok, made
    assert (made["path"], made["status"]) == (PATH, "open")
    ok, found = world.tool("writer", "hb_proposals")
    assert ok
    assert [p["id"] for p in found["proposals"]] == [made["id"]]
    ok, one = world.tool("writer", "hb_proposals", id=made["id"])
    assert ok
    assert "+Twice a day." in one["diff"]
    ok, _ = world.tool(
        "agent-a", "hb_propose", path=PATH, body=NEW + "x", base_version=1, id=made["id"]
    )
    assert ok
    assert not world.tool("agent-b", "hb_review", id=made["id"], decision="accept", revision=2)[0]
    ok, done = world.tool("writer", "hb_review", id=made["id"], decision="accept", revision=2)
    assert ok
    assert done == {
        "id": made["id"],
        "path": PATH,
        "status": "accepted",
        "revision": 2,
        "version": 2,
    }
    assert Proposals(world.core.store).get(made["id"]).version == 2
