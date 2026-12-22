"""An MVD with made-up data on this machine, for ``walk.mjs``: every page opened in a browser.

    uv run --frozen python tools/pages/serve.py DIR PORT

Writes ``DIR/state.json``, the browser state of a person signed in as with a passkey, and then
serves until it is stopped. DIR must be new or empty. Never run it on real data.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

REGISTRY = """
[[system]]
id = "server-a"
kind = "machine"
name = "Server A"

[[system]]
id = "web-app"
kind = "service"
name = "Example web app"
parent = "server-a"

[[check]]
id = "web-app.backup"
system = "web-app"
type = "push"
interval_seconds = 3600

[[check]]
id = "web-app.job"
system = "web-app"
type = "push"
interval_seconds = 3600

[[check]]
id = "server-a.load"
system = "server-a"
type = "load"
via = "server-a"
interval_seconds = 3600

[[check]]
id = "server-a.disk"
system = "server-a"
type = "disk"
via = "server-a"
interval_seconds = 3600
"""


def _prepare(folder: Path) -> None:
    """The settings of the server, before MVD is loaded: it reads them from the environment."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise SystemExit(f"{folder} is not empty")
    (folder / "vault").mkdir(mode=0o700)
    store = folder / "vault" / "store.sqlite3"
    shutil.copyfile(ROOT / "tests/fixtures/security/ss-vault-v3.sqlite3", store)
    store.chmod(0o600)
    key = folder / "vault.key"
    key.write_bytes(bytes(range(32)))  # the counting key of the test vault
    key.chmod(0o600)
    (folder / "monitoring.toml").write_text(REGISTRY, encoding="utf-8")
    for name in [n for n in os.environ if n.startswith("MVD_")]:
        del os.environ[name]
    voice = folder / "voice.key"
    voice.write_text("made-up-key", encoding="utf-8")
    voice.chmod(0o600)
    os.environ["MVD_AI_VOICE_OPENAI_KEY_FILE"] = str(voice)
    os.environ["MVD_AI_VOICE_ELEVENLABS_KEY_FILE"] = str(voice)
    os.environ["MVD_VAULT_DIR"] = str(folder / "vault")
    os.environ["MVD_VAULT_KEY_FILE"] = str(key)
    os.environ["MVD_MONITORING_REGISTRY"] = str(folder / "monitoring.toml")


