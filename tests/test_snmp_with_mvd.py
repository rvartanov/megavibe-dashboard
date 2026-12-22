"""A network device from its SNMPv3 answer to the notice (issue #19): a made-up router on
loopback, the real agent and the real MVD app with its vault. Synthetic data only."""

from __future__ import annotations

import io
import json
import shutil
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mvd_agent import cli, collect, vault
from mvd_agent.client import AgentError
from pysnmp.proto import rfc1902
from snmp_device import AUTH, IN_ERRORS, PRIV, STATUS, UPTIME, USER, Device, router, running
from strong import strong_headers

from mvd import monitoring, security
from mvd.app import DOMAINS, build_core, create_app
from mvd.core.identity import Kind

EXAMPLE_VAULT = Path(__file__).parent / "fixtures" / "security" / "ss-vault-v3.sqlite3"
URL = "https://mvd.example.test"
FOLDER = "shared/network"
WAN = 2  # its row on the made-up router


def registry(port: int) -> str:
    return f"""
[[system]]
id = "home-net"
kind = "network"

[[check]]
id = "router.wan"
system = "home-net"
type = "snmp"
via = "server-a"
host = "127.0.0.1"
port = {port}
interfaces = ["wan"]
credential = "{FOLDER}/router"
interval_seconds = 60
"""


def test_connection_down_and_errors_give_a_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    with running(router()) as device:
        kept = _follow(device, tmp_path, monkeypatch)
    printed = capsys.readouterr()
    everything = kept + printed.out + printed.err + caplog.text
    vault_token = (tmp_path / "vault-token").read_text()
    for secret in (AUTH, PRIV, vault_token):
        assert secret not in everything


