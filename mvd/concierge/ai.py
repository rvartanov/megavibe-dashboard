"""The AI that answers as the Concierge inside MVD (ADR 0023): whether it is on, the emergency
stop, what it did and what it cost. The conversation with the model is in
:mod:`mvd.concierge.runner`.

- **Off by default.** Settings > Concierge names the provider; without a provider, a key and an
  agent of its own that fills the ``concierge`` role, nothing leaves MVD.
- **Emergency stop.** One row; while it is there nothing starts, and what runs ends. Whoever may
  stop can always stop; going on is a risky action that a person decides.
- **A real limit.** Before a request MVD sets aside the most it can cost, and refuses it when the
  month would go over the limit. What it did cost replaces that afterwards; when nobody knows
  (a broken connection), the whole amount stays counted.
- **Nothing twice.** A message is taken once. Work whose process stopped ends as failed; it is
  not done again by itself.
- **What waits for an approval** is kept here with the exact call, and runs at most once.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from mvd.concierge.cases import CASE_ID, CASE_NOTE, CASE_READ
from mvd.concierge.own import acting, agent_id
from mvd.concierge.threads import THREAD_READ, THREAD_REPLY
from mvd.core.actions import Action, Risk
from mvd.core.aiport import AiPort, Choice, Source
from mvd.core.context import Core
from mvd.core.i18n import DEFAULT_LANGUAGE, LANGUAGES
from mvd.core.identity import Principal
from mvd.core.permissions import Mode
from mvd.core.settings import Kind, Setting, TopicStatus
from mvd.core.settings import Source as SettingSource
from mvd.core.taskport import TaskTurn

READ = "concierge.ai.read"
STOP = "concierge.ai.stop"
RESUME = "concierge.ai.resume"
ACTIONS = (
    Action(READ, Risk.READ, "action.concierge.ai.read"),
    Action(STOP, Risk.WRITE, "action.concierge.ai.stop", proposable=False),
    Action(RESUME, Risk.RISKY, "action.concierge.ai.resume", person_decides=True, proposable=False),
)

TOPIC = "concierge"
PROVIDER = "concierge.ai.provider"
KEY = "concierge.ai.anthropic_key"
MODEL = "concierge.ai.model"
FALLBACK = "concierge.ai.fallback_provider"
FALLBACK_MODEL = "concierge.ai.fallback_model"
FALLBACK_LEVEL = "concierge.ai.fallback_level"
FALLBACK_PAID = "concierge.ai.fallback_paid"
SIDE_CHAT = "concierge.ai.side_chat"  # the one chat at Muse for the Concierge
MONTH = "concierge.ai.dollars_per_month"
PER_HOUR = "concierge.ai.answers_per_hour"
ALONE = "concierge.ai.alone"
LANGUAGE = "concierge.ai.note_language"
LEVEL = "concierge.ai.level"  # how much it thinks
OFF = "off"
ASKS, UNDOABLE = "asks", "undoable"  # what it does by itself (ADR 0023 decision 5)
ANTHROPIC = "anthropic"
OPENAI, COMPATIBLE = "openai", "compatible"
GATEWAY, OPENROUTER, CLAUDE_CODE = "gateway", "openrouter", "claude_code"
MUSE = "muse"
GOOGLE, XAI = "google", "xai"
PROVIDERS = (
    ANTHROPIC,
    CLAUDE_CODE,
    OPENAI,
    GOOGLE,
    XAI,
    OPENROUTER,
    GATEWAY,
    MUSE,
    COMPATIBLE,
)
FIRST_MODEL = "claude-opus-5-6"  # until somebody picks one: of Anthropic, as from the start
OWN = "own"  # as much as the model thinks by itself
LEVELS = (OWN, "low", "medium", "high", "xhigh", "max")

SETTINGS = (
    Setting(
        PROVIDER,
        Kind.CHOICE,
        "settings.concierge.provider",
        TOPIC,
        default=OFF,
        choices=(OFF, *PROVIDERS),
        hint="settings.concierge.provider.hint",
    ),
    Setting(
        KEY,
        Kind.SECRET,
        "settings.concierge.anthropic_key",
        TOPIC,
        env=("MVD_CONCIERGE_AI_ANTHROPIC_KEY_FILE",),
        hint="settings.concierge.anthropic_key.hint",
        only=ANTHROPIC,
    ),
    Setting(
        MODEL,
        Kind.MODEL,
        "settings.concierge.model",
        TOPIC,
        default=FIRST_MODEL,
        hint="settings.concierge.model.hint",
        unless=MUSE,
    ),
    Setting(
        SIDE_CHAT,
        Kind.CHAT,
        "settings.concierge.side_chat",
        TOPIC,
        hint="settings.concierge.side_chat.hint",
        only=MUSE,
    ),
    Setting(
        LEVEL,
        Kind.CHOICE,
        "settings.concierge.level",
        TOPIC,
        default="medium",
        choices=LEVELS,
        hint="settings.concierge.level.hint",
        unless=MUSE,
    ),
    Setting(
        FALLBACK,
        Kind.CHOICE,
        "settings.concierge.fallback",
        TOPIC,
        default=OFF,
        choices=(OFF, *PROVIDERS),
        more=True,
        hint="settings.concierge.fallback.hint",
    ),
    Setting(
        FALLBACK_MODEL,
        Kind.MODEL,
        "settings.concierge.fallback_model",
        TOPIC,
        more=True,
        unless=MUSE,
    ),
    Setting(
        FALLBACK_LEVEL,
        Kind.CHOICE,
        "settings.concierge.fallback_level",
        TOPIC,
        default="medium",
        choices=LEVELS,
        more=True,
        unless=MUSE,
    ),
    Setting(
        FALLBACK_PAID,
        Kind.CHOICE,
        "settings.concierge.fallback_paid",
        TOPIC,
        default="no",
        choices=("no", "yes"),
        more=True,
        hint="settings.concierge.fallback_paid.hint",
    ),
    Setting(
        MONTH,
        Kind.NUMBER,
        "settings.concierge.dollars_per_month",
        TOPIC,
        default=100,
        minimum=1,
        maximum=1000,
        more=True,
        hint="settings.concierge.dollars_per_month.hint",
    ),
    Setting(
        PER_HOUR,
        Kind.NUMBER,
        "settings.concierge.answers_per_hour",
        TOPIC,
        default=20,
        minimum=1,
        maximum=200,
        more=True,
        hint="settings.concierge.answers_per_hour.hint",
    ),
    Setting(
        ALONE,
        Kind.CHOICE,
        "settings.concierge.alone",
        TOPIC,
        default=OFF,
        choices=(OFF, ASKS, UNDOABLE),
        more=True,
        hint="settings.concierge.alone.hint",
    ),
    Setting(
        LANGUAGE,
        Kind.CHOICE,
        "settings.concierge.note_language",
        TOPIC,
        default=DEFAULT_LANGUAGE,
        choices=LANGUAGES,
        more=True,
        hint="settings.concierge.note_language.hint",
    ),
)

LEASE = timedelta(minutes=10)  # above what one step takes; renewed with every step
HOUR = timedelta(hours=1)
SETTLE = timedelta(minutes=2)  # a case may clear by itself, and more signals may come
LOOK_ROOM = 2_000_000  # two dollars: with less a look would only stop halfway
TASK_ID = re.compile(r"T-[1-9][0-9]*")
TURNS_PER_DAY = 10  # at one task: its owner and someone else can go back and forth
DAYS = 10  # what it may do by itself in a month lasts at least this many days
LOOKS_PER_DAY = 3  # at one subject, so a check that comes and goes costs little
# It did not get to look, through no fault of the case: it looks again.
AGAIN = ("stopped", "server stops", "left behind")
WARN = 0.8  # of the limit
BOTH_FAILED = "both_failed"  # neither the first choice nor the fallback
# A person has to change something, or look at the service.
KEY_CODES = (
    "key_refused",
    "model_missing",
    "no_provider",
    "sign_in_refused",
    "signed_out",
    "no_program",
    "no_chat",
    "provider_unreachable",
    "provider_limit",
    BOTH_FAILED,
)
# Of these, what somebody can put right without another key or model: asked again after a while.
PUT_RIGHT = ("no_program", "no_chat", "provider_unreachable")
# Of these, what the month and its limit go before.
PASSES = ("provider_unreachable", "provider_limit", BOTH_FAILED)
KEY_AGAIN = timedelta(minutes=5)


_PLACE = "COALESCE(j.thread, j.case_id, j.task)"
# Twice the id of the place. A closed thread tells its person in the next one.
_HERE = (
    f"({_PLACE} = ? OR (t.closed_at IS NOT NULL AND t.principal ="  # noqa: S608 (constant)
    " (SELECT principal FROM concierge_thread WHERE id = ?)))"
)


class OverLimit(Exception):
    """The next request could take the month over its limit."""


@dataclass(frozen=True)
class Job:
    """Work on a message (``seq``) in a thread, on the newest signal (``seq``) of a case, or on
    a task as others left it (``seq``)."""

    id: int
    place: str  # the id of the thread, the case or the task
    seq: int

    @property
    def alone(self) -> bool:
        """It does this by itself: no person asked for it in a conversation."""
        return is_case(self.place) or is_task(self.place)


def is_case(place: str) -> bool:
    return CASE_ID.fullmatch(place) is not None


def is_task(place: str) -> bool:
    return TASK_ID.fullmatch(place) is not None


@dataclass(frozen=True)
class Change:
    id: int
    line: str
    done: bool  # else it began and nobody knows how it ended


@dataclass(frozen=True)
class Waiting:
    """A call that a person must approve first, or that ended without being done."""

    id: int
    job: Job
    approval: str
    person: str
    tool: str
    arguments: dict[str, Any] = field(repr=False)
    line: str
    state: str  # waits, rejected, expired (undecided), late (approved, not run) or failed


@dataclass(frozen=True)
class Ready:
    """Everything a run needs, read fresh."""

    who: Principal  # the agent, acting as the role
    source: Source  # the provider and the model, with its key
    about: str  # which key and model these are, for what the provider says about them
    moved: str = ""  # the first choice and why it is not that one from the start


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


class Ai:
    def __init__(self, core: Core, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._core = core
        self.now = now

    # -- whether it may work ----------------------------------------------------------

    def agent(self) -> Principal | None:
        """The agent of MVD itself (:mod:`mvd.concierge.own`), acting as the ``concierge``
        role, or None while it does not fill the role or the role may not answer by itself. Read
        fresh, so ending its assignment ends its work."""
        who = acting(self._core)
        if who is None:
            return None
        reply = self._core.permissions.mode(who, THREAD_REPLY)
        if reply in (None, Mode.APPROVE) or not self._core.permissions.allowed(who, THREAD_READ):
            return None  # it could not answer
        return who

    def on(self) -> bool:
        return self._core.ai.port is not None and self._core.settings.text(PROVIDER) != OFF

    @property
    def port(self) -> AiPort:
        if self._core.ai.port is None:
            raise RuntimeError("no domain gives a model")
        return self._core.ai.port

    def choice(self) -> Choice:
        settings = self._core.settings
        provider, level = settings.text(PROVIDER), settings.text(LEVEL)
        if provider == MUSE:
            return Choice(provider, settings.text(SIDE_CHAT))
        model = settings.resolved(MODEL)
        # The first model is one of Anthropic: at another provider somebody picks one.
        picked = provider == ANTHROPIC or model.source is not SettingSource.DEFAULT
        return Choice(provider, str(model.value) if picked else "", "" if level == OWN else level)

    def second(self) -> Choice | None:
        settings = self._core.settings
        provider, level = settings.text(FALLBACK), settings.text(FALLBACK_LEVEL)
        if provider == OFF or self._same():
            return None
        if provider == MUSE:
            return Choice(provider, settings.text(SIDE_CHAT))
        return Choice(provider, settings.text(FALLBACK_MODEL), "" if level == OWN else level)

    def fallback(self, began: Choice | None = None) -> Source | None:
        """Who goes on when the first choice cannot, if somebody chose one that can be asked.
        ``began``: with whom the work began, when the choice can be another one by now."""
        second = self.second()
        found = None if second is None or self.waits_for_yes(began) else self.port.source(second)
        return None if found is None or found.over else found

    def _second_misses(self) -> tuple[str, ...]:
        second = self.second()
        if second is None:
            return ()
        picked = SIDE_CHAT if second.provider == MUSE else FALLBACK_MODEL
        return self.port.missing(second.provider) + (() if second.model else (picked,))

    def _fallback_over(self) -> bool:
        second = self.second()
        found = None if second is None else self.port.source(second)
        return found is not None and found.over

    def waits_for_yes(self, began: Choice | None = None) -> bool:
        """Whether the fallback costs dollars and the first choice does not, and nobody said yes
        to that (ADR 0029 decision 14)."""
        second = self.second()
        if second is None or not second.model or self._core.settings.text(FALLBACK_PAID) == "yes":
            return False
        first = [self.choice(), *([] if began is None else [began])]
        return min(self.port.most(one, 0) for one in first) == 0 < self.port.most(second, 1)

    def still_first(self, ready: Ready) -> bool:
        """Whether that first choice, with its key, is still what somebody chose."""
        return self._about_key() == ready.about

    def _same(self) -> bool:
        """Whether the fallback is the first choice itself, which cannot help."""
        text, first = self._core.settings.text, self.choice()
        if text(FALLBACK) == MUSE:
            return first.provider == MUSE
        return (text(FALLBACK), text(FALLBACK_MODEL)) == (first.provider, first.model)

    def alone(self) -> str:
        """What it does with cases and tasks by itself: ``off``, ``asks`` or ``undoable``."""
        return self._core.settings.text(ALONE)

    def may_note(self, who: Principal) -> bool:
        """Whether it can put a note on a case at once. After an approval is no use: MVD would ask
        again every few seconds."""
        return self._core.permissions.mode(who, CASE_NOTE) not in (None, Mode.APPROVE)

    def may_look(self, who: Principal) -> bool:
        """Whether it works on cases, and the role may read them and add what it found."""
        if self.alone() == OFF or not self.may_note(who):
            return False
        return self._core.permissions.allowed(who, CASE_READ)

    def missing(self) -> tuple[str, ...]:
        """The settings that still need something before it can work."""
        choice = self.choice()
        if choice.provider == OFF:  # just now
            return ()
        picked = SIDE_CHAT if choice.provider == MUSE else MODEL
        return self.port.missing(choice.provider) + (() if choice.model else (picked,))

    def ready(self) -> Ready | None:
        if not self.on() or self.stopped() is not None:
            return None
        about = self._about_key()  # first: a key that comes now is not blamed for this one
        who, source = self.agent(), self.port.source(self.choice())
        if who is None or source is None:
            return None
        return Ready(who, source, about)

    def ready_for(self, ready: Ready, person: str) -> Ready | None:
        """``ready`` for the questions of this person, or of nobody ("") for what it does by
        itself: with the fallback when the first choice is there for somebody else only, and None
        when the fallback cannot do it either. The name of the chat stays with whose it is."""
        if ready.source.person in ("", person):
            return ready
        other = self.fallback()
        if other is None or other.person not in ("", person):
            return None
        return replace(ready, source=other, moved=f"{ready.source.choice.provider} only_own")

    def state(self) -> str:
        """``off``, ``stopped``, ``not_set_up`` (no key), ``key_refused`` or ``model_missing``
        (the provider does not take the key, or not for this model), ``no_chat`` (the side chat is
        gone), ``signed_out`` (at Muse), ``no_provider`` (nobody gives this model on the terms of
        MVD), ``sign_in_refused`` or ``no_program`` (a program on this machine, with its own
        sign-in), ``starting`` (the server makes its agent within seconds), ``no_role`` (somebody
        took the role away), ``provider_unreachable``, ``provider_limit`` (no credit there) or
        ``both_failed`` (nor could the fallback) as the last question or look at the key found,
        ``limit`` (of the month), ``little`` (what is left of it is not enough for one question)
        or ``ready``."""
        if not self.on():
            return "off"
        if self.stopped() is not None:
            return "stopped"
        if self.missing():
            return "not_set_up"
        if self.agent() is None:
            return "starting" if agent_id(self._core) is None else "no_role"
        code = self.key_code()
        if code in KEY_CODES and code not in PASSES:
            return code
        return self._short(self.choice()) or (code if code in PASSES else "ready")

    def _short(self, choice: Choice) -> str:
        """``limit`` or ``little`` when not even the smallest request fits any more."""
        room = self.limit() - self.spent()
        if max(room, 0) >= self.port.most(choice, 1):
            return ""
        return "limit" if room <= 0 else "little"

    def shown(self) -> str:
        """The state for people: ``on_fallback`` when the first choice cannot and the questions
        of everybody go to that one."""
        state = self.state()
        taken = ("key_refused", "sign_in_refused", "signed_out", "provider_limit", *PUT_RIGHT)
        second = self.fallback() if state in taken else None
        if second is None or second.person:
            return state
        return self._short(self.choice()) or self._short(second.choice) or "on_fallback"

    def status(self) -> TopicStatus:
        state = self.shown()
        if state == "off":
            return TopicStatus(TOPIC, "not_used", "settings.status.concierge.off")
        if state == "not_set_up":
            # Of Claude Code nothing on the page can put that right.
            there = self.choice().provider != CLAUDE_CODE or not self.port.missing(CLAUDE_CODE)
            why = f"settings.status.concierge.{'missing' if there else 'no_install'}"
            return TopicStatus(TOPIC, "not_set_up", why, missing=self.missing())
        if state in ("starting", "no_role", "on_fallback", *KEY_CODES):
            how = "works" if state == "starting" else "problem"
            return TopicStatus(TOPIC, how, f"settings.status.concierge.{state}")
        values = {"spent": dollars(self.spent()), "limit": dollars(self.limit())}
        if state == "ready" and self._core.settings.text(FALLBACK) != OFF and not self.fallback():
            why = "fallback_paid" if self.waits_for_yes() else "fallback"
            why = "fallback_same" if self._same() else why
            why = "fallback_over" if self._fallback_over() else why
            names = self._second_misses() if why == "fallback" else ()
            return TopicStatus(
                TOPIC, "works", f"settings.status.concierge.{why}", missing=names, values=values
            )
        if state == "ready" and self.spent() >= WARN * self.limit():
            return TopicStatus(TOPIC, "works", "settings.status.concierge.nearly", values=values)
        if state == "ready":
            return TopicStatus(TOPIC, "works", "settings.status.concierge.ready", values=values)
        if state in ("limit", "little"):
            return TopicStatus(
                TOPIC, "problem", f"settings.status.concierge.{state}", values=values
            )
        return TopicStatus(TOPIC, "problem", "settings.status.concierge.stopped")

    # -- the key -----------------------------------------------------------------------

    def _about_key(self) -> str:
        choice = self.choice()
        return "" if choice.provider == OFF else self.port.about(choice)

    def key_code(self) -> str:
        """What the provider said about this key and this model; empty when it takes them, or
        when it was not asked."""
        return self._kept(self._about_key())

    def _kept(self, about: str) -> str:
        with self._core.store.reading() as conn:
            row = conn.execute("SELECT about, code FROM concierge_ai_key").fetchone()
        return str(row[1]).partition(" ")[0] if row is not None and row[0] == about else ""

    def key_said(self, about: str, code: str) -> None:
        """What a request says about the key it was made with (``Ready.about``), unless there is
        another one by now. Only what changes is written."""
        if not self._still(about):
            return
        kept = self._kept(about)
        if code == "no_provider" and kept == "model_missing":
            return  # the list says it more exactly
        if code in KEY_CODES or kept in KEY_CODES:
            self._keep_key(about, code)

    def fallback_said(self, about: str, why: str, code: str) -> None:
        """What a request to the fallback says: ``why`` the first choice could not, and ``code``
        why the fallback could not either, or empty when it answered. A first choice that was
        only busy is no reason to say anything."""
        if why in KEY_CODES and self._still(about) and (code or self._kept(about) == BOTH_FAILED):
            self._keep_key(about, f"{BOTH_FAILED} {why}" if code else why)

    def _still(self, about: str) -> bool:
        """Whether this key and model are the ones in use. Turned off meanwhile, what was found
        out is kept for when it is on again."""
        return self._about_key() in (about, "")

    def _keep_key(self, about: str, code: str) -> None:
        with self._core.store.unit() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO concierge_ai_key (one, about, code, checked_at)"
                " VALUES (1, ?, ?, ?)",
                (about, code, _iso(self.now())),
            )

    def forget_key(self) -> None:
        """Ask once more: a key in a file on the server can be another one after a restart."""
        with self._core.store.unit() as conn:
            conn.execute("DELETE FROM concierge_ai_key")

    def check_key(self) -> None:
        """Ask the provider whether it takes the key, once for each key and model; again after a
        while when there was no clear answer. Several servers of one MVD ask it once."""
        if not self.on() or self.stopped() is not None:
            return
        source = self.port.source(self.choice())
        if source is None:
            return
        about = self._about_key()
        with self._core.store.unit() as conn:
            row = conn.execute("SELECT about, code, checked_at FROM concierge_ai_key").fetchone()
            if row is not None and row[0] == about:
                said = str(row[1]).rpartition(" ")[2]  # of both, what the first choice said
                clear = said in ("", *KEY_CODES) and said not in PUT_RIGHT
                if clear or str(row[2]) > _iso(self.now() - KEY_AGAIN):
                    return
            self._keep_key(about, "asking")
        code = self.port.check(source)
        if self._still(about):  # else another key came meanwhile, which is asked next
            self._keep_key(about, code)

    # -- the emergency stop -----------------------------------------------------------

    def stopped(self) -> str | None:
        """Since when it is stopped, or None."""
        with self._core.store.reading() as conn:
            row = conn.execute("SELECT stopped_at FROM concierge_ai_stop").fetchone()
        return None if row is None else str(row[0])

    def stop(self) -> None:
        """Runs inside :meth:`Core.perform` with :data:`STOP`; the audit log says who."""
        with self._core.store.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO concierge_ai_stop (id, stopped_at) VALUES (1, ?)",
                (_iso(self.now()),),
            )

    def resume(self) -> None:
        """Runs inside :meth:`Core.perform` with :data:`RESUME`."""
        with self._core.store.transaction() as conn:
            conn.execute("DELETE FROM concierge_ai_stop")

    # -- money ------------------------------------------------------------------------

    def limit(self) -> int:
        return int(self._core.settings.value(MONTH)) * 1_000_000

    def room_alone(self) -> int:
        """What cases and tasks may still cost this month: half of the limit is for people."""
        return min(self.limit() // 2 - self.spent(alone=True), self.limit() - self.spent())

    def spent(self, *, alone: bool = False, today: bool = False) -> int:
        """This calendar month (UTC), in millionths of a dollar, with what is set aside.
        ``alone``: only what it did by itself. ``today``: only since midnight (UTC)."""
        since = self.now().astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        if not today:
            since = since.replace(day=1)
        with self._core.store.reading() as conn:
            (total,) = conn.execute(
                "SELECT COALESCE(SUM(c.millionths), 0) FROM concierge_ai_cost c"
                " JOIN concierge_ai_job j ON j.id = c.job WHERE c.at >= ?"
                " AND (? = 0 OR j.thread IS NULL)",
                (_iso(since), int(alone)),
            ).fetchone()
        return int(total)

    def set_aside(self, job: Job, millionths: int) -> int:
        """Count the most the next request can cost; :class:`OverLimit` when that is too much."""
        now = self.now()
        with self._core.store.unit() as conn:
            room = self.room_alone() if job.alone else self.limit() - self.spent()
            # What costs nothing goes on when the month is used up.
            if millionths > max(room, 0):
                raise OverLimit
            conn.execute(
                "UPDATE concierge_ai_job SET busy_until = ? WHERE id = ?",
                (_iso(now + LEASE), job.id),
            )
            made = conn.execute(
                "INSERT INTO concierge_ai_cost (job, at, millionths) VALUES (?, ?, ?)",
                (job.id, _iso(now), millionths),
            ).lastrowid
        return int(made or 0)

    def settle(self, cost: int, millionths: int, tokens_in: int = 0, tokens_out: int = 0) -> None:
        with self._core.store.transaction() as conn:
            conn.execute(
                "UPDATE concierge_ai_cost SET millionths = ?, settled = 1, input_tokens = ?,"
                " output_tokens = ? WHERE id = ?",
                (millionths, tokens_in, tokens_out, cost),
            )

    def cost_of(self, job: Job) -> int:
        with self._core.store.reading() as conn:
            (total,) = conn.execute(
                "SELECT COALESCE(SUM(millionths), 0) FROM concierge_ai_cost WHERE job = ?",
                (job.id,),
            ).fetchone()
        return int(total)

    # -- work -------------------------------------------------------------------------

    def take(self, thread: str, seq: int, name: str) -> Job | None:
        """Take one message, once; None when it was taken, when something else runs, or when the
        hour is full (it then waits)."""
        now = self.now()
        with self._core.store.unit() as conn:
            (busy,) = conn.execute(
                "SELECT COUNT(*) FROM concierge_ai_job WHERE ended_at IS NULL"
            ).fetchone()
            (hour,) = conn.execute(
                # Only what reached the provider: each request there has its cost set aside.
                "SELECT COUNT(*) FROM concierge_ai_job j WHERE started_at > ?"
                " AND EXISTS (SELECT 1 FROM concierge_ai_cost c WHERE c.job = j.id)",
                (_iso(now - HOUR),),
            ).fetchone()
            if busy or hour >= int(self._core.settings.value(PER_HOUR)):
                return None
            made = conn.execute(
                "INSERT OR IGNORE INTO concierge_ai_job (thread, seq, model, started_at,"
                " busy_until) VALUES (?, ?, ?, ?, ?)",
                (thread, seq, name, _iso(now), _iso(now + LEASE)),
            )
            if made.rowcount != 1:
                return None
        return Job(int(made.lastrowid or 0), thread, seq)

    def take_case(self, choice: Choice) -> Job | None:
        """Take the open case whose newest signal waits longest for a look; None when there is
        none, when something else runs, or when its share of the hour or the month is used: half,
        so people keep getting answers. ``choice``: what will really be asked, which can be the
        fallback."""
        now = self.now()
        with self._core.store.unit() as conn:
            if not self._free(conn, now, choice):
                return None
            again = ", ".join("?" for _ in AGAIN)
            row = conn.execute(
                "SELECT c.id, MAX(e.seq) AS newest, MAX(e.at) AS last FROM concierge_case c"  # noqa: S608 (constant)
                " JOIN concierge_case_entry e ON e.case_id = c.id AND e.source = 'signal'"
                " WHERE c.closed_at IS NULL"
                " AND (SELECT COUNT(*) FROM concierge_ai_job j"
                " JOIN concierge_case o ON o.id = j.case_id"
                " WHERE o.kind = c.kind AND o.subject = c.subject AND j.started_at > ?) < ?"
                " GROUP BY c.id HAVING last <= ? AND NOT EXISTS (SELECT 1 FROM concierge_ai_job j"
                " WHERE j.case_id = c.id AND j.seq >= newest"
                f" AND COALESCE(j.outcome, '') NOT IN ({again}))"
                " ORDER BY last, c.id LIMIT 1",
                (
                    _iso(now - timedelta(days=1)),
                    LOOKS_PER_DAY,
                    (now - SETTLE).astimezone(UTC).isoformat(timespec="seconds"),
                    *AGAIN,
                ),
            ).fetchone()
            if row is None:
                return None
            made = conn.execute(
                "INSERT INTO concierge_ai_job (case_id, seq, model, started_at, busy_until)"
                " VALUES (?, ?, ?, ?, ?)",
                (str(row[0]), int(row[1]), choice.model, _iso(now), _iso(now + LEASE)),
            )
        return Job(int(made.lastrowid or 0), str(row[0]), int(row[1]))

    def take_task(self, turns: Sequence[TaskTurn], choice: Choice) -> Job | None:
        """As :meth:`take_case`, for its own task that others left longest ago."""
        now = self.now()
        with self._core.store.unit() as conn:
            if not self._free(conn, now, choice):
                return None
            for turn in sorted(turns, key=lambda t: (t.at, t.id)):
                if datetime.fromisoformat(turn.at) > now - SETTLE:
                    continue
                again = ", ".join("?" for _ in AGAIN)
                (seen, today) = conn.execute(
                    "SELECT COALESCE(SUM(seq >= ? AND"  # noqa: S608 (constant)
                    f" COALESCE(outcome, '') NOT IN ({again})), 0),"
                    " COALESCE(SUM(started_at > ?), 0) FROM concierge_ai_job WHERE task = ?",
                    (turn.seq, *AGAIN, _iso(now - timedelta(days=1)), turn.id),
                ).fetchone()
                if seen or today >= TURNS_PER_DAY:
                    continue
                made = conn.execute(
                    "INSERT INTO concierge_ai_job (task, seq, model, started_at, busy_until)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (turn.id, turn.seq, choice.model, _iso(now), _iso(now + LEASE)),
                )
                return Job(int(made.lastrowid or 0), turn.id, turn.seq)
        return None

    def _free(self, conn: sqlite3.Connection, now: datetime, choice: Choice) -> bool:
        """Whether it may start something by itself: nothing runs, half of the hour and of the
        month stays for people, and today did not use up its share of that."""
        (busy, hour) = conn.execute(
            "SELECT COALESCE(SUM(ended_at IS NULL), 0),"
            " COALESCE(SUM(thread IS NULL AND started_at > ?), 0) FROM concierge_ai_job",
            (_iso(now - HOUR),),
        ).fetchone()
        half = int(self._core.settings.value(PER_HOUR)) // 2
        most = self.port.most(choice, 1)
        if busy or hour >= half:
            return False
        if not most:
            return True  # what costs nothing takes nobody's share
        if self.room_alone() < max(LOOK_ROOM, most):
            return False
        return self.share_left()

    def share_left(self) -> bool:
        """Whether today's share of what it may spend by itself is not used up."""
        return self.spent(alone=True, today=True) < self.limit() // 2 // DAYS

    def end(self, job: Job, outcome: str) -> bool:
        """End a job; False when it had ended already."""
        with self._core.store.transaction() as conn:
            done = conn.execute(
                "UPDATE concierge_ai_job SET ended_at = ?, outcome = ? WHERE id = ?"
                " AND ended_at IS NULL",
                (_iso(self.now()), outcome, job.id),
            )
        return done.rowcount == 1

    # -- what it changed, until the person is told -----------------------------------------

    def changing(self, job: Job, line: str) -> int:
        """A change begins: ``line`` is what the person will read."""
        with self._core.store.transaction() as conn:
            made = conn.execute(
                "INSERT INTO concierge_ai_change (job, line) VALUES (?, ?)", (job.id, line)
            )
        return int(made.lastrowid or 0)

    def changed(self, change: int, line: str) -> None:
        with self._core.store.transaction() as conn:
            conn.execute(
                "UPDATE concierge_ai_change SET done = 1, line = ? WHERE id = ?", (line, change)
            )

    def not_changed(self, change: int) -> None:
        self.told([change])

    def untold(self, place: str) -> list[Change]:
        """What a case, a task or a thread still has to tell, the thread with that of closed
        threads of the same person."""
        with self._core.store.reading() as conn:
            rows = conn.execute(
                "SELECT c.id, c.line, c.done FROM concierge_ai_change c"  # noqa: S608 (constant)
                " JOIN concierge_ai_job j ON j.id = c.job"
                f" LEFT JOIN concierge_thread t ON t.id = j.thread WHERE {_HERE} ORDER BY c.id",
                (place,) * 2,
            ).fetchall()
        return [Change(int(r[0]), str(r[1]), bool(r[2])) for r in rows]

    def told(self, changes: Sequence[int]) -> None:
        """The person was told; from here on the audit log is what remembers them."""
        with self._core.store.transaction() as conn:
            conn.executemany(
                "DELETE FROM concierge_ai_change WHERE id = ?", [(c,) for c in changes]
            )

    # -- what waits for an approval -----------------------------------------------------------

    def waits(
        self,
        job: Job,
        change: int,
        approval: str,
        person: str,
        tool: str,
        arguments: Mapping[str, Any],
        line: str,
    ) -> None:
        """The change that began was not made: a person must approve this exact call first."""
        with self._core.store.transaction() as conn:
            conn.execute("DELETE FROM concierge_ai_change WHERE id = ?", (change,))
            # Asked for twice in one answer: the same approval, so the same call.
            conn.execute(
                "INSERT OR IGNORE INTO concierge_ai_waiting (job, approval, person, tool,"
                " arguments, line) VALUES (?, ?, ?, ?, ?, ?)",
                (job.id, approval, person, tool, json.dumps(arguments), line),
            )

    def waiting(self) -> list[Waiting]:
        """Every call that still waits, oldest first."""
        return self._waiting("w.state = 'waits'", ())

    def untold_waiting(self, place: str) -> list[Waiting]:
        """As :meth:`untold`, for calls that wait or ended without being done."""
        return self._waiting(f"w.told = 0 AND {_HERE}", (place,) * 2)

    def _waiting(self, where: str, values: tuple[str, ...]) -> list[Waiting]:
        with self._core.store.reading() as conn:
            rows = conn.execute(
                f"SELECT w.id, w.job, {_PLACE}, j.seq, w.approval,"  # noqa: S608 (constant)
                " w.person, w.tool, w.arguments, w.line, w.state FROM concierge_ai_waiting w"
                " JOIN concierge_ai_job j ON j.id = w.job"
                f" LEFT JOIN concierge_thread t ON t.id = j.thread WHERE {where} ORDER BY w.id",
                values,
            ).fetchall()
        return [
            Waiting(
                int(r[0]),
                Job(int(r[1]), str(r[2]), int(r[3])),
                str(r[4]),
                str(r[5]),
                str(r[6]),
                json.loads(r[7]),
                str(r[8]),
                str(r[9]),
            )
            for r in rows
        ]

    def left_to_tell(self) -> list[str]:
        """Cases, tasks and open threads where it was not told yet what became of something."""
        with self._core.store.reading() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT {_PLACE} AS place FROM concierge_ai_job j"  # noqa: S608 (constant)
                " LEFT JOIN concierge_thread t ON t.id = j.thread WHERE t.closed_at IS NULL"
                " AND (EXISTS (SELECT 1 FROM concierge_ai_change c WHERE c.job = j.id)"
                " OR EXISTS (SELECT 1 FROM concierge_ai_waiting w WHERE w.job = j.id"
                " AND w.told = 0)) ORDER BY place"
            ).fetchall()
        return [str(r[0]) for r in rows]

    def approved(self, call: Waiting) -> int:
        """The call runs now, and never again: from here on it is a change that began."""
        with self._core.store.transaction() as conn:
            gone = conn.execute(
                "DELETE FROM concierge_ai_waiting WHERE id = ? AND state = 'waits'", (call.id,)
            )
            if gone.rowcount != 1:
                raise LookupError("this call does not wait any more")
            made = conn.execute(
                "INSERT INTO concierge_ai_change (job, line) VALUES (?, ?)",
                (call.job.id, call.line),
            )
        return int(made.lastrowid or 0)

    def not_done(self, call: Waiting, state: str, line: str, change: int | None = None) -> None:
        """The call ended without being done; what it held is not kept."""
        with self._core.store.transaction() as conn:
            if change is not None:
                conn.execute("DELETE FROM concierge_ai_change WHERE id = ?", (change,))
            conn.execute("DELETE FROM concierge_ai_waiting WHERE id = ?", (call.id,))
            conn.execute(
                "INSERT INTO concierge_ai_waiting (job, approval, person, tool, arguments, line,"
                " state) VALUES (?, ?, ?, ?, '{}', ?, ?)",
                (call.job.id, call.approval, call.person, call.tool, line, state),
            )

    def told_waiting(self, calls: Sequence[Waiting]) -> None:
        """The person was told; a call that still waits stays, one that ended goes."""
        with self._core.store.transaction() as conn:
            for call in calls:
                # Only in the state the person read: it can have ended in the meantime.
                conn.execute(
                    "UPDATE concierge_ai_waiting SET told = 1 WHERE id = ? AND state = ?",
                    (call.id, call.state),
                )
            conn.execute("DELETE FROM concierge_ai_waiting WHERE told = 1 AND state != 'waits'")

    def open(self, job: Job) -> bool:
        """Whether nobody ended this job yet."""
        with self._core.store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM concierge_ai_job WHERE id = ? AND ended_at IS NULL", (job.id,)
            ).fetchone()
        return row is not None

    def left_behind(self, *, starting: bool = False) -> list[Job]:
        """Work that nobody does any more: its process stopped. ``starting``: the one process
        that does this work has just started, so nothing can be running."""
        with self._core.store.reading() as conn:
            rows = conn.execute(
                f"SELECT j.id, {_PLACE}, j.seq FROM concierge_ai_job j"  # noqa: S608 (constant)
                " WHERE j.ended_at IS NULL"
                " AND (? OR busy_until < ?)",
                (int(starting), _iso(self.now())),
            ).fetchall()
        return [Job(int(r[0]), str(r[1]), int(r[2])) for r in rows]

    def answering(self, place: str) -> bool:
        """Whether it works on this thread, case or task now."""
        with self._core.store.reading() as conn:
            row = conn.execute(
                f"SELECT 1 FROM concierge_ai_job j WHERE {_PLACE} = ?"  # noqa: S608 (constant)
                " AND j.ended_at IS NULL",
                (place,),
            ).fetchone()
        return row is not None

    def to_json(self, who: Principal) -> dict[str, Any]:
        """For the Concierge page. Amounts in whole cents, never a key."""
        allowed = self._core.permissions.allowed
        return {
            "state": self.shown(),
            "missing": list(self.missing()) if self.on() else [],
            "stopped_at": self.stopped(),
            "model": self._core.settings.text(MODEL),
            "spent": dollars(self.spent()),
            "limit": dollars(self.limit()),
            "nearly": self.spent() >= WARN * self.limit(),
            "may_stop": allowed(who, STOP),
            "may_resume": allowed(who, RESUME),
        }


def dollars(millionths: int) -> str:
    return f"${millionths / 1_000_000:.2f}"
