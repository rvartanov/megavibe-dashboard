#!/usr/bin/env python3
"""A stand-in for the ``caddy`` program, for tests: no real Caddy is needed.

``validate --config FILE`` exits 1 when the environment variable FAKE_CADDY_REJECT is set.
``run --config FILE`` serves the admin interface on the Unix socket named in the configuration
(``GET /config/``, ``POST /load``) and writes every loaded configuration to ``loaded.json`` next
to the socket, until it gets SIGTERM.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socketserver
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any


def _socket_path(config: dict[str, Any]) -> str:
    listen = str(config["admin"]["listen"])
    return listen.removeprefix("unix/").split("|")[0]


def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[2] != "--config":
        return 2
    config = json.loads(Path(argv[3]).read_text())
    if argv[1] == "validate":
        return 1 if os.environ.get("FAKE_CADDY_REJECT") else 0
    if argv[1] != "run":
        return 2
    path = _socket_path(config)
    loaded = Path(path).with_name("loaded.json")
    loaded.write_text(json.dumps(config))
    current = {"config": config}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            return None

        def _answer(self, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _bad_host(self) -> bool:
            # Real Caddy checks the Host header of its admin interface.
            if self.headers.get("Host") == "127.0.0.1":
                return False
            self.send_error(403, "host not allowed")
            return True

        def do_GET(self) -> None:
            if self._bad_host():
                return
            self._answer(json.dumps(current["config"]).encode())

        def do_POST(self) -> None:
            if self._bad_host():
                return
            size = int(self.headers.get("Content-Length", "0"))
            current["config"] = json.loads(self.rfile.read(size))
            loaded.write_text(json.dumps(current["config"]))
            self._answer(b"")

    with socketserver.UnixStreamServer(path, Handler) as server:

        def stop(*_: object) -> None:
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, stop)
        with contextlib.suppress(KeyboardInterrupt):
            server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
