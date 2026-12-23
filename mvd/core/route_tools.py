"""A tool from an API route: the same function, so the same checks, approvals and audit.

For what a page does and nobody needs a call of its own shape for. The arguments of the tool are
the path and query values of the route with the fields of its body, checked the same way. A route
that looks at the browser session (it takes the ``Request``) cannot be a tool: what a person does
there needs their own sign-in. Neither can one with a check outside its function (``Depends``),
which a tool would skip.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from typing import Any, get_args

from fastapi import APIRouter, Request
from fastapi.params import Depends as Dependency
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, ValidationError, create_model
from starlette.background import BackgroundTasks

from mvd.core.identity import Principal
from mvd.core.tools import Tool, ToolError


def _model(kind: Any) -> type[BaseModel] | None:
    """The body of a route, also when it may be left out."""
    for one in (kind, *get_args(kind)):
        if isinstance(one, type) and issubclass(one, BaseModel):
            return one
    return None


def _values(name: str, model: type[BaseModel], args: Mapping[str, Any]) -> BaseModel:
    try:
        return model.model_validate(dict(args))
    except ValidationError as exc:
        # The place and the rule, never the value.
        wrong = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5])
        raise ToolError(f"{name}: {wrong}") from None


def route_tool(
    api: APIRouter,
    route: str,
    name: str,
    description: str,
    *,
    action: str,
    read_only: bool = True,
    called: Mapping[str, str] | None = None,
    must: tuple[str, ...] = (),
) -> Tool:
    """The tool ``name`` for the route whose function is called ``route``. ``called``: other names
    for its path and query values, by their name there. ``must``: fields of the body that the page
    always sends and a tool has to give too."""
    [found] = [r for r in api.routes if isinstance(r, APIRoute) and r.name == route]
    if found.dependencies:
        raise ValueError(f"tool {name}: {route} is guarded outside its function")
    endpoint = found.endpoint
    other = called or {}
    body: tuple[str, type[BaseModel]] | None = None
    needed = True  # whether the body has to be there
    plain: dict[str, str] = {}  # the tool's argument -> the function's
    fields: dict[str, Any] = {}
    for p in inspect.signature(endpoint, eval_str=True).parameters.values():
        if p.name == "who":
            continue
        if p.annotation in (Request, BackgroundTasks):
            raise ValueError(f"tool {name}: {route} takes the request")
        if any(isinstance(one, Dependency) for one in (p.default, *get_args(p.annotation))):
            raise ValueError(f"tool {name}: {route} takes more than the caller")
        if (model := _model(p.annotation)) is not None:
            body = (p.name, model)
            needed = p.default is inspect.Parameter.empty
            continue
        shown = other.get(p.name, p.name)
        plain[shown] = p.name
        fields[shown] = (p.annotation, ... if p.default is inspect.Parameter.empty else p.default)
    whole: type[BaseModel] = create_model(name, __config__=ConfigDict(extra="forbid"), **fields)
    schema = whole.model_json_schema()
    if body is not None:
        inside = body[1].model_json_schema()
        if set(inside["properties"]) & set(fields):
            raise ValueError(f"tool {name}: two arguments with one name")
        schema["properties"] |= inside["properties"]
        if needed:
            schema["required"] = [*schema.get("required", ()), *inside.get("required", ())]
        if must:
            schema["required"] = [*schema.get("required", ()), *must]
        if "$defs" in inside:
            schema["$defs"] = {**schema.get("$defs", {}), **inside["$defs"]}
    run: Callable[..., Any] = endpoint

    def handler(who: Principal, args: Mapping[str, Any]) -> Any:
        values = _values(name, whole, {k: v for k, v in args.items() if body is None or k in plain})
        given = {there: getattr(values, here) for here, there in plain.items()}
        if body is not None:
            rest = {k: v for k, v in args.items() if k not in plain}
            if unknown := sorted(set(rest) - set(body[1].model_fields)):
                raise ToolError(f"{name}: unknown arguments {', '.join(unknown)[:200]}")
            if missing := [k for k in must if rest.get(k) is None]:
                raise ToolError(f"{name}: {', '.join(missing)} is needed")
            if needed or rest:
                given[body[0]] = _values(name, body[1], rest)
        return run(**given, who=who)

    return Tool(name, description, handler, action=action, read_only=read_only, schema=schema)
