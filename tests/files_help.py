"""What the tests of files share: a server with a key, people with rights, an upload."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi.testclient import TestClient

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.mcp import run_tool, tools_of

MVD = "https://mvd.example.test"
FILES = "/api/core/files"

Person = tuple[Principal, dict[str, str]]


def someone(core: Core, name: str, *actions: str, kind: Kind = Kind.PERSON) -> Person:
    who = core.identities.add(name, kind)
    for action in actions:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who, {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def upload(
    client: TestClient, who: Person, data: bytes = b"hello", name: str = "note.txt"
) -> dict[str, Any]:
    answer = client.post(
        FILES, content=data, headers={**who[1], "MVD-File-Name": quote(name, safe="")}
    )
    assert answer.status_code == 201, answer.text
    made: dict[str, Any] = answer.json()["file"]
    return made


def call(core: Core, who: Person, tool: str, **args: Any) -> Any:
    return run_tool(core, who[0], tools_of(core)[tool], args)
