"""mvd-agent on a bad day: a full disk, an answer that breaks off, odd bytes from a program.
Whatever happens to one round, the agent goes on reporting. Synthetic data only."""

from __future__ import annotations

import errno
import http.client
import sys
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from mvd_agent import cli, client, collect, logs
from mvd_agent.apply import Applier, run_program
from mvd_agent.checks import host

ODD = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'caf\\xc3 ok')"]


class Cut:
    """The body of an error answer whose connection breaks off."""

    def __init__(self, broken: Exception) -> None:
        self.broken = broken

    def read(self, *_: object) -> bytes:
        raise self.broken

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    "broken", [TimeoutError(), ConnectionResetError(), http.client.IncompleteRead(b"")]
)
def test_an_error_answer_that_breaks_off_keeps_its_status(
    monkeypatch: pytest.MonkeyPatch, broken: Exception
) -> None:
    class Opener:
        def open(self, *_: object, **__: object) -> Any:
            body: Any = Cut(broken)
            raise urllib.error.HTTPError("https://mvd.example.test", 502, "", Message(), body)

    monkeypatch.setattr(client, "_OPENER", Opener())
    with pytest.raises(client.AgentError) as told:
        client.call("https://mvd.example.test", "GET", "/api")
    assert told.value.params["status"] == 502
    assert told.value.away


def test_odd_bytes_from_a_program_do_not_stop_the_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert collect.said(ODD) == "caf\ufffd ok"
    assert run_program(ODD) == (0, "caf\ufffd ok")
    real = host.subprocess.run
    monkeypatch.setattr(host.subprocess, "run", lambda _argv, **more: real(ODD, **more))
    assert host._systemctl("show") == "caf\ufffd ok"


def test_caddy_that_breaks_off_gives_no_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    def urlopen(*_: object, **__: object) -> Any:
        raise http.client.BadStatusLine("")

    monkeypatch.setattr(collect.urllib.request, "urlopen", urlopen)
    assert collect.caddy_config("http://127.0.0.1:2019") is None


def _applier(folder: Path) -> Applier:
    return Applier(
        managed=folder / "mvd.caddy",
        caddyfile=folder / "Caddyfile",
        caddy="caddy",
        admin="http://127.0.0.1:2019",
        run=lambda _: (0, ""),
        running=lambda: None,
    )


def _desired(revision: int) -> dict[str, Any]:
    header = "# Managed by MVD: changes here are overwritten."
    return {"revision": revision, "file": f"{header} Revision {revision}.\n", "routes": []}


def test_a_full_disk_is_told_as_a_change_that_did_not_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    applier = _applier(tmp_path)
    assert applier.step(_desired(1)) == (1, True, None)
    applier.delivered()

    def full(_: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("mvd_agent.apply.os.fsync", full)
    assert applier.step(_desired(2)) == (2, False, "apply_failed")
    applier.delivered()
    assert applier.step(_desired(2)) is None  # not over and over
    assert applier.managed.read_text() == _desired(1)["file"]
    assert list(tmp_path.iterdir()) == [applier.managed]


def test_a_managed_file_that_is_no_text_is_someone_elses(tmp_path: Path) -> None:
    applier = _applier(tmp_path)
    applier.managed.write_bytes(b"\xff\xfe odd")
    assert applier.step(_desired(1)) == (1, False, "managed_foreign")
    assert applier.managed.read_bytes() == b"\xff\xfe odd"


class Stop(Exception):
    pass


def test_a_fault_in_one_round_does_not_end_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    token = tmp_path / "token"
    token.write_text("made-up\n")
    token.chmod(0o600)
    sent: list[str] = []
    naps: list[int] = []

    def call(_base: str, _method: str, path: str, *_: object, **__: object) -> Any:
        sent.append(path.partition("?")[0])
        return {}

    def build(*_: object, **__: object) -> dict[str, Any]:
        if not naps:
            raise RuntimeError("made up")
        return {}

    def sleep(seconds: int) -> None:
        naps.append(seconds)
        if len(naps) == 2:
            raise Stop

    monkeypatch.setattr(cli, "call", call)
    monkeypatch.setattr(cli, "build_report", build)
    monkeypatch.setattr(cli, "_sleep", sleep)
    argv = ["report", "--url", "https://mvd.example.test", "--token-file", str(token)]
    with pytest.raises(Stop):
        cli.main(argv)
    assert "/api/system/agent/report" in sent  # the second round
    assert "RuntimeError" in capsys.readouterr().err
    naps.clear()
    with pytest.raises(RuntimeError):  # asked for by a person: they see what went wrong
        cli.main([*argv, "--once"])


def test_a_key_file_left_empty_by_a_power_cut_is_made_again(tmp_path: Path) -> None:
    path = tmp_path / "key"
    path.touch()
    key = logs.secret_key(path)
    assert len(key) == 32
    assert logs.secret_key(path) == key
    path.write_text("ab\n")  # something else is wrong: a person has to look
    with pytest.raises(ValueError, match="damaged"):
        logs.secret_key(path)
