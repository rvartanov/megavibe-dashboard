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
from dataclasses import dataclass, replace
from datetime import datetime

from mvd.monitoring.model import Observation
from mvd.monitoring.monitors import dns, domain, http, line, repository, site, tcp, tls, usage
from mvd.monitoring.monitors.agent import AGENT
from mvd.monitoring.monitors.agent_fields import AGENT_FIELDS, AWAY_FIELD
from mvd.monitoring.monitors.common import Field
from mvd.monitoring.registry import AWAY, MAX_AWAY_DAYS, Check, Registry, RegistryError


@dataclass(frozen=True)
class PullType:
    run: Callable[[Check, datetime], Observation]
    validate: Callable[[Check], None]
    # The settings the editor offers. Empty: such a check is added on the server only.
    fields: tuple[Field, ...] = ()
    # Asks several questions in one look, so it takes seconds: such checks come after the
    # quick ones in a pass and get a small part of it (``runner.SLOW_SECONDS``).
    slow: bool = False


@dataclass(frozen=True)
class PushType:
    """``validate`` checks the settings; ``receive`` may judge a report before it counts."""

    validate: Callable[[Check], None] = lambda check: None
    receive: Callable[[Check, Observation], Observation] = lambda check, report: report
    fields: tuple[Field, ...] = ()


@dataclass(frozen=True)
class AgentType:
    """A check of a machine's agent that may be added and changed with the editor. The agent
    module has the rules for its settings."""

    fields: tuple[Field, ...]


PULL: dict[str, PullType] = {
    "http": PullType(http.run, http.validate, http.FIELDS),
    "tls": PullType(tls.run, tls.validate, tls.FIELDS),
    "site": PullType(site.run, site.validate, site.FIELDS, slow=True),
    "domain": PullType(domain.run, domain.validate, domain.FIELDS),
    "dns": PullType(dns.run, dns.validate, dns.FIELDS),
    "tcp": PullType(tcp.run, tcp.validate, tcp.FIELDS),
    line.TYPE: PullType(line.run, line.validate, line.FIELDS),
    # On its own it can reach nothing; the service puts the app's connection in (``Settings``).
    repository.TYPE: PullType(
        repository.monitor(None), repository.validate, repository.FIELDS, slow=True
    ),
    # Without keys; the service gives those of Settings.
    usage.TYPE: PullType(
        usage.monitor(lambda provider: None), usage.validate, usage.FIELDS, slow=True
    ),
}
PUSH: Mapping[str, PushType] = {
    "push": PushType(),
    usage.PUSH_TYPE: PushType(usage.validate_push, usage.judge_push, usage.PUSH_FIELDS),
}
# Not every type of AGENT: the others are for ``mvd monitoring merge`` on the server.
AGENT_EDITABLE: Mapping[str, AgentType] = {
    name: AgentType((*fields, AWAY_FIELD)) for name, fields in AGENT_FIELDS.items()
}


def known_types() -> frozenset[str]:
    return frozenset(PULL) | frozenset(PUSH) | frozenset(AGENT)


def validate(registry: Registry) -> None:
    """Check the settings of every check; raise RegistryError on the first problem."""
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
    kind = pull.get(check.type) or PUSH.get(check.type)
    try:
        if agent is not None:
            days = check.settings.get(AWAY, 1)
            if type(days) is not int or not 1 <= days <= MAX_AWAY_DAYS:
                raise ValueError(
                    f"check {check.id}: {AWAY} must be a whole number from 1 to {MAX_AWAY_DAYS}"
                )
            agent(replace(check, settings={k: v for k, v in check.settings.items() if k != AWAY}))
        elif kind is not None:
            kind.validate(check)
    except ValueError as exc:
        raise RegistryError(str(exc)) from exc
