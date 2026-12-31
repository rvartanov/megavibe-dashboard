"""The wiki's pages (ADR 0013 decision 10): versions, history, diff, restore, owner, search,
over the API and the hub-named MCP tools, all through core permissions. Synthetic data only;
the tests are rewritten from the hub's handbook tests."""

from __future__ import annotations

import difflib
import random
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.permissions import Mode
from mvd.docs.pages import (
    MAX_BODY,
    Conflict,
    PageError,
    PageNotFound,
    Pages,
    diff_text,
    title_of,
)
from mvd.docs.privacy import findings

ORIGIN = "https://mvd.example.test"
API = "/api/docs"
PAGE = "# Backups\n\nThe copy runs on {{host}} every night.\n"
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": "2025-11-25",
}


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


EDITOR = {"role": "docs-editor"}
READER = {"role": "docs-reader"}


def _save(client: TestClient, token: str, path: str, body: str, base: int, **more: Any) -> Any:
    return client.put(
        f"{API}/page",
        json={"path": path, "body": body, "base_version": base, **more},
        headers=_auth(token),
    )


# -- the store ------------------------------------------------------------------


def test_versions_history_diff_and_restore(core: Core) -> None:
    pages = Pages(core.store)
    who = core.identities.add("editor-a", Kind.PERSON)
    assert pages.write(who, "services/backups", PAGE, 0, reason="first").version == 1
    pages.write(who, "services/backups", PAGE + "\nKept for 30 days.\n", 1, source="runbook")
    now = pages.version("services/backups")
    assert (now.version, now.title, now.source) == (2, "Backups", "runbook")
    assert "+Kept for 30 days." in pages.diff("services/backups", 1, 2)
    restored = pages.restore(who, "services/backups", 1, 2)
    assert (restored.version, restored.restored_from, restored.body) == (3, 1, PAGE)
    assert restored.reason == ""
    assert [v.version for v in pages.history("services/backups")] == [3, 2, 1]
    assert pages.version("services/backups", 2).body.endswith("30 days.\n")
    page = pages.page("services/backups")
    assert (page.version, page.owner, page.updated_by) == (3, who.id, "editor-a")
    assert pages.version("services/backups", 1).actor == "person:editor-a"


def test_a_stale_base_is_a_conflict_and_nothing_changed_is_refused(core: Core) -> None:
    pages = Pages(core.store)
    who = core.identities.add("editor-a", Kind.PERSON)
    pages.write(who, "house", PAGE, 0)
    with pytest.raises(Conflict):
        pages.write(who, "house", PAGE + "x", 0)
    with pytest.raises(Conflict):  # a new page that already exists
        pages.write(who, "house", PAGE + "y", None)
    with pytest.raises(PageError, match="nothing changed"):
        pages.write(who, "house", PAGE, 1)


def test_versions_and_pages_are_kept_forever(core: Core) -> None:
    pages = Pages(core.store)
    pages.write(core.identities.add("editor-a", Kind.PERSON), "house", PAGE, 0)
    for statement in (
        "UPDATE docs_version SET body = 'x'",
        "DELETE FROM docs_version",
        "DELETE FROM docs_page",
    ):
        with pytest.raises(sqlite3.DatabaseError), core.store.transaction() as conn:
            conn.execute(statement)
    assert pages.version("house").body == PAGE


@pytest.mark.parametrize(
    "path", ["", "/a", "a/", "A", "a b", "a/../b", "a//b", "-a", "x" * 201, "a/b/c/d/e/f/g"]
)
def test_bad_paths_are_refused(core: Core, path: str) -> None:
    with pytest.raises(PageError):
        Pages(core.store).write(core.identities.add("w", Kind.PERSON), path, PAGE, 0)


def test_the_title_comes_from_the_first_heading_or_the_path() -> None:
    assert title_of("services/backups", "Intro\n\n# Night copy ##\n") == "Night copy"
    assert title_of("services/backups", "no heading") == "backups"


