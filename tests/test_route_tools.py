"""A tool made from an API route: the same function, with its arguments checked the same way."""

from __future__ import annotations

from typing import Annotated, Any, cast

import pytest
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from mvd.core.identity import Kind, Principal
from mvd.core.route_tools import route_tool
from mvd.core.tools import ToolError

WHO = Principal("p_1", "person-a", Kind.PERSON, True)


class Inner(BaseModel):
    port: int = Field(ge=1)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(max_length=5)
    inner: Inner | None = None


api = APIRouter()


@api.post("/things/{name}")
def save(name: str, body: Body, who: Principal, days: int = Query(3, ge=1)) -> dict[str, Any]:
    return {
        "name": name,
        "body": body.model_dump(exclude_unset=True),
        "days": days,
        "who": who.name,
    }


@api.post("/run")
def run(who: Principal, body: Body | None = None) -> dict[str, Any]:
    return {"body": None if body is None else body.title}


@api.post("/strong")
def strong(request: Request, who: Principal) -> None:
    raise AssertionError


def _refuse() -> None:
    raise AssertionError


@api.post("/guarded", dependencies=[Depends(_refuse)])
def guarded(who: Principal) -> None:
    raise AssertionError


@api.post("/hidden")
def hidden(who: Principal, checked: Annotated[None, Depends(_refuse)]) -> None:
    raise AssertionError


def _tool(route: str, **more: Any) -> Any:
    return route_tool(api, route, "thing_save", "x", action="a.b", **more)


def test_path_query_and_body_are_the_arguments() -> None:
    tool = _tool("save", called={"name": "thing"})
    schema = cast("dict[str, Any]", tool.schema)
    assert set(schema["properties"]) == {"thing", "days", "title", "inner"}
    assert sorted(schema["required"]) == ["thing", "title"]
    assert "Inner" in schema["$defs"]
    said = tool.handler(WHO, {"thing": "a", "title": "t", "inner": {"port": 2}})
    assert said == {
        "name": "a",
        "body": {"title": "t", "inner": {"port": 2}},
        "days": 3,
        "who": "person-a",
    }


@pytest.mark.parametrize(
    ("args", "place"),
    [
        ({"title": "t"}, "thing"),
        ({"thing": "a"}, "title"),
        ({"thing": "a", "title": "t", "days": 0}, "days"),
        ({"thing": "a", "title": "t", "inner": {"port": 0}}, "inner.port"),
        ({"thing": "a", "title": "t", "who": "someone"}, "who"),
    ],
)
def test_wrong_arguments_are_refused_by_name(args: dict[str, Any], place: str) -> None:
    with pytest.raises(ToolError, match=place):
        _tool("save", called={"name": "thing"}).handler(WHO, args)


def test_a_wrong_value_is_not_repeated() -> None:
    with pytest.raises(ToolError) as refused:
        _tool("run").handler(WHO, {"title": "far-too-long"})
    assert "far-too-long" not in str(refused.value)


def test_a_body_that_may_be_left_out() -> None:
    tool = _tool("run")
    assert not cast("dict[str, Any]", tool.schema).get("required")
    assert tool.handler(WHO, {}) == {"body": None}
    assert tool.handler(WHO, {"title": "t"}) == {"body": "t"}


def test_a_route_that_looks_at_the_session_is_no_tool() -> None:
    with pytest.raises(ValueError, match="takes the request"):
        _tool("strong")


@pytest.mark.parametrize("route", ["guarded", "hidden"])
def test_a_check_outside_the_function_is_never_skipped(route: str) -> None:
    with pytest.raises(ValueError, match=r"guarded outside|more than the caller"):
        _tool(route)


def test_a_field_the_page_always_sends_can_be_asked_for() -> None:
    tool = _tool("run", must=("title",))
    assert cast("dict[str, Any]", tool.schema)["required"] == ["title"]
    with pytest.raises(ToolError, match="title is needed"):
        tool.handler(WHO, {})
    assert tool.handler(WHO, {"title": "t"}) == {"body": "t"}
