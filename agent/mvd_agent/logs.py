"""``mvd-agent-logs``: counts the errors per service in the journal, on the machine itself.

A separate program under its own user, because reading the journal is a wide right that the
agent, which talks to MVD, should not have. It has no network, and writes one small file for
the agent with per service: how many errors, since when, and a **fingerprint** per kind of
error. A log line never goes in that file.

The fingerprint is a keyed hash of the line without its numbers, names between quotes,
addresses and paths. The key stays on the machine, so nobody can find out elsewhere which text
belongs to it. On the machine ``mvd-agent-logs --show FINGERPRINT`` prints the lines; with
``--filtered`` the last few, without what looks like a secret, a person or an address.

What counts as an error is fixed here and in a file on the machine; no AI is involved.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import time
import tomllib
import unicodedata
from collections import deque
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mvd_agent.inventory import unit_name
from mvd_agent.messages import text

VERSION = 1
FOLDER = Path("/var/lib/mvd-agent-logs")
DEFAULT_OUT = FOLDER / "errors.json"
ORDERS_NAME = "orders.json"
DEFAULT_CONFIG = Path("/etc/mvd-agent/logs.toml")
HOUR = 3600
WEEK = 7 * 24
# The first run reads this far back, so what already happens every day is not new.
LOOK_BACK = 7 * 86400
# A kind that stayed away this long is forgotten.
# Longer than a week, for what goes wrong every week.
FORGET = 10 * 86400
MAX_LINES = 200_000
MAX_SECONDS = 60
MAX_SERVICES = 200
MAX_KINDS = 30  # per service; whatever comes on top counts as the kind "other"
MAX_ALL_KINDS = 400
OWN_KINDS = 5  # every service has room for these, however busy the others are
MAX_USER_SERVICES = 40  # any user can make these
MAX_LINE = 300
# Further behind than this, the lines in between are skipped.
MAX_LAG = 3600
OTHER = "other"
# A clear jump: this many errors in an hour, and over twice the busiest hour of a week.
JUMP_FROM = 20
JUMP_TIMES = 2
JOURNAL = "/usr/bin/journalctl"
FIELDS = "MESSAGE,PRIORITY,UNIT,_SYSTEMD_UNIT,_SYSTEMD_USER_UNIT,CONTAINER_NAME"

# What systemd itself wrote when it started the unit of an order (``mvd_agent.runner.work``),
# or tried to.
ORDER_STARTS = ("_PID=1", "JOB_TYPE=start")
ORDER_UNIT = re.compile(r"mvd-order-([1-9][0-9]{0,15})\.service", re.ASCII)
ORDERS_BACK = 14 * 24 * HOUR  # MVD compares once a day; also after a machine was off a while
MAX_NUMBER = 2**53
MAX_ORDERS = 5000

ERROR = re.compile(
    r"\b(ERROR|CRITICAL|FATAL)\b|\blevel=(error|fatal)\b|\"level\":\s*\"(error|fatal)\"|^panic: "
    r"|^[\w.]*(Error|Exception)(:|$)",
    re.MULTILINE,
)
# Anyone on the internet can make sshd log an error; fail2ban is judged for that.
SKIPPED = frozenset({"ssh.service", "sshd.service", "ssh@.service", "sshd@.service"})


class ConfigError(Exception):
    pass


class JournalError(Exception):
    pass


# -- what counts as an error ----------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    error: tuple[re.Pattern[str], ...] = ()
    ignore: tuple[re.Pattern[str], ...] = ()
    skip: bool = False


@dataclass(frozen=True)
class Rules:
    """The patterns of the configuration: for every service, and per service on top."""

    every: Rule = field(default_factory=Rule)
    service: Mapping[str, Rule] = field(default_factory=dict)

    def counts(self, service: str, priority: int, message: str) -> bool:
        own = self.service.get(service, Rule(skip=service in SKIPPED))
        if own.skip:
            return False
        if any(p.search(message) for p in (*self.every.ignore, *own.ignore)):
            return False
        # Docker and Podman call everything on stderr an error, also plain messages.
        marked = priority <= 3 and not service.startswith("container:")
        return (
            marked
            or ERROR.search(message) is not None
            or any(p.search(message) for p in (*self.every.error, *own.error))
        )


def _rule(data: Any, where: str) -> Rule:
    if not isinstance(data, dict) or set(data) - {"error", "ignore", "skip"}:
        raise ConfigError(where)
    found: dict[str, tuple[re.Pattern[str], ...]] = {}
    for key in ("error", "ignore"):
        patterns = data.get(key, [])
        if not isinstance(patterns, list) or not all(isinstance(p, str) and p for p in patterns):
            raise ConfigError(f"{where}.{key}")
        try:
            found[key] = tuple(re.compile(p) for p in patterns)
        except re.error:
            raise ConfigError(f"{where}.{key}") from None
    skip = data.get("skip", False)
    if not isinstance(skip, bool):
        raise ConfigError(f"{where}.skip")
    return Rule(found["error"], found["ignore"], skip)


def rules(path: Path) -> Rules:
    """The configuration; without a file the built-in patterns are all there is."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Rules()
    except (OSError, ValueError):
        raise ConfigError(str(path)) from None
    if set(data) - {"every", "service"} or not isinstance(data.get("service", {}), dict):
        raise ConfigError(str(path))
    return Rules(
        _rule(data.get("every", {}), "every"),
        {name: _rule(part, f"service.{name}") for name, part in data.get("service", {}).items()},
    )


