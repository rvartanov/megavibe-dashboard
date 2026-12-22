"""The managed Caddy: its own process, its own admin socket, its own directory.

MVD runs and manages **its own** Caddy instance next to the app; a Caddy that the system runs
is never touched. The admin interface is a Unix socket (mode 0600) in the system directory, so
any MVD process on the machine (the server, the command line) can talk to the running Caddy;
only ``mvd serve`` starts and stops the process. Targets are on loopback only.
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from mvd.core.paths import ensure_private_dir
from mvd.system import model
from mvd.system.errors import RuntimeFailure

MAX_BODY = 4_000_000
PING_TIMEOUT = 4
LOAD_TIMEOUT = 30  # Caddy may take a while to apply a configuration (certificates, listeners)
# Over a Unix socket Caddy still checks the Host header of the admin interface; the loopback
# address is one it accepts.
ADMIN_HOST = "127.0.0.1"
ADMIN_SOCKET = "admin.sock"
START_TRIES = 60
EXPIRY_WARNING = timedelta(days=14)
# Caddy renews a certificate when a third of its lifetime is left. Below a sixth, renewal has
# been failing for a while, however short the lifetime is (12 hours for the local authority).
EXPIRY_WARNING_SHARE = 6


@dataclass(frozen=True)
class Certificate:
    """One certificate (or the way HTTPS is managed) for a host name."""

    domain: str
    issuer: str  # local_ca, acme or tailscale
    state: str  # valid, expiring, expired, not_in_storage, managed, no_openssl
    expires: datetime | None = None

    def days_left(self, now: datetime) -> int | None:
        return None if self.expires is None else (self.expires - now).days

    def to_json(self, now: datetime) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "issuer": self.issuer,
            "state": self.state,
            "expires": None if self.expires is None else self.expires.isoformat(),
            "days_left": self.days_left(now),
        }


class Runtime(Protocol):
    """What the service needs from the managed Caddy; tests replace it."""

    def ping(self) -> bool: ...

    def config(self, state: model.State) -> dict[str, Any]: ...

    def validate(self, doc: dict[str, Any]) -> None: ...

    def load(self, doc: dict[str, Any]) -> None: ...

    def certificates(self, routes: Iterable[model.Route], now: datetime) -> list[Certificate]: ...


def encoded(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


class _Unix(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float = PING_TIMEOUT) -> None:
        super().__init__(ADMIN_HOST, timeout=timeout)
        self.path = os.fspath(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def expiry_state(expires: datetime, now: datetime, starts: datetime | None = None) -> str:
    """``valid``, ``expiring`` or ``expired``, judged by the certificate's own lifetime.

    It is expiring in its last 14 days, or in the last sixth of its lifetime when that is
    shorter. Without a (sensible) start only the 14 days count.
    """
    if expires <= now:
        return "expired"
    warning = EXPIRY_WARNING
    if starts is not None and starts < expires:
        warning = min(warning, (expires - starts) / EXPIRY_WARNING_SHARE)
    return "expiring" if expires - now <= warning else "valid"


class CaddyRuntime:
    """The real thing: a Caddy binary and a directory."""

    def __init__(
        self,
        directory: Path,
        binary: Path | str,
        port: int,
        public_http: int | None = None,
        public_https: int | None = None,
    ) -> None:
        self.directory = Path(directory)
        self.port = port
        self.public_http = public_http
        self.public_https = public_https
        self.binary = str(Path(shutil.which(str(binary)) or str(binary)).resolve())
        self.admin = self.directory / ADMIN_SOCKET
        self.process: subprocess.Popen[bytes] | None = None

    def _check_ready(self) -> None:
        if not os.access(self.binary, os.X_OK):
            raise RuntimeFailure("runtime_down")
        ensure_private_dir(self.directory)
        if len(os.fsencode(self.admin)) > 95 or "|" in str(self.admin):
            raise RuntimeFailure("runtime_down")  # a Unix socket path has a length limit

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            XDG_CONFIG_HOME=str(self.directory / "caddy-config"),
            XDG_DATA_HOME=str(self.directory / "caddy-data"),
        )
        env.pop("CADDY_ADMIN", None)
        return env

    def config(self, state: model.State) -> dict[str, Any]:
        doc = model.render_caddy(
            state.routes,
            self.port,
            public_http_port=self.public_http,
            public_https_port=self.public_https,
        )
        doc["admin"] = {"listen": f"unix/{self.admin}|0600", "config": {"persist": False}}
        return doc

    def validate(self, doc: dict[str, Any]) -> None:
        self._check_ready()
        fd, tmp = tempfile.mkstemp(prefix=".candidate-", suffix=".json", dir=self.directory)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(encoded(doc))
            with tempfile.TemporaryDirectory(prefix=".check-", dir=self.directory) as scratch:
                env = dict(
                    self._env(),
                    XDG_CONFIG_HOME=scratch + "/config",
                    XDG_DATA_HOME=scratch + "/data",
                )
                try:
                    out = subprocess.run(  # noqa: S603 - fixed arguments, absolute binary
                        [self.binary, "validate", "--config", tmp],
                        env=env,
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        timeout=12,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    raise RuntimeFailure("caddy_rejected") from None
            if out.returncode:
                raise RuntimeFailure("caddy_rejected")
        finally:
            os.unlink(tmp)

    def _request(
        self, method: str, path: str, body: bytes | None = None, timeout: float = PING_TIMEOUT
    ) -> bytes:
        conn = _Unix(self.admin, timeout)
        try:
            conn.request(method, path, body=body, headers={"Content-Type": "application/json"})
            res = conn.getresponse()
            data = res.read(MAX_BODY + 1)
            if res.status != 200 or len(data) > MAX_BODY:
                raise OSError("Caddy did not accept the request")
            return data
        finally:
            conn.close()

    def ping(self) -> bool:
        try:
            self._request("GET", "/config/admin")  # a small part of the configuration
        except (OSError, http.client.HTTPException):
            return False
        return True

    def load(self, doc: dict[str, Any]) -> None:
        try:
            self._request("POST", "/load", encoded(doc), LOAD_TIMEOUT)
        except (OSError, http.client.HTTPException):
            raise RuntimeFailure("runtime_down") from None

    # -- the process (only ``mvd serve``) -----------------------------------------------

    def start(self, state: model.State) -> bool:
        """Start the Caddy with ``state``; an instance that answers already is adopted.

        Returns True when this call started the process (and so must stop it).
        """
        self._check_ready()
        doc = self.config(state)
        try:
            kind = self.admin.lstat().st_mode  # lstat: a symlink is never followed
        except FileNotFoundError:
            kind = None
        if kind is not None:
            if not stat.S_ISSOCK(kind):
                raise RuntimeFailure("runtime_down")
            if self.ping():
                self.load(doc)
                return False
            self.admin.unlink()
        self.validate(doc)
        path = self.directory / "run.json"
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(encoded(doc))
        os.replace(tmp, path)
        log = os.open(
            self.directory / "caddy.log",
            os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW,
            0o600,
        )
        try:
            self.process = subprocess.Popen(  # noqa: S603 - fixed arguments, absolute binary
                [self.binary, "run", "--config", str(path)],
                env=self._env(),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
            )
        finally:
            os.close(log)
        for _ in range(START_TRIES):
            if self.process.poll() is not None:
                raise RuntimeFailure("runtime_down")
            if self.ping():
                return True
            time.sleep(0.1)
        self.stop()
        raise RuntimeFailure("runtime_down")

    def stop(self) -> None:
        process = self.process
        if process is not None and process.poll() is None:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    # -- certificates -------------------------------------------------------------------

    def certificates(self, routes: Iterable[model.Route], now: datetime) -> list[Certificate]:
        """The expiry of the certificates in this Caddy's own storage (nothing is issued)."""
        base = self.directory / "caddy-data/caddy/certificates"
        openssl = shutil.which("openssl")
        found: list[Certificate] = []
        seen: set[tuple[str, str]] = set()
        for route in sorted(routes, key=lambda r: (r.domain, r.access)):
            if route.tls == "off" or (route.domain, route.tls) in seen:
                continue
            seen.add((route.domain, route.tls))
            issuer = {"internal": "local_ca", "acme": "acme", "tailscale": "tailscale"}[route.tls]
            if route.tls == "tailscale":
                found.append(Certificate(route.domain, issuer, "managed"))
            elif not openssl:
                found.append(Certificate(route.domain, issuer, "no_openssl"))
            else:
                validity = _newest_validity(base, route, openssl)
                if validity is None:
                    found.append(Certificate(route.domain, issuer, "not_in_storage"))
                else:
                    starts, expires = validity
                    state = expiry_state(expires, now, starts)
                    found.append(Certificate(route.domain, issuer, state, expires))
        return found


