"""The Concierge: the fixed chat panel that explains and steers the estate.

AI is a layer, not a dependency (ADR 0001). Without an AI provider the
Concierge still answers: it says what it can do and points to the place in
the dashboard. When a provider is added it acts only through registered
actions with the asker's own grants; text in a chat never grants authority.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from mvd.core.actions import Action, Risk
from mvd.core.context import Core
from mvd.core.domain import Domain
from mvd.core.web import CallerDep, perform

ACTIONS = (Action("concierge.chat.ask", Risk.READ, "action.concierge.chat.ask"),)


class Question(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


def router(core: Core) -> APIRouter:
    api = APIRouter()

    @api.post("/ask")
    def ask(body: Question, who: CallerDep) -> dict[str, Any]:
        def answer() -> dict[str, Any]:
            allowed = set(core.permissions.allowed_actions(who))
            places = [
                {"path": item.path, "label": item.label}
                for domain in core.domains
                for item in domain.nav
                if item.action in allowed
            ]
            return {"reply": "concierge.no_ai", "places": places}

        return perform(core, who, "concierge.chat.ask", answer)

    return api


DOMAIN = Domain(
    name="concierge",
    label="domain.concierge",
    icon="concierge-bell",
    actions=ACTIONS,
    router=router,
    order=900,
)
