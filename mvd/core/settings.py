"""Server settings in the database, with the environment winning (ADR 0011 decision 7).

A domain declares its settings in its domain contract (:class:`Setting`: key, kind, default,
i18n label, check); core keeps the saved values in the table ``setting`` and serves them all
under ``/api/core/settings``. Resolving a value:

1. **Environment.** A value set in the environment (or a systemd credential, for a secret)
   keeps working unchanged and locks the setting: it shows as "set on the server" and cannot
   be changed from a page. That is the migration promise for a running install.
2. **Saved.** A value saved from the Settings page (key, JSON value, who, when).
3. **Default.** The declared default.

Secrets are write only (decision 8): the value is never returned anywhere. A secret set from
the page lives in the vault, in the folder ``mvd/`` reserved for MVD, through the
:class:`SecretStore` port that the security domain implements and ``mvd.app`` wires; the
``setting`` row then records only who set it and when. Deploy-time settings (program paths,
ports, the vault directory and key) are declared ``editable=False``: Settings shows their
status, never a path.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from mvd.core.actions import ACTION_NAME
from mvd.core.storage import Migration, Schema, Store, utc_now

READ = "core.settings.read"
MANAGE = "core.settings.manage"

# The cards of the Settings page, in order (docs/design/product.md section 3.3).
TOPICS = (
    "general",
    "mail",
    "notices",
    "dns",
    "github",
    "ai",
    "concierge",
    "voice",
    "vault",
    "files",
    "server",
    "background",
    "about",
)

# The vault folder reserved for MVD's own secrets (section 3.2).
SECRET_FOLDER = "mvd"  # noqa: S105 - a folder name
MAX_TEXT = 500
MAX_SECRET = 16_384
MAX_PEOPLE = 50

SCHEMA = Schema(
    "core_settings",
    (
        Migration(
            1,
            "server settings saved from the Settings page",
            (
                """CREATE TABLE setting (
                    key     TEXT PRIMARY KEY,
                    value   TEXT,
                    set_by  TEXT NOT NULL,
                    set_at  TEXT NOT NULL
                ) STRICT""",
            ),
        ),
    ),
)


_MODEL = re.compile(r"[\w.:/@+-]{1,200}")


class Kind(StrEnum):
    TEXT = "text"
    NUMBER = "number"
    CHOICE = "choice"
    TIME = "time"
    TIMEZONE = "timezone"
    URL = "url"
    EMAIL = "email"
    LIST = "list"  # a comma-separated list of short names
    PEOPLE = "people"  # a list of people (principal ids), picked on the page
    SECRET = "secret"  # noqa: S105 - a kind name
    MODEL = "model"  # a model of an AI provider, picked from its own list on the page
    CHAT = "chat"  # a conversation at an AI provider, picked from its own list on the page
    PATH = "path"  # deploy-time only; never shown


class Source(StrEnum):
    DEFAULT = "default"
    SAVED = "saved"
    ENVIRONMENT = "environment"


class SettingError(ValueError):
    """A value that does not fit its setting. The message never repeats the value."""


class UnknownSetting(LookupError):
    """No setting with this key is declared."""


class Locked(Exception):
    """The setting is set on the server, or cannot be set from a page at all."""


class Refused(Exception):
    """Several settings were to change at once and at least one cannot: nothing changed.
    ``why`` holds a code per key (``invalid``, ``locked_...``, ``secret``, ``needs_vault``)."""

    def __init__(self, why: Mapping[str, str]) -> None:
        super().__init__("nothing is saved")
        self.why = dict(why)


class NoSecretStore(Exception):
    """A secret cannot be kept: there is no vault (and no credential on the server)."""


class SecretStore(Protocol):
    """Where MVD keeps the secrets set from the Settings page (the vault folder ``mvd/``)."""

    def available(self) -> bool: ...

    def read(self, name: str) -> str | None: ...

    def write(self, name: str, value: str) -> None: ...

    def remove(self, name: str) -> None: ...


_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
_EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,253}\.[^@\s]{2,63}")
# A sender set on the server keeps what MVD accepted before settings moved into the
# database: a bare ``name@host`` or ``Display name <name@host>``.
_ENV_EMAIL = re.compile(r"[^@\s<>]+@[^@\s<>]+|[^<>]*<[^@\s<>]+@[^@\s<>]+>")
_LIST_ITEM = re.compile(r"[a-z0-9][a-z0-9.-]{0,252}")
_PRINCIPAL_ID = re.compile(r"[a-z]{1,8}_[0-9a-f]{1,64}")


@dataclass(frozen=True)
class Setting:
    """One server setting a domain declares.

    ``key`` is ``<domain>.<topic>.<name>``; ``topic`` is its card on the Settings page;
    ``label`` and ``hint`` are i18n keys. ``env`` are the environment variables that set it
    (the first one set wins; for a secret, a variable naming a file), ``credential`` the
    systemd credential of a secret. ``legacy`` variables are honoured but marked "legacy".
    ``required`` settings must have a value before their topic counts as set up.
    ``editable=False`` is a deploy-time setting: status only. ``check`` normalises a value
    or raises :class:`SettingError`. ``tied`` (on a secret) are the settings that decide
    where the secret is sent (the mail server for the SMTP password): while the secret is
    set on the server they are locked too, and changing one clears a secret saved on the
    page, so nobody can point a saved secret at a server of their own. ``more``: nobody has to look
    at it to get going; it is folded away at the end of its card."""

    key: str
    kind: Kind
    label: str
    topic: str
    default: Any = None
    env: tuple[str, ...] = ()
    legacy: tuple[str, ...] = ()
    credential: str = ""
    choices: tuple[str, ...] = ()
    minimum: int | None = None
    maximum: int | None = None
    required: bool = False
    editable: bool = True
    hint: str = ""
    check: Callable[[Any], Any] | None = None
    tied: tuple[str, ...] = ()
    more: bool = False
    # Only of use, and only shown, while a setting on the same card has this choice.
    only: str = ""
    # The other way round: of no use while the provider in the same form is this one.
    unless: str = ""
    # A secret that MVD gets by itself, from a sign-in: no page takes it or removes it.
    made: bool = False

    def __post_init__(self) -> None:
        if not ACTION_NAME.fullmatch(self.key):
            raise ValueError(f"setting key must be domain.topic.name: {self.key!r}")
        if self.topic not in TOPICS:
            raise ValueError(f"unknown settings topic {self.topic!r}")
        if self.kind is Kind.CHOICE and not self.choices:
            raise ValueError(f"{self.key}: a choice needs choices")
        if self.kind is Kind.PATH and self.editable:
            raise ValueError(f"{self.key}: a path is never set from a page")
        if self.tied and self.kind is not Kind.SECRET:
            raise ValueError(f"{self.key}: only a secret has tied settings")
        if self.made and (self.kind is not Kind.SECRET or self.env or self.credential):
            raise ValueError(f"{self.key}: only a secret that MVD keeps itself is made")

    @property
    def domain(self) -> str:
        return self.key.split(".", 1)[0]

    @property
    def secret_name(self) -> str:
        """The item name in the vault folder ``mvd/``: ``mail-smtp-password``. Unique among
        the declared settings (checked when they are declared)."""
        _, topic, name = self.key.split(".")
        return f"{topic}-{name}".replace("_", "-")

    def normalise(self, value: Any) -> Any:
        """The value to store, or :class:`SettingError`."""
        if self.kind in (Kind.SECRET, Kind.PATH):
            raise SettingError("this setting has no value to store here")
        if self.kind is Kind.PEOPLE:
            result: Any = _people(value)
        elif self.kind is Kind.NUMBER:
            if isinstance(value, bool) or not isinstance(value, int | str):
                raise SettingError("a whole number is needed")
            try:
                number = int(value)
            except ValueError:
                raise SettingError("a whole number is needed") from None
            if self.minimum is not None and number < self.minimum:
                raise SettingError(f"at least {self.minimum}")
            if self.maximum is not None and number > self.maximum:
                raise SettingError(f"at most {self.maximum}")
            result = number
        else:
            if not isinstance(value, str):
                raise SettingError("a text is needed")
            text = value.strip()
            if not text or len(text) > MAX_TEXT or any(ord(c) < 32 for c in text):
                raise SettingError(f"a text of 1 to {MAX_TEXT} characters on one line")
            result = _check_text(self, text)
        return self.check(result) if self.check else result


def _people(value: Any) -> list[str]:
    """A list of principal ids, each once, in the order given. Whether each is a person who
    can be reached is checked by the caller, who knows the people."""
    if not isinstance(value, list) or not value or len(value) > MAX_PEOPLE:
        raise SettingError(f"pick 1 to {MAX_PEOPLE} people")
    found: list[str] = []
    for item in value:
        if not isinstance(item, str) or not _PRINCIPAL_ID.fullmatch(item):
            raise SettingError("pick people from the list")
        if item not in found:
            found.append(item)
    return found


def _check_text(setting: Setting, text: str) -> Any:
    kind = setting.kind
    if kind is Kind.CHOICE and text not in setting.choices:
        raise SettingError("one of: " + ", ".join(setting.choices))
    if kind is Kind.TIME and not _TIME.fullmatch(text):
        raise SettingError("a time as HH:MM, 24 hours")
    if kind is Kind.TIMEZONE:
        try:
            ZoneInfo(text)
        except (KeyError, ValueError, OSError):
            raise SettingError("not a known time zone, for example Europe/Amsterdam") from None
    if kind is Kind.URL:
        if not re.fullmatch(r"https://[a-z0-9.-]+(:[0-9]{1,5})?(/[^\s]*)?", text.lower()):
            raise SettingError("an https address, for example https://mvd.example.test")
        return text.rstrip("/")
    if kind is Kind.MODEL and not _MODEL.fullmatch(text):
        raise SettingError("the name of a model, without spaces")
    if kind is Kind.EMAIL and not _EMAIL.fullmatch(text):
        raise SettingError("a mail address")
    if kind is Kind.LIST:
        items = [i.strip().lower().rstrip(".") for i in text.split(",") if i.strip()]
        if not items or not all(_LIST_ITEM.fullmatch(i) for i in items):
            raise SettingError("names separated by commas")
        return ",".join(items)
    return text


@dataclass(frozen=True)
class Resolved:
    """A setting's current state, without ever a secret or a path in it."""

    setting: Setting
    source: Source
    value: Any = None
    present: bool = False
    legacy: bool = False
    set_at: str | None = None
    set_by: str | None = None
    # The value set in the environment does not fit the setting: it is not used, and the
    # card shows a problem (never the value itself).
    invalid: bool = False
    # Why it cannot be changed from the page: ``environment`` (set on the server, or tied to
    # a secret set on the server), ``deploy-time``, or empty.
    locked: str = ""
    # The saved secrets that this change cleared (``tied``), for the answer to the page.
    cleared: tuple[str, ...] = ()


