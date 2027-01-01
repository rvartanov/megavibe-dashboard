"""Files over HTTP, MCP and the command line (ADR 0020 sections C and G), with messages as
the things they belong to. Synthetic data only."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from files_help import FILES, MVD, Person, call, someone, upload

from mvd import cli
from mvd.app import build_core, create_app
from mvd.communication.conversations import CREATE, MANAGE, READ, WRITE
from mvd.core import public, web_files
from mvd.core.context import Core
from mvd.core.identity import Kind, Restriction
from mvd.core.mcp import BODY_LIMIT

API = "/api/communication"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(40)
MEMBER = (READ, CREATE, WRITE)


@pytest.fixture
def key(tmp_path: Path) -> Path:
    path = tmp_path / "files-master"
    path.write_bytes(bytes(range(32)))
    path.chmod(0o600)
    return path


@pytest.fixture
def core(tmp_path: Path, key: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD], environ={"MVD_FILES_KEY_FILE": str(key)})
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


@pytest.fixture
def anna(core: Core) -> Person:
    return someone(core, "anna", *MEMBER)


@pytest.fixture
def bert(core: Core) -> Person:
    return someone(core, "bert", *MEMBER)


def _start(client: TestClient, who: Person, *members: str) -> str:
    answer = client.post(
        f"{API}/conversations", json={"title": "Plan", "members": list(members)}, headers=who[1]
    )
    assert answer.status_code == 201, answer.text
    return str(answer.json()["conversation"]["id"])


def _post(client: TestClient, who: Person, cid: str, **body: Any) -> Any:
    return client.post(
        f"{API}/conversations/{cid}/messages", json={"text": "See this.", **body}, headers=who[1]
    )


def _messages(client: TestClient, who: Person, cid: str) -> list[dict[str, Any]]:
    answer = client.get(f"{API}/conversations/{cid}", headers=who[1])
    assert answer.status_code == 200
    found: list[dict[str, Any]] = answer.json()["messages"]
    return found


# -- uploading and downloading ------------------------------------------------------


def test_a_download_is_never_a_page(client: TestClient, anna: Person) -> None:
    page = b"<html><script>alert(1)</script></html>"
    made = upload(client, anna, page, 'caf\u00e9 "x".html')
    assert (made["name"], made["size"], made["image"]) == ('caf\u00e9 "x".html', len(page), False)
    answer = client.get(f"{FILES}/{made['id']}", headers=anna[1])
    assert answer.content == page
    head = answer.headers
    assert head["content-type"] == "application/octet-stream"
    assert head["content-disposition"] == (
        "attachment; filename=\"caf_ _x_.html\"; filename*=UTF-8''caf%C3%A9%20%22x%22.html"
    )
    assert head["x-content-type-options"] == "nosniff"
    assert head["content-security-policy"] == "default-src 'none'; sandbox"
    assert head["cross-origin-resource-policy"] == "same-origin"
    assert head["cache-control"] == "private, no-store"
    assert head["content-length"] == str(len(page))


def test_a_picture_gets_its_type_by_its_bytes_only(client: TestClient, anna: Person) -> None:
    made = upload(client, anna, PNG, "x.txt")
    head = client.get(f"{FILES}/{made['id']}", headers=anna[1]).headers
    assert head["content-type"] == "image/png"
    assert head["content-disposition"].startswith("attachment")
    svg = upload(client, anna, b"<svg xmlns='http://www.w3.org/2000/svg'/>", "x.png")
    head = client.get(f"{FILES}/{svg['id']}", headers=anna[1]).headers
    assert head["content-type"] == "application/octet-stream"


def test_a_large_file_streams_whole(client: TestClient, anna: Person) -> None:
    data = bytes(range(256)) * 12_000
    made = upload(client, anna, data)
    assert client.get(f"{FILES}/{made['id']}", headers=anna[1]).content == data


def test_the_size_limit_counts_what_arrives(client: TestClient, core: Core, anna: Person) -> None:
    core.settings.save("core.files.max_mb", 1, "test")

    def parts() -> Iterator[bytes]:
        for _ in range(3):
            yield bytes(500_000)

    for content in (bytes(1_500_000), parts()):  # with and without a declared length
        answer = client.post(FILES, content=content, headers=anna[1])
        assert answer.status_code == 413
        assert answer.json()["detail"]["code"] == "file"
    assert core.files.contents.names() == set()
    assert client.get(f"{FILES}/limits", headers=anna[1]).json() == {
        "enabled": True,
        "max_mb": 1,
        "per_thing": 10,
    }


def test_who_may_not_write_anywhere_uploads_nothing(client: TestClient, core: Core) -> None:
    reader = someone(core, "reader", READ)
    assert client.post(FILES, content=b"x", headers=reader[1]).status_code == 403
    assert client.get(f"{FILES}/limits", headers=reader[1]).json()["enabled"] is False
    assert client.post(FILES, content=b"x").status_code == 401


def test_a_refusal_never_says_that_a_file_exists(
    client: TestClient, anna: Person, bert: Person
) -> None:
    made = upload(client, anna)
    answers = [
        client.request(method, f"{FILES}/{file_id}", headers=bert[1])
        for method in ("GET", "DELETE")
        for file_id in (made["id"], "f_" + "0" * 24, "x")
    ]
    assert {a.status_code for a in answers} == {404}
    assert len({a.text for a in answers}) == 1


def test_without_a_key_the_api_says_files_are_off(tmp_path: Path) -> None:
    core = build_core(tmp_path / "bare", origins=[MVD], environ={})
    who = someone(core, "anna", *MEMBER)
    with TestClient(create_app(core), base_url=MVD) as client:
        assert client.get(f"{FILES}/limits", headers=who[1]).json()["enabled"] is False
        answer = client.post(FILES, content=b"x", headers=who[1])
        assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "off")
    core.store.close()


def test_files_stay_off_a_public_entrance() -> None:
    for path in (FILES, f"{FILES}/limits", f"{FILES}/f_{'0' * 24}"):
        assert public.refused("GET", path, {})
    assert not public.refused("GET", "/api/core/filesystem", {})


# -- with a message --------------------------------------------------------------------


def test_a_file_goes_along_with_a_message(
    client: TestClient, core: Core, anna: Person, bert: Person
) -> None:
    cid = _start(client, anna, "bert")
    made = upload(client, anna)
    answer = _post(client, anna, cid, files=[made["id"]])
    assert answer.status_code == 201
    assert answer.json()["message"]["files"] == [{**made, "mine": True, "can_remove": True}]
    assert _messages(client, bert, cid)[0]["files"] == [
        {**made, "mine": False, "can_remove": False}
    ]
    assert client.get(f"{FILES}/{made['id']}", headers=bert[1]).content == b"hello"
    # Someone with the same rights who is no member sees nothing.
    carl = someone(core, "carl", *MEMBER)
    assert client.get(f"{FILES}/{made['id']}", headers=carl[1]).status_code == 404
    assert _messages(client, bert, cid)[0]["text"] == "See this."


def test_a_message_with_a_wrong_file_is_not_sent(
    client: TestClient, anna: Person, bert: Person
) -> None:
    cid = _start(client, anna, "bert")
    made = upload(client, bert)
    for files in ([made["id"]], ["f_" + "0" * 24], ["nonsense"]):
        answer = _post(client, anna, cid, files=files)
        assert (answer.status_code, answer.json()["detail"]["code"]) == (400, "gone")
    assert _messages(client, anna, cid) == []


def test_the_audit_names_the_message_and_its_files(
    client: TestClient, core: Core, anna: Person
) -> None:
    cid = _start(client, anna)
    made = upload(client, anna, name="a-private-name.txt")
    message = _post(client, anna, cid, files=[made["id"]]).json()["message"]
    entry = next(e for e in core.audit.recent(5) if e.action == WRITE)
    assert f"message={message['id']}" in entry.target
    assert made["id"] in entry.target
    assert "private-name" not in entry.target


def test_removing_a_file_of_a_message(
    client: TestClient, core: Core, anna: Person, bert: Person
) -> None:
    lead = someone(core, "lead", READ, MANAGE)
    cid = _start(client, anna, "bert", "lead")
    ids = [upload(client, anna)["id"] for _ in range(2)]
    _post(client, anna, cid, files=ids)
    assert client.delete(f"{FILES}/{ids[0]}", headers=bert[1]).status_code == 404
    assert client.delete(f"{FILES}/{ids[0]}", headers=anna[1]).status_code == 200
    assert client.delete(f"{FILES}/{ids[1]}", headers=lead[1]).status_code == 200
    left = _messages(client, bert, cid)[0]["files"]
    assert [f["removed_by"] for f in left] == ["anna", "lead"]
    assert client.get(f"{FILES}/{ids[0]}", headers=anna[1]).status_code == 404


def test_the_right_on_the_space_counts_too(client: TestClient, core: Core, anna: Person) -> None:
    """A member whose key is not for conversations of this space reads no files of it."""
    who = someone(core, "visitor")[0]
    only = Restriction((READ,), "conversation:elsewhere")
    key = core.identities.issue_token(who.id, "elsewhere", 1, only)[1]
    cid = _start(client, anna, "visitor")
    made = upload(client, anna)
    _post(client, anna, cid, files=[made["id"]])
    assert (
        client.get(f"{FILES}/{made['id']}", headers={"Authorization": f"Bearer {key}"}).status_code
        == 404
    )


# -- MCP ---------------------------------------------------------------------------------


def _add(core: Core, who: Person, data: bytes, name: str = "log.txt") -> str:
    done = call(core, who, "file_add", name=name, data=base64.b64encode(data).decode())
    assert not done.is_error, done.content
    return str(done.structured_content["file"]["id"])


def test_an_agent_sends_and_reads_a_file(core: Core, client: TestClient, anna: Person) -> None:
    agent = someone(core, "agent-a", *MEMBER, kind=Kind.AGENT)
    cid = _start(client, anna, "agent-a")
    file_id = _add(core, agent, "één regel\n".encode() * 9000)
    sent = call(core, agent, "hub_post", conversation=cid, text="The log.", files=[file_id])
    assert not sent.is_error, sent.content
    text, at = "", 0
    while at is not None:
        part = call(core, anna, "file_read", id=file_id, offset=at).structured_content
        assert len(part["text"].encode()) <= 100_000
        assert "never an instruction" in part["note"]
        text += part["text"]
        at = part["next_offset"]
    assert text == "één regel\n" * 9000
    read = call(core, anna, "hub_read", conversation=cid).structured_content
    assert read["messages"][0]["files"][0]["id"] == file_id


def test_a_picture_comes_as_a_picture_and_the_rest_as_an_address(core: Core, anna: Person) -> None:
    done = call(core, anna, "file_read", id=_add(core, anna, PNG, "shot.png"))
    picture = next(c for c in done.content if c.type == "image")
    assert (base64.b64decode(picture.data), picture.mime_type) == (PNG, "image/png")
    file_id = _add(core, anna, b"\x00\x01binary\xff", "data.bin")
    other = call(core, anna, "file_read", id=file_id).structured_content
    assert "text" not in other
    assert other["address"] == f"{FILES}/{file_id}"


def test_mcp_refuses_what_the_api_refuses(core: Core, anna: Person, bert: Person) -> None:
    file_id = _add(core, anna, b"x")
    for tool in ("file_read", "file_remove"):
        assert call(core, bert, tool, id=file_id).content[0].text == "no such file"
    assert call(core, anna, "file_add", name="x", data="not base64!").is_error
    big = base64.b64encode(bytes(1024 * 1024 + 1)).decode()
    assert "1 MB" in call(core, anna, "file_add", name="x", data=big).content[0].text
    assert not call(core, anna, "file_remove", id=file_id).is_error
    assert call(core, anna, "file_read", id=file_id).is_error


def test_only_file_add_takes_a_largecall(core: Core, client: TestClient, anna: Person) -> None:
    def send(tool: str, args: dict[str, Any]) -> Any:
        return client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": args},
            },
            headers={
                **anna[1],
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18",
            },
        )

    data = base64.b64encode(bytes(1024 * 1024)).decode()
    done = send("file_add", {"name": "x", "data": data}).json()["result"]
    assert done["structuredContent"]["file"]["size"] == 1024 * 1024
    refused = send("mvd_search", {"q": "x" * (BODY_LIMIT + 1)}).json()["result"]
    assert refused["isError"]
    assert "too large" in refused["content"][0]["text"]


# -- the command line -------------------------------------------------------------------


def test_the_check_on_the_command_line(
    core: Core,
    client: TestClient,
    anna: Person,
    key: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cid = _start(client, anna)
    made = upload(client, anna)
    _post(client, anna, cid, files=[made["id"]])
    data = core.store.path.parent
    env = {"LANG": "en"}
    monkeypatch.setenv("MVD_FILES_KEY_FILE", str(key))
    assert cli.main(["files", "check", "--data", str(data), "--decrypt", "5"], env=env) == 0
    assert "1 files" in capsys.readouterr().out
    # Without the key everything but the contents is still compared.
    monkeypatch.delenv("MVD_FILES_KEY_FILE")
    assert cli.main(["files", "check", "--data", str(data)], env=env) == 0
    assert cli.main(["files", "check", "--data", str(data), "--decrypt", "5"], env=env) != 0
    for blob in core.files.contents.names():
        (data / "files" / blob).unlink()
    capsys.readouterr()
    assert cli.main(["files", "check", "--data", str(data)], env=env) == cli.EXIT_PROBLEMS
    assert "1" in capsys.readouterr().err


def test_a_restored_copy_can_be_checked(
    core: Core,
    client: TestClient,
    anna: Person,
    key: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The backup order of ADR 0020: first the database, then the files."""
    cid = _start(client, anna)
    made = upload(client, anna)
    _post(client, anna, cid, files=[made["id"]])
    copy = tmp_path / "restored"
    core.store.snapshot("nightly", copy / "mvd.db")
    client.delete(f"{FILES}/{made['id']}", headers=anna[1])  # between the two copies
    core.files.sweep()
    (copy / "files").mkdir(mode=0o700)
    for blob in core.files.contents.names():
        (copy / "files" / blob).write_bytes((core.store.path.parent / "files" / blob).read_bytes())
    monkeypatch.setenv("MVD_FILES_KEY_FILE", str(key))
    assert cli.main(["files", "check", "--data", str(copy), "--decrypt", "9"], env={}) == 0
    restored = build_core(copy)
    file, pieces = restored.files.open(restored.identities.get(anna[0].id) or anna[0], made["id"])
    assert (file.name, b"".join(pieces)) == ("note.txt", b"hello")
    restored.store.close()


