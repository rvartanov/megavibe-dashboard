"""Display names of agents and roles (ADR 0003 decision 20). Synthetic names only."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import mvd.ui
from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import IdentityError, Kind, Principal, clean_display_name
from mvd.core.roles import RoleError

NODE = shutil.which("node")
ACTOR = Path(mvd.ui.__file__).parent / "static" / "actor.js"
EN = Path(mvd.ui.__file__).parents[1] / "core" / "i18n" / "en.json"


@pytest.fixture
def core(tmp_path: Path) -> Core:
    return build_core(tmp_path)


@pytest.fixture
def admin(core: Core) -> Principal:
    person = core.identities.add("person-a", Kind.PERSON)
    core.permissions.grant(person, by=person, role="admin", bootstrap=True)
    for action in ("core.role.manage", "core.grant.manage"):
        core.permissions.grant(person, by=person, pattern=action, bootstrap=True)
    return person


@pytest.mark.parametrize(
    ("text", "shown"),
    [("  Agent   A ", "Agent A"), ("Financiën & Co.", "Financiën & Co."), ("", None), (None, None)],
)
def test_what_a_display_name_becomes(text: str | None, shown: str | None) -> None:
    assert clean_display_name(text) == shown


@pytest.mark.parametrize(
    "text",
    [
        *("x" * 49, "a\u202eb", "a\u200bb", "<b>", "role:x", "-a", "a=b", "a_b", "a, b"),
        # Invisible, blank or another script's letter in place of a Latin one.
        *("robin\u034f", "robin\ufe0f", "robin\u3164", "ro\u115fbin", "r\u043ebin"),
        *("rob\u0131n", "\u0251gent", "a\u01c0ice"),
        # What the pages say for someone else.
        *("MVD itself", "mvd  zelf", "Me", "Niemand", "person-a (role admin)", "Role finance"),
        *("Role-finance", "MVD itseIf", "Iemand", "N0body"),
    ],
)
def test_what_is_no_display_name(text: str) -> None:
    with pytest.raises(IdentityError):
        clean_display_name(text)


def test_an_agent_is_never_shown_as_someone_else(core: Core, admin: Principal) -> None:
    ids = core.identities
    one, two = ids.add("agent-a", Kind.AGENT), ids.add("agent-b", Kind.AGENT)
    # Its own name in another shape is fine.
    assert ids.set_display_name(one.id, "Agent-A") == "Agent-A"
    assert ids.set_display_name(one.id, "Helper") == "Helper"
    for taken in ("Person-A", "AGENT-A", "Agent A", "helper", "Hélper.", "HeIper", "Person A"):
        with pytest.raises(IdentityError, match="in use"):
            ids.set_display_name(two.id, taken)
    # Nor does anyone new get a name that is shown for another.
    with pytest.raises(IdentityError, match="in use"):
        ids.add("helper", Kind.PERSON)
    machine = ids.add("machine.server-a", Kind.AGENT)
    for no_agent in (admin, machine):
        with pytest.raises(IdentityError, match="only an agent"):
            ids.set_display_name(no_agent.id, "Boss")
    assert ids.display_names() == {one.id: "Helper"}
    assert ids.set_display_name(one.id, "") is None
    assert ids.display_names() == {}
    assert ids.by_name("agent-a") == one


def test_a_role_is_never_shown_as_another(core: Core, admin: Principal) -> None:
    roles = core.roles
    one, two = roles.create_role("job-a", by=admin), roles.create_role("job-b", by=admin)
    roles.describe_role(one.id, by=admin, name="job-a", alias="helper", description="")
    assert roles.set_display_name(one.id, "Finance", by=admin).display_name == "Finance"
    for taken in ("JOB-A", "Helper", "finance", "Person A"):
        with pytest.raises(RoleError, match="in use"):
            roles.set_display_name(two.id, taken, by=admin)
    with pytest.raises(RoleError, match="in use"):
        roles.create_role("finance", by=admin)
    with pytest.raises(RoleError, match="in use"):
        roles.describe_role(two.id, by=admin, name="job-b", alias="finance", description="")
    # A new person does not get a name that a role is shown under.
    with pytest.raises(IdentityError, match="in use"):
        core.identities.add("finance", Kind.PERSON)
    # Nothing finds a role by it, and a rename keeps it.
    assert roles.role_by_name("Finance") is None
    renamed = roles.describe_role(one.id, by=admin, name="job-c", alias=None, description="")
    assert renamed.display_name == "Finance"
    assert roles.role(one.id) == renamed
    with pytest.raises(RoleError):
        roles.set_display_name(two.id, "<b>", by=admin)


def test_whoever_fills_a_role_does_not_name_it(core: Core, admin: Principal) -> None:
    role = core.roles.create_role("role-a", by=admin)
    person = core.identities.add("person-b", Kind.PERSON)
    core.permissions.grant(person, by=admin, role="admin")
    core.roles.assign(role.id, by=admin, principal=person)
    with pytest.raises(RoleError, match="fill"):
        core.roles.set_display_name(role.id, "Boss", by=person)


def test_the_api_names_only_for_who_may_read_and_the_record_keeps_the_name(
    core: Core, admin: Principal
) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    role = core.roles.create_role("role-a", by=admin)
    core.identities.set_display_name(agent.id, "Agent A")
    core.roles.set_display_name(role.id, "Finance", by=admin)
    reader = core.identities.add("person-b", Kind.PERSON)
    with TestClient(create_app(core), base_url="https://testserver") as client:

        def get(who: Principal, path: str) -> object:
            _, token = core.identities.issue_token(who.id, label="test")
            answer = client.get(f"/api/core/{path}", headers={"Authorization": f"Bearer {token}"})
            assert answer.status_code == 200, answer.text
            return answer.json()

        everything = {"agents": {"agent-a": "Agent A"}, "roles": {"role-a": "Finance"}}
        assert get(admin, "display-names") == everything
        assert get(reader, "display-names") == {"agents": {}, "roles": {}}
        core.permissions.grant(reader, by=admin, pattern="core.role.read")
        assert get(reader, "display-names") == {"agents": {}, "roles": everything["roles"]}
        found = get(admin, f"principals/{agent.id}")
        assert isinstance(found, dict)
        assert (found["name"], found["display_name"]) == ("agent-a", "Agent A")
        # A token is no fresh sign-in of a person, so it changes nothing.
        _, token = core.identities.issue_token(admin.id, label="test")
        for path in (f"principals/{agent.id}", f"estate/roles/{role.id}"):
            answer = client.put(
                f"/api/core/{path}/display-name",
                json={"display_name": "Other"},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert answer.status_code == 403, answer.text
    assert core.identities.display_names() == {agent.id: "Agent A"}


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_a_page_reads_an_actor_by_its_display_names() -> None:
    names = {"agents": {"agent-a": "Agent A"}, "roles": {"role-a": "Finance"}}
    actors = {
        "role:role-a via agent:agent-a with role:role-b": "Agent A (role Finance, role-b)",
        "agent:agent-a": "Agent A",
        "role:role-a via agent:agent-a on behalf of person:person-a": None,
        "agent:constructor": "constructor",
    }
    texts = {k: v for k, v in json.loads(EN.read_text("utf-8")).items() if k.startswith("actor.")}
    script = f"""
      import {{ actorName, loadDisplayNames }} from {json.dumps(ACTOR.as_uri())};
      const texts = {json.dumps(texts)};
      const t = (key, vars = {{}}) => texts[key].replace(/\\{{(\\w+)\\}}/g, (_, n) => vars[n]);
      const read = () => {json.dumps(list(actors))}.map((a) => actorName({{ t }}, a));
      await loadDisplayNames(async () => ({json.dumps(names)}));
      const shown = read();
      await loadDisplayNames(async () => {{ throw new Error("403"); }});
      console.log(JSON.stringify([shown, read()]));
    """
    done = subprocess.run(
        [str(NODE), "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    shown, without = json.loads(done.stdout)
    for actor, text, plain in zip(actors, shown, without, strict=True):
        assert text == (actors[actor] or text)
        assert "Agent A" not in plain
    assert "Agent A (role Finance)" in shown[2]