def test_private_data_is_refused() -> None:
    # Built from parts so the repository holds no real-looking identifier.
    for text in (
        "server at " + ".".join(["203", "0", "113", "7"]),
        "mail someone" + "@" + "private-mail.test",
        "node box.tail0000" + ".ts" + ".net",
        "token mvd_" + "a" * 30,
        "access mvda_" + "x" * 43,
        "refresh mvdr_" + "x" * 43,
        "oidc mvdor_" + "x" * 43,
        "secret mvdss_" + "x" * 43,
        "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
        "connect to https://[" + ":".join(["2001", "db8", "", "7"]) + "]/",
        "host at " + ":".join(["fd00", "1", "2", "", "9"]),
    ):
        assert findings(text), text
    assert findings("listen on 127.0.0.1, mail ops@example.test, version 1.10.7.1") == []
    assert findings("loopback ::1, at 12:30:45, std::vector, mac 00:1a:2b:3c:4d:5e") == []
    # An allowed example domain counts at a label boundary only.
    assert findings("mail ops" + "@" + "notexample.com")
    assert findings("mail ops" + "@" + "mail.example.com") == []
    # A name before the sign, not only signs; and an address right behind another one.
    assert findings("run --" + "@" + "scope.name") == []
    assert findings("mail ops@example.com.b" + "@" + "private-mail.test")
    assert findings("at BOX.TAIL0000" + ".TS" + ".NET")


@pytest.mark.parametrize(
    "piece", ["a-", "a.", "a", " ", ".", "@", "a@", "a@a.", "# ", "#", "1.", "a:", "\n#", ".ts.net"]
)
def test_a_long_text_takes_a_time_that_grows_with_its_length_only(piece: str) -> None:
    for start in ("", "# a"):
        text = start + piece * (MAX_BODY // len(piece) - 2) + "!"
        begun = time.perf_counter()
        findings(text)
        title_of("a/page", text)
        assert time.perf_counter() - begun < 2  # in the old way: minutes to hours


def test_the_title_is_the_first_heading() -> None:
    for body, title in (
        ("# Plain", "Plain"),
        ("text\n#\t Closed  ##  \nmore", "Closed"),
        ("## Second\n# First # of all #", "First # of all"),
        ("# #", "#"),
        ("#\u00a0Pasted", "Pasted"),
        ("#none\n# ", "page"),
    ):
        assert title_of("a/page", body) == title


def test_the_text_is_checked_before_it_is_kept(core: Core) -> None:
    pages = Pages(core.store)
    who = core.identities.add("w", Kind.PERSON)
    with pytest.raises(PageError, match="IP address"):
        pages.write(who, "p", "# P\nat " + ".".join(["198", "51", "100", "9"]), 0)
    with pytest.raises(PageError, match="needs text"):
        pages.write(who, "p", "  \n", 0)
    with pytest.raises(PageNotFound):
        pages.version("p")
    # Control characters go, newlines and tabs stay.
    saved = pages.write(who, "p", "# P\r\n\ta\x07b\n", 0)
    assert saved.body == "# P\n\tab\n"


def test_search_finds_every_word_in_the_current_version(core: Core) -> None:
    pages = Pages(core.store)
    who = core.identities.add("w", Kind.PERSON)
    pages.write(who, "services/backups", "# Backups\n\nRestic copies the home folder.\n", 0)
    pages.write(who, "services/web", "# Web\n\nThe proxy, also for backups of logs.\n", 0)
    hits = pages.search("backups")
    assert [h["path"] for h in hits] == ["services/backups", "services/web"]  # title first
    assert [h["path"] for h in pages.search("resti home")] == ["services/backups"]
    assert "Restic" in str(pages.search("restic")[0]["snippet"])
    pages.write(who, "services/backups", "# Backups\n\nBorg now.\n", 1)
    assert pages.search("restic") == []
    assert pages.search("100%_") == []  # LIKE wildcards are plain text
    with pytest.raises(PageError):
        pages.search("  ?! ")
    assert [p.path for p in pages.pages("services/")] == ["services/backups", "services/web"]


# -- the API --------------------------------------------------------------------


def test_an_editor_writes_and_a_reader_reads(core: Core, client: TestClient) -> None:
    editor = _holder(core, "editor-a", EDITOR)
    reader = _holder(core, "reader-a", READER)
    saved = _save(client, editor, "services/backups", PAGE, 0, reason="first", source="runbook")
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"path": "services/backups", "version": 1, "title": "Backups"}
    got = client.get(f"{API}/page", params={"path": "services/backups"}, headers=_auth(reader))
    assert got.json()["version"]["body"] == PAGE
    assert got.json()["page"]["owner_name"] == "editor-a"
    listed = client.get(f"{API}/pages", headers=_auth(reader)).json()["pages"]
    assert [p["path"] for p in listed] == ["services/backups"]
    assert _save(client, reader, "services/backups", PAGE + "x", 1).status_code == 403
    last = core.audit.entries()[-1]
    assert (last.action, last.outcome) == ("docs.page.write", "denied")
    nobody = _holder(core, "nobody")
    assert client.get(f"{API}/pages", headers=_auth(nobody)).status_code == 403