# -- the kind of an error -------------------------------------------------------------------

QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'|`[^`]*`")


def _word(word: str) -> str:
    """A word that differs each time makes place for a sign."""
    name, equals, _ = word.partition("=")
    if equals and name:
        return f"{name}=#"
    bare = word.lstrip("([{<")
    if "@" in word or "/" in word or bare.startswith("~") or any(c.isdigit() for c in word):
        return "#"
    return word


def kind(message: str) -> str:
    """The line without what differs each time; the same for the same kind of error."""
    lines = [line.strip() for line in message.splitlines() if line.strip()]
    if not lines:
        return ""
    # Python puts what went wrong at the end of a traceback.
    line = lines[-1] if "Traceback (most recent call last)" in message else lines[0]
    # Short, so a log full of very long lines costs little.
    line = QUOTED.sub("#", line[:MAX_LINE])
    return " ".join(_word(word) for word in line.lower().split())[:200]


def fingerprint(key: bytes, service: str, message: str) -> str:
    digest = hmac.new(key, f"{service}\0{kind(message)}".encode(), hashlib.sha256)
    return digest.hexdigest()[:12]


# -- lines for an assistant -----------------------------------------------------------------

MAX_FILTERED = 20
MAX_FILTERED_LINE = 600
MAX_RAW = 50_000
ESCAPES = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)?|\[[0-?]*[ -/]*[@-~]?|.)")
BLOCK = re.compile(r"-----BEGIN .*?(?:-----END [^-]*-----|\Z)", re.DOTALL)
QUOTES = re.compile(r"\"(?:[^\"\\]|\\.)*\"|(?<!\w)'(?:[^'\\]|\\.)*'(?!\w)|`[^`]*`")
HIDE_AFTER = (
    r"pass|pwd|\bpw\b|secret|token|key|credential|auth|cookie|session|sig|\bpin\b|\botp\b"
    r"|wachtwoord|geheim|sleutel|kennwort"
)
# From here to the end of the line: where a secret stops cannot be known.
REST = (
    re.compile(rf"(?i)((?:{HIDE_AFTER})[\w.-]{{0,40}}[\"'\])]?\s*(?:=>|:=|[:=]|%3d|\bis\b)).*"),
    re.compile(rf"(?i)(\s--?[\w-]{{0,40}}(?:{HIDE_AFTER})[\w-]{{0,40}}\s).*"),
    re.compile(r"(\s-[pu])(?:\s|\S).*"),
    re.compile(r"(?i)(\b(?:bearer|basic)\s).*"),
)
# The word after these may be the secret itself, also without a sign in between.
SECRET = {"password", "passwd", "passphrase", "passcode", "passe", "pwd", "pw", "pin", "otp"}
SECRET |= {"secret", "token", "key", "wachtwoord", "geheim", "sleutel", "kennwort"}
# A name often comes after these, unless the sentence simply goes on.
PERSON = {"user", "username", "role", "account", "customer", "client", "login", "owner", "host"}
GOES_ON = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "by",
    "can",
    "cannot",
    "could",
    "did",
    "does",
    "error",
    "expired",
    "failed",
    "for",
    "from",
    "had",
    "has",
    "have",
    "in",
    "invalid",
    "is",
    "it",
    "locked",
    "missing",
    "must",
    "name",
    "not",
    "of",
    "on",
    "or",
    "required",
    "the",
    "to",
    "unknown",
    "was",
    "were",
    "will",
    "with",
    "without",
}
FILES = {"py", "js", "service", "socket", "timer", "mount", "scope", "conf", "toml", "json", "so"}
# ConnectionRefusedError and permission_denied, but no long run of letters.
PLAIN = re.compile(r"[A-Z]{0,15}[a-z]{0,15}(?:[A-Z]{1,5}[a-z]{2,15}){0,6}")
SMALL = re.compile(r"\d{1,3}(?:ms|s|%|kb|mb|gb)?", re.IGNORECASE)
PLACE = re.compile(r"\d{1,5}")
EDGES = "()[]{}<>,.;:!?"