@dataclass(frozen=True)
class TopicStatus:
    """The status line of one card: ``works``, ``not_set_up``, ``problem`` or ``not_used``.
    ``reason`` is an i18n key; ``missing`` are the keys that still need a value."""

    topic: str
    state: str
    reason: str = ""
    missing: tuple[str, ...] = ()
    values: Mapping[str, str] = field(default_factory=dict)
    # Lines within the card (one per background job), each a small mapping of texts.
    items: tuple[Mapping[str, str], ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "topic": self.topic,
            "state": self.state,
            "reason": self.reason,
            "missing": list(self.missing),
            "values": dict(self.values),
            "items": [dict(i) for i in self.items],
        }


class Settings:
    """Every declared setting, resolved from the environment, the table and the defaults."""

    def __init__(
        self,
        store: Store,
        declared: Iterable[Setting],
        environ: Mapping[str, str] | None = None,
        secrets: SecretStore | None = None,
    ) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the settings schema")
        self._store = store
        self._environ = environ
        self.secrets = secrets
        self._declared: dict[str, Setting] = {}
        for setting in declared:
            self._add(setting)

    def _add(self, setting: Setting) -> None:
        if setting.key in self._declared:
            raise ValueError(f"setting {setting.key} is declared twice")
        if setting.kind is Kind.SECRET:
            for other in self._declared.values():
                if other.kind is Kind.SECRET and other.secret_name == setting.secret_name:
                    raise ValueError(
                        f"{setting.key} and {other.key} share the vault item {setting.secret_name}"
                    )
        self._declared[setting.key] = setting

    def register(self, declared: Iterable[Setting], *, domain: str) -> None:
        for setting in declared:
            if setting.domain != domain:
                raise ValueError(f"{setting.key} does not belong to domain {domain}")
            self._add(setting)

    @property
    def environ(self) -> Mapping[str, str]:
        return os.environ if self._environ is None else self._environ

    def declared(self) -> list[Setting]:
        return list(self._declared.values())

    def get(self, key: str) -> Setting:
        try:
            return self._declared[key]
        except KeyError:
            raise UnknownSetting(key) from None

    def secrets_available(self) -> bool:
        return self.secrets is not None and self.secrets.available()

    # -- reading ------------------------------------------------------------

    def _from_env(self, setting: Setting) -> tuple[str | None, bool]:
        """The environment value (or, for a secret, the file it names) and whether it came
        from a legacy variable."""
        env = self.environ
        for names, legacy in ((setting.env, False), (setting.legacy, True)):
            for name in names:
                value = env.get(name, "").strip()
                if value:
                    return value, legacy
        if setting.credential and env.get("CREDENTIALS_DIRECTORY"):
            path = Path(env["CREDENTIALS_DIRECTORY"]) / setting.credential
            if path.is_file():
                return str(path), False
        return None, False

    def _rows(self) -> dict[str, tuple[Any, str, str]]:
        with self._store.reading() as conn:
            rows = conn.execute("SELECT key, value, set_by, set_at FROM setting").fetchall()
        return {r[0]: (json.loads(r[1]) if r[1] is not None else None, r[2], r[3]) for r in rows}

    def _tied_to(self, setting: Setting) -> list[Setting]:
        """The secrets that ``setting`` decides the destination of."""
        return [
            s for s in self._declared.values() if s.kind is Kind.SECRET and setting.key in s.tied
        ]

    def _lock(self, setting: Setting) -> str:
        if not setting.editable:
            return "deploy-time"
        if self._from_env(setting)[0] is not None:
            return "environment"
        # A secret set on the server also locks where it is sent.
        if any(self._from_env(s)[0] is not None for s in self._tied_to(setting)):
            return "environment"
        return ""

    def _env_checked(self, setting: Setting, raw: str) -> tuple[Any, bool]:
        """An environment value through the same check as a saved one: ``(value, valid)``.
        A list of people set on the server is an older form (an address) that its domain
        reads itself, so it passes as it is."""
        if setting.kind is Kind.PEOPLE:
            return raw, True
        if setting.kind is Kind.EMAIL:
            text = raw.strip()
            return (text, True) if _ENV_EMAIL.fullmatch(text) else (None, False)
        try:
            return setting.normalise(raw), True
        except SettingError:
            return None, False

    def _resolve(self, setting: Setting, rows: Mapping[str, tuple[Any, str, str]]) -> Resolved:
        env_value, legacy = self._from_env(setting)
        hidden = setting.kind in (Kind.SECRET, Kind.PATH)
        lock = self._lock(setting)
        if env_value is not None:
            if hidden:
                return Resolved(setting, Source.ENVIRONMENT, None, True, legacy, locked=lock)
            value, valid = self._env_checked(setting, env_value)
            if not valid:
                # Readers get the default, the card says the server value does not fit.
                value = setting.default
                return Resolved(
                    setting, Source.ENVIRONMENT, value, False, legacy, invalid=True, locked=lock
                )
            return Resolved(setting, Source.ENVIRONMENT, value, True, legacy, locked=lock)
        row = rows.get(setting.key)
        if row is not None and setting.editable:
            saved, by, at = row
            if setting.kind is Kind.SECRET:
                present = self._secret_from_store(setting) is not None
                if present:
                    return Resolved(
                        setting, Source.SAVED, None, True, set_at=at, set_by=by, locked=lock
                    )
            elif saved is not None:
                return Resolved(
                    setting, Source.SAVED, saved, True, set_at=at, set_by=by, locked=lock
                )
        default = None if hidden else setting.default
        return Resolved(setting, Source.DEFAULT, default, default not in (None, ""), locked=lock)

    def _secret_from_store(self, setting: Setting) -> str | None:
        if self.secrets is None:
            return None
        try:
            if not self.secrets.available():
                return None
            value = self.secrets.read(setting.secret_name)
        except Exception:  # noqa: BLE001 - a broken vault reads as "not there"
            return None
        return value or None

    def resolved(self, key: str) -> Resolved:
        return self._resolve(self.get(key), self._rows())

    def all(self) -> list[Resolved]:
        rows = self._rows()
        return [self._resolve(s, rows) for s in self._declared.values()]

    def value(self, key: str) -> Any:
        """The value in force (never for a secret or a path: use :meth:`secret`, :meth:`path`)."""
        return self.resolved(key).value

    def text(self, key: str) -> str:
        value = self.value(key)
        return "" if value is None else str(value)

    def path(self, key: str) -> Path | None:
        """The path a deploy-time setting names, for the code that uses it; never shown."""
        setting = self.get(key)
        value, _ = self._from_env(setting)
        return Path(value) if value else None

    def secret(self, key: str) -> str | None:
        """The secret in force: the file or credential on the server, else the vault."""
        setting = self.get(key)
        if setting.kind is not Kind.SECRET:
            raise SettingError("not a secret")
        path, _ = self._from_env(setting)
        if path is not None:
            try:
                return Path(path).read_text(encoding="utf-8").strip() or None
            except OSError:
                return None
        if setting.key not in self._rows():
            return None
        return self._secret_from_store(setting)

    # -- changing -----------------------------------------------------------

    def _check_changeable(self, setting: Setting) -> None:
        lock = self._lock(setting)
        if lock:
            raise Locked(lock)

    def _clear_tied(self, conn: Any, setting: Setting, before: Any, after: Any) -> tuple[str, ...]:
        """When ``setting`` changes, the secrets saved on the page that it decides the
        destination of are removed (vault item and row): a new destination needs the secret
        entered again. Runs inside the caller's transaction."""
        if before == after:
            return ()
        cleared: list[str] = []
        for secret in self._tied_to(setting):
            saved = conn.execute("SELECT 1 FROM setting WHERE key = ?", (secret.key,)).fetchone()
            if saved is not None and (self.secrets is None or not self.secrets_available()):
                # Without the vault the saved secret could not be removed with its row.
                raise NoSecretStore(secret.key)
            gone = conn.execute("DELETE FROM setting WHERE key = ?", (secret.key,)).rowcount
            if not gone:
                continue
            if self.secrets is not None and self.secrets_available():
                self.secrets.remove(secret.secret_name)
            cleared.append(secret.key)
        return tuple(cleared)

    def save(self, key: str, value: Any, by: str) -> Resolved:
        """Save a value (or a secret, into the vault). Raises :class:`Locked`,
        :class:`SettingError` or :class:`NoSecretStore`. Runs in the caller's transaction."""
        setting = self.get(key)
        self._check_changeable(setting)
        stored: str | None
        if setting.kind is Kind.SECRET:
            if not isinstance(value, str) or not value.strip() or len(value) > MAX_SECRET:
                raise SettingError(f"a secret of 1 to {MAX_SECRET} characters")
            secret = value.strip()
            if setting.check is not None:
                # A secret's own check (a key that must parse); its message never holds it.
                secret = setting.check(secret)
            if not self.secrets_available() or self.secrets is None:
                raise NoSecretStore
            self.secrets.write(setting.secret_name, secret)
            stored = None
        else:
            normalised = setting.normalise(value)
            stored = json.dumps(normalised)
        before = None if setting.kind is Kind.SECRET else self.value(key)
        with self._store.unit() as conn:
            conn.execute(
                "INSERT INTO setting (key, value, set_by, set_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
                " set_by = excluded.set_by, set_at = excluded.set_at",
                (key, stored, by, utc_now()),
            )
            cleared = (
                ()
                if setting.kind is Kind.SECRET
                else self._clear_tied(conn, setting, before, normalised)
            )
        return dataclasses.replace(self.resolved(key), cleared=cleared)

    def clear(self, key: str) -> Resolved:
        """Back to the default; a secret leaves the vault. Raises :class:`Locked`, or
        :class:`NoSecretStore` for a secret while the vault is not available (the saved
        secret would stay behind in it)."""
        setting = self.get(key)
        self._check_changeable(setting)
        if setting.kind is Kind.SECRET:
            if not self.secrets_available() or self.secrets is None:
                raise NoSecretStore
            self.secrets.remove(setting.secret_name)
        before = None if setting.kind is Kind.SECRET else self.value(key)
        with self._store.unit() as conn:
            conn.execute("DELETE FROM setting WHERE key = ?", (key,))
            after = setting.default
            cleared = (
                ()
                if setting.kind is Kind.SECRET
                else self._clear_tied(conn, setting, before, after)
            )
        return dataclasses.replace(self.resolved(key), cleared=cleared)

    def _why_not(self, setting: Setting, value: Any, check: Callable[[Setting, Any], None]) -> str:
        """Why this change cannot be made, as a code; empty when it can."""
        if setting.kind is Kind.SECRET:
            return "secret"  # one at a time, through :meth:`save`
        lock = self._lock(setting)
        if lock:
            return f"locked_{lock}"
        after = setting.default
        if value is not None:
            try:
                after = setting.normalise(value)
                check(setting, after)
            except SettingError:
                return "invalid"
        if after != self.value(setting.key) and not self.secrets_available():
            rows = self._rows()
            if any(secret.key in rows for secret in self._tied_to(setting)):
                return "needs_vault"
        return ""

    def save_all(
        self,
        changes: Mapping[str, Any],
        by: str,
        check: Callable[[Setting, Any], None] = lambda setting, value: None,
    ) -> list[Resolved]:
        """Save several settings together; ``None`` puts one back to its default. Everything is
        checked before anything changes (the vault is no part of the transaction, so a saved
        secret must not be removed for a change that then fails): :class:`Refused` says what
        does not fit. Never for a secret. Runs in the caller's transaction."""
        why = {k: self._why_not(self.get(k), value, check) for k, value in changes.items()}
        refused = {key: code for key, code in why.items() if code}
        if refused:
            raise Refused(refused)
        with self._store.unit():
            return [
                self.clear(key) if value is None else self.save(key, value, by)
                for key, value in changes.items()
            ]

    # -- status -------------------------------------------------------------

    def missing(self, topic: str) -> tuple[str, ...]:
        """The required settings of a topic without a value (an invalid value set on the
        server is not missing: see :meth:`invalid`)."""
        return tuple(
            r.setting.key
            for r in self._topic(topic)
            if r.setting.required and not r.present and not r.invalid
        )

    def invalid(self, topic: str) -> tuple[str, ...]:
        """The settings of a topic whose value set in the environment does not fit."""
        return tuple(r.setting.key for r in self._topic(topic) if r.invalid)

    def _topic(self, topic: str) -> list[Resolved]:
        rows = self._rows()
        return [self._resolve(s, rows) for s in self._declared.values() if s.topic == topic]


