"""Drop boxes: leave files for someone else, one way (ADR 0020 section F).

Files that go with a message or a task are core's (:mod:`mvd.core.files`); this domain adds the
box. The scope of its actions is ``dropbox:<name>``:

- ``files.drop.send`` (write): leave files. The sender gets a receipt (when, how much, whether
  it was fetched) and never sees the contents again, nor that anybody else left something.
- ``files.drop.read`` (write, so that a look-only role does not have it and every download is
  recorded): see the deliveries and fetch the files.
- ``files.drop.manage`` (write): make and change boxes and remove what is in them. It does not
  give the contents.

A box also names its **receivers**: who is told of a delivery. That gives no right; a receiver
must hold ``files.drop.read`` on the box. A box empties itself: 30 days after all files of a
delivery were fetched they go. What nobody fetched stays, with a Concierge case after 14 days.

A box the caller may do nothing with answers "no such drop box", like one that does not exist.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from mvd.core.actions import Action, Risk
from mvd.core.context import Core
from mvd.core.domain import Domain, Health, NavItem, Status
from mvd.core.files import File, FileHost, check_ids, in_audit
from mvd.core.identity import Kind, Principal
from mvd.core.packages import Part
from mvd.core.permissions import Holder, Mode, RoleTemplate
from mvd.core.push import PushError, both
from mvd.core.removal import Leaving
from mvd.core.tools import Tool, ToolError
from mvd.core.web import CallerDep
from mvd.core.web import perform as web_perform
from mvd.core.web_files import NOTE, attaching, files_schema, tool_errors
from mvd.files.store import (
    MAX_ABOUT,
    MAX_NOTE,
    MAX_RECEIVERS,
    MAX_TITLE,
    SCHEMA,
    Box,
    BoxConflict,
    BoxError,
    Boxes,
    BoxNotFound,
    Delivery,
    check_name,
    clean,
)

log = logging.getLogger(__name__)

SEND = "files.drop.send"
READ = "files.drop.read"
MANAGE = "files.drop.manage"

ACTIONS = (
    # Someone without the right does not know the box, so there is nothing to propose.
    Action(SEND, Risk.WRITE, "action.files.drop.send", proposable=False),
    Action(READ, Risk.WRITE, "action.files.drop.read", proposable=False),
    Action(MANAGE, Risk.WRITE, "action.files.drop.manage"),
)
ROLES = (
    RoleTemplate("dropbox-sender", "role.dropbox_sender", (SEND,)),
    RoleTemplate("dropbox-receiver", "role.dropbox_receiver", (READ,)),
)

FILE_KIND = "delivery"
KEEP_FETCHED_DAYS = 30
UNFETCHED_DAYS = 14
Perform = Callable[..., Any]


class Service:
    """The operations, each through ``perform`` (``Core.perform`` or the web variant)."""

    def __init__(self, core: Core, perform: Perform) -> None:
        self._core = core
        self._perform = perform
        self.boxes = Boxes(core.store)

    # -- rights -----------------------------------------------------------

    def may(self, who: Principal, box: Box) -> list[str]:
        allowed = self._core.permissions.allowed
        may = [a.rpartition(".")[2] for a in (SEND, READ, MANAGE) if allowed(who, a, box.scope)]
        # A download cannot wait for an approval, and then the list gives nothing away either.
        if self._core.permissions.mode(who, READ, box.scope) is Mode.APPROVE:
            may.remove("read")
        return may

    def _visible(self, who: Principal, name: object) -> Box:
        box = self.boxes.get(name)
        if not self.may(who, box):
            raise BoxNotFound("no such drop box")
        return box

    def scope_of(self, _: Principal, ref: str) -> str | None:
        """The scope of the box a delivery is in, for core's checks on its files."""
        try:
            return f"dropbox:{self.boxes.delivery(ref).box}"
        except BoxNotFound:
            return None

    # -- receivers --------------------------------------------------------

    def _reads(self, kind: str, ref: str, scope: str) -> bool:
        core = self._core
        holds = core.permissions.holder_allowed
        if kind != "principal":
            return holds(Holder(kind, ref), READ, scope)
        person = core.identities.get(ref)
        if person is None or not person.active:
            return False
        return core.permissions.allowed(person, READ, scope) or any(
            holds(role.holder, READ, scope) for _, role in core.roles.live_roles(person)
        )

    def _receivers(self, names: object, scope: str) -> list[tuple[str, str]]:
        """``name``, ``role:<name>`` or ``group:<name>``; each must be able to read."""
        if not isinstance(names, Sequence) or isinstance(names, str) or not names:
            raise BoxError("name at least one receiver")
        if len(names) > MAX_RECEIVERS:
            raise BoxError(f"a box has at most {MAX_RECEIVERS} receivers")
        core = self._core
        found: dict[tuple[str, str], None] = {}
        for given in names:
            kind, _, name = str(given).partition(":")
            holder: tuple[str, str] | None = None
            if kind == "role" and name:
                role = core.roles.role_by_name(name)
                holder = ("role", role.id) if role and role.active else None
            elif kind == "group" and name:
                group = next((g for g in core.roles.groups() if g.name == name), None)
                holder = ("group", group.id) if group else None
            else:
                person = core.identities.by_name(str(given)) or core.identities.get(str(given))
                holder = ("principal", person.id) if person else None
            if holder is None or not self._reads(*holder, scope):
                raise BoxError(f"a receiver needs the right {READ} on {scope} first")
            found[holder] = None
        return list(found)

    def _named(self, box: Box) -> list[str]:
        """The receivers as they are given."""
        core, names = self._core, []
        for kind, ref in self.boxes.receivers(box.name):
            if kind == "principal":
                person = core.identities.get(ref)
                names.append(person.name if person else ref)
            else:
                named = core.roles.role(ref) if kind == "role" else core.roles.group(ref)
                names.append(f"{kind}:{named.name if named else ref}")
        return names

    def _tell(self, who: Principal, box: Box) -> None:
        """Push to the people and wake the agents that receive and may read right now. It
        says that something is there, never what."""
        core = self._core
        wanted = set(self.boxes.receivers(box.name))
        agents = []
        for person in core.identities.all():
            if not person.active or person.id == who.id:
                continue
            is_now = {
                ("principal", person.id),
                *(("group", g.id) for g in core.roles.groups_of(person)),
                *(("role", r.id) for _, r in core.roles.live_roles(person)),
            }
            if not wanted & is_now or not self._reads("principal", person.id, box.scope):
                continue
            if person.kind is not Kind.PERSON:
                agents.append(person.id)
                continue
            try:
                # The sender is who leaves it, so its own hourly limit counts.
                title = both("push.message.dropbox")
                core.push.send(who, person, title, box.title, f"#/dropboxes?b={box.name}")
            except PushError as exc:  # the delivery stands; a ping is extra
                log.warning("drop box ping not queued: %s", type(exc).__name__)
        core.wakes.wake(agents)

    # -- showing ----------------------------------------------------------

    def _show(self, who: Principal, box: Box) -> dict[str, Any]:
        return {
            "name": box.name,
            "title": box.title,
            "about": box.about,
            "closed": box.closed,
            "receivers": self._named(box),
            "may": self.may(who, box),
        }

    def mine(self, who: Principal) -> list[dict[str, Any]]:
        return [self._show(who, b) for b in self.boxes.all() if self.may(who, b)]

    def read(self, who: Principal, name: object) -> dict[str, Any]:
        """The box, with ``receipts`` for who may send and ``deliveries`` for who may read."""
        box = self._visible(who, name)
        shown = self._show(who, box)
        out: dict[str, Any] = {"box": shown}
        if "send" in shown["may"]:
            out["receipts"] = [d.receipt() for d in self.boxes.deliveries(box.name, who.id)]
        if "read" in shown["may"]:
            out["deliveries"] = self._deliveries(who, box)
        return out

    def _deliveries(self, who: Principal, box: Box) -> list[dict[str, Any]]:
        found = self.boxes.deliveries(box.name)
        files = self._core.files.of(who, FILE_KIND, [d.id for d in found if not d.emptied_at])

        @functools.cache
        def name(ref: str) -> str:
            person = self._core.identities.get(ref)
            return person.name if person else ref

        def one(delivery: Delivery) -> dict[str, Any]:
            return {
                "id": delivery.id,
                "from": delivery.sender,
                "from_name": name(delivery.sender),
                "note": delivery.note,
                "created_at": delivery.created_at,
                "fetched_at": delivery.fetched_at,
                "emptied_at": delivery.emptied_at,
                "files": files.get(delivery.id, []),
            }

        return [one(d) for d in found]

    # -- changing ---------------------------------------------------------

    def add(self, who: Principal, given: Mapping[str, Any]) -> dict[str, Any]:
        name = check_name(given.get("name"))
        title = clean(given.get("title"), "the title", MAX_TITLE)
        about = clean(given.get("about") or "", "the description", MAX_ABOUT, empty=True)
        scope = f"dropbox:{name}"

        def run() -> Box:
            receivers = self._receivers(given.get("receivers"), scope)
            return self.boxes.add(who, name, title, about, receivers)

        return self._show(who, self._perform(who, MANAGE, run, scope=scope, detail="added"))

    def change(self, who: Principal, name: object, given: Mapping[str, Any]) -> dict[str, Any]:
        box = self._visible(who, name)
        put: dict[str, Any] = {"closed": given.get("closed")}
        if given.get("title") is not None:
            put["title"] = clean(given["title"], "the title", MAX_TITLE)
        if given.get("about") is not None:
            put["about"] = clean(given["about"], "the description", MAX_ABOUT, empty=True)

        def run() -> Box:
            if given.get("receivers") is not None:
                put["receivers"] = self._receivers(given["receivers"], box.scope)
            return self.boxes.change(box.name, **put)

        detail = f"changed fields={','.join(sorted(given))}"
        return self._show(who, self._perform(who, MANAGE, run, scope=box.scope, detail=detail))

    def send(self, who: Principal, name: object, ids: object, note: object) -> dict[str, Any]:
        """Leave files in a box; what the sender gets is a receipt."""
        box = self._visible(who, name)
        files = check_ids(ids)
        text = clean(note or "", "the note", MAX_NOTE, empty=True)

        def run() -> Delivery:
            if not files:
                raise BoxError("name at least one file")
            made = self.boxes.deliver(who, box, text, len(files))
            size = sum(self._core.files.describe(who, i).size for i in files)
            self._core.files.attach(who, files, FILE_KIND, made)
            done = self.boxes.weigh(made, size)
            self._tell(who, box)
            return done

        sent: Delivery = self._perform(
            who,
            SEND,
            run,
            scope=box.scope,
            outcome_detail=lambda d: f"delivery={d.id}{in_audit(files)}",
        )
        return sent.receipt()

    def opened(self, who: Principal, file: File, perform: Perform) -> Callable[[], None]:
        """Somebody opens a file: checked and recorded, every time, before they get anything.
        It counts as fetched once they have all of it."""
        delivery = self.boxes.delivery(str(file.host_ref))
        perform(
            who,
            READ,
            lambda: None,
            scope=f"dropbox:{delivery.box}",
            detail=f"delivery={delivery.id} file={file.id}",
        )

        def taken() -> None:
            there = self._core.files.there(FILE_KIND, [delivery.id])[delivery.id]
            self.boxes.fetched(delivery.id, file.id, there)

        return taken