def filtered(message: str) -> str:
    """Only what is ordinary in a message: words, the names of errors and small numbers.

    Everything else becomes ``#``, because no list can name all that is secret. A password or a
    name that looks like an ordinary word, in the middle of a sentence, still gets through.
    """
    message = unicodedata.normalize("NFKC", ESCAPES.sub("", message[:MAX_RAW]))
    message = "".join(c for c in message if c.isprintable() or c in "\n\t")
    message = QUOTES.sub("#", BLOCK.sub("#", _spoken(message)))
    lines = [_ordinary(line) for line in message.splitlines() if line.strip()]
    result = " ".join(lines)
    if len(result) <= MAX_FILTERED_LINE:
        return result
    # What went wrong is at the start, or at the end of a traceback.
    return f"{result[:200]} ... {result[-(MAX_FILTERED_LINE - 205) :]}"


def _spoken(message: str) -> str:
    """Of a line in JSON only the sentence; the other fields can hold anything."""
    if not message.lstrip().startswith("{"):
        return message
    try:
        data = json.loads(message)
    except (ValueError, RecursionError):
        return message
    names = ("level", "severity", "msg", "message", "error", "event", "exception")
    found = [data[n] for n in names if isinstance(data.get(n), str)]
    return "\n".join(found) or "#"


def _ordinary(line: str) -> str:
    line = f" {line}"
    for pattern in REST:
        line = pattern.sub(r"\1 #", line)
    words = line.split()
    kept: list[str] = []
    for at, word in enumerate(words):
        before = words[at - 1].lower().strip(EDGES) if at else ""
        beside = "".join(words[max(at - 1, 0) : at] + words[at + 1 : at + 2])
        # "Failed password for hunter from ...", as sshd writes it.
        named = before == "for" and words[at + 1 : at + 2] == ["from"]
        kept.append(word if not named and _is_ordinary(word, before, beside) else "#")
    return re.sub(r"#(?: #)+", "#", " ".join(kept))


def _is_ordinary(word: str, before: str, beside: str) -> bool:
    bare = word.strip(EDGES)
    if not bare:
        return True
    if bare[0].isdigit():
        if before in ("line", "port"):
            return PLACE.fullmatch(bare) is not None
        return SMALL.fullmatch(bare) is not None and not any(c.isdigit() for c in beside)
    if before in PERSON | SECRET and bare.lower() not in GOES_ON:
        return False
    if bare == "=":
        return True
    if bare.endswith("="):  # its value was after it
        bare = bare[:-1]
    parts = re.split(r"[._/-]", bare.replace("'", ""))
    if not all(PLAIN.fullmatch(part) for part in parts):
        return False
    if "/" in bare:  # a path of the system, not of a person
        return parts[0] == "" and parts[1] in ("usr", "opt", "srv", "etc", "var", "lib", "run")
    # A dotted name is a class or a file here, or else a host.
    return "." not in bare or parts[-1] in FILES or parts[-1][:1].isupper()


# -- the journal ----------------------------------------------------------------------------


CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
CONTAINER_UNIT = re.compile(r"docker\.service|libpod-[a-z0-9-]+\.scope")


@dataclass(frozen=True)
class Line:
    cursor: str
    at: int
    service: str
    priority: int
    message: str


