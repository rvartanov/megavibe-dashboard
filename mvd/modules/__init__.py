"""Modules: programs outside MVD that an AI reaches through MVD (ADR 0027).

A module is a registered service with a manifest: it says which actions it has, and a person says
yes to exactly that text. MVD then shows an action as a tool to an agent that has the right to it
and whose connection was given the module, checks each call, and passes it on with a proof that is
for that one call (:mod:`mvd.core.module_calls`). Step 1: only actions that read, only for agents,
only on private entrances.

- ``modules.module.manage`` (risky): register, approve, turn off and remove a module, and choose
  which connection sees it. For a person only.
- ``modules.action.read`` on ``module:<name>/<action>``: use one action, or with
  ``module:<name>`` all of them that read. Only a right that names the module counts.
"""

from __future__ import annotations

from mvd.core import context, domain, packages
from mvd.core.actions import Action, Risk
from mvd.core.identity import Principal
from mvd.core.permissions import valid_scope
from mvd.core.tools import Tool
from mvd.modules import store, web
from mvd.modules.manifest import ACTION, NAME
from mvd.modules.service import MANAGE, READ, Service

ACTIONS = (
    Action(
        MANAGE, Risk.RISKY, "action.modules.module.manage", person_decides=True, proposable=False
    ),
    Action(READ, Risk.READ, "action.modules.action.read", proposable=False, given_by=MANAGE),
)


def _scope(scope: str) -> bool:
    name, _, action = scope.removeprefix("module:").partition("/")
    return valid_scope(scope) and bool(
        NAME.fullmatch(name) and (action == "" or ACTION.fullmatch(action)) and scope[-1] != "/"
    )


def live_tools(core: context.Core, who: Principal) -> list[Tool]:
    return Service(core).tools(who)


DOMAIN = domain.Domain(
    name="modules",
    label="domain.modules",
    icon="layout-grid",
    actions=ACTIONS,
    packages=(
        packages.Part(
            "modules", look=(READ,), by_name=(MANAGE,), places=("module",), on_one=(READ,)
        ),
    ),
    schemas=(store.SCHEMA,),
    router=web.router,
    live_tools=live_tools,
    sees=web.sees,
    scope_checks={"module": _scope},
    order=75,
)