def topics_of(declared: Sequence[Setting]) -> list[str]:
    """The topics that have at least one setting, in page order."""
    used = {s.topic for s in declared}
    return [t for t in TOPICS if t in used]


# -- the settings core keeps itself (Settings > General) ------------------------

ADDRESS = "core.general.address"
LANGUAGE = "core.general.language"
TIMEZONE = "core.general.timezone"
QUIET_START = "core.general.quiet_start"
QUIET_END = "core.general.quiet_end"
DEFAULT_TIMEZONE = "Europe/Amsterdam"

GENERAL = (
    Setting(
        ADDRESS,
        Kind.URL,
        "settings.general.address",
        "general",
        hint="settings.general.address.hint",
    ),
    Setting(
        LANGUAGE,
        Kind.CHOICE,
        "settings.general.language",
        "general",
        default="nl",
        legacy=("MVD_MONITORING_MAIL_LANGUAGE",),
        choices=("nl", "en"),
        hint="settings.general.language.hint",
    ),
    Setting(
        TIMEZONE,
        Kind.TIMEZONE,
        "settings.general.timezone",
        "general",
        default=DEFAULT_TIMEZONE,
        legacy=("MVD_MONITORING_TIMEZONE",),
        hint="settings.general.timezone.hint",
    ),
    Setting(
        QUIET_START,
        Kind.TIME,
        "settings.general.quiet_start",
        "general",
        default="23:00",
        hint="settings.general.quiet.hint",
    ),
    Setting(QUIET_END, Kind.TIME, "settings.general.quiet_end", "general", default="08:00"),
)