def parse(raw: str | bytes) -> Line | None:
    """One line of ``journalctl --output=json``; None when it is not of a service."""
    try:
        data = json.loads(raw)
        cursor, at = str(data["__CURSOR"]), int(data["__REALTIME_TIMESTAMP"]) // 1_000_000
    except (ValueError, KeyError, TypeError):
        return None
    message = data.get("MESSAGE")
    if isinstance(message, list):  # not plain text: the journal gives the bytes
        with suppress(ValueError, TypeError):
            message = bytes(message).decode("utf-8", "replace")
    if not isinstance(message, str):
        message = ""
    if len(message) > 2000:  # the end too: there a traceback says what went wrong
        message = f"{message[:1000]}\n{message[-1000:]}"
    try:
        priority = int(data.get("PRIORITY", 6))
    except (ValueError, TypeError):
        priority = 6
    return Line(cursor, at, _service(data), priority, message)


def _service(data: dict[str, Any]) -> str:
    """Whose line this is, or nothing. The journal itself fills in the fields with a ``_``; a
    program can claim any container name, so that counts only from a container's own unit."""
    unit, user_unit = data.get("_SYSTEMD_UNIT"), data.get("_SYSTEMD_USER_UNIT")
    if not isinstance(unit, str):
        return ""
    container = data.get("CONTAINER_NAME")
    if (
        CONTAINER_UNIT.fullmatch(unit)
        and isinstance(container, str)
        and CONTAINER.fullmatch(container)
    ):
        return f"container:{container}"
    name = unit_name(user_unit if isinstance(user_unit, str) else unit)
    if name is None or not name.endswith(".service"):
        return ""
    return f"user:{name}" if isinstance(user_unit, str) else name


def journal(start: Sequence[str]) -> Iterator[bytes]:
    """The raw lines of the journal from a place on; stops the program when the reader does."""
    argv = [JOURNAL, "--output=json", f"--output-fields={FIELDS}", "--no-pager", "--quiet", "--all"]
    try:
        child = subprocess.Popen(  # noqa: S603 - fixed program, arguments from our own state
            [*argv, *start],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"LC_ALL": "C"},
        )
    except OSError:
        raise JournalError from None
    assert child.stdout is not None  # noqa: S101 - asked for above
    finished = False
    try:
        yield from child.stdout
        finished = True
    finally:
        child.stdout.close()
        if not finished:
            child.kill()
        code = child.wait()
    if code != 0:
        raise JournalError


# -- counting -------------------------------------------------------------------------------


