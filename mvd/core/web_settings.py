"""Server settings under ``/api/core/settings`` (ADR 0011 decisions 7 and 8; design section 3).

- ``GET /settings``: every declared setting with its ``source`` (``default``, ``saved`` or
  ``environment``); a secret, a path, a deploy-time setting or a list of people set on the
  server only says ``present``. Needs ``core.settings.read``.
- ``PUT /settings/{key}`` and ``DELETE /settings/{key}`` (back to the default): need
  ``core.settings.manage`` (risky, never proposed) from a fresh browser session of a strong
  sign-in (a passkey, or a password with a second step). A setting set in the environment is
  locked (409). The audit names the key, never the value.
- ``PATCH /settings`` with ``{"changes": {key: value}}``: several settings (one card of the
  page) in one transaction, all or nothing; ``null`` is back to the default. Same right and
  session. What does not fit comes back as a code per key. A secret is always on its own.
- ``POST /settings/mail/test``: a test mail to the caller's own confirmed address, with the
  mail settings in force; same right and session as a change.
- ``GET /settings/status``: one status line per Settings card (mail works, the vault works,
  ...), from core and from each domain's ``setup``; the setup checklist builds on it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from mvd import __version__
from mvd.core import heartbeat, i18n, mail
from mvd.core.context import Core
from mvd.core.identity import Kind as PrincipalKind
from mvd.core.identity import Principal
from mvd.core.sessions import COOKIE
from mvd.core.settings import (
    MANAGE,
    READ,
    TOPICS,
    Kind,
    Locked,
    NoSecretStore,
    Refused,
    Resolved,
    Setting,
    SettingError,
    Source,
    TopicStatus,
    UnknownSetting,
    topics_of,
)
from mvd.core.tools import Tool
from mvd.core.web import CallerDep, perform, require_same_origin

STRONG = {
    "code": "strong_sign_in",
    "message": "this needs a fresh sign-in with a passkey (or a password"
    " with a second step) in this browser",
}


class NewValue(BaseModel):
    value: Any


class Changes(BaseModel):
    changes: dict[str, Any] = Field(min_length=1, max_length=50)


def strong_session(
    core: Core, request: Request, who: Principal, what: str, action: str = MANAGE
) -> None:
    """Refuse (403, audited) unless the caller is a person in a fresh browser session of a
    strong sign-in, without a narrowed token. A bearer token never changes a setting."""
    live = None
    if request.headers.get("authorization") is None:
        sid = request.cookies.get(COOKIE)
        live = core.sessions.lookup(sid) if sid else None
    if (
        live is None
        or not live.strong
        or not live.fresh()
        or live.principal.id != who.id
        or who.kind is not PrincipalKind.PERSON
        or who.restriction is not None
        or who.assignment is not None
    ):
        core.audit.append(who.actor, action, f"core {what}", "denied")
        raise HTTPException(status.HTTP_403_FORBIDDEN, STRONG)
    require_same_origin(request)


def _setting_json(core: Core, found: Resolved) -> dict[str, Any]:
    setting = found.setting
    hidden = setting.kind in (Kind.SECRET, Kind.PATH)
    # A deploy-time setting is status only, and a list of people set on the server is an
    # older form (a mail address): neither value is shown, only that it is present.
    status_only = (
        hidden
        or not setting.editable
        or (setting.kind is Kind.PEOPLE and found.source is Source.ENVIRONMENT)
    )
    by = core.identities.get(found.set_by) if found.set_by else None
    found_json = {
        "key": setting.key,
        "topic": setting.topic,
        "kind": setting.kind.value,
        "label": setting.label,
        "hint": setting.hint,
        "choices": list(setting.choices),
        "minimum": setting.minimum,
        "maximum": setting.maximum,
        "required": setting.required,
        # On a secret: the settings that decide where it goes; changing one removes it
        # when it is saved on the page (the page shows that before the change).
        "tied": list(setting.tied),
        "more": setting.more,
        "only": setting.only,
        "unless": setting.unless,
        "made": setting.made,
        "default": None if hidden else setting.default,
        "value": None if status_only else found.value,
        "present": found.present,
        "source": found.source.value,
        "legacy": found.legacy,
        "editable": not found.locked,
        # ``environment`` (set on the server, or where a secret set on the server goes),
        # ``deploy-time``, or empty.
        "locked": found.locked,
        # A value set on the server that does not fit: not used (never shown back).
        "invalid": found.invalid,
        "set_at": found.set_at,
        "set_by": by.name if by else None,
    }
    if found.cleared:
        # A change of where a saved secret goes cleared it: enter it again.
        found_json["cleared"] = list(found.cleared)
    if setting.kind is Kind.PEOPLE:
        found_json.update(_people_json(core, found))
    return found_json


def _people_json(core: Core, found: Resolved) -> dict[str, Any]:
    """For a list of people: who can be picked (every active person; one without a confirmed
    mail address is greyed with that reason), and who the default is (the maintainer).
    Names and whether an address is confirmed, never the address itself."""
    reachable = core.credentials.with_confirmed_address()
    people = [
        {"id": p.id, "name": p.name, "address": p.id in reachable}
        for p in core.identities.all()
        if p.kind is PrincipalKind.PERSON and p.active
    ]
    people.sort(key=lambda p: str(p["name"]).lower())
    maintainer = core.permissions.first_administrator()
    named = core.identities.get(maintainer) if maintainer else None
    return {
        "people": people,
        "default_people": [{"id": named.id, "name": named.name}] if named else [],
    }


def check_people(core: Core, ids: Any) -> None:
    """Every picked id is an active person with a confirmed mail address, else 400."""
    reachable = core.credentials.with_confirmed_address()
    for item in ids if isinstance(ids, list) else []:
        who = core.identities.get(item) if isinstance(item, str) else None
        if (
            who is None
            or who.kind is not PrincipalKind.PERSON
            or not who.active
            or who.id not in reachable
        ):
            raise SettingError("pick people with a confirmed mail address")


def core_status(core: Core) -> list[TopicStatus]:
    """The status lines core gives: general, mail and about."""
    settings = core.settings
    general_invalid = settings.invalid("general")
    out = [
        TopicStatus("general", "problem", "settings.status.general.invalid", general_invalid)
        if general_invalid
        else TopicStatus("general", "works")
    ]
    invalid = settings.invalid("mail")
    if invalid:
        # A value set on the server that does not fit: MVD sends no mail until it is fixed.
        out.append(TopicStatus("mail", "problem", "settings.status.mail.invalid", invalid))
    elif mail.MailSettings.from_settings(settings) is not None:
        out.append(TopicStatus("mail", "works"))
    else:
        missing = settings.missing("mail")
        reason = "settings.status.mail.missing" if missing else "settings.status.mail.invalid"
        out.append(TopicStatus("mail", "not_set_up" if missing else "problem", reason, missing))
    with core.store.reading() as conn:
        row = conn.execute(
            "SELECT max(completed_at) FROM mvd_snapshot_marker WHERE completed_at IS NOT NULL"
        ).fetchone()
    out.append(core.files.status())
    values = {"version": __version__}
    if row and row[0]:
        values["backup_at"] = str(row[0])
    out.append(TopicStatus("about", "works", values=values))
    return out


def jobs(core: Core) -> list[heartbeat.Job]:
    found = [heartbeat.WAKE]
    for domain in core.domains:
        found.extend(domain.jobs)
    return found


def all_status(core: Core) -> list[TopicStatus]:
    found = {s.topic: s for s in core_status(core)}
    found["background"] = heartbeat.status(core, jobs(core))
    for domain in core.domains:
        if domain.setup is None:
            continue
        try:
            lines = list(domain.setup(core))
        except Exception:  # noqa: BLE001 - one broken part must not hide the others
            lines = []
        for line in lines:
            found[line.topic] = line
    rank = {t: i for i, t in enumerate(TOPICS)}
    return sorted(found.values(), key=lambda s: rank.get(s.topic, len(rank)))


def locked(exc: Locked) -> HTTPException:
    where = str(exc)
    message = {
        "environment": "set on the server: clear it there to change it here",
        "made": "MVD gets this from a sign-in",
    }.get(where, "this is set when the server is installed, not from a page")
    return HTTPException(status.HTTP_409_CONFLICT, {"code": f"locked_{where}", "message": message})


def _needs_vault() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        {"code": "needs_vault", "message": "needs the vault, or a credential on the server"},
    )


def save_one(core: Core, who: Principal, key: str, value: Any, detail: str) -> dict[str, Any]:
    """Save one setting through ``perform``, for a caller that passed :func:`strong_session`."""

    def run() -> Resolved:
        setting = core.settings.get(key)
        if setting.made:
            raise Locked("made")
        fixed = core.settings.resolved(key).source is Source.ENVIRONMENT
        if setting.kind is Kind.PEOPLE and setting.editable and not fixed:
            check_people(core, setting.normalise(value))
        return core.settings.save(key, value, who.id)

    try:
        found = perform(core, who, MANAGE, run, detail=detail)
    except Locked as exc:
        raise locked(exc) from None
    except SettingError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    except NoSecretStore:
        raise _needs_vault() from None
    return _setting_json(core, found)


def brief(tool: Tool) -> Tool:
    """The tool with only what there is to say of each setting: a page can use that a field is
    empty, and to a model the whole list would be cut off."""

    def handler(who: Principal, args: Mapping[str, Any]) -> Any:
        found = tool.handler(who, args)
        always = ("value", "present")
        settings = [
            # 0 says something, as a lowest value, and in Python it is equal to False.
            {
                k: v
                for k, v in s.items()
                if k in always or not (v is None or v is False or v in ("", []))
            }
            for s in found["settings"]
        ]
        return {**found, "settings": settings}

    return replace(tool, handler=handler)


def routes(api: APIRouter, core: Core) -> None:
    def one(key: str) -> None:
        try:
            core.settings.get(key)
        except UnknownSetting:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such setting") from None

    @api.get("/settings")
    def read_settings(who: CallerDep) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            found = core.settings.all()
            return {
                "topics": topics_of(core.settings.declared()),
                "order": list(TOPICS),
                "settings": [_setting_json(core, r) for r in found],
                "secrets": core.settings.secrets_available(),
            }

        return perform(core, who, READ, run)

    @api.get("/settings/status")
    def settings_status(who: CallerDep) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            return {"topics": [s.to_json() for s in all_status(core)]}

        return perform(core, who, READ, run)

    @api.patch("/settings")
    def save_settings(body: Changes, request: Request, who: CallerDep) -> dict[str, Any]:
        for key in body.changes:
            one(key)
        what = f"keys={','.join(sorted(body.changes))}"
        strong_session(core, request, who, what)

        def check(setting: Setting, value: Any) -> None:
            if setting.kind is Kind.PEOPLE:
                check_people(core, value)

        try:
            found = perform(
                core,
                who,
                MANAGE,
                lambda: core.settings.save_all(body.changes, who.id, check),
                detail=what,
            )
        except Refused as exc:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                {"code": "refused", "message": str(exc), "refused": exc.why},
            ) from None
        except NoSecretStore:  # the vault went away after the check; nothing is saved
            raise _needs_vault() from None
        return {
            "settings": [_setting_json(core, r) for r in found],
            "cleared": sorted({key for r in found for key in r.cleared}),
        }

    @api.put("/settings/{key}")
    def save_setting(key: str, body: NewValue, request: Request, who: CallerDep) -> dict[str, Any]:
        one(key)
        strong_session(core, request, who, f"key={key}")
        return save_one(core, who, key, body.value, f"key={key}")

    @api.delete("/settings/{key}")
    def clear_setting(key: str, request: Request, who: CallerDep) -> dict[str, Any]:
        one(key)
        strong_session(core, request, who, f"key={key}")

        def clear() -> Resolved:
            if core.settings.get(key).made:
                raise Locked("made")
            return core.settings.clear(key)

        try:
            found = perform(core, who, MANAGE, clear, detail=f"key={key} clear")
        except Locked as exc:
            raise locked(exc) from None
        except NoSecretStore:
            raise _needs_vault() from None
        return _setting_json(core, found)

    @api.post("/settings/mail/test")
    def mail_test(request: Request, who: CallerDep) -> dict[str, Any]:
        strong_session(core, request, who, "mail test")

        def check() -> tuple[mail.Sender, str]:
            # The right, the settings and the address, inside the action's transaction;
            # the mail itself goes after it, so the store is not held for an SMTP session.
            sender = core.credentials.sender
            if sender is None:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    {"code": "mail_not_set_up", "message": "mail is not set up"},
                )
            address = core.credentials.notice_address(who)
            if address is None:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    {"code": "no_address", "message": "confirm your own mail address first"},
                )
            return sender, address

        sender, address = perform(core, who, MANAGE, check, detail="mail test")
        subject = " / ".join(i18n.translate("mail.test.subject", lang) for lang in ("nl", "en"))
        text = "\n\n---\n\n".join(i18n.translate("mail.test.body", lang) for lang in ("nl", "en"))
        try:
            sender(address, subject, text)
        except mail.MailError as exc:
            core.audit.append(who.actor, MANAGE, "core mail test sent", "failed")
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, {"code": "send_failed", "message": str(exc)}
            ) from None
        core.audit.append(who.actor, MANAGE, "core mail test sent", "ok")
        return {"sent": True}