def test_a_write_is_audited_without_its_text(core: Core, client: TestClient) -> None:
    editor = _holder(core, "editor-a", EDITOR)
    _save(client, editor, "house", PAGE, 0, reason="why not")
    entry = core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("docs.page.write", "ok")
    assert "page:house" in entry.target
    assert "v1" in entry.target
    assert "{{host}}" not in entry.target
    assert "why not" not in entry.target
    assert core.audit.verify().ok


def test_a_grant_on_a_folder_covers_the_pages_under_it(core: Core, client: TestClient) -> None:
    folder = _holder(
        core,
        "folder-a",
        READER,
        {"pattern": "docs.page.write", "scope": "page:services"},
    )
    assert _save(client, folder, "services", PAGE, 0).status_code == 200
    assert _save(client, folder, "services/backups", PAGE, 0).status_code == 200
    assert _save(client, folder, "rules/house", PAGE, 0).status_code == 403
    assert _save(client, folder, "servicesx", PAGE, 0).status_code == 403


def test_history_diff_and_restore_over_the_api(core: Core, client: TestClient) -> None:
    editor = _holder(core, "editor-a", EDITOR)
    _save(client, editor, "house", PAGE, 0)
    _save(client, editor, "house", PAGE + "Second line.\n", 1)
    auth = _auth(editor)
    versions = client.get(f"{API}/history", params={"path": "house"}, headers=auth).json()
    assert [v["version"] for v in versions["versions"]] == [2, 1]
    assert "body" not in versions["versions"][0]
    assert versions["versions"][0]["size"] > 0
    diff = client.get(f"{API}/diff", params={"path": "house", "from": 1, "to": 2}, headers=auth)
    assert "+Second line." in diff.json()["diff"]
    stale = client.post(
        f"{API}/restore", json={"path": "house", "version": 1, "base_version": 1}, headers=auth
    )
    assert stale.status_code == 409
    done = client.post(
        f"{API}/restore", json={"path": "house", "version": 1, "base_version": 2}, headers=auth
    )
    assert done.json()["version"] == 3
    old = client.get(f"{API}/page", params={"path": "house", "version": 1}, headers=auth).json()
    assert (old["version"]["version"], old["page"]["version"]) == (1, 3)
    missing = client.get(f"{API}/page", params={"path": "nope"}, headers=auth)
    assert missing.status_code == 404
    bad = _save(client, editor, "Bad Path", PAGE, 0)
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "path"


def test_bad_text_is_refused_before_the_action(core: Core, client: TestClient) -> None:
    editor = _holder(core, "editor-a", EDITOR)

    # The server itself may still be writing about its start.
    def written() -> int:
        return sum(1 for e in core.audit.entries() if "editor-a" in e.actor)

    before = written()
    leak = _save(client, editor, "p", "# P\nmail x" + "@" + "private-mail.test", 0)
    assert leak.status_code == 400
    assert leak.json()["detail"]["code"] == "private"
    assert "e-mail" in leak.json()["detail"]["message"]
    assert written() == before