def _ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def tidy(core: Core) -> None:
    """The round of the server, hourly: empty what was fetched 30 days ago, and tell the
    Concierge which boxes hold something that nobody fetched for 14 days."""
    boxes = Boxes(core.store)
    holding = boxes.holding()
    there = core.files.there(FILE_KIND, [d.id for d in holding])
    waiting: dict[str, str] = {}
    unsure: set[str] = set()
    for delivery in holding:
        try:
            late = _tidy_one(core, boxes, delivery, there[delivery.id])
        except Exception:  # one delivery must not stop the others
            log.exception("tidying delivery %s failed", delivery.id)
            unsure.add(delivery.box)
            continue
        if late:
            waiting.setdefault(delivery.box, delivery.created_at[:10])
    for box, day in waiting.items():
        core.events.publish("files.dropbox.waiting", "system:mvd", {"box": box, "day": day})
    core.events.publish(
        "files.dropboxes.checked", "system:mvd", {"waiting": sorted({*waiting, *unsure})}
    )


def _tidy_one(core: Core, boxes: Boxes, delivery: Delivery, there: set[str]) -> bool:
    """Whether the delivery has waited too long for someone to fetch it."""
    if not there:
        boxes.empty(delivery.id)  # everything in it was removed by hand
    elif delivery.fetched_at is None:
        # A file that was not fetched may have been removed since: look again.
        boxes.fetched(delivery.id, None, there)
        still = boxes.delivery(delivery.id).fetched_at is None
        return still and delivery.created_at < _ago(UNFETCHED_DAYS)
    elif delivery.fetched_at < _ago(KEEP_FETCHED_DAYS):
        with core.store.atomic():
            core.files.expire(FILE_KIND, delivery.id)
            boxes.empty(delivery.id)
            target = f"dropbox:{delivery.box} emptied delivery={delivery.id}"
            core.audit.append("system:mvd", MANAGE, target, "ok")
    return False