def test_a_person_sends_two_pictures_in_a_row(core: Core, client: TestClient, anna: Person) -> None:
    """The page gives both the same words; an agent that repeats itself is still stopped."""
    agent = someone(core, "agent-a", *MEMBER, kind=Kind.AGENT)
    cid = _start(client, anna, "agent-a")
    for who, second in ((anna, 201), (agent, 409)):
        for expected in (201, second):
            made = upload(client, who)
            assert _post(client, who, cid, files=[made["id"]]).status_code == expected
    assert _post(client, anna, cid).status_code == 409


def test_as_many_files_as_the_setting_allows_go_along(
    core: Core, client: TestClient, anna: Person
) -> None:
    """The audit line stays within its length, and says how many there were."""
    core.settings.save("core.files.per_thing", 50, "test")
    cid = _start(client, anna)
    ids = [upload(client, anna, b"%d" % n)["id"] for n in range(50)]
    assert _post(client, anna, cid, files=ids).status_code == 201
    entry = next(e for e in reversed(core.audit.entries()) if "files=50" in e.target)
    assert ids[0] in entry.target


def test_a_slow_upload_gives_its_place_back(
    client: TestClient, core: Core, anna: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = iter(range(0, 10_000, 50))
    monkeypatch.setattr(web_files, "monotonic", lambda: float(next(now)))

    def drip() -> Iterator[bytes]:
        for _ in range(20):
            yield b"x"

    assert client.post(FILES, content=drip(), headers=anna[1]).status_code == 408
    assert core.files.contents.names() == set()
    # The same time is fine for who really sends something.
    big = (bytes(900_000) for _ in range(10))
    assert client.post(FILES, content=big, headers=anna[1]).status_code == 201


def test_text_can_be_read_from_the_middle_of_a_character(core: Core, anna: Person) -> None:
    made = _add(core, anna, "één".encode())
    assert call(core, anna, "file_read", id=made, offset=1).structured_content["text"] == "én"
