"""MCP tools for what the pages Machines and Domains do (ADR 0023 step 4): the routes of this
server and of the machines, domains, certificates, and what a machine reported. Each calls the
function of the page's own route, so the checks, approvals and audit are the same."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter
from pydantic import ValidationError

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.route_tools import route_tool
from mvd.core.tools import Tool, ToolError
from mvd.system import actions
from mvd.system.web_machines import MAX_AHEAD, Expected, mark_expected

_PLAN = " Answers what changes, whether it is public, and the plan_id to apply it with."
_APPLY = (
    " Give the revision and plan_id of the preview; a public one needs acknowledge_public and a"
    " person's approval."
)


def tools(core: Core, errors: Any, api: APIRouter) -> list[Tool]:
    def expect(who: Principal, args: Mapping[str, Any]) -> dict[str, Any]:
        if who.kind is Kind.PERSON and who.via is None and who.standing is None:
            # As on the page, which asks for a strong sign-in.
            core.audit.append(who.actor, actions.INVENTORY_EXPECT, "machine tool", "denied")
            raise ToolError("a person says in the browser what belongs on a machine")
        name = args.get("machine")
        if not isinstance(name, str):
            raise ToolError("machine is the name of a machine")
        try:
            body = Expected.model_validate(
                {"items": args.get("items"), "ahead": args.get("ahead", False)}
            )
        except ValidationError:
            raise ToolError(
                "items is a list of kind and name, as machine_details shows; with ahead at most"
                f" {MAX_AHEAD} exact names, no errors and no port from 32768 up"
            ) from None
        return mark_expected(core, errors, who, name, body)

    machine = {"name": "machine"}
    return [
        route_tool(
            api,
            "read_status",
            "system_status",
            "Whether this server's own Caddy works, and whether changes to its routes are paused.",
            action=actions.ROUTE_READ,
        ),
        route_tool(
            api,
            "read_routes",
            "system_routes",
            "The routes of this server (which address goes to which service) with their revision.",
            action=actions.ROUTE_READ,
        ),
        route_tool(
            api,
            "preview",
            "system_route_preview",
            "Preview a change to the routes of this server: save_route (with route), remove_route"
            " (with route_id) or rollback (to the version before)." + _PLAN,
            action=actions.ROUTE_PREVIEW,
        ),
        route_tool(
            api,
            "apply",
            "system_route_apply",
            "Save or remove a route of this server, as previewed." + _APPLY,
            action=actions.ROUTE_APPLY,
            read_only=False,
            must=("plan_id",),
        ),
        route_tool(
            api,
            "rollback",
            "system_route_rollback",
            "Go back to the version of this server's routes before the last change." + _APPLY,
            action=actions.ROUTE_ROLLBACK,
            read_only=False,
            must=("plan_id",),
        ),
        route_tool(
            api,
            "recheck",
            "system_recheck",
            "Compare this server's Caddy with its routes; when they agree, a pause ends.",
            action=actions.ROUTE_RECHECK,
            read_only=False,
        ),
        route_tool(
            api,
            "read_domains",
            "system_domains",
            "The domains that routes of this server may use.",
            action=actions.DOMAIN_READ,
        ),
        route_tool(
            api,
            "save_domain",
            "system_domain_save",
            "Add a domain that routes may use, or change it. mode: existing (it serves elsewhere"
            " too) or new.",
            action=actions.DOMAIN_MANAGE,
            read_only=False,
        ),
        route_tool(
            api,
            "remove_domain",
            "system_domain_remove",
            "Take a domain off the list; not while a route uses it. DNS does not change.",
            action=actions.DOMAIN_MANAGE,
            read_only=False,
            called={"name": "domain"},
        ),
        route_tool(
            api,
            "read_certificates",
            "system_certificates",
            "The certificates of this server and of the machines you may see, the first to end"
            " first.",
            action=actions.CERTIFICATE_READ,
        ),
        route_tool(
            api,
            "read_machine",
            "machine_details",
            "What one machine last reported: services, timers, containers, apps, open ports,"
            " sites, certificates, counts of errors, and what is new there. No text of a log.",
            action=actions.MACHINE_READ,
            called=machine,
        ),
        Tool(
            "machine_expect",
            "Say that something new on a machine belongs there (new in machine_details), so its"
            " warning ends. With ahead: before you install or start something yourself, so it gives"
            " no warning when it comes within a day. Changes nothing on the machine.",
            expect,
            action=actions.INVENTORY_EXPECT,
            read_only=False,
            schema={
                "type": "object",
                "properties": {
                    "machine": {"type": "string", "maxLength": 31},
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 100,
                        "items": {
                            "type": "object",
                            "properties": {
                                "kind": {
                                    "type": "string",
                                    "enum": ["service", "timer", "container", "port", "error"],
                                },
                                "name": {"type": "string", "minLength": 1, "maxLength": 253},
                            },
                            "required": ["kind", "name"],
                            "additionalProperties": False,
                        },
                    },
                    "ahead": {"type": "boolean", "default": False},
                },
                "required": ["machine", "items"],
                "additionalProperties": False,
            },
        ),
        route_tool(
            api,
            "machine_routes",
            "machine_routes",
            "The routes MVD manages on one machine, with their revision and whether the machine"
            " has them.",
            action=actions.ROUTE_READ,
            called=machine,
        ),
        route_tool(
            api,
            "preview_machine",
            "machine_route_preview",
            "Preview a change to the routes on one machine: save_route (with route), remove_route"
            " (with route_id) or rollback." + _PLAN,
            action=actions.ROUTE_PREVIEW,
            called=machine,
        ),
        route_tool(
            api,
            "apply_machine",
            "machine_route_apply",
            "Change the routes on one machine, as previewed." + _APPLY + " When the preview says"
            " handwritten, it replaces something made by hand and needs acknowledge_handwritten."
            " When it says wildcards, it takes the name away from a wildcard site and needs"
            " acknowledge_wildcard.",
            action=actions.ROUTE_APPLY,
            read_only=False,
            called=machine,
        ),
    ]
