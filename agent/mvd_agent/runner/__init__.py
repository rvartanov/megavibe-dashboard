"""The runner: the part of a machine that carries out orders from MVD (ADR 0016).

It is a program of its own, apart from ``mvd-agent``. It runs as root without a network; the
agent only hands it orders. This package decides **whether** an order may run and exactly
**what** then runs (:meth:`mvd_agent.runner.gate.Gate.decide`). It trusts nothing that the
agent says: the order carries MVD's signature, and the files of root on this machine have the
last word.

Nothing here starts a command yet, and no machine uses it.

Needs the extra ``mvd-agent[runner]`` (``cryptography``); a machine that only reports does not.
"""

from __future__ import annotations


class Refused(Exception):
    """An order that is not carried out. The code says why and holds nothing of the order."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code
