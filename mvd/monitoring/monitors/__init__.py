"""Monitor types. Each type is a named service of the domain, never a custom job.

A pull type measures by itself: ``run(check, now)`` returns an observation and
``validate(check)`` checks its settings when the registry loads. A push type receives
observations from a service app or a script (``mvd monitoring record`` or the
``monitoring.observation.record`` action); the domain itself only notices when they stop
coming. An agent type is measured by ``mvd-agent`` on the machine the check names with
``via`` (see :mod:`mvd.monitoring.monitors.agent`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from mvd.monitoring.model import Observation
from mvd.monitoring.monitors import dns, domain, http, site, tcp, tls
from mvd.monitoring.monitors.agent import AGENT
from mvd.monitoring.monitors.common import Field
from mvd.monitoring.registry import Check, Registry, RegistryError


@dataclass(frozen=True)
class PullType:
    run: Callable[[Check, datetime], Observation]
    validate: Callable[[Check], None]
    # The settings the editor offers. Empty: such a check is added on the server only.
    fields: tuple[Field, ...] = ()


PULL: dict[str, PullType] = {
    "http": PullType(http.run, http.validate, http.FIELDS),
    "tls": PullType(tls.run, tls.validate, tls.FIELDS),
    "site": PullType(site.run, site.validate, site.FIELDS),
    "domain": PullType(domain.run, domain.validate, domain.FIELDS),
    "dns": PullType(dns.run, dns.validate, dns.FIELDS),
    "tcp": PullType(tcp.run, tcp.validate, tcp.FIELDS),
}
PUSH: frozenset[str] = frozenset({"push"})


def known_types() -> frozenset[str]:
    return frozenset(PULL) | PUSH | frozenset(AGENT)


def validate(registry: Registry) -> None:
    """Check the settings of every pull and agent check; raise RegistryError on the
    first problem."""
    for check in registry.checks.values():
        validate_check(check)


def validate_check(check: Check, pull: Mapping[str, PullType] = PULL) -> None:
    """The same for one check."""
    agent = AGENT.get(check.type)
    if agent is not None and check.via is None:
        raise RegistryError(
            f"check {check.id}: a {check.type} check needs via, the machine that measures it"
        )
    if agent is None and check.via is not None:
        raise RegistryError(f"check {check.id}: a {check.type} check takes no via")
    kind = pull.get(check.type)
    try:
        if agent is not None:
            agent(check)
        elif kind is not None:
            kind.validate(check)
    except ValueError as exc:
        raise RegistryError(str(exc)) from exc
