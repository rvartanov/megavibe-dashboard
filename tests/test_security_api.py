"""The security API: vault folders, names, values and search, through core permissions."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvd import security
from mvd.app import DOMAINS, build_core, create_app
from mvd.core import secret_file
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.sessions import COOKIE, digest
from mvd.security.actions import folder_scope
from mvd.security.service import Service, Settings, read_key
from mvd.security.vault import Vault, VaultError

ORIGIN = "https://mvd.example.test"
KEY = bytes(range(32))
FIXTURE = Path(__file__).parent / "fixtures" / "security" / "ss-vault-v3.sqlite3"


@pytest.fixture
def vault_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "vault"
    directory.mkdir(mode=0o700)
    shutil.copyfile(FIXTURE, directory / "store.sqlite3")
    os.chmod(directory / "store.sqlite3", 0o600)
    return directory


@pytest.fixture
def core(tmp_path: Path, vault_dir: Path) -> Iterator[Core]:
    settings = Settings(directory=vault_dir, key=KEY)
    domains = [security.domain(settings) if d.name == "security" else d for d in DOMAINS]
    built = build_core(tmp_path / "data", domains=domains, origins=[ORIGIN])
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> TestClient:
    return TestClient(create_app(core), base_url=ORIGIN)


def agent(core: Core, name: str, *grants: dict[str, str]) -> dict[str, str]:
    who = core.identities.add(name, Kind.AGENT)
    boss = core.identities.by_name("boss") or core.identities.add("boss", Kind.PERSON)
    for grant in grants:
        core.permissions.grant(who, by=boss, bootstrap=True, **grant)
    return {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}


def passkey_session(core: Core, person_id: str) -> str:
    """A session on a token a passkey owns, as a passkey sign-in starts (synthetic row)."""
    token_id, _ = core.identities.issue_token(person_id, "passkey")
    with core.store.transaction() as conn:
        conn.execute(
            "INSERT INTO passkey (id, principal, credential_id, public_key, user_handle, rp_id,"
            " name, token, created_at) VALUES ('pk_a', ?, 'cred-a', x'00', x'00',"
            " 'mvd.example.test', 'key a', ?, '2026-01-01T00:00:00+00:00')",
            (person_id, token_id),
        )
    sid, _, _ = core.sessions.start(token_id)
    return sid


def read(scope: str = "vault:demo") -> dict[str, str]:
    return {"pattern": "security.secret.read", "scope": scope}


def test_an_agent_reads_only_inside_its_folder(core: Core, client: TestClient) -> None:
    auth = agent(core, "reader", read())
    ok = client.post(
        "/api/security/secrets/read",
        json={"folder": "demo", "name": "example-service"},
        headers=auth,
    )
    assert ok.json() == {"value": "synthetic-value-1"}
    sub = client.post(
        "/api/security/secrets/read", json={"folder": "demo/child", "name": "nested"}, headers=auth
    )
    assert sub.json() == {"value": "synthetic-value-2"}
    other = client.post(
        "/api/security/secrets/read",
        json={"folder": "infra", "name": "backup/password"},
        headers=auth,
    )
    assert other.status_code == 403
    entry = core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("security.secret.read", "denied")
    missing = client.post(
        "/api/security/secrets/read", json={"folder": "demo", "name": "nope"}, headers=auth
    )
    assert missing.status_code == 404


def test_reads_are_audited_without_the_value(core: Core, client: TestClient) -> None:
    auth = agent(core, "reader", read())
    client.post(
        "/api/security/secrets/read",
        json={"folder": "demo", "name": "example-service"},
        headers=auth,
    )
    entry = core.audit.entries()[-1]
    assert (entry.action, entry.outcome) == ("security.secret.read", "ok")
    assert "vault:demo" in entry.target
    assert "synthetic" not in entry.target


def test_no_wildcard_or_template_hands_out_values(core: Core, client: TestClient) -> None:
    for name, grant in (
        ("viewer", {"role": "viewer"}),
        ("admin", {"role": "admin"}),
        ("star", {"pattern": "security.*"}),
    ):
        auth = agent(core, name, grant)
        answer = client.post(
            "/api/security/secrets/read",
            json={"folder": "demo", "name": "example-service"},
            headers=auth,
        )
        assert answer.status_code == 403, name


def test_an_exception_keeps_a_folder_out(core: Core, client: TestClient) -> None:
    who = core.identities.add("policy", Kind.AGENT)
    boss = core.identities.add("boss", Kind.PERSON)
    core.permissions.grant(
        who, by=boss, bootstrap=True, pattern="security.secret.read", excluded=["vault:private"]
    )
    auth = {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}
    assert (
        client.post(
            "/api/security/secrets/read",
            json={"folder": "infra", "name": "backup/password"},
            headers=auth,
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/security/secrets/read", json={"folder": "private", "name": "diary"}, headers=auth
        ).status_code
        == 403
    )


def test_writing_and_creating(core: Core, client: TestClient, vault_dir: Path) -> None:
    auth = agent(
        core,
        "writer",
        {"pattern": "security.secret.write", "scope": "vault:demo"},
        {"pattern": "security.folder.create", "scope": "vault:demo"},
    )
    put = client.put(
        "/api/security/secrets", json={"folder": "demo", "name": "new", "secret": "v"}, headers=auth
    )
    assert put.json() == {"saved": True}
    again = client.put(
        "/api/security/secrets",
        json={"folder": "demo", "name": "new", "secret": "w", "create_only": True},
        headers=auth,
    )
    assert again.status_code == 409
    assert Vault(vault_dir, KEY).get("demo", "new") == "v"
    assert (
        client.post("/api/security/folders", json={"name": "demo/sub"}, headers=auth).status_code
        == 201
    )
    assert (
        client.post("/api/security/folders", json={"name": "elsewhere"}, headers=auth).status_code
        == 403
    )
    outside = client.put(
        "/api/security/secrets", json={"folder": "infra", "name": "x", "secret": "v"}, headers=auth
    )
    assert outside.status_code == 403
    assert (
        client.post("/api/security/folders", json={"name": "a/../b"}, headers=auth).status_code
        == 400
    )


def test_a_write_waiting_for_approval_never_stores_the_value(
    core: Core, client: TestClient, vault_dir: Path
) -> None:
    plain = "synthetic-plain-value-7f3a"
    auth = agent(
        core,
        "careful-writer",
        {"pattern": "security.secret.write", "scope": "vault:demo", "mode": "approve"},
    )
    body = {"folder": "demo", "name": "pending", "secret": plain}
    waiting = client.put("/api/security/secrets", json=body, headers=auth)
    assert waiting.status_code in (202, 403, 409)
    with core.store.reading() as conn:
        summaries = [str(r[0]) for r in conn.execute("SELECT summary FROM approval")]
    assert summaries
    assert all(plain not in text for text in summaries)
    proposed = client.put("/api/security/secrets", json=body, headers={**auth, "MVD-Propose": "1"})
    assert proposed.status_code < 500
    core.store.close()
    for path in core.store.path.parent.glob(core.store.path.name + "*"):
        assert plain.encode() not in path.read_bytes()
    with pytest.raises(KeyError):
        Vault(vault_dir, KEY).get("demo", "pending")


def test_a_folder_is_made_inside_one_you_hold(core: Core, client: TestClient) -> None:
    # A right on demo/child lets you make demo/child/x, not demo/child2 or demo/child itself.
    auth = agent(core, "maker", {"pattern": "security.folder.create", "scope": "vault:demo/child"})

    def make(name: str) -> int:
        answer = client.post("/api/security/folders", json={"name": name}, headers=auth)
        return answer.status_code

    assert make("demo/child/x") == 201
    assert make("demo/child2") == 403
    assert make("demo/child") == 403
    assert make("top") == 403


def test_names_are_listed_only_where_allowed(core: Core, client: TestClient) -> None:
    auth = agent(core, "lister", {"pattern": "security.folder.read", "scope": "vault:demo"})
    assert client.get("/api/security/folders", headers=auth).json() == {
        "folders": ["demo", "demo/child"],
        "reserved": [],
    }
    counted = client.get("/api/security/folders", params={"counts": True}, headers=auth).json()
    assert counted["folders"] == ["demo", "demo/child"]
    for folder, count in counted["counts"].items():
        items = client.get(f"/api/security/folders/{folder}/items", headers=auth).json()["items"]
        assert count == len(items)
    assert client.get("/api/security/folders/demo/child/items", headers=auth).json() == {
        "folder": "demo/child",
        "items": ["nested"],
        "reserved": False,
    }
    assert client.get("/api/security/folders/infra/items", headers=auth).status_code == 403
    found = client.get("/api/security/search", params={"q": "e"}, headers=auth).json()
    assert {i["folder"] for i in found["items"]} <= {"demo", "demo/child"}
    assert found["folders"] == ["demo", "demo/child"]
    viewer = agent(core, "viewer", {"role": "security-viewer"})
    assert len(client.get("/api/security/folders", headers=viewer).json()["folders"]) == 4


def test_a_folder_with_a_space_gets_its_own_scope(
    core: Core, client: TestClient, vault_dir: Path
) -> None:
    Vault(vault_dir, KEY).create_folder("My keys")
    Vault(vault_dir, KEY).put("My keys", "a", "b")
    assert folder_scope("My keys/sub") == "vault:My%20keys/sub"
    auth = agent(core, "spaced", read("vault:My%20keys"))
    answer = client.post(
        "/api/security/secrets/read", json={"folder": "My keys", "name": "a"}, headers=auth
    )
    assert answer.json() == {"value": "b"}


def test_a_person_in_the_browser_confirms_first_and_is_limited(
    core: Core, client: TestClient
) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    boss = core.identities.add("boss", Kind.PERSON)
    core.permissions.grant(who, by=boss, bootstrap=True, **read())
    body = {"folder": "demo", "name": "example-service"}
    headers = {"Origin": ORIGIN}
    # A session from a token or a sign-in link is fresh but not a passkey sign-in.
    plain, _, _ = core.sessions.start(core.identities.issue_token(who.id, "t")[0])
    client.cookies.set(COOKIE, plain)
    refused = client.post("/api/security/secrets/read", json=body, headers=headers)
    assert refused.status_code == 403
    assert "passkey" in refused.json()["detail"]
    linked, _, _ = core.sessions.redeem_link(core.sessions.new_link(who.id))
    client.cookies.set(COOKIE, linked)
    assert client.post("/api/security/secrets/read", json=body, headers=headers).status_code == 403
    sid = passkey_session(core, who.id)
    client.cookies.set(COOKIE, sid)
    for _ in range(12):
        assert (
            client.post("/api/security/secrets/read", json=body, headers=headers).status_code == 200
        )
    limited = client.post("/api/security/secrets/read", json=body, headers=headers)
    assert limited.status_code == 429
    # A sign-in older than five minutes must be confirmed again.
    old = (datetime.now(UTC) - timedelta(minutes=6)).isoformat()
    with sqlite3.connect(core.store.path) as conn:
        conn.execute("UPDATE web_session SET created_at = ? WHERE hash = ?", (old, digest(sid)))
    stale = client.post("/api/security/secrets/read", json=body, headers=headers)
    assert stale.status_code == 403
    assert "passkey" in stale.json()["detail"]


def test_no_vault_or_a_broken_one(tmp_path: Path) -> None:
    core = build_core(tmp_path / "data", origins=[ORIGIN])
    client = TestClient(create_app(core), base_url=ORIGIN)
    auth = agent(core, "reader", read())
    answer = client.post(
        "/api/security/secrets/read", json={"folder": "demo", "name": "x"}, headers=auth
    )
    assert answer.status_code in (403, 409)
    health = client.get("/health").json()
    assert health["status"] == "ok"
    core.store.close()
    other = tmp_path / "v"
    other.mkdir(mode=0o700)
    with pytest.raises(VaultError):
        Service(Settings(directory=other, key=KEY)).vault()
    # A directory that is not private or a damaged file is a VaultError too, so health
    # warns and the API answers 503 instead of failing the whole page.
    os.chmod(other, 0o755)  # noqa: S103 - the test needs a directory others can read
    with pytest.raises(VaultError, match="cannot be opened"):
        Service(Settings(directory=other, key=KEY)).vault()
    os.chmod(other, 0o700)
    (other / "store.sqlite3").write_bytes(b"not a database at all" * 10)
    os.chmod(other / "store.sqlite3", 0o600)
    with pytest.raises(VaultError):
        Service(Settings(directory=other, key=KEY)).vault()
    broken = security.domain(Settings(directory=other, key=KEY))
    assert broken.health is not None
    assert broken.health(core).status.name == "WARNING"


def test_the_key_file_must_be_private_and_exact(tmp_path: Path) -> None:
    key = tmp_path / "key"
    key.write_bytes(KEY)
    os.chmod(key, 0o600)
    assert read_key(key) == KEY
    os.chmod(key, 0o644)
    with pytest.raises(VaultError, match="private"):
        read_key(key)
    os.chmod(key, 0o400)
    assert read_key(key) == KEY
    short = tmp_path / "short"
    short.write_bytes(b"x" * 31)
    os.chmod(short, 0o600)
    with pytest.raises(VaultError, match="32 bytes"):
        read_key(short)
    service = Service(
        Settings(directory=tmp_path, environ={"CREDENTIALS_DIRECTORY": str(tmp_path)})
    )
    with pytest.raises(VaultError, match="cannot be opened"):
        service.vault()


def _credential(tmp_path: Path, mode: int = 0o440, dir_mode: int = 0o550) -> tuple[Path, Path]:
    """A synthetic systemd credentials directory holding ``vault-master``."""
    creds = tmp_path / "credentials"
    creds.mkdir()
    key = creds / "vault-master"
    key.write_bytes(KEY)
    os.chmod(key, mode)
    os.chmod(creds, dir_mode)
    return creds, key


@pytest.fixture
def as_service_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as another user: the files this test makes stand for root's credential files."""
    real = os.geteuid()
    monkeypatch.setattr(secret_file, "ROOT_UID", real)
    monkeypatch.setattr(os, "geteuid", lambda: real + 12345)