def _newest_validity(
    base: Path, route: model.Route, openssl: str
) -> tuple[datetime, datetime] | None:
    """The start and the end of the stored certificate that lasts longest."""
    found: list[tuple[datetime, datetime]] = []
    try:
        folders = list(base.iterdir())[:35]
    except OSError:
        folders = []
    for folder in folders:
        if (route.tls == "internal") != (folder.name == "local"):
            continue
        cert = folder / route.domain / (route.domain + ".crt")
        try:
            if (
                not cert.is_file()
                or cert.is_symlink()
                or base.resolve() not in cert.resolve().parents
            ):
                continue
            raw = subprocess.run(  # noqa: S603 - fixed arguments, absolute binary
                [openssl, "x509", "-noout", "-startdate", "-enddate", "-in", str(cert)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=2,
                check=True,
            )
            dates = dict(
                line.split("=", 1) for line in raw.stdout.decode("ascii").splitlines() if line
            )
            starts, expires = (
                datetime.fromtimestamp(ssl.cert_time_to_seconds(dates[name]), UTC)
                for name in ("notBefore", "notAfter")
            )
            found.append((starts, expires))
        except (KeyError, ValueError, OSError, subprocess.SubprocessError):
            continue
    return max(found, key=lambda dates: dates[1]) if found else None
