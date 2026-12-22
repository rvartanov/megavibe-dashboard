"""The shell and the Reception: the page every person lands on.

Serves the single-page interface (plain ES modules, the vendored design
system in ``static/ds``, no build step), the text catalogues for it, and the
Reception overview: the health of every domain. The menu comes from
``/api/core/nav`` and only lists what the caller may see.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from mvd.core import i18n
from mvd.core.actions import Action, Risk
from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem, Status
from mvd.core.web import CallerDep, perform

STATIC = Path(__file__).resolve().parent / "static"

ACTIONS = (Action("ui.reception.read", Risk.READ, "action.reception.overview.read"),)


def router(core: Core) -> APIRouter:
    api = APIRouter()

    @api.get("/i18n/{language}")
    def catalogue(language: str) -> dict[str, str]:
        if language not in i18n.LANGUAGES:
            raise HTTPException(404, "unknown language")
        return dict(i18n.catalogue(language))

    @api.get("/reception")
    def reception(who: CallerDep) -> list[dict[str, Any]]:
        def overview() -> list[dict[str, Any]]:
            rows = []
            for domain in core.domains:
                if domain.name in ("core", "ui", "concierge"):
                    continue
                health = domain.health(core) if domain.health else Health(Status.OK)
                rows.append(
                    {
                        "domain": domain.name,
                        "label": domain.label,
                        "icon": domain.icon,
                        # A domain without a health check has not moved into MVD yet.
                        "moved": domain.health is not None,
                        **health.to_json(),
                    }
                )
            return rows

        return perform(core, who, "ui.reception.read", overview)

    return api


def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", media_type="text/html")


def service_worker() -> FileResponse:
    """The push service worker; never cached, so a new version takes over at once."""
    return FileResponse(
        STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"}
    )


DOMAIN = Domain(
    name="ui",
    label="domain.reception",
    icon="house",
    actions=ACTIONS,
    nav=(
        NavItem("/reception", "domain.reception", "house", "ui.reception.read"),
        # Shown to whoever may read one of the kinds the search covers.
        NavItem(
            "/search",
            "search.title",
            "search",
            "docs.page.read",
            also=(
                "communication.conversation.read",
                "docs.register.read",
                "docs.log.read",
                "tasks.task.read",
            ),
            group="estate",
        ),
    ),
    router=router,
    order=0,
)
