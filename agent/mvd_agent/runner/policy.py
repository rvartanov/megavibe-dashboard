"""What this machine allows, whatever MVD grants: ``/etc/mvd-agent/policy.toml``.

    [role.director]
    account = "mvd-r-director"
    allow = ["actions", "ssh", "sudo", "root"]
    max_minutes = 60

    [role.director.agents]       # optional: every agent with this role has its own folder
    at_once = 2                  # commands of one agent at the same time
    memory_percent = 40          # of the machine, for one command

Only root can write the file, and MVD can only read what it says. A role that is not in it can do
nothing here, and without the file nobody can.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mvd_agent.runner import Refused, trusted

RIGHTS = ("actions", "ssh", "sudo", "root")
SESSION_RIGHTS = ("ssh", "root")  # any command, but only within a session
MAX_MINUTES = 60
MAX_AT_ONCE = 8  # commands on this machine, of all roles together
MEMORY_PERCENT = 80
ROLE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}", re.ASCII)
# Accounts the runner makes; the start of the name keeps them apart from every other account.
ACCOUNT = re.compile(r"mvd-r-[a-z0-9][a-z0-9-]{0,24}", re.ASCII)


@dataclass(frozen=True)
class RolePolicy:
    account: str
    allow: frozenset[str]
    max_minutes: int
    at_once: int | None = None  # per agent; None: the agents of this role share one folder
    memory_percent: int = MEMORY_PERCENT


@dataclass(frozen=True)
class Policy:
    digest: str
    roles: dict[str, RolePolicy]

    def role(self, name: str, right: str) -> RolePolicy:
        """What the role may do here; ``Refused`` when that does not include ``right``."""
        found = self.roles.get(name)
        if found is None or right not in found.allow:
            raise Refused("not_allowed_here")
        return found


def load(path: Path, owner: int = trusted.ROOT) -> Policy:
    data = trusted.read(path, "policy_unusable", owner)
    try:
        roles = _roles(tomllib.loads(data.decode("utf-8")))
    except (ValueError, RecursionError):  # not UTF-8, not TOML, or not a policy
        raise Refused("policy_unusable") from None
    return Policy(hashlib.sha256(data).hexdigest(), roles)


def _roles(raw: dict[str, Any]) -> dict[str, RolePolicy]:
    if set(raw) != {"role"} or not isinstance(raw["role"], dict):
        raise ValueError("only [role.<name>] sections")
    roles: dict[str, RolePolicy] = {}
    for name, section in raw["role"].items():
        if not ROLE.fullmatch(name) or not isinstance(section, dict):
            raise ValueError("role")
        if set(section) - {"agents"} != {"account", "allow", "max_minutes"}:
            raise ValueError("fields")
        account, allow, minutes = section["account"], section["allow"], section["max_minutes"]
        if not isinstance(account, str) or not ACCOUNT.fullmatch(account):
            raise ValueError("account")
        if not isinstance(allow, list) or not all(right in RIGHTS for right in allow):
            raise ValueError("allow")
        if not _within(minutes, MAX_MINUTES):
            raise ValueError("max_minutes")
        at_once, memory = _agents(section["agents"]) if "agents" in section else NO_AGENTS
        roles[name] = RolePolicy(account, frozenset(allow), minutes, at_once, memory)
    if len({role.account for role in roles.values()}) != len(roles):
        raise ValueError("two roles with one account")
    return roles


NO_AGENTS = (None, MEMORY_PERCENT)


def _agents(raw: object) -> tuple[int, int]:
    if not isinstance(raw, dict) or set(raw) != {"at_once", "memory_percent"}:
        raise ValueError("agents")
    if not _within(raw["at_once"], MAX_AT_ONCE):
        raise ValueError("at_once")
    if not _within(raw["memory_percent"], MEMORY_PERCENT):
        raise ValueError("memory_percent")
    return raw["at_once"], raw["memory_percent"]


def _within(value: object, most: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= most