def count(state: dict[str, Any], lines: Iterable[Line], key: bytes, rule: Rules) -> None:
    """Add the errors among these lines to the state."""
    services = state["services"]
    total = sum(len(s["kinds"]) for s in services.values())
    users = sum(name.startswith("user:") for name in services)
    for line in lines:
        state["cursor"], state["read_to"] = line.cursor, line.at
        if not line.service or not rule.counts(line.service, line.priority, line.message):
            continue
        if line.service not in services:
            user = line.service.startswith("user:")
            if len(services) >= MAX_SERVICES or (user and users >= MAX_USER_SERVICES):
                continue
            users += user
        seen = services.setdefault(line.service, {"hours": {}, "kinds": {}, "jump_at": None})
        hour = str(line.at // HOUR)
        seen["hours"][hour] = seen["hours"].get(hour, 0) + 1
        found = fingerprint(key, line.service, line.message)
        number = len(seen["kinds"])
        full = number >= MAX_KINDS or (total >= MAX_ALL_KINDS and number >= OWN_KINDS)
        if found not in seen["kinds"]:
            found = OTHER if full else found
            total += found not in seen["kinds"]
        known = seen["kinds"].setdefault(found, {"first": line.at, "last": line.at, "count": 0})
        known["last"] = max(known["last"], line.at)
        known["count"] += 1


def jumps(state: dict[str, Any], since: int) -> None:
    """Note per service the last hour from ``since`` on with a clear jump."""
    for seen in state["services"].values():
        hours = {int(hour): number for hour, number in seen["hours"].items()}
        for hour in sorted(h for h in hours if h >= since // HOUR):
            busiest = max((n for h, n in hours.items() if hour - WEEK <= h < hour), default=0)
            if hours[hour] >= JUMP_FROM and hours[hour] > JUMP_TIMES * busiest:
                seen["jump_at"] = hour * HOUR


def tidy(state: dict[str, Any], now: int) -> None:
    services = state["services"]
    for name in list(services):
        seen = services[name]
        oldest = now // HOUR - WEEK - 24
        seen["hours"] = {h: n for h, n in seen["hours"].items() if int(h) >= oldest}
        seen["kinds"] = {k: v for k, v in seen["kinds"].items() if now - v["last"] < FORGET}
        if seen["jump_at"] is not None and now - seen["jump_at"] >= 86400:
            seen["jump_at"] = None
        if not seen["hours"] and not seen["kinds"]:
            del services[name]


def shown(state: dict[str, Any], now: int) -> list[dict[str, Any]]:
    """What the agent may pass on: names of services, numbers, fingerprints and times."""
    hour = now // HOUR
    found = []
    for name, seen in sorted(state["services"].items()):
        hours = {int(h): n for h, n in seen["hours"].items()}
        found.append(
            {
                "service": name,
                "day": sum(n for h, n in hours.items() if h > hour - 24),
                "week": sum(n for h, n in hours.items() if h > hour - WEEK),
                "jump_at": seen["jump_at"],
                "kinds": [
                    {"id": i, "first": k["first"], "last": k["last"], "count": k["count"]}
                    for i, k in sorted(seen["kinds"].items())
                ],
            }
        )
    return found


# -- the orders of MVD ----------------------------------------------------------------------


def _raw_at(raw: bytes) -> tuple[dict[str, Any], int]:
    data = json.loads(raw)
    return data, int(data["__REALTIME_TIMESTAMP"]) // 1_000_000


def orders_run(now: int, read: Any = journal) -> dict[str, Any]:
    """The numbers of the orders that ran here, as systemd wrote them down in the journal; for
    MVD to compare with its own log (ADR 0016). Only numbers: no command and no account."""
    since = now - ORDERS_BACK
    source = read([f"--since=@{since}", "_PID=1"])
    try:  # a journal that does not go back that far says nothing about before
        since = max(since, _raw_at(next(source))[1])
    except StopIteration:
        raise JournalError from None  # two weeks without a line: this user may not read it
    except (ValueError, KeyError, TypeError):
        raise JournalError from None
    finally:
        source.close()
    ran: dict[int, int] = {}
    for raw in read([f"--since=@{since}", *ORDER_STARTS]):
        with suppress(ValueError, KeyError, TypeError):
            data, at = _raw_at(raw)
            unit = ORDER_UNIT.fullmatch(str(data["UNIT"]))
            if unit and int(unit[1]) <= MAX_NUMBER:
                ran[int(unit[1])] = at
    newest = sorted(ran, key=lambda number: ran[number])
    if len(newest) > MAX_ORDERS:
        newest = newest[-MAX_ORDERS:]
        since = ran[newest[0]] + 1  # of that second and before, some are left out
    return {"version": VERSION, "since": since, "until": now, "numbers": sorted(newest)}


# -- files ----------------------------------------------------------------------------------


def _write(path: Path, content: str, mode: int) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        os.fchmod(fh.fileno(), mode)
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def secret_key(path: Path) -> bytes:
    """The key of this machine's fingerprints. In a file of its own: when the counts are lost
    the kinds keep their fingerprint."""
    try:
        found = bytes.fromhex(path.read_text(encoding="ascii").strip())
    except FileNotFoundError:
        found = b""
    if not found:  # or an empty file, after a power cut in the first minute
        found = secrets.token_bytes(32)
        _write(path, found.hex() + "\n", 0o600)
    if len(found) != 32:
        raise ValueError("the key file is damaged")
    return found


def earlier(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["version"] == VERSION and isinstance(data["services"], dict):
            return dict(data)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"version": VERSION, "cursor": None, "read_to": None, "ready": False, "services": {}}


def _start(state: Mapping[str, Any], now: int) -> list[str]:
    if state["cursor"]:
        return [f"--after-cursor={state['cursor']}"]
    if state["read_to"]:
        return [f"--since=@{state['read_to'] + 1}"]  # that second was counted already
    return [f"--since=@{now - LOOK_BACK}"]


def step(state: dict[str, Any], key: bytes, rule: Rules, now: int, read: Any = journal) -> None:
    """Read on from where the last run stopped, for a bounded time.

    ``ready`` is false until the first look back is complete. Later a flood of lines may keep
    the program behind; what it counted stays valid, and too far behind it skips to now.
    """
    had = state["read_to"]
    stop = time.monotonic() + MAX_SECONDS
    behind = False
    numbers = 0

    def lines() -> Iterator[Line]:
        nonlocal behind, numbers
        source = read(_start(state, now))
        try:
            for raw in source:
                line = parse(raw)
                if line is not None:
                    numbers += 1
                    yield line
                if numbers >= MAX_LINES or time.monotonic() > stop:
                    behind = True
                    return
        finally:
            source.close()

    try:
        count(state, lines(), key, rule)
    except JournalError:
        # The place in the journal may be gone; the next run starts from the time instead.
        state["cursor"] = None
        raise
    if had is None and not numbers:
        raise JournalError  # a week without a single line: this user may not read the journal
    if state["ready"]:
        jumps(state, had or now)
    state["ready"] = state["ready"] or not behind
    if state["ready"] and behind and now - state["read_to"] > MAX_LAG:
        state["cursor"], state["read_to"] = None, now
    tidy(state, now)


def found(wanted: str, key: bytes, rule: Rules, now: int, read: Any) -> Iterator[Line]:
    """The lines of one kind of the last week."""
    for raw in read([f"--since=@{now - LOOK_BACK}"]):
        line = parse(raw)
        if (
            line is not None
            and line.service
            and rule.counts(line.service, line.priority, line.message)
            and fingerprint(key, line.service, line.message) == wanted
        ):
            yield line


def _printed(line: Line, message: str) -> str:
    when = time.strftime("%d-%m-%Y %H:%M:%S", time.localtime(line.at))
    # Whoever writes to a log must not be able to steer the terminal of the reader.
    safe = "".join(c if c.isprintable() else " " for c in message)
    return f"{when} {line.service} {safe}"


def show(wanted: str, key: bytes, rule: Rules, now: int, read: Any = journal) -> Iterator[str]:
    """All lines of one kind, as they are, for a person on the machine."""
    for line in found(wanted, key, rule, now, read):
        yield _printed(line, line.message)


def show_filtered(
    wanted: str, key: bytes, rule: Rules, now: int, read: Any = journal
) -> Iterator[str]:
    """The last lines of one kind for an assistant, after a word of warning."""
    last = deque(found(wanted, key, rule, now, read), maxlen=MAX_FILTERED)
    yield text("logs.filtered.none") if not last else text("logs.filtered.start", lines=len(last))
    for line in last:
        yield "| " + _printed(line, filtered(line.message))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mvd-agent-logs", description=text("logs.help"))
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=text("facts.out.help"))
    parser.add_argument(
        "--config", type=Path, default=DEFAULT_CONFIG, help=text("logs.config.help")
    )
    parser.add_argument("--show", metavar="FINGERPRINT", help=text("logs.show.help"))
    parser.add_argument("--filtered", action="store_true", help=text("logs.filtered.help"))
    args = parser.parse_args(argv)
    if args.filtered and args.show is None:
        parser.error(text("logs.filtered.alone"))
    now = int(time.time())
    state_file, key_file = args.out.with_name("state.json"), args.out.with_name("key")
    try:
        rule = rules(args.config)
        if args.show is not None:
            if not key_file.exists():
                raise FileNotFoundError(key_file)
            lines = show_filtered if args.filtered else show
            for line in lines(args.show, secret_key(key_file), rule, now):
                print(line)
            return 0
        key, state = secret_key(key_file), earlier(state_file)
        try:
            step(state, key, rule, now)
        finally:
            _write(state_file, json.dumps(state), 0o600)
        services = shown(state, now) if state["ready"] else None
        answer = {"version": VERSION, "taken_at": now, "services": services}
        _write(args.out, json.dumps(answer), 0o640)
        _write(args.out.with_name(ORDERS_NAME), json.dumps(orders_run(now)), 0o640)
    except ConfigError as exc:
        print(text("logs.config.error", where=exc), file=sys.stderr)
        return 1
    except JournalError:
        print(text("logs.journal.error"), file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(text("logs.error", path=args.out.parent, kind=type(exc).__name__), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