@pytest.mark.usefixtures("as_service_user")
@pytest.mark.parametrize("mode", [0o440, 0o400])
def test_the_systemd_credential_is_read_directly(tmp_path: Path, mode: int) -> None:
    creds, key = _credential(tmp_path, mode)
    assert read_key(key, str(creds)) == KEY
    environ = {"CREDENTIALS_DIRECTORY": str(creds)}
    assert Service(Settings(directory=tmp_path, environ=environ))._key() == KEY
    # The key file named directly, but inside the credentials directory, works too.
    environ["MVD_VAULT_KEY_FILE"] = str(key)
    assert Service(Settings(directory=tmp_path, environ=environ))._key() == KEY


@pytest.mark.usefixtures("as_service_user")
def test_a_root_file_elsewhere_keeps_the_strict_rule(tmp_path: Path) -> None:
    _, key = _credential(tmp_path)
    with pytest.raises(VaultError, match="private") as caught:
        read_key(key)
    assert KEY.hex() not in str(caught.value)
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    with pytest.raises(VaultError, match="private"):
        read_key(key, str(other))
    with pytest.raises(VaultError, match="private"):
        read_key(key, "credentials")  # systemd always gives an absolute path


@pytest.mark.usefixtures("as_service_user")
@pytest.mark.parametrize("mode", [0o444, 0o460, 0o640, 0o600, 0o442, 0o4440])
def test_a_credential_with_a_loose_mode_is_refused(tmp_path: Path, mode: int) -> None:
    creds, key = _credential(tmp_path, mode)
    with pytest.raises(VaultError, match="private"):
        read_key(key, str(creds))


