"""An MVD with made-up data on this machine, for ``walk.mjs``: every page opened in a browser.

    uv run --frozen python tools/pages/serve.py DIR PORT

Writes ``DIR/state.json``, the browser state of a person signed in as with a passkey, and then
serves at https://localhost:PORT until it is stopped. Https with a made-up certificate
(``DIR/cert.pem``), because Safari's engine keeps no secure cookie for a plain address.
``POST /__release/first`` and ``/__release/second`` choose between two releases for
``release.mjs``; until then it is MVD as it stands here. DIR must be new or empty. Never run it
on real data.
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

[[system]]
id = "repo-app"
kind = "external"
name = "Repository app"

[[check]]
id = "repo-app.github"
system = "repo-app"
type = "github"
interval_seconds = 3600
severity = 3
repository = "acme/app"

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

    def tool(self, headers: dict[str, str], name: str, arguments: dict[str, Any]) -> Any:
        call = {"name": name, "arguments": arguments}
        answer = self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call},
            headers={**headers, "Accept": "application/json, text/event-stream"},
        )
        if answer.status_code >= 400 or answer.json()["result"].get("isError"):
            raise SystemExit(f"{name}: {answer.status_code} {answer.text}")
        return answer.json()["result"].get("structuredContent")

    def at(self, **ahead: float) -> str:
        return (self.now + timedelta(**ahead)).isoformat()

    def fill(self, me: dict[str, str]) -> None:
        from mvd.core.identity import Kind

        admin = self.core.identities.by_name("robin")
        writer = self.call(me, "POST", "core/estate/roles", {"name": "writer"})["id"]
        # The role of the Concierge comes with MVD.
        roles = {"concierge": self.core.roles.role_by_name("concierge").id, "writer": writer}
        for template in ("docs-editor", "conversation-lead"):
            self.call(me, "POST", f"core/estate/roles/{roles['writer']}/grants", {"role": template})
        agents = {}
        for role, agent in (("concierge", "assistant-a"), ("writer", "assistant-b")):
            made = self.core.roles.connect(roles[role], agent, by=admin, days=30)
            agents[agent] = {"Authorization": f"Bearer {made[-1]}"}
        # A second connection of the first agent, and a role with an alias.
        first = self.core.identities.by_name("assistant-a")
        connect = self.core.roles.connect
        connect(roles["concierge"], "assistant-a-2", by=admin, days=30, agent=first.id)
        # Paused agents: ``agents.mjs`` removes two of them, the walk sees what is left.
        for old in ("retired-a", "retired-b", "retired-c"):
            made = connect(roles["writer"], old, by=admin, days=30)
            self.core.identities.set_active(made[0].id, False)
        names = {"name": "writer", "alias": "scribe", "description": "Keeps the wiki"}
        self.call(me, "PUT", f"core/estate/roles/{roles['writer']}", names)
        self.core.identities.add("sam", Kind.PERSON)
        # Names for people to read, next to agents and roles without one.
        second = self.core.identities.by_name("assistant-b")
        self.core.identities.set_display_name(second.id, "Assistant B")
        self.core.roles.set_display_name(roles["writer"], "Wiki writer", by=admin)

        # On, so the pages show the buttons; ``voice.mjs`` answers in place of the providers.
        self.core.settings.save("ai.voice.listen", "openai", "person:robin")
        self.core.settings.save("ai.voice.elevenlabs_voice", "madeUpVoice0001", "person:robin")
        self.core.settings.save("ai.voice.aloud", "elevenlabs", "person:robin")
        # The AI at the Concierge: on, but without its key, so nothing here calls a provider.
        self.core.settings.save("concierge.ai.provider", "anthropic", "person:robin")
        self.machine(me)
        self.wiki_and_talk(me, agents["assistant-a"], agents["assistant-b"])
        self.approval(admin)
        self.old_secrets(admin)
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
            "listeners": [
                {"bind": "*", "port": 443, "process": "caddy"},
                {"bind": "::1", "port": 9000, "process": None},
            ],
            "listeners_own_only": True,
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
        self.visits(agent)
        self.home_devices(me, agent)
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
        self.problem()

    def problem(self) -> None:
        """An open problem of a repository: two bad looks in a row, without asking GitHub."""
        from mvd.app import monitoring_service
        from mvd.monitoring.monitors.common import result
        from mvd.monitoring.runner import Measured
        from mvd.monitoring.service import Batch, Status

        service = monitoring_service(self.core)
        registry = service.require_registry()
        check = registry.checks["repo-app.github"]
        said = (
            "An alert about a vulnerable dependency is open.",
            "Er staat een melding open over een kwetsbare afhankelijkheid.",
        )
        seen = None
        for minutes in (-60, 0):
            at = self.now + timedelta(minutes=minutes)
            look = result(check, at, Status.DEGRADED, *said)
            batch = Batch(registry, at, [Measured(check, look, seen)])
            with self.core.store.atomic():
                outcomes = service.apply(batch)
            service.publish(outcomes, "operator:cli")
            seen = at

    def home_devices(self, me: dict[str, str], agent: dict[str, str]) -> None:
        """A router that is watched, a phone that is not, and two that were only found."""
        seen: list[tuple[str, int, str | None]] = [
            ("00:00:5e:00:53:01", 5, "gate"),
            ("02:00:5e:00:53:02", 7200, "phone-of-robin"),
            ("00:00:5e:00:53:03", 60, "printer"),
            ("06:00:5e:00:53:04", 90000, None),
        ]
        found = [
            {"mac": mac, "address": f"192.0.2.{n}", "ago": ago, "name": name}
            for n, (mac, ago, name) in enumerate(seen, 1)
        ]
        self.call(agent, "POST", "system/agent/devices", {"devices": found})
        lines = self.call(me, "GET", "monitoring/devices")["found"]
        ids = {d["name"]: d["id"] for d in lines}
        for name, body in (
            ("gate", {"kind": "router", "name": "Front door router"}),
            ("phone-of-robin", {"kind": "phone", "name": "Phone of Robin"}),
        ):
            self.call(me, "POST", f"monitoring/devices/{ids[name]}/add", body)

    def visits(self, agent: dict[str, str]) -> None:
        """Two sites with visitors, and one that only bots ask for."""
        for back in range(20):
            sites = []
            for site, people in (("blog.example.test", 30 + back % 7), ("old.example.test", 0)):
                tops = {
                    "page": [["/", people], ["/a-long-title-of-a-page-that-somebody-wrote/", 9]],
                    "referrer": [["news.example.test", 4]],
                    "search": [["DuckDuckGo", 6]],
                    "country": [["NL", people - 3], ["??", 3]],
                    "device": [["phone", people]],
                    "browser": [["Safari", people - 2], ["other", 2]],
                    "download": [["/episode-1.mp3", 2]],
                    "error": [["404 /gone/", 3]],
                }
                counts = {"visitors": people, "views": people * 2, "downloads": 2 if people else 0}
                sites.append(
                    {"site": site, **counts, "bots": 12, "own": 5, "tops": tops if people else {}}
                )
            day = self.at(days=-back)[:10]
            self.call(agent, "POST", "system/agent/visits", {"day": day, "sites": sites})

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
        self.questions(writer, made)

    def approval(self, admin: Any) -> None:
        """A big step at GitHub that waits for a yes, filed as MVD does after its own look at
        GitHub, which nothing here calls."""
        from mvd.core.approvals import RequestContext

        action, scope = "security.github.visibility", "github:acme/app"
        self.core.permissions.grant(admin, by=admin, bootstrap=True, pattern=action, scope=scope)
        step = {
            "repository": "acme/app",
            "repository_id": 7,
            "operation": "repository.visibility",
            "body": {"visibility": "public"},
        }
        asked = RequestContext("made-up", "MCP github_manage", body=json.dumps(step).encode())
        asker = self.core.identities.by_name("assistant-b")
        self.core.approvals.file(asker, action, scope, asked)

    def old_secrets(self, admin: Any) -> None:
        """A folder of the vault to clear out (``vault.mjs``), one item of it still in use."""
        import hashlib

        import httpx

        from mvd.core.identity import Kind
        from mvd.security import passwords
        from mvd.security.service import Service

        # The pages never ask the real service about leaked passwords: here "made-up" is in a leak.
        digest = hashlib.sha1(b"made-up", usedforsecurity=False).hexdigest().upper()
        passwords.TRANSPORT = httpx.MockTransport(
            lambda request: httpx.Response(200, text=f"{digest[5:]}:3\r\n")
        )
        vault = Service().vault()
        vault.create_folder("old")
        for name in ("mail-password", "test-key", "unused-token"):
            vault.put("old", name, "made-up")
        facts = {"kind": "login", "user": "person-a", "address": "https://mail.example.test"}
        about = {"about": "Sends the invoices", "expires": "2026-01-31"}
        vault.describe("old", "mail-password", facts | about, "made-up note")
        for right in ("secret.remove", "secret.erase", "secret.move", "vault.export"):
            pattern = f"security.{right}"
            self.core.permissions.grant(admin, by=admin, bootstrap=True, pattern=pattern)
        program = self.core.identities.add("program-a", Kind.AGENT)
        with self.core.store.unit() as conn:  # keys of the old hub: one used, one never
            conn.executemany(
                "INSERT INTO comm_hub_token (id, hash, principal, label, created_at, last_used_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("t_1", "made-up-1", program.id, "old key", self.at(days=-60), self.at()),
                    ("t_2", "made-up-2", program.id, "spare", self.at(days=-60), None),
                ],
            )
        self.core.permissions.grant(
            program, by=admin, bootstrap=True, pattern="security.secret.read", scope="vault:old"
        )
        token = self.core.identities.issue_token(program.id, "made up")[1]
        read = {"folder": "old", "name": "mail-password"}
        self.call({"Authorization": f"Bearer {token}"}, "POST", "security/secrets/read", read)

    def questions(self, asker: dict[str, str], conversation: str) -> None:
        """Questions with options: open, to answer where it was asked, and answered there."""

        def ask(summary: str, **more: Any) -> str:
            asked = self.tool(
                asker,
                "request_create",
                {
                    "conversation": conversation,
                    "person": "robin",
                    "kind": "work",
                    "summary": summary,
                    "action": "Move the photos to server-b. The site is away for two minutes.",
                    "reason": "The disk of server-a is almost full.",
                    "options": [
                        {"label": "Tonight", "effect": "Done tomorrow morning."},
                        {"label": "At the weekend", "effect": "Until then no new photos."},
                    ],
                    "recommended": 0,
                    **more,
                },
            )
            return str(asked["request"]["id"])

        ask("When can the photos move?")
        ask("Which day suits the restart?")
        chat = "https://chat.example.test/thread/1"
        ask("May the old copy go?", source=chat, answer_at_source=True)
        closed = ask("Which album goes first?", source=chat)
        how = {"request": closed, "outcome": "elsewhere", "note": "The oldest one."}
        self.tool(asker, "request_close", how)


def _certificate(folder: Path) -> tuple[Path, Path]:
    """A certificate for localhost, signed by itself, and its key."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert, secret = folder / "cert.pem", folder / "cert.key"
    cert.write_bytes(made.public_bytes(serialization.Encoding.PEM))
    secret.touch(mode=0o600)
    secret.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert, secret


