"""What a person set aside, under ``/api/core/later`` (ADR 0025 decision 16): only their own list,
only from their own browser session. It gives no right and shows nothing but keys the page gave."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from mvd.core.context import Core
from mvd.core.later import LaterError
from mvd.core.web_push import PersonDep

STATUS = {"invalid": 422, "too_long": 409, "too_many": 409}


class SetAside(BaseModel):
    item: str = Field(max_length=300)
    state: str = Field(max_length=64)
    when: str = Field(max_length=10)


class Back(BaseModel):
    item: str = Field(max_length=300)


def routes(api: APIRouter, core: Core) -> None:
    @api.get("/later")
    def listed(who: PersonDep) -> dict[str, Any]:
        return core.later.listed(who.id)

    @api.post("/later")
    def set_aside(body: SetAside, who: PersonDep) -> dict[str, Any]:
        try:
            return core.later.put(who.id, body.item, body.state, body.when)
        except LaterError as exc:
            raise HTTPException(STATUS[exc.code], str(exc)) from None

    @api.post("/later/back")
    def back(body: Back, who: PersonDep) -> dict[str, Any]:
        return core.later.back(who.id, body.item)