def test_a_credential_of_another_user_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.geteuid()
    monkeypatch.setattr(secret_file, "ROOT_UID", real + 2)
    monkeypatch.setattr(os, "geteuid", lambda: real + 1)
    creds, key = _credential(tmp_path, dir_mode=0o700)
    with pytest.raises(VaultError, match="private"):
        read_key(key, str(creds))


@pytest.mark.usefixtures("as_service_user")
def test_a_writable_credentials_directory_keeps_the_strict_rule(tmp_path: Path) -> None:
    creds, key = _credential(tmp_path, dir_mode=0o770)
    with pytest.raises(VaultError, match="private"):
        read_key(key, str(creds))


@pytest.mark.usefixtures("as_service_user")
def test_no_way_out_of_the_credentials_directory(tmp_path: Path) -> None:
    creds, _ = _credential(tmp_path, dir_mode=0o750)
    outside = tmp_path / "outside"
    outside.write_bytes(KEY)
    os.chmod(outside, 0o440)
    (creds / "link").symlink_to(outside)
    with pytest.raises(VaultError, match="cannot be opened"):
        read_key(creds / "link", str(creds))
    deeper = creds / "sub"
    deeper.mkdir()
    (deeper / "vault-master").write_bytes(KEY)
    os.chmod(deeper / "vault-master", 0o440)
    with pytest.raises(VaultError, match="private"):
        read_key(deeper / "vault-master", str(creds))
    # A symlinked credentials directory is resolved: the file is still the one inside.
    alias = tmp_path / "alias"
    alias.symlink_to(creds)
    assert read_key(alias / "vault-master", str(creds)) == KEY