class Seed:
    """Fills MVD through its own API, so the data is what the pages really get."""

    def __init__(self, core: Any, client: Any) -> None:
        self.core = core
        self.client = client
        self.now = datetime.now(UTC)

    def call(self, headers: dict[str, str], method: str, path: str, body: Any = None) -> Any:
        answer = self.client.request(method, f"/api/{path}", json=body, headers=headers)
        if answer.status_code >= 400:
            raise SystemExit(f"{method} {path}: {answer.status_code} {answer.text}")
        return answer.json() if answer.content else None

    def tool(self, headers: dict[str, str], name: str, arguments: dict[str, Any]) -> None:
        call = {"name": name, "arguments": arguments}
        answer = self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call},
            headers={**headers, "Accept": "application/json, text/event-stream"},
        )
        if answer.status_code >= 400 or answer.json()["result"].get("isError"):
            raise SystemExit(f"{name}: {answer.status_code} {answer.text}")

    def at(self, **ahead: float) -> str:
        return (self.now + timedelta(**ahead)).isoformat()

    def fill(self, me: dict[str, str]) -> None:
        from mvd.core.identity import Kind

        admin = self.core.identities.by_name("robin")
        roles = {}
        for preset, name in (("concierge", "concierge"), (None, "writer")):
            body = {"name": name, **({"preset": preset} if preset else {})}
            roles[name] = self.call(me, "POST", "core/estate/roles", body)["id"]
        for template in ("docs-editor", "conversation-lead"):
            self.call(me, "POST", f"core/estate/roles/{roles['writer']}/grants", {"role": template})
        agents = {}
        for role, agent in (("concierge", "assistant-a"), ("writer", "assistant-b")):
            made = self.core.roles.connect(roles[role], agent, by=admin, days=30)
            agents[agent] = {"Authorization": f"Bearer {made[-1]}"}
        self.core.identities.add("sam", Kind.PERSON)

        # On, so the pages show the buttons; ``voice.mjs`` answers in place of the providers.
        self.core.settings.save("ai.voice.listen", "openai", "person:robin")
        self.core.settings.save("ai.voice.elevenlabs_voice", "madeUpVoice0001", "person:robin")
        self.core.settings.save("ai.voice.aloud", "elevenlabs", "person:robin")
        self.machine(me)
        self.wiki_and_talk(me, agents["assistant-a"], agents["assistant-b"])
        for title, more in (("Look at the backup", {"due": self.at(days=-2)[:10]}), ("Plan", {})):
            self.call(me, "POST", "tasks/tasks", {"title": title, **more})
        service = {"name": "photos", "redirect_uris": ["https://photos.example.test/callback"]}
        self.call(me, "POST", "core/services", service)

    def machine(self, me: dict[str, str]) -> None:
        self.call(me, "POST", "monitoring/registry/import")
        self.call(me, "POST", "system/machines", {"name": "server-b"})
        code = self.call(me, "POST", "system/machines", {"name": "server-a"})["code"]
        enrol = {"machine": "server-a", "code": code, "version": "0.1"}
        token = self.call({}, "POST", "system/agent/enrol", enrol)["token"]
        agent = {"Authorization": f"Bearer {token}"}
        site = {"managed": False, "upstreams": ["127.0.0.1:8080"]}
        report = {
            "version": "0.1",
            "caddy": {"version": "v2.11", "sites": [{"host": "app.example.test", **site}]},
            "certificates": [
                {"host": "app.example.test", "issuer": "Example CA", "not_after": self.at(days=9)}
            ],
            "tailscale": [{"port": 443, "target": "127.0.0.1:8080"}],
            "listeners": [],
            "inventory": {
                "services": [{"name": "web.service", "state": "active"}],
                "timers": [],
                "containers": None,
                "apps": [{"name": "app-a", "version": "1.0"}],
            },
        }
        self.call(agent, "POST", "system/agent/report", report)
        report["inventory"]["services"].append({"name": "new.service", "state": "failed"})  # type: ignore[index]
        self.call(agent, "POST", "system/agent/report", report)
        results = [
            {"check": f"server-a.{name}", "status": status, "summary_en": en, "summary_nl": nl}
            | {"metrics": {"used_percent": 42.0}}
            for name, status, en, nl in (
                ("load", "healthy", "Quiet", "Rustig"),
                ("disk", "failed", "Full", "Vol"),
            )
        ]
        self.call(agent, "POST", "system/agent/checks", {"results": results})
        for name, status in (("backup", "healthy"), ("job", "failed")):
            seen = {
                "schema_version": 2,
                "resource_id": "web-app",
                "source": "script",
                "fresh_for_seconds": 7200,
                "status": status,
                "summary": {"en": f"It is {status}", "nl": f"Het is {status}"},
                "observed_at": self.at(),
            }
            self.call(me, "POST", f"monitoring/checks/web-app.{name}/observations", seen)

    def wiki_and_talk(
        self, me: dict[str, str], keeper: dict[str, str], writer: dict[str, str]
    ) -> None:
        for path, body in (("home", "# Home\n\nSee [photos](services/photos).\n"),):
            self.call(me, "PUT", "docs/page", {"path": path, "body": body, "reason": "first"})
        page = {"path": "services/photos", "body": "# Photos\n\nOn server-a.\n", "reason": "first"}
        self.call(writer, "PUT", "docs/page", page)
        thread = self.call(me, "POST", "concierge/threads", {"text": "Which certificates end?"})
        answer = {"text": "Only app.example.test, in nine days."}
        self.call(keeper, "POST", f"concierge/threads/{thread['thread']['id']}/messages", answer)
        talk = {"title": "Moving the photos", "members": ["assistant-a", "assistant-b"]}
        made = self.call(me, "POST", "communication/conversations", talk)["conversation"]["id"]
        task = {"text": "Can you update the page?", "kind": "task", "assignee": "assistant-b"}
        self.call(me, "POST", f"communication/conversations/{made}/messages", task)
        ask = {"conversation": made, "person": "robin", "summary": "Publish the new page"}
        ask |= {"action": "Put services/photos on the site.", "kind": "publish"}
        self.tool(writer, "request_create", ask)


def main(folder: Path, port: int) -> None:
    _prepare(folder)
    import uvicorn
    from fastapi.testclient import TestClient
    from strong import strong_headers

    from mvd.app import build_core, create_app
    from mvd.cli import _risky
    from mvd.core.identity import Kind

    core = build_core(folder / "data")
    admin = core.identities.add("robin", Kind.PERSON)
    # As ``mvd init`` does: the template, and every risky action by its own name.
    core.permissions.grant(admin, by=admin, role="admin", bootstrap=True)
    for name in _risky(core):
        core.permissions.grant(admin, by=admin, pattern=name, bootstrap=True)
    me = strong_headers(core, core.identities.issue_token(admin.id, "pages")[1])
    with TestClient(create_app(core)) as client:
        Seed(core, client).fill(me)
    name, value = me["Cookie"].split("=", 1)
    cookie = {"name": name, "value": value, "domain": "localhost", "path": "/", "expires": -1}
    cookie |= {"httpOnly": True, "secure": True, "sameSite": "Lax"}
    state = folder / "state.json"
    state.write_text(json.dumps({"cookies": [cookie], "origins": []}), encoding="utf-8")
    uvicorn.run(create_app(core), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]))
