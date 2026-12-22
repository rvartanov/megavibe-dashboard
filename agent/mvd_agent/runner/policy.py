"""What this machine allows, whatever MVD grants: ``/etc/mvd-agent/policy.toml``.

    [role.director]
    account = "mvd-r-director"
    allow = ["actions", "ssh", "sudo", "root"]
    max_minutes = 60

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
ROLE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}", re.ASCII)
# Accounts the runner makes; the start of the name keeps them apart from every other account.
ACCOUNT = re.compile(r"mvd-r-[a-z0-9][a-z0-9-]{0,24}", re.ASCII)


@dataclass(frozen=True)
class RolePolicy:
    account: str
    allow: frozenset[str]
    max_minutes: int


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
        if set(section) != {"account", "allow", "max_minutes"}:
            raise ValueError("fields")
        account, allow, minutes = section["account"], section["allow"], section["max_minutes"]
        if not isinstance(account, str) or not ACCOUNT.fullmatch(account):
            raise ValueError("account")
        if not isinstance(allow, list) or not all(right in RIGHTS for right in allow):
            raise ValueError("allow")
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            raise ValueError("max_minutes")
        if not 1 <= minutes <= MAX_MINUTES:
            raise ValueError("max_minutes")
        roles[name] = RolePolicy(account, frozenset(allow), minutes)
    if len({role.account for role in roles.values()}) != len(roles):
        raise ValueError("two roles with one account")
    return roles
