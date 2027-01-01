"""The assembled app: health, sign-in, the menu, one path per action with audit."""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from strong import strong_headers

from mvd.app import DOMAINS, build_core, create_app
from mvd.core.audit import Entry
from mvd.core.context import Core
from mvd.core.domain import NavItem
from mvd.core.i18n import catalogue
from mvd.core.identity import Kind, Restriction
from mvd.core.sessions import COOKIE
from mvd.security.details import KINDS
from mvd.ui import STATIC
from mvd.ui.pages import Release


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> TestClient:
    return TestClient(create_app(core))


def _token(core: Core, name: str, *grants: dict[str, str]) -> str:
    who = core.identities.add(name, Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=who, bootstrap=True, **grant)
    return core.identities.issue_token(who.id, "test")[1]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_health_is_public_and_has_the_shared_shape(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert set(body) >= {"status", "reason", "time", "version"}


def test_every_page_carries_the_security_headers(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "'unsafe-eval'" not in response.headers["content-security-policy"]
    assert "'unsafe-inline'" not in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


def test_the_api_needs_a_token(client: TestClient) -> None:
    assert client.get("/api/core/me").status_code == 401
    assert client.get("/api/core/me", headers=_auth("mvd_wrong")).status_code == 401


def test_the_api_description_names_every_api_route(core: Core) -> None:
    app = create_app(core)
    routes = {
        (method, re.sub(r":\w+}", "}", route.path))  # {folder:path} is described as {folder}
        for route in iter_route_contexts(app.routes)
        for method in route.methods or ()
        if route.path is not None and route.path.startswith("/api/")
    }
    assert {path.split("/")[2] for _, path in routes} == {
        d.name for d in DOMAINS if d.router is not None
    }
    described = TestClient(app).get("/openapi.json", headers=_auth(_token(core, "agent-a")))
    assert described.status_code == 200
    paths = {
        (method.upper(), path)
        for path, item in described.json()["paths"].items()
        for method in item
        if path.startswith("/api/")
    }
    assert routes == paths


def test_the_menu_shows_only_what_the_caller_may_see(core: Core, client: TestClient) -> None:
    nobody = _token(core, "nobody")
    # Talking is for everybody; nothing else shows without a right.
    seen = client.get("/api/core/nav", headers=_auth(nobody)).json()
    assert [d["domain"] for d in seen] == ["ui", "communication"]
    viewer = _token(core, "viewer", {"role": "viewer"})
    names = [d["domain"] for d in client.get("/api/core/nav", headers=_auth(viewer)).json()]
    assert names[0] == "ui"
    assert {"monitoring", "security", "docs"} <= set(names)
    # Domains that have not moved in yet have no menu entry (ADR 0011).
    assert not {"ai"} & set(names)
    assert "communication" in names
    groups = {
        i["path"]: i["group"]
        for d in client.get("/api/core/nav", headers=_auth(viewer)).json()
        for i in d["items"]
    }
    assert groups["/reception"] == "none"
    assert groups["/monitoring"] == "estate"
    assert groups["/docs"] == "estate"


def test_a_menu_entry_names_a_known_group() -> None:
    with pytest.raises(ValueError, match="menu group"):
        NavItem("/x", "nav.x", "circle", "x.read", group="elsewhere")


def test_a_refused_write_is_403_and_audited(core: Core, client: TestClient) -> None:
    viewer = _token(core, "viewer", {"role": "viewer"})
    response = client.post(
        "/api/core/principals", json={"name": "agent-x", "kind": "agent"}, headers=_auth(viewer)
    )
    assert response.status_code == 403
    last = core.audit.entries()[-1]
    assert (last.actor, last.action, last.outcome) == (
        "person:viewer",
        "core.principal.manage",
        "denied",
    )


def test_an_allowed_write_is_audited(core: Core, client: TestClient) -> None:
    admin = _token(core, "admin", {"role": "admin"})
    response = client.post(
        "/api/core/principals", json={"name": "agent-x", "kind": "agent"}, headers=_auth(admin)
    )
    assert response.status_code == 201
    assert core.audit.entries()[-1].outcome == "ok"
    assert core.audit.verify().ok


RISKY = ({"pattern": "core.token.issue"}, {"pattern": "core.grant.manage"})
RISKY_NAMES = ("core.token.issue", "core.grant.manage", "core.role.manage")


def test_tokens_and_grants_need_an_explicit_risky_grant(core: Core, client: TestClient) -> None:
    admin = _token(core, "admin", {"role": "admin"}, {"pattern": "core.*"})
    target = core.identities.add("agent-y", Kind.AGENT)
    url = f"/api/core/principals/{target.id}/tokens"
    assert (
        client.post(url, json={"label": "x"}, headers=strong_headers(core, admin)).status_code
        == 403
    )
    owner = _token(core, "owner", {"role": "admin"}, *RISKY)
    issued = client.post(url, json={"label": "x"}, headers=strong_headers(core, owner))
    assert issued.status_code == 201
    assert core.identities.authenticate(issued.json()["token"]) == target
    last = [e for e in core.audit.entries() if e.action == "core.token.issue"][-1]
    assert last.outcome == "ok"
    assert f"token={issued.json()['id']}" in last.target


def test_a_scoped_issuer_cannot_mint_a_wider_token(core: Core, client: TestClient) -> None:
    # The issuer may manage one object; the agent has the same action on every object.
    issuer = _token(
        core, "issuer", *RISKY, {"pattern": "core.principal.manage", "scope": "principal:x"}
    )
    agent = core.identities.add("agent-w", Kind.AGENT)
    core.permissions.grant(agent, by=agent, pattern="core.principal.manage", bootstrap=True)
    url = f"/api/core/principals/{agent.id}/tokens"
    assert (
        client.post(url, json={"label": "x"}, headers=strong_headers(core, issuer)).status_code
        == 403
    )


def test_a_restricted_token_does_only_what_it_says(core: Core, client: TestClient) -> None:
    who = core.identities.add("agent-n", Kind.AGENT)
    core.permissions.grant(who, by=who, role="admin", bootstrap=True)
    restriction = Restriction(("core.principal.read",), None)
    _, token = core.identities.issue_token(who.id, "narrow", restriction=restriction)
    assert client.get("/api/core/principals", headers=_auth(token)).status_code == 200
    created = client.post(
        "/api/core/principals", json={"name": "x-1", "kind": "agent"}, headers=_auth(token)
    )
    assert created.status_code == 403
    assert client.get("/api/core/audit", headers=_auth(token)).status_code == 403


def test_a_failed_write_leaves_no_change_without_audit(core: Core, client: TestClient) -> None:
    admin = _token(core, "admin", {"role": "admin"})
    original = core.audit.append

    def broken(actor: str, action: str, target: str, outcome: str) -> Entry:
        if outcome == "ok":
            raise RuntimeError("audit disk full")
        return original(actor, action, target, outcome)

    core.audit.append = broken  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        client.post(
            "/api/core/principals", json={"name": "ghost", "kind": "agent"}, headers=_auth(admin)
        )
    core.audit.append = original  # type: ignore[method-assign]
    assert core.identities.by_name("ghost") is None
    assert core.audit.entries()[-1].outcome == "failed"


def test_failed_sign_ins_and_denied_reads_are_audited(core: Core, client: TestClient) -> None:
    client.get("/api/core/me", headers=_auth("mvd_wrong"))
    last = core.audit.entries()[-1]
    assert (last.actor, last.outcome, last.target) == ("anonymous", "denied", "bearer")
    nobody = _token(core, "nobody")
    client.get("/api/core/audit", headers=_auth(nobody))
    last = core.audit.entries()[-1]
    assert (last.action, last.outcome) == ("core.audit.read", "denied")


def test_nobody_grants_themselves_or_more_than_they_hold(core: Core, client: TestClient) -> None:
    # A person who may only manage grants cannot lift themselves or another to admin.
    agent = core.identities.add("person-g", Kind.PERSON)
    core.permissions.grant(agent, by=agent, pattern="core.grant.manage", bootstrap=True)
    token = core.identities.issue_token(agent.id, "t")[1]
    own = f"/api/core/principals/{agent.id}/grants"
    assert (
        client.post(
            own, json={"pattern": "core.token.issue"}, headers=strong_headers(core, token)
        ).status_code
        == 400
    )
    other = core.identities.add("agent-h", Kind.AGENT)
    url = f"/api/core/principals/{other.id}/grants"
    assert (
        client.post(url, json={"role": "admin"}, headers=strong_headers(core, token)).status_code
        == 400
    )
    assert (
        client.post(
            url, json={"pattern": "core.grant.manage"}, headers=strong_headers(core, token)
        ).status_code
        == 201
    )


def test_no_token_for_another_person_or_a_stronger_agent(core: Core, client: TestClient) -> None:
    owner = _token(core, "owner", {"role": "viewer"}, *RISKY)
    person = core.identities.add("person-b", Kind.PERSON)
    url = f"/api/core/principals/{person.id}/tokens"
    assert (
        client.post(url, json={"label": "x"}, headers=strong_headers(core, owner)).status_code
        == 403
    )
    strong = core.identities.add("agent-s", Kind.AGENT)
    core.permissions.grant(strong, by=strong, role="admin", bootstrap=True)
    url = f"/api/core/principals/{strong.id}/tokens"
    assert (
        client.post(url, json={"label": "x"}, headers=strong_headers(core, owner)).status_code
        == 403
    )


def test_a_narrowed_token_switches_off_only_itself(core: Core, client: TestClient) -> None:
    whole = _token(core, "person-a")
    who = core.identities.by_name("person-a")
    assert who is not None
    other = core.identities.issue_token(who.id, "other")[0]
    limit = Restriction(("tasks.task.read",), None)
    itself, narrow = core.identities.issue_token(who.id, "narrow", restriction=limit)
    refused = client.delete(f"/api/core/tokens/{other}", headers=_auth(narrow))
    assert refused.status_code == 403
    assert core.audit.entries()[-1].outcome == "denied"
    done = client.delete(f"/api/core/tokens/{itself}", headers=_auth(narrow))
    assert done.json() == {"revoked": True}
    # A browser session from a narrowed token is just as narrow.
    second, narrow = core.identities.issue_token(who.id, "second", restriction=limit)
    client.cookies.set(COOKIE, core.sessions.start_with_token(narrow)[0])
    here = {"Origin": str(client.base_url)}
    assert client.delete(f"/api/core/tokens/{other}", headers=here).status_code == 403
    done = client.delete(f"/api/core/tokens/{second}", headers=here)
    assert done.json() == {"revoked": True}
    client.cookies.clear()
    done = client.delete(f"/api/core/tokens/{other}", headers=_auth(whole))
    assert done.json() == {"revoked": True}


def test_tokens_can_be_listed_and_revoked(core: Core, client: TestClient) -> None:
    admin = _token(core, "admin", {"role": "admin"})
    agent = core.identities.add("agent-r", Kind.AGENT)
    token_id, token = core.identities.issue_token(agent.id, "t")
    listed = client.get(f"/api/core/principals/{agent.id}/tokens", headers=_auth(admin)).json()
    assert [t["id"] for t in listed] == [token_id]
    assert "hash" not in listed[0]
    assert client.delete(f"/api/core/tokens/{token_id}", headers=_auth(admin)).json() == {
        "revoked": True
    }
    assert core.identities.authenticate(token) is None


def test_own_token_can_always_be_switched_off(core: Core, client: TestClient) -> None:
    who = core.identities.add("agent-o", Kind.AGENT)
    token_id, token = core.identities.issue_token(who.id, "t")
    assert client.delete(f"/api/core/tokens/{token_id}", headers=_auth(token)).status_code == 200
    assert core.identities.authenticate(token) is None


def test_the_concierge_answers_without_ai(core: Core, client: TestClient) -> None:
    viewer = _token(core, "viewer", {"role": "viewer"})
    answer = client.post("/api/concierge/ask", json={"text": "hello"}, headers=_auth(viewer))
    assert answer.status_code == 200
    assert answer.json()["reply"] == "concierge.no_ai"
    assert any(p["path"] == "/monitoring" for p in answer.json()["places"])


def test_reception_lists_the_estate_domains(core: Core, client: TestClient) -> None:
    viewer = _token(core, "viewer", {"role": "viewer"})
    rows = client.get("/api/ui/reception", headers=_auth(viewer)).json()
    # A domain that is not built yet (no health of its own) has no row (ADR 0011).
    assert {r["domain"] for r in rows} == {
        "docs",
        "files",
        "monitoring",
        "security",
        "system",
        "tasks",
    }
    assert all(r["status"] == "ok" for r in rows)


def test_every_label_and_action_text_exists_in_both_languages(client: TestClient) -> None:
    en = client.get("/api/ui/i18n/en").json()
    nl = client.get("/api/ui/i18n/nl").json()
    for domain in DOMAINS:
        keys = [domain.label, *(a.label for a in domain.actions), *(n.label for n in domain.nav)]
        for key in keys:
            assert key in en, key
            assert key in nl, key


def test_a_valid_token_still_works_after_many_bad_ones(core: Core, client: TestClient) -> None:
    good = _token(core, "viewer", {"role": "viewer"})
    for _ in range(40):
        client.get("/api/core/me", headers=_auth("mvd_wrong"))
    assert client.get("/api/core/me", headers=_auth("mvd_wrong")).status_code == 429
    assert client.get("/api/core/me", headers=_auth(good)).status_code == 200


def test_a_role_token_cannot_mint_a_plain_token(core: Core, client: TestClient) -> None:
    admin = core.identities.add("admin-r", Kind.PERSON)
    core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    for name in RISKY_NAMES:
        core.permissions.grant(admin, by=admin, bootstrap=True, pattern=name)
    role = core.roles.create_role("director", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.token.issue")
    agent = core.identities.add("agent-r", Kind.AGENT)
    assignment = core.roles.assign(role.id, by=admin, principal=agent)
    _, token = core.identities.issue_token(agent.id, "role", assignment=assignment.id)
    url = f"/api/core/principals/{agent.id}/tokens"
    assert client.post(url, json={"label": "x"}, headers=_auth(token)).status_code == 403


def test_a_token_for_an_agent_covers_the_roles_it_fills(core: Core, client: TestClient) -> None:
    admin = core.identities.add("admin-r", Kind.PERSON)
    core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    for name in RISKY_NAMES:
        core.permissions.grant(admin, by=admin, bootstrap=True, pattern=name)
    role = core.roles.create_role("director", by=admin)
    core.permissions.grant_holder(role.holder, by=admin, pattern="core.grant.manage")
    agent = core.identities.add("agent-r", Kind.AGENT)
    core.roles.assign(role.id, by=admin, principal=agent)
    issuer = _token(core, "issuer", {"pattern": "core.token.issue"})
    url = f"/api/core/principals/{agent.id}/tokens"
    assert (
        client.post(url, json={"label": "x"}, headers=strong_headers(core, issuer)).status_code
        == 403
    )


def test_a_new_principal_records_who_made_it(core: Core, client: TestClient) -> None:
    owner = _token(core, "owner", {"role": "admin"})
    made = client.post(
        "/api/core/principals", json={"name": "agent-m", "kind": "agent"}, headers=_auth(owner)
    )
    assert made.status_code == 201
    creator = core.identities.by_name("owner")
    assert creator is not None
    assert core.identities.created_by(made.json()["id"]) == creator.id


def test_the_roles_page_is_in_the_menu_for_who_may_read_roles(
    core: Core, client: TestClient
) -> None:
    def paths(token: str) -> list[str]:
        menu = client.get("/api/core/nav", headers=_auth(token)).json()
        return [i["path"] for d in menu if d["domain"] == "core" for i in d["items"]]

    assert paths(_token(core, "plain", {"pattern": "monitoring.*"})) == []
    assert paths(_token(core, "keeper", {"pattern": "core.role.read"})) == ["/roles"]
    page = client.get("/static/roles.js")
    assert page.status_code == 200
    assert "export async function showRoles" in page.text


def test_the_consent_page_is_served(client: TestClient) -> None:
    page = client.get("/static/oauth.js")
    assert page.status_code == 200
    assert "export async function showOAuth" in page.text
    # It only ever follows the address the server built, never one from the page address.
    assert "location.assign(answer.redirect)" in page.text


def test_a_plain_file_is_asked_for_again(client: TestClient) -> None:
    first = client.get("/static/app.js")
    assert first.headers["cache-control"] == "no-cache"
    again = client.get("/static/app.js", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["cache-control"] == "no-cache"
    old = client.get("/static/app.js", headers={"If-None-Match": '"of-another-release"'})
    assert (old.status_code, old.text) == (200, first.text)


def test_a_page_from_before_an_update_gets_only_scripts_of_this_release(
    client: TestClient,
) -> None:
    """A browser can still show an old page, which names plain addresses."""
    base = Release(STATIC).base
    for name in ("app.js", "app.css", "ds/js/nav.js"):
        plain = client.get(f"/static/{name}")
        assert plain.text == client.get(f"{base}{name}").text
        assert client.head(f"{base}{name}").status_code == 200
    app = client.get("/static/app.js").text
    assert f'from "{base}machines.js"' in app
    assert 'from "/static/machines.js"' not in app
    assert client.get("/static/icons/icon-192.png").headers["content-type"] == "image/png"
    assert client.get("/static/../app.py").status_code == 404


def _scripts(client: TestClient) -> dict[str, str]:
    """Every script and style the page loads, followed through the imports."""
    page = client.get("/")
    assert page.headers["cache-control"] == "no-store"
    found: dict[str, str] = {}
    todo = re.findall(r'(?:src|href)="(/static/[^"]+\.(?:js|css))"', page.text)
    while todo:
        path = todo.pop()
        if path not in found:
            answer = client.get(path)
            assert answer.status_code == 200, path
            assert "immutable" in answer.headers["cache-control"], path
            found[path] = answer.text
            todo += re.findall(r'from "(/static/[^"]+)"', answer.text)
    return found


def test_every_script_of_the_page_has_the_address_of_the_release(client: TestClient) -> None:
    """A browser that keeps a script cannot put it next to those of another release: an empty
    page (Safari did so, also with "no-cache")."""
    found = _scripts(client)
    assert len({path.split("/")[2] for path in found}) == 1
    names = {path.split("/", 3)[3] for path in found}
    assert {"app.js", "app.css", "boot.js", "approvals.js", "ds/js/nav.js"} <= names
    for path, text in found.items():
        # Also a worklet or a style named in a script.
        assert not re.search(r"""["'`]/static/(?!v-)[^"'`]+\.(?:js|css|json)["'`]""", text), path


def test_the_texts_of_a_page_are_one_file_per_language_of_this_release(client: TestClient) -> None:
    app = client.get("/static/app.js").text
    texts = {}
    for language in ("en", "nl"):
        path = f"{Release(STATIC).base}i18n/{language}.json"
        assert f'"{path}"' in app
        answer = client.get(path, headers={"Accept-Encoding": "gzip"})
        assert "immutable" in answer.headers["cache-control"]
        assert answer.headers["content-encoding"] == "gzip"
        assert answer.headers["content-type"].startswith("application/json")
        texts[language] = answer.json()
        assert catalogue(language).items() <= texts[language].items()
        assert texts[language]["shell.menu"]  # the design system's own
    # A page loads one of them, so neither may lack a text.
    assert texts["en"].keys() == texts["nl"].keys()
    assert all(texts["nl"].values())


def test_scripts_travel_packed_and_answers_of_the_api_never_do(client: TestClient) -> None:
    path = next(p for p in _scripts(client) if p.endswith("/app.js"))
    plain = client.get(path, headers={"Accept-Encoding": "identity"})
    for address in (path, "/static/app.js"):
        packed = client.get(address, headers={"Accept-Encoding": "br, gzip"})
        assert packed.headers["content-encoding"] == "gzip"
        assert packed.headers["vary"] == "Accept-Encoding"
        assert packed.text == plain.text
        assert int(packed.headers["content-length"]) * 2 < len(plain.content)
    refused = client.get(path, headers={"Accept-Encoding": "gzip;q=0"})
    assert "content-encoding" not in refused.headers
    assert "content-encoding" not in plain.headers
    # What an answer holds may be secret, and its packed size would tell about it.
    texts = client.get("/api/ui/i18n/en", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in texts.headers


def test_another_release_has_other_addresses_and_never_answers_for_this_one(
    client: TestClient, tmp_path: Path
) -> None:
    shutil.copytree(STATIC, tmp_path / "static")
    (tmp_path / "static/roles.js").write_text("export const other = 1;\n", encoding="utf-8")
    other = Release(tmp_path / "static")
    ours = Release(STATIC)
    assert other.version != ours.version
    refused = client.get(f"/static/v-{other.version}/roles.js")
    assert refused.status_code == 404
    assert refused.headers["cache-control"] == "no-store"
    assert client.get(f"/static/v-{ours.version}/nothing.js").status_code == 404
    # New files on the disk while the old MVD still runs do not go out under its address.
    old = other.plain("roles.js", "")
    (tmp_path / "static/roles.js").write_text("export const newer = 1;\n", encoding="utf-8")
    now = other.plain("roles.js", "")
    assert old is not None
    assert now is not None
    assert (bytes(now.body), now.status_code) == (bytes(old.body), 200)


def test_the_page_says_in_both_languages_that_the_app_did_not_start(client: TestClient) -> None:
    page = client.get("/").text
    assert "{{" not in page
    assert "MVD is niet gestart." in page
    assert "MVD did not start." in page


def test_the_vault_has_its_own_address_and_the_old_one_goes_there(
    client: TestClient, core: Core
) -> None:
    items = [item for domain in core.domains for item in domain.nav if item.path == "/vault"]
    assert [item.label for item in items] == ["domain.security"]
    script = client.get("/static/app.js").text
    assert 'security: "#/vault"' in script
    assert 'page === "vault") await showSecurity' in script
    # Without a vault the page points at the card that says what is missing.
    assert 'href="#/settings?card=vault"' in client.get("/static/security.js").text


def test_the_vault_pages_are_served_with_their_texts(client: TestClient) -> None:
    import re

    names = (
        "security.js",
        "vault_item.js",
        "vault_step.js",
        "vault_bin.js",
        "vault_reach.js",
        "vault_look.js",
        "vault_arrange.js",
        "vault_carry.js",
        "vault_csv.js",
        "vault_words.js",
    )
    pages = {name: client.get(f"/static/{name}").text for name in names}
    assert "export async function showSecurity" in pages["security.js"]
    item = pages["vault_item.js"]
    # A shown value is only ever set as a field value, never put into markup.
    assert "field.value = text" in item
    assert "${text}" not in item
    # Voice control needs the visible word first in the accessible name (WCAG 2.5.3).
    for word in ("show", "hide"):
        assert f'`${{t("vault.{word}")}}: ${{label}}`' in item
    source = "".join(pages.values())
    keys = set(re.findall(r'\bt\(\s*"(vault\.[a-z0-9_.]+)"', source))
    keys |= set(
        re.findall(r'"(vault\.(?:bring|error|item|look|replace|take|version)\.[a-z_]+)"', source)
    )
    fields = ("kind", "user", "address", "address_hint", "about", "about_hint", "expires")
    keys |= {f"vault.detail.{name}" for name in fields}
    keys |= {f"vault.kind_of.{name}" for name in KINDS}
    for lang in ("en", "nl"):
        assert sorted(keys - set(catalogue(lang))) == [], lang


def test_the_concierge_page_is_in_the_menu_with_its_texts(core: Core, client: TestClient) -> None:
    import json
    import re

    from mvd.core import i18n

    def paths(token: str) -> list[str]:
        menu = client.get("/api/core/nav", headers=_auth(token)).json()
        return [i["path"] for d in menu if d["domain"] == "concierge" for i in d["items"]]

    assert paths(_token(core, "plain", {"pattern": "monitoring.*"})) == []
    assert paths(_token(core, "asker", {"pattern": "concierge.chat.ask"})) == ["/concierge"]
    texts: set[str] = set()
    for name in ("concierge.js", "app.js"):
        page = client.get(f"/static/{name}")
        assert page.status_code == 200
        texts |= set(re.findall(r'"(concierge\.[a-z_.]+)"', page.text))
    source = client.get("/static/concierge.js").text
    assert "export async function showConcierge" in source
    # Message text only ever goes into markup through esc().
    assert "${m.text}" not in source
    folder = Path(i18n.__file__).parent
    for lang in ("en", "nl"):
        catalogue = json.loads((folder / f"{lang}.json").read_text(encoding="utf-8"))
        assert sorted(k for k in texts if k not in catalogue) == [], lang


def test_a_domain_listens_once_per_core_and_hears_events(tmp_path: Path) -> None:
    from mvd.core.domain import Domain
    from mvd.core.events import Event

    heard: list[Event] = []
    calls: list[Core] = []

    def listen(core: Core) -> None:
        calls.append(core)
        core.events.subscribe("sample.thing.happened", heard.append)

    sample = Domain(name="sample", label="nav.sample", icon="circle", listen=listen)
    core = build_core(tmp_path / "data", domains=(*DOMAINS, sample))
    try:
        assert calls == [core]
        core.events.publish("sample.thing.happened", "operator:cli", {"n": 1})
        assert [e.data["n"] for e in heard] == [1]
    finally:
        core.store.close()


def test_wide_blocks_can_be_scrolled_with_the_keyboard() -> None:
    """A table or a diff that scrolls sideways takes focus and has a name (WCAG 2.1.1)."""
    import re

    pages = Path(__file__).parents[1] / "mvd" / "ui" / "static"
    for page in pages.glob("*.js"):
        text = page.read_text(encoding="utf-8")
        for tag in re.findall(r'<[a-z]+ class="(?:ds-table-wrap|mvd-diff)"[^>]*>', text):
            assert 'tabindex="0" role="group" aria-label' in tag, (page.name, tag)
