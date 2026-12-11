"""The real :class:`mvd.system.edge.Edge` with the ``tailscale`` program replaced by a small
model of its Serve status, for tests. Synthetic data only."""

from __future__ import annotations

import copy
from typing import Any

from mvd.system.edge import Edge
from mvd.system.errors import RuntimeFailure

HOST = "node-a.tail-example.ts.net"


def entry(port: int, public: bool = False, backend: int | None = None) -> dict[str, Any]:
    """The Serve status of one port, as ``tailscale serve status --json`` shows it."""
    name = f"{HOST}:{port}"
    target = port + 20_000 if backend is None else backend
    return {
        "TCP": {str(port): {"HTTPS": True}},
        "Web": {name: {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{target}"}}}},
        "AllowFunnel": {name: True} if public else {},
    }


class TailscaleStub(Edge):
    """Edge over a dictionary. ``run`` understands ``serve|funnel --bg --https=N URL`` and
    ``serve|funnel --https=N off``."""

    def __init__(self, *entries: dict[str, Any]) -> None:
        super().__init__()
        self.doc: dict[str, Any] = {"TCP": {}, "Web": {}, "AllowFunnel": {}}
        for one in entries:
            self.put(one)
        self.calls: list[list[str]] = []
        self.unreadable = False
        self.wrong_result = False  # the entry made by ``--bg`` is not what was asked for

    def put(self, one: dict[str, Any]) -> None:
        for key in ("TCP", "Web", "AllowFunnel"):
            self.doc[key].update(one[key])

    def drop(self, port: int) -> None:
        self.doc["TCP"].pop(str(port), None)
        for name in [n for n in self.doc["Web"] if n.endswith(f":{port}")]:
            self.doc["Web"].pop(name)
            self.doc["AllowFunnel"].pop(name, None)

    def snapshot(self) -> dict[str, Any]:
        if self.unreadable:
            raise RuntimeFailure("tailscale_failed")
        return copy.deepcopy(self.doc)

    def hostname(self) -> str:
        return HOST

    def run(self, args: list[str]) -> bytes:
        self.calls.append(args)
        mode = args[0]
        port = int(next(a for a in args if a.startswith("--https=")).split("=")[1])
        if args[-1] == "off":
            self.drop(port)
        else:
            backend = int(args[-1].rsplit(":", 1)[1])
            self.put(entry(port, mode == "funnel", backend + 1 if self.wrong_result else backend))
        return b""
