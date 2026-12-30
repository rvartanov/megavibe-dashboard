"""Files with a task (ADR 0020): the board decides who reads, adds and removes them."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from files_help import FILES, MVD, Person, call, someone, upload

from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.files import check_ids
from mvd.tasks import BOARD_MANAGE, CREATE, READ, UPDATE

API = "/api/tasks"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    key = tmp_path / "files-master"
    key.write_bytes(bytes(range(32)))
    key.chmod(0o600)
    built = build_core(tmp_path / "data", origins=[MVD], environ={"MVD_FILES_KEY_FILE": str(key)})
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as c:
        yield c


def _task(client: TestClient, who: Person, **body: Any) -> Any:
    return client.post(f"{API}/tasks", json={"title": "Fix it", **body}, headers=who[1])


def _files(client: TestClient, who: Person, task_id: str) -> list[dict[str, Any]]:
    answer = client.get(f"{API}/tasks/{task_id}", headers=who[1])
    assert answer.status_code == 200
    found: list[dict[str, Any]] = answer.json()["files"]
    return found


def test_a_task_is_made_with_files_and_gets_more(core: Core, client: TestClient) -> None:
    anna = someone(core, "anna", READ, CREATE, UPDATE)
    first, second = upload(client, anna), upload(client, anna)
    made = _task(client, anna, files=[first["id"]])
    assert made.status_code == 201
    task_id = made.json()["task"]["id"]
    assert _files(client, anna, task_id) == [{**first, "mine": True, "can_remove": True}]
    more = client.post(
        f"{API}/tasks/{task_id}/files", json={"files": [second["id"]]}, headers=anna[1]
    )
    assert more.status_code == 200
    assert [f["id"] for f in more.json()["files"]] == [first["id"], second["id"]]
    assert more.json()["files"] == _files(client, anna, task_id)
    entry = next(e for e in core.audit.recent(5) if e.action == UPDATE)
    assert second["id"] in entry.target


def test_adding_takes_the_right_to_change_the_task(core: Core, client: TestClient) -> None:
    anna = someone(core, "anna", READ, CREATE, UPDATE)
    maker = someone(core, "maker", READ, CREATE)
    task_id = _task(client, anna).json()["task"]["id"]
    file_id = upload(client, maker)["id"]
    path = f"{API}/tasks/{task_id}/files"
    assert client.post(path, json={"files": [file_id]}, headers=maker[1]).status_code == 403
    # And a file of somebody else goes nowhere.
    answer = client.post(path, json={"files": [file_id]}, headers=anna[1])
    assert (answer.status_code, answer.json()["detail"]["code"]) == (400, "gone")
    assert _task(client, anna, files=[file_id]).status_code == 400
    assert len(client.get(f"{API}/tasks", headers=anna[1]).json()["tasks"]) == 1


def test_the_board_decides_who_reads_and_removes(core: Core, client: TestClient) -> None:
    boss = someone(core, "boss", READ, BOARD_MANAGE)
    made = client.post(f"{API}/boards", json={"name": "garden", "title": "Garden"}, headers=boss[1])
    assert made.status_code == 201, made.text
    anna = someone(core, "anna", READ, CREATE, UPDATE)
    outsider = someone(core, "outsider")
    core.permissions.grant(
        outsider[0], by=outsider[0], bootstrap=True, pattern="tasks.*", scope="board:estate"
    )
    file_id = upload(client, anna)["id"]
    task_id = _task(client, anna, board="garden", files=[file_id]).json()["task"]["id"]
    path = f"{FILES}/{file_id}"
    assert client.get(path, headers=boss[1]).content == b"hello"
    for method in ("GET", "DELETE"):
        assert client.request(method, path, headers=outsider[1]).status_code == 404
    editor = someone(core, "editor", READ, UPDATE)
    assert client.delete(path, headers=editor[1]).status_code == 404
    assert client.delete(path, headers=boss[1]).status_code == 200
    assert _files(client, anna, task_id)[0]["removed_by"] == "boss"


def test_a_file_does_not_follow_a_task_to_another_board(
    core: Core, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task moves after the right was judged and before the file is attached."""
    boss = someone(core, "boss", "tasks.*")
    for board in ("open", "closed"):
        made = {"name": board, "title": board}
        assert client.post("/api/tasks/boards", json=made, headers=boss[1]).status_code == 201
    helper = someone(core, "helper")
    for action in (READ, UPDATE):
        core.permissions.grant(
            helper[0], by=boss[0], bootstrap=True, pattern=action, scope="board:open"
        )
    body = {"title": "x", "board": "open"}
    task = client.post("/api/tasks/tasks", json=body, headers=boss[1]).json()["task"]
    path = f"/api/tasks/tasks/{task['id']}"
    file = upload(client, helper)
    real = check_ids

    def meanwhile(ids: object) -> Any:
        monkeypatch.setattr("mvd.tasks.check_ids", real)
        change = {"version": task["version"], "board": "closed"}
        assert client.patch(path, json=change, headers=boss[1]).status_code == 200
        return real(ids)

    monkeypatch.setattr("mvd.tasks.check_ids", meanwhile)
    answer = client.post(f"{path}/files", json={"files": [file["id"]]}, headers=helper[1])
    assert answer.status_code == 409, answer.text
    assert client.get(path, headers=boss[1]).json()["files"] == []


def test_an_agent_adds_files_to_a_task(core: Core, client: TestClient) -> None:
    agent = someone(core, "agent-a", READ, CREATE, UPDATE)
    file_id = upload(client, agent)["id"]
    more = upload(client, agent)["id"]
    made = call(core, agent, "task_create", title="Look", files=[file_id])
    task_id = made.structured_content["task"]["id"]
    done = call(core, agent, "task_add_files", id=task_id, files=[more])
    assert [f["id"] for f in done.structured_content["files"]] == [file_id, more]
    got = call(core, agent, "task_get", id=task_id).structured_content
    assert [f["id"] for f in got["files"]] == [file_id, more]
    assert call(core, agent, "task_add_files", id=task_id, files=[more]).is_error


def test_a_task_takes_as_many_files_as_the_setting_allows(core: Core, client: TestClient) -> None:
    core.settings.save("core.files.per_thing", 50, "test")
    who = someone(core, "many", CREATE, READ, UPDATE)
    ids = [upload(client, who, b"%d" % n)["id"] for n in range(50)]
    made = _task(client, who, title="First", files=ids[:30])
    assert made.status_code == 201, made.text
    task_id = made.json()["task"]["id"]
    more = client.post(f"{API}/tasks/{task_id}/files", json={"files": ids[30:]}, headers=who[1])
    assert more.status_code in (200, 201), more.text
    assert len(_files(client, who, task_id)) == 50