def _follow(device: Device, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Runs the whole story; returns all that was mailed and stored."""
    now = [datetime(2026, 12, 11, 12, 0, tzinfo=UTC)]
    file = tmp_path / "monitoring.toml"
    file.write_text(registry(device.port))
    (tmp_path / "pw").write_text("pw\n")
    mails: list[str] = []
    watching = monitoring.Settings(
        registry=file,
        clock=lambda: now[0],
        environ={
            "MVD_MONITORING_SMTP_HOST": "smtp.example.test",
            "MVD_MONITORING_SMTP_USER": "alerts@example.test",
            "MVD_MONITORING_MAIL_SENDER": "alerts@example.test",
            "MVD_MONITORING_MAIL_RECIPIENT": "person@example.test",
            "MVD_MONITORING_SMTP_PASSWORD_FILE": str(tmp_path / "pw"),
        },
        send=lambda mail, config: mails.append(repr(mail)),
    )
    (tmp_path / "vault").mkdir(mode=0o700)
    shutil.copyfile(EXAMPLE_VAULT, tmp_path / "vault" / "store.sqlite3")
    (tmp_path / "vault" / "store.sqlite3").chmod(0o600)
    keeping = security.Settings(directory=tmp_path / "vault", key=bytes(range(32)))
    own = {"monitoring": monitoring.domain(watching), "security": security.domain(keeping)}
    core = build_core(tmp_path / "data", domains=[own.get(d.name, d) for d in DOMAINS])
    client = TestClient(create_app(core))

    def call(base: str, method: str, path: str, body: Any = None, token: str | None = None) -> Any:
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        answer = client.request(method, path, json=body, headers=headers)
        if answer.status_code >= 400:
            raise AgentError("error.http", status=answer.status_code, code=answer.text)
        return answer.json()

    monkeypatch.setattr(cli, "call", call)
    monkeypatch.setattr(vault, "call", call)
    monkeypatch.setattr(collect, "caddy_config", lambda admin: None)

    # The sign-in is in the vault; a role of its own reads that one folder.
    person = core.identities.add("operator", Kind.PERSON)
    core.permissions.grant(person, by=person, bootstrap=True, pattern="system.machine.manage")
    for pattern in ("security.secret.write", "security.folder.create"):
        core.permissions.grant(
            person, by=person, bootstrap=True, pattern=pattern, scope="vault:shared"
        )
    operator = core.identities.issue_token(person.id, "t")[1]
    sign_in = json.dumps({"user": USER, "auth_password": AUTH, "priv_password": PRIV})
    item = {"folder": FOLDER, "name": "router", "secret": sign_in}
    call(URL, "POST", "/api/security/folders", {"name": FOLDER}, token=operator)
    call(URL, "PUT", "/api/security/secrets", item, token=operator)
    reader = core.identities.add("network-reader", Kind.AGENT)
    core.permissions.grant(
        reader,
        by=person,
        bootstrap=True,
        pattern="security.secret.read",
        scope=f"vault:{FOLDER}",
    )
    vault_token = tmp_path / "vault-token"
    vault_token.write_text(core.identities.issue_token(reader.id, "t")[1])
    vault_token.chmod(0o600)

    made = client.post(
        "/api/system/machines", json={"name": "server-a"}, headers=strong_headers(core, operator)
    )
    code = made.json()["code"]
    monkeypatch.setattr("sys.stdin", io.StringIO(code + "\n"))
    token_file = str(tmp_path / "agent-token")
    enrol = ["enrol", "--url", URL, "--machine", "server-a", "--token-file", token_file]
    assert cli.main(enrol) == 0

    def wan(status: int, errors: int) -> Callable[[], None]:
        def change() -> None:
            device.values[f"{STATUS}.{WAN}"] = rfc1902.Integer32(status)
            device.values[f"{IN_ERRORS}.{WAN}"] = rfc1902.Counter32(errors)

        return change

    up, down = wan(1, 0), wan(2, 0)
    many, more = wan(1, 100), wan(1, 200)
    steps = [up, down, down, up, up, many, more]
    service = monitoring.Service(core, watching)
    seen: list[tuple[str, int]] = []
    left = iter(steps)
    next(left)()

    def minute(_: float) -> None:
        """Between two rounds of the agent: MVD's own run, then the next step a minute on."""
        service.run()
        latest = service.ledger.latest("router.wan")
        assert latest is not None
        seen.append((latest.status.value, len(mails)))
        now[0] += timedelta(seconds=60)
        ticks = 360_000 + int((now[0] - start).total_seconds()) * 100
        device.values[UPTIME] = rfc1902.TimeTicks(ticks)
        step = next(left, None)
        if step is None:
            raise KeyboardInterrupt
        step()

    start = now[0]
    real = cli.rounds_for

    def timed(args: Any, marks: Any) -> Any:
        rounds = real(args, marks)
        rounds._clock = lambda: (now[0] - start).total_seconds()
        rounds._now = lambda: now[0]
        return rounds

    monkeypatch.setattr(cli, "rounds_for", timed)
    monkeypatch.setattr(cli, "_sleep", minute)
    report = ["report", "--url", URL, "--token-file", token_file]
    assert cli.main([*report, "--vault-token-file", str(vault_token)]) == 130

    assert [status for status, _ in seen] == [
        "healthy",
        "failed",
        "failed",
        "healthy",
        "healthy",
        "degraded",
        "degraded",
    ]
    # The second bad result opens the incident; the second good one closes it.
    assert [count for _, count in seen] == [0, 0, 1, 1, 2, 2, 3]
    assert "wan" in mails[0]
    assert "write" not in device.kinds
    everything = "".join(mails) + file.read_text() + _stored(core)
    core.store.close()
    return everything


def _stored(core: Any) -> str:
    with core.store.reading() as conn:
        rows = conn.execute("SELECT body FROM monitoring_observation").fetchall()
    audit = " ".join(f"{e.actor} {e.action} {e.target} {e.outcome}" for e in core.audit.entries())
    return " ".join(str(r[0]) for r in rows) + audit