# -- HTTP ---------------------------------------------------------------------


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewBox(Strict):
    name: str = Field(max_length=40)
    title: str = Field(max_length=MAX_TITLE)
    about: str = Field(default="", max_length=MAX_ABOUT)
    receivers: list[str] = Field(max_length=MAX_RECEIVERS)


class ChangeBox(Strict):
    title: str | None = Field(default=None, max_length=MAX_TITLE)
    about: str | None = Field(default=None, max_length=MAX_ABOUT)
    receivers: list[str] | None = Field(default=None, max_length=MAX_RECEIVERS)
    closed: bool | None = None


class NewDelivery(Strict):
    files: list[str] = Field(max_length=50)
    note: str = Field(default="", max_length=MAX_NOTE)


@contextmanager
def _errors() -> Iterator[None]:
    try:
        yield
    except BoxNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    except BoxConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except BoxError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None


def router(core: Core) -> APIRouter:
    api = APIRouter()
    service = Service(core, functools.partial(web_perform, core))

    @api.get("/boxes")
    def boxes(who: CallerDep) -> dict[str, Any]:
        may_add = MANAGE in core.permissions.allowed_actions(who)
        return {"boxes": service.mine(who)} | ({"may_add": True} if may_add else {})

    @api.post("/boxes", status_code=201)
    def add(body: NewBox, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return {"box": service.add(who, body.model_dump())}

    @api.get("/boxes/{name}")
    def read(name: str, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return service.read(who, name)

    @api.patch("/boxes/{name}")
    def change(name: str, body: ChangeBox, who: CallerDep) -> dict[str, Any]:
        with _errors():
            return {"box": service.change(who, name, body.model_dump(exclude_unset=True))}

    @api.post("/boxes/{name}/deliveries", status_code=201)
    def send(name: str, body: NewDelivery, who: CallerDep) -> dict[str, Any]:
        with _errors(), attaching():
            return {"receipt": service.send(who, name, body.files, body.note)}

    return api


# -- MCP ----------------------------------------------------------------------


@contextmanager
def _tool_errors() -> Iterator[None]:
    try:
        with tool_errors():
            yield
    except (BoxNotFound, BoxConflict, BoxError) as exc:
        raise ToolError(str(exc)) from None


def tools(core: Core) -> list[Tool]:
    service = Service(core, core.perform)

    def show(who: Principal, args: Mapping[str, Any]) -> dict[str, Any]:
        with _tool_errors():
            if args.get("box") is None:
                return {"boxes": service.mine(who)}
            return {**service.read(who, args["box"]), "note": NOTE}

    def send(who: Principal, args: Mapping[str, Any]) -> dict[str, Any]:
        with _tool_errors():
            made = service.send(who, args.get("box"), args.get("files"), args.get("note"))
        return {"receipt": made}

    def uses_a_box(who: Principal) -> bool:
        return bool({SEND, READ, MANAGE} & set(core.permissions.allowed_actions(who)))

    name = {"type": "string", "maxLength": 40}
    return [
        Tool(
            "dropbox_list",
            "The drop boxes you may use. With box: your receipts there and, when you receive"
            " from it, the deliveries with their files (read one with file_read; that is"
            " recorded). " + NOTE,
            show,
            schema={
                "type": "object",
                "properties": {"box": name},
                "additionalProperties": False,
            },
            shown=uses_a_box,
        ),
        Tool(
            "dropbox_send",
            "Leave files (added with file_add) in a drop box for its receivers. One way: you"
            " get a receipt and cannot read them again. A password or key goes in the vault,"
            " not here.",
            send,
            SEND,
            {
                "type": "object",
                "properties": {
                    "box": name,
                    "files": files_schema(core),
                    "note": {"type": "string", "maxLength": MAX_NOTE},
                },
                "required": ["box", "files"],
                "additionalProperties": False,
            },
            read_only=False,
        ),
    ]


def health(core: Core) -> Health:
    """The tables answer."""
    Boxes(core.store).all()
    return Health(Status.OK)


def file_hosts(core: Core) -> list[FileHost]:
    """Who sent a file has no more right to it: reading is for the receivers, removing for
    who manages the box."""
    service = Service(core, core.perform)
    return [FileHost(FILE_KIND, (SEND,), READ, MANAGE, MANAGE, service.scope_of, service.opened)]


def leaving(core: Core) -> Leaving:
    """A removed agent receives no drop box any more; what it left in one stays."""
    where = "FROM dropbox_receiver WHERE kind = 'principal' AND ref = ?"

    def goes(agent: str) -> dict[str, int]:
        with core.store.reading() as conn:
            row = conn.execute(f"SELECT COUNT(*) {where}", (agent,)).fetchone()
        return {"dropboxes": int(row[0])}

    def clear(agent: str, by: Principal) -> None:
        with core.store.unit() as conn:
            conn.execute(f"DELETE {where}", (agent,))

    return Leaving(goes=goes, clear=clear)


PACKAGES = (
    Part(
        "files",
        places=("dropbox",),
        work=("files.drop.send", "files.drop.read"),
        manage=("files.drop.manage",),
    ),
)


DOMAIN = Domain(
    name="files",
    label="domain.files",
    icon="scroll-text",
    actions=ACTIONS,
    packages=PACKAGES,
    roles=ROLES,
    schemas=(SCHEMA,),
    nav=(
        NavItem("/dropboxes", "domain.files", "scroll-text", SEND, also=(READ, MANAGE), group="ai"),
    ),
    router=router,
    health=health,
    tools=tools,
    file_hosts=file_hosts,
    leaving=leaving,
    order=27,
)
