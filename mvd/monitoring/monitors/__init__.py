"""Monitor types. Each type is a named service of the domain, never a custom job.

A pull type measures by itself: ``run(check, now)`` returns an observation and
``validate(check)`` checks its settings when the registry loads. A push type receives
observations from a service app or a script (``mvd monitoring record`` or the
``monitoring.observation.record`` action); the domain itself only notices when they stop
coming.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from mvd.monitoring.model import Observation
from mvd.monitoring.monitors import dns, domain, http, site, tcp, tls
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
    return frozenset(PULL) | PUSH


def validate(registry: Registry) -> None:
    """Check the settings of every pull check; raise RegistryError on the first problem."""
    for check in registry.checks.values():
        pull = PULL.get(check.type)
        if pull is None:
            continue
        try:
            pull.validate(check)
        except ValueError as exc:
            raise RegistryError(str(exc)) from exc