def test_the_owner_is_a_label_set_through_its_own_action(core: Core, client: TestClient) -> None:
    editor = _holder(core, "editor-a", EDITOR)
    writer = _holder(core, "writer-a", READER, {"pattern": "docs.page.write"})
    other = core.identities.add("keeper-a", Kind.AGENT)
    _save(client, editor, "house", PAGE, 0)
    refused = client.put(
        f"{API}/meta", json={"path": "house", "owner": "keeper-a"}, headers=_auth(writer)
    )
    assert refused.status_code == 403
    done = client.put(
        f"{API}/meta", json={"path": "house", "owner": "keeper-a"}, headers=_auth(editor)
    )
    assert done.json()["page"]["owner"] == other.id
    # Owning a page grants nothing: the owner still needs a grant to write it.
    assert not core.permissions.allowed(other, "docs.page.write", "page:house")
    cleared = client.put(
        f"{API}/meta", json={"path": "house", "owner": None}, headers=_auth(editor)
    )
    assert cleared.json()["page"]["owner"] is None
    unknown = client.put(
        f"{API}/meta", json={"path": "house", "owner": "nobody-x"}, headers=_auth(editor)
    )
    assert unknown.status_code == 400
    missing = client.put(f"{API}/meta", json={"path": "none"}, headers=_auth(editor))
    assert missing.status_code == 404


def test_a_write_in_approve_mode_waits(core: Core, client: TestClient) -> None:
    token = _holder(
        core,
        "agent-a",
        READER,
        {"pattern": "docs.page.write", "mode": Mode.APPROVE},
        kind=Kind.AGENT,
    )
    waiting = _save(client, token, "house", PAGE, 0)
    assert waiting.status_code == 202
    assert waiting.json()["detail"]["status"] == "approval_required"
    assert Pages(core.store).pages() == []


def test_search_over_the_api(core: Core, client: TestClient) -> None:
    editor = _holder(core, "editor-a", EDITOR)
    _save(client, editor, "services/backups", PAGE, 0)
    hits = client.get(f"{API}/search", params={"q": "nightly every"}, headers=_auth(editor))
    assert hits.json() == {"hits": []}
    hits = client.get(f"{API}/search", params={"q": "every night"}, headers=_auth(editor))
    assert [h["path"] for h in hits.json()["hits"]] == ["services/backups"]


def test_the_wiki_is_in_the_menu_and_reports_health(core: Core, client: TestClient) -> None:
    reader = _holder(core, "reader-a", READER)
    menu = client.get("/api/core/nav", headers=_auth(reader)).json()
    items = [i for d in menu if d["domain"] == "docs" for i in d["items"]]
    assert items == [
        {"path": "/docs", "label": "domain.docs", "icon": "book-open", "group": "estate"}
    ]


# -- MCP --------------------------------------------------------------------------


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


WRITE_TOOLS = {"hb_write", "hb_restore", "hb_meta"}
READ_TOOLS = {"hb_list", "hb_read", "hb_search", "hb_history"}


def test_the_hub_tools_follow_the_grants(core: Core, client: TestClient) -> None:
    reader = _holder(core, "reader-a", READER, kind=Kind.AGENT)
    names = _tools(client, reader)
    assert names >= READ_TOOLS
    assert not WRITE_TOOLS & names
    editor = _holder(core, "editor-a", EDITOR, kind=Kind.AGENT)
    assert _tools(client, editor) >= READ_TOOLS | WRITE_TOOLS
    refused = _call(client, reader, "hb_write", path="house", body=PAGE, base_version=0)
    assert refused["isError"] is True
    assert (core.audit.entries()[-1].action, core.audit.entries()[-1].outcome) == (
        "docs.page.write",
        "denied",
    )