class Releases:
    """MVD, and on request one of two other releases of it in the same place. Those differ in
    the name of one export, so a script of the one does not load next to those of the other."""

    def __init__(self, core: Any, folder: Path) -> None:
        self.core, self.folder = core, folder
        self.apps = {"": self._app(None)}
        self.now = ""

    def _app(self, name: str | None) -> Any:
        from mvd import ui
        from mvd.app import create_app

        if name is None:
            return create_app(self.core)
        real, copy = ui.STATIC, self.folder / name
        shutil.copytree(real, copy)
        for script, line in (
            ("push.js", f"export const {name}Release = 1;"),
            ("app.js", f'import {{ {name}Release }} from "/static/push.js";'),
        ):
            with (copy / script).open("a", encoding="utf-8") as out:
                out.write(f"\n{line}\n")
        ui.STATIC = copy
        try:
            return create_app(self.core)
        finally:
            ui.STATIC = real

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if scope["type"] == "http" and path.startswith("/__release/"):
            name = path.removeprefix("/__release/")
            known = scope["method"] == "POST" and name in ("first", "second")
            if known:
                if name not in self.apps:
                    self.apps[name] = self._app(name)
                self.now = name
            status = 204 if known else 404
            await send({"type": "http.response.start", "status": status, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        app = self.apps["" if scope["type"] == "lifespan" else self.now]
        await app(scope, receive, send)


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
    cert, secret = _certificate(folder)
    uvicorn.run(
        Releases(core, folder),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        ssl_certfile=str(cert),
        ssl_keyfile=str(secret),
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]))
