"""The log says in words what an entry is about; the exact text stays (#216)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import mvd.ui
from mvd.app import build_core, create_app
from mvd.core.identity import Kind

NODE = shutil.which("node")
MODULE = Path(mvd.ui.__file__).parent / "static" / "log_about.js"
EN = Path(mvd.ui.__file__).parents[1] / "core" / "i18n" / "en.json"
ROLE = "r_0123456789abcdef"
NAMES = {ROLE: "writer", "p_0123456789abcdef": "robin"}

CASES = [
    (
        f"role:{ROLE} role=docs-editor pattern=None grant=hg_01",
        "Role writer: docs-editor",
    ),
    ("principal:p_0123456789abcdef pattern=docs.* grant=g_0123456789abcdef", "robin: docs.*"),
    ("principal:p_ffffffffffffffff revoked", "Someone"),
    (f"core create name=concierge preset=concierge role={ROLE}", "concierge"),
    ("machine:server-a sites=1 listeners=0 changed=True", "Machine server-a"),
    ("system create machine=server-b", "Machine server-b"),
    ("check:web-app.job status=failed events=0", "Check web-app.job"),
    ("page:services/photos page=services/photos len=23", "Page services/photos"),
    ("board:estate len=18+0 task=T-2", "Task T-2"),
    ("conversation:general/cv_0123456789abcdef kind=task", "A conversation"),
    (
        "conversation:general/cv_0 conversation=cv_0123456789abcdef request=rq_0123456",
        "A request",
    ),
    ("core keys=core.mail.sender,core.mail.smtp_host", "Settings: Mail"),
    ("core key=core.unknown.thing", ""),
    ("concierge thread=th_0123456789abcdef len=36", "A question to the Concierge"),
    ("revoked=0", ""),
    ("core proposal=pr_0123456789abcdef reason='name=All-is-fine'", "A proposal"),
    ('machine:server-a proposal=pr_0123456 reason="it\'s name=fine"', "Machine server-a"),
    ("system create machine=constructor", "Machine constructor"),
    ("something else", "something else"),
    ("", ""),
]


@pytest.mark.skipif(NODE is None, reason="needs node")
def test_targets_in_words(tmp_path: Path) -> None:
    module = tmp_path / "about.mjs"
    module.write_text(MODULE.read_text(encoding="utf-8"), encoding="utf-8")
    script = f"""
      import {{ aboutWords }} from {json.dumps(module.as_uri())};
      import {{ readFileSync }} from "node:fs";
      const texts = JSON.parse(readFileSync({json.dumps(str(EN))}, "utf-8"));
      const t = (key, vars = {{}}) =>
        (texts[key] ?? key).replace(/\\{{(\\w+)\\}}/g, (_, n) => vars[n]);
      const cases = {json.dumps([c[0] for c in CASES])};
      console.log(JSON.stringify(cases.map((c) => aboutWords(t, c, {json.dumps(NAMES)}))));
    """
    done = subprocess.run(
        [str(NODE), "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert dict(zip([c[0] for c in CASES], json.loads(done.stdout), strict=True)) == dict(CASES)


def test_the_log_names_the_ids_and_keeps_the_exact_target(tmp_path: Path) -> None:
    core = build_core(tmp_path / "data", environ={})
    who = core.identities.add("admin-a", Kind.PERSON)
    core.permissions.grant(who, by=who, bootstrap=True, role="admin")
    role = core.roles.create_role("writer", by=who)
    target = f"role:{role.id} principal={who.id} group=grp_ffffffffffffffff"
    core.audit.append(who.actor, "core.role.manage", target, "ok")
    headers = {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}
    client = TestClient(create_app(core))
    rows: list[dict[str, Any]] = client.get(
        "/api/core/audit", params={"action": "core.role.manage"}, headers=headers
    ).json()
    assert rows[0]["target"] == target
    assert rows[0]["names"] == {role.id: "writer", who.id: "admin-a"}
    # The filter on who still takes the exact text.
    assert client.get("/api/core/audit", params={"actor": who.actor}, headers=headers).json()
    core.store.close()