def test_an_agent_keeps_its_handbook_calls(core: Core, client: TestClient) -> None:
    token = _holder(core, "agent-a", EDITOR, kind=Kind.AGENT)
    first = _call(client, token, "hb_write", path="services/backups", body=PAGE, base_version=0)
    assert first["structuredContent"] == {
        "path": "services/backups",
        "version": 1,
        "title": "Backups",
    }
    again = _call(
        client,
        token,
        "hb_write",
        path="services/backups",
        body=PAGE + "More.\n",
        base_version=1,
        reason="more",
        source="a request in a test",
    )
    assert again["structuredContent"]["version"] == 2
    conflict = _call(
        client, token, "hb_write", path="services/backups", body="# B\nx", base_version=1
    )
    assert conflict["isError"] is True
    assert "version 2" in str(conflict["content"])
    read = _call(client, token, "hb_read", path="services/backups", version=1)
    assert read["structuredContent"]["body"] == PAGE
    assert read["structuredContent"]["current_version"] == 2
    listed = _call(client, token, "hb_list", prefix="services/")["structuredContent"]["pages"]
    assert [p["path"] for p in listed] == ["services/backups"]
    hits = _call(client, token, "hb_search", q="night")["structuredContent"]["hits"]
    assert [h["path"] for h in hits] == ["services/backups"]
    history = _call(client, token, "hb_history", path="services/backups")["structuredContent"]
    assert [v["version"] for v in history["versions"]] == [2, 1]
    assert history["versions"][0]["source"] == "a request in a test"
    diff = _call(client, token, "hb_history", path="services/backups", **{"from": 1, "to": 2})
    assert "+More." in diff["structuredContent"]["diff"]
    back = _call(client, token, "hb_restore", path="services/backups", version=1, base_version=2)
    assert back["structuredContent"]["version"] == 3
    owner = _call(client, token, "hb_meta", path="services/backups", owner="boss")
    assert owner["structuredContent"]["page"]["owner_name"] == "boss"
    bad = _call(client, token, "hb_write", path="../x", body=PAGE, base_version=0)
    assert bad["isError"] is True


def test_a_diff_of_normal_pages_is_the_plain_unified_diff() -> None:
    rng = random.Random(7)  # noqa: S311
    texts = ["", "one", "one\n", "one\ntwo"]
    for size in (3, 12, 60, 400):
        lines = [rng.choice(["", "- item", f"line {n}"]) for n in range(size)]
        texts.append("\n".join(lines))
        for _ in range(5):
            lines = list(lines)
            for _ in range(rng.randint(1, 6)):
                at = rng.randrange(len(lines) + 1)
                lines[at : at + rng.randrange(3)] = [f"new {rng.random()}"] * rng.randrange(3)
            texts.append("\n".join(lines))
    for old in texts:
        for new in texts:
            plain = difflib.unified_diff(
                old.splitlines(), new.splitlines(), "page v1", "page v2", lineterm=""
            )
            assert diff_text(old, new, "page v1", "page v2") == "\n".join(plain)


def test_a_long_page_with_many_changes_is_compared_line_by_line() -> None:
    old = [f"line {n} of a long page" for n in range(5_000)]
    new = [f"{line}, changed" if n % 7 == 0 else line for n, line in enumerate(old)]
    found = diff_text("\n".join(old), "\n".join(new), "a", "b").splitlines()
    assert not [line for line in found if line.startswith("\\")]
    assert len([line for line in found if line.startswith("+line")]) == 715


def _many_short_lines(seed: int) -> list[str]:
    rng = random.Random(seed)  # noqa: S311
    return [chr(0x4E00 + rng.randrange(150)) for _ in range(MAX_BODY // 2 - 10)]


def test_a_diff_with_too_much_to_compare_is_one_block() -> None:
    same = [f"same {n}" for n in range(10)]
    old, new = _many_short_lines(1), _many_short_lines(2)
    old[0], new[0], old[-1], new[-1] = "a", "b", "c", "d"
    start = time.process_time()
    found = diff_text(
        "\n".join(same + old + same), "\n".join(same + new + same), "page v1", "page v2"
    ).splitlines()
    assert time.process_time() - start < 10  # it took half a minute and more
    assert found[:2] == ["--- page v1", "+++ page v2"]
    assert found[2].startswith("\\ ")
    assert "one block" in found[2]
    assert found[3] == f"@@ -8,{len(old) + 6} +8,{len(new) + 6} @@"
    assert found[4:7] == [" same 7", " same 8", " same 9"]
    assert found[7:-3] == [f"-{line}" for line in old] + [f"+{line}" for line in new]
    assert found[-3:] == [" same 0", " same 1", " same 2"]


def test_one_block_says_so_also_when_lines_were_only_added() -> None:
    old = _many_short_lines(1)
    middle = len(old) // 2
    new = [*old[:middle], "a new line", *old[middle:]]
    found = diff_text("\n".join(old), "\n".join(new), "a", "b").splitlines()
    assert found[2].startswith("\\ ")
    assert [line for line in found[4:] if line[0] != " "] == ["+a new line"]
    assert diff_text("\n".join(old), "\n".join(old), "a", "b") == ""