@pytest.mark.usefixtures("as_service_user")
def test_a_credentials_directory_of_another_user_keeps_the_strict_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    creds, key = _credential(tmp_path)
    assert read_key(key, str(creds)) == KEY
    real_fstat = os.fstat

    def fstat(fd: int) -> os.stat_result:
        st = real_fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            return st
        fields = list(st)
        fields[stat.ST_UID] = st.st_uid + 1  # neither root nor the service user
        return os.stat_result(fields)

    monkeypatch.setattr(os, "fstat", fstat)
    with pytest.raises(VaultError, match="private"):
        read_key(key, str(creds))


@pytest.mark.usefixtures("as_service_user")
def test_the_credential_is_opened_through_the_checked_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Swapping the directory after the check cannot bring in another file."""
    creds, key = _credential(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    (other / "vault-master").write_bytes(b"\x01" * 32)
    os.chmod(other / "vault-master", 0o440)
    real_ok = secret_file._credentials_dir_ok

    def swap_after_check(st: os.stat_result) -> bool:
        ok = real_ok(st)
        creds.rename(tmp_path / "moved")
        other.rename(creds)
        return ok

    monkeypatch.setattr(secret_file, "_credentials_dir_ok", swap_after_check)
    assert read_key(key, str(creds)) == KEY


@pytest.mark.usefixtures("as_service_user")
def test_a_directory_swapped_for_a_symlink_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    creds, key = _credential(tmp_path)
    real_name = secret_file._credential_name

    def swap_after_resolve(path: Path, credentials: str | None) -> tuple[str, str] | None:
        found = real_name(path, credentials)
        creds.rename(tmp_path / "moved")
        creds.symlink_to(tmp_path / "moved")
        return found

    monkeypatch.setattr(secret_file, "_credential_name", swap_after_resolve)
    with pytest.raises(VaultError, match="cannot be opened"):
        read_key(key, str(creds))
