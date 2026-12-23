"""``mvd-agent-visits``: counts the visitors of the public sites from Caddy's access logs, on
the machine itself (issue #63).

A separate program under its own user, because an access log holds the address of every
visitor and the agent, which talks to MVD, should not read those. It has no network and writes
one small file for the agent with totals per site and day. An address never goes in that file,
nor in any other file of this program.

**Who is one visitor.** Per site and day, a keyed hash of the address and the browser's name
for itself. The key is random and new every day. The key and the hashes live in a folder that
is only in memory (a mount without swap), never on a disk or in a backup. Every run takes them
out of that folder before it does anything else and puts back what belongs to today, so they are
gone after the first run of a new day, however that run ends. So nobody can follow a visitor from
one day to the next, or find out later who it was; not even someone with this machine and the
address. After a restart of the machine or a run that broke off, someone may be counted twice
that day.

**What is a visit.** A page that was really shown to a browser. Our own monitors, known bots
and whatever does not behave like a browser are counted apart. The lists are in ``visits.toml``
next to this file, and what ``/etc/mvd-agent/visits.toml`` adds.

A path can hold a secret or a name (a link to reset a password): the part after ``?`` is never
kept, and a piece of a path that looks like a key, a number, a bare date or an address
becomes ``…``. A name made of ordinary words cannot be told from a title: a site where people sign
in belongs in ``skip_sites``.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import ipaddress
import json
import os
import re
import secrets
import sys
import time
import tomllib
import unicodedata
import zlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import IO, Any
from urllib.parse import unquote, urlsplit

from mvd_agent.geo import Countries, GeoError
from mvd_agent.logs import _write
from mvd_agent.messages import text

VERSION = 1
DEFAULT_LOGS = Path("/var/log/caddy")
FOLDER = Path("/var/lib/mvd-agent-visits")
DEFAULT_OUT = FOLDER / "visits.json"
MEMORY = Path("/run/mvd-agent-visits")
DEFAULT_CONFIG = Path("/etc/mvd-agent/visits.toml")
DEFAULT_COUNTRIES = Path("/var/lib/mvd-agent-countries/countries.mmdb")
BUILT_IN = Path(__file__).with_name("visits.toml")

KEEP_DAYS = 15  # two weeks and one more
MAX_LINE = 256 * 1024
MAX_URI = 2000  # a visitor chooses how long these are, and every pattern takes time
MAX_AGENT = 512
MAX_BODY = 200 * 1024  # MVD takes 256 KiB
TRIES = 3  # runs that wait for a rolled file that cannot be read
MAX_SITES = 100
MAX_SEEN = 300_000  # hashes of one day, over all sites
MAX_NAMES = 2000  # per site, day and list
MAX_NAME = 120
# How many of each list go to MVD.
TOPS = {
    "page": 50,
    "referrer": 30,
    "search": 20,
    "country": 100,
    "device": 5,
    "browser": 10,
    "download": 50,
    "error": 10,
}
COUNTS = ("visitors", "views", "downloads", "bots", "own")
SITES_AT_ONCE = 5
WHOLE_PART = 64 * 1024  # a smaller piece of a file is a player that only looks

LISTS = frozenset(
    {
        "skip_sites",
        "skip_paths",
        "own_agents",
        "own_addresses",
        "bots",
        "players",
        "downloads",
    }
)
HOST = re.compile(r"(?=.{4,253}$)[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
ROLLED = re.compile(
    r"(?P<base>.+)-(?P<at>\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d\.\d{3})(-[a-z]+)?\.log(\.gz)?"
)


class ConfigError(Exception):
    pass


# -- the lists --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rules:
    skip_sites: frozenset[str] = frozenset()
    skip_paths: tuple[str, ...] = ()
    downloads: tuple[str, ...] = ()
    own_agents: tuple[re.Pattern[str], ...] = ()
    bots: tuple[re.Pattern[str], ...] = ()
    players: tuple[re.Pattern[str], ...] = ()
    own_addresses: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    search: Mapping[str, re.Pattern[str]] = field(default_factory=dict)


def _pattern(value: str, where: str) -> re.Pattern[str]:
    try:
        return re.compile(value, re.IGNORECASE)
    except re.error:
        raise ConfigError(where) from None


def rules(config: Path = DEFAULT_CONFIG) -> Rules:
    lists: dict[str, list[str]] = {name: [] for name in LISTS}
    search: dict[str, re.Pattern[str]] = {}
    for path in (BUILT_IN, config):
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            if path == BUILT_IN:
                raise
            continue
        except (tomllib.TOMLDecodeError, UnicodeDecodeError):
            raise ConfigError(str(path)) from None
        for name, value in data.items():
            if name == "search" and isinstance(value, dict):
                for label, pattern in value.items():
                    if not isinstance(pattern, str) or not 0 < len(label) <= MAX_NAME:
                        raise ConfigError(f"search.{label}")
                    search[label] = _pattern(pattern, f"search.{label}")
                continue
            known = name in LISTS and isinstance(value, list)
            if not known or not all(isinstance(v, str) and v for v in value):
                raise ConfigError(name)
            lists[name] += value
    try:
        own = tuple(ipaddress.ip_network(value) for value in lists["own_addresses"])
    except ValueError:
        raise ConfigError("own_addresses") from None
    patterns = {
        name: tuple(_pattern(value, name) for value in lists[name])
        for name in ("own_agents", "bots", "players")
    }
    return Rules(
        skip_sites=frozenset(site_name(value) or value for value in lists["skip_sites"]),
        skip_paths=tuple(value.lower() for value in lists["skip_paths"]),
        downloads=tuple(value.lower() for value in lists["downloads"]),
        own_addresses=own,
        search=search,
        **patterns,
    )


# -- one line ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Hit:
    """What a line says, as far as it counts. ``who`` holds the address: it stays in memory."""

    at: float
    site: str
    kind: str  # view, download, error, bot, own
    path: str
    who: str = ""
    address: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    agent: str = ""
    referrer: str = ""
    status: int = 200


def site_name(host: str) -> str | None:
    name = host.lower().split(":", 1)[0].rstrip(".").removeprefix("www.")
    return name if HOST.fullmatch(name) and not name.replace(".", "").isdigit() else None


_WORDS = re.compile(r"[-_.~: ]+")
_HEX = re.compile(r"[0-9a-f]{12,}", re.IGNORECASE)
_ORDINARY = re.compile(r"s\d{1,2}e\d{1,3}|\d{1,2}x\d{1,4}", re.IGNORECASE)  # s01e02, 5x200
# Another date, also with the day first; an IP address; a telephone number in pairs.
_EXACT = re.compile(
    r"\d{4}-\d\d-\d\d|(?<!\d)\d{1,2}([-_. ])\d{1,2}\1(19|20)\d\d(?!\d)"
    r"|\d{1,3}([.,]\d{1,3}){3}|(?<!\d)\d\d([-_. ]\d\d){4}(?!\d)"
)
# The date of a title, as blogs and podcasts have; alone it may be of a person.
_DATED = re.compile(r"(?<![^-])20\d\d-\d\d-\d\d(?![^-])")
_TITLE = re.compile(r"(?<![^\W_])[^\W\d_]{3,}(?![^\W_])")
_FILE = re.compile(r"\.[a-z][a-z0-9]{1,3}$", re.IGNORECASE)
_TURNS = re.compile(r"(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])")
_CAPITALS = re.compile(r"(?<=[a-z])(?=[A-Z])")
LONGEST_WORD = 30


def _mixed(word: str) -> bool:
    """Letters and digits through each other, as in a code; ``episode12`` and ``2nd`` are not."""
    turns = len(_TURNS.findall(word))
    if not turns or _ORDINARY.fullmatch(word):
        return False
    return turns > 1 or len(word) > 15 or (word != word.lower() and word != word.upper())


def _private(piece: str) -> bool:
    """Whether a piece of a path may be a key, a number of someone, or a mail address."""
    if "@" in piece or " at " in piece or piece.count(":") > 1:
        return True
    title = _FILE.sub("", piece)
    titled = any(word == word.lower() for word in _TITLE.findall(title))
    if titled:
        title = _DATED.sub("", title, count=1)
    if _EXACT.search(title):
        return True
    words = [word for word in _WORDS.split(title) if word]
    # Distances and counts in a title are short; a telephone number has longer parts.
    least = 3 if titled else 1
    numbers = [run for run in re.findall(r"\d+", title) if len(run) >= least]
    loose = [word for word in words if word.isdigit() and len(word) >= least]
    if sum(map(len, numbers)) > 7 or len(loose) > 2:
        return True  # a telephone number, a date, the number of a customer
    if any(any(c.isdigit() for c in run) for run in _HEX.findall(title)):
        return True
    codes = [word for word in words if _mixed(word) or len(word) > LONGEST_WORD]
    # A name in CamelCase has a few capitals; a key has them everywhere.
    codes += [word for word in words if len(_CAPITALS.findall(word)) > 3]
    in_capitals = len(numbers) > 1 and any(word.isupper() for word in words)
    several = sum(1 for word in words if _TURNS.search(word)) > 1
    return bool(codes) or in_capitals or several


def page_name(uri: str) -> str:
    """The path of an address as it may be kept: no query, nothing that looks like a secret."""
    path = unquote(uri[:MAX_URI].split("?", 1)[0].split("#", 1)[0], errors="replace")
    clean = "".join(c for c in unicodedata.normalize("NFC", path) if c.isprintable())
    pieces = ["…" if _private(piece) else piece for piece in clean.split("/")]
    name = "/".join(pieces) or "/"
    return name if len(name) <= MAX_NAME else name[: MAX_NAME - 1] + "…"


def _header(headers: Any, name: str) -> str:
    value = headers.get(name) if isinstance(headers, dict) else None
    first = value[0] if isinstance(value, list) and value else ""
    return first if isinstance(first, str) else ""


# Since these versions every request says how the browser came to ask (Sec-Fetch-Mode).
_ASKS = (
    (re.compile(r"Chrome/(\d{1,4})"), 80),
    (re.compile(r"Firefox/(\d{1,4})"), 90),
    (re.compile(r"Version/(\d{1,4})[\d.]* (?:Mobile/\w+ )?Safari/"), 17),
)


def _browser_like(headers: Any, agent: str) -> bool:
    """Every browser says which languages it wants, and one of the last years how it came to
    ask. Most programs that borrow a browser's name do neither."""
    if not agent.startswith("Mozilla/") or not _header(headers, "Accept-Language"):
        return False
    if _header(headers, "Sec-Fetch-Mode"):
        return True
    versions = ((sign.search(agent), since) for sign, since in _ASKS)
    return not any(found and int(found[1]) >= since for found, since in versions)


def parse(raw: bytes, rule: Rules) -> Hit | None:
    """One line of the access log; None when it is nothing that counts."""
    try:
        line = json.loads(raw)
        request = line["request"]
        came_in = request.get("client_ip") or request["remote_ip"]  # some lines lack the first
        at, status, size = float(line["ts"]), int(line["status"]), int(line["size"])
        method, uri, headers = request["method"], request["uri"], request["headers"]
        address = ipaddress.ip_address(str(came_in).split("%", 1)[0])
        site = site_name(str(request["host"])[:300])
        if not 0 < at < 32503680000:  # until the year 3000
            return None
        answer = _header(line.get("resp_headers"), "Content-Type")
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        return None
    if method != "GET" or not isinstance(uri, str) or site is None or site in rule.skip_sites:
        return None
    lower = uri[:MAX_URI].split("?", 1)[0].lower()
    if any(lower.startswith(start) for start in rule.skip_paths):
        return None
    html = answer.lower().startswith("text/html")
    if status == 304:  # the browser still had the page, and shows it
        html = _header(headers, "Accept").startswith("text/html")
    if lower.endswith(rule.downloads):
        if status not in (200, 206) or (status == 206 and size < WHOLE_PART):
            return None
        kind = "download"
    elif html and status in (200, 304):
        # Something a page fetches by itself, or ahead of time, is not a page that was opened.
        if _header(headers, "Sec-Fetch-Dest") not in ("", "document"):
            return None
        if "prefetch" in _header(headers, "Sec-Purpose") + _header(headers, "Purpose"):
            return None
        kind = "view"
    elif status in (404, 410) or status >= 500:
        kind = "error"
    else:
        return None

    agent = _header(headers, "User-Agent")[:MAX_AGENT]
    own = not address.is_global or any(
        address.version == net.version and address in net for net in rule.own_addresses
    )
    if own or any(p.search(agent) for p in rule.own_agents):
        kind = "own" if kind != "error" else ""
    elif kind == "download" and any(p.search(agent) for p in rule.players):
        pass
    elif not _browser_like(headers, agent) or any(p.search(agent) for p in rule.bots):
        kind = "bot" if kind != "error" else ""
    if not kind:
        return None
    if kind in ("own", "bot"):
        return Hit(at, site, kind, "")
    # Of an IPv6 address a home has the first half; the rest changes during the day.
    near = str(address) if address.version == 4 else str(int(address) >> 64)
    path = page_name(uri)
    came = _header(headers, "Referer")[:MAX_URI]
    return Hit(at, site, kind, path, f"{near}|{agent}", address, agent, came, status)


def device(agent: str) -> str:
    if re.search(r"iPad|Tablet|Android(?!.*Mobile)", agent):
        return "tablet"
    return "phone" if re.search(r"iPhone|Android|Mobile", agent) else "computer"


def browser(agent: str) -> str:
    for name, sign in (
        ("Edge", r"Edg(e|A|iOS)?/"),
        ("Opera", r"OPR/|Opera"),
        ("Samsung Internet", r"SamsungBrowser/"),
        ("Firefox", r"Firefox/|FxiOS/"),
        ("Chrome", r"Chrome/|CriOS/"),
        ("Safari", r"Version/[\d.]+.* Safari/"),
    ):
        if re.search(sign, agent):
            return name
    return "other"


def came_from(referrer: str, site: str, rule: Rules) -> tuple[str, str] | None:
    """The list (``search`` or ``referrer``) and the name; only ever a domain, no address."""
    try:
        host = site_name(urlsplit(referrer).hostname or "")
    except ValueError:
        return None
    if host is None or host == site or host in rule.skip_sites:
        return None
    for label, pattern in rule.search.items():
        if pattern.search(host):
            return "search", label
    # The name in front may be of a person or a session; the domain is enough.
    name = ".".join(host.split(".")[-3:])
    return None if _private(name) else ("referrer", name[:MAX_NAME])


# -- counting ----------------------------------------------------------------------------------


def day_of(at: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(at))


class Counter:
    """The totals (kept on disk) and who was already counted today (only in memory)."""

    def __init__(self, state: dict[str, Any], memory: dict[str, Any], rule: Rules) -> None:
        self.days: dict[str, dict[str, Any]] = state["days"]
        self.closed: str = state["closed"]
        self.rule = rule
        self.countries: Countries | None = None
        self._keys: dict[str, bytes] = {d: bytes.fromhex(k) for d, k in memory["keys"].items()}
        self._seen: dict[str, set[str]] = {d: set(s) for d, s in memory["seen"].items()}

    def memory(self) -> dict[str, Any]:
        return {
            "keys": {day: key.hex() for day, key in self._keys.items()},
            "seen": {day: sorted(seen) for day, seen in self._seen.items()},
        }

    def _first(self, day: str, what: str) -> bool:
        """Whether this is the first time today; remembers only a keyed hash of it."""
        key = self._keys.setdefault(day, secrets.token_bytes(32))
        seen = self._seen.setdefault(day, set())
        mark = hashlib.blake2b(what.encode("utf-8", "replace"), key=key, digest_size=8).hexdigest()
        if mark in seen or len(seen) >= MAX_SEEN:
            return False
        seen.add(mark)
        return True

    def add(self, hit: Hit) -> None:
        day = day_of(hit.at)
        if day <= self.closed:
            return  # its key is gone, so nobody can say any more who was counted
        sites = self.days.setdefault(day, {})
        if hit.site not in sites:
            if hit.kind == "error" or len(sites) >= MAX_NAMES:
                return
            sites[hit.site] = {**dict.fromkeys(COUNTS, 0), "tops": {}}
        found = sites[hit.site]
        if hit.kind in ("bot", "own"):
            found["bots" if hit.kind == "bot" else "own"] += 1
        elif hit.kind == "error":
            self._name(found, "error", f"{hit.status} {hit.path}")
        elif hit.kind == "download":
            if self._first(day, f"file|{hit.site}|{hit.path}|{hit.who}"):
                found["downloads"] += 1
                self._name(found, "download", hit.path)
        else:
            found["views"] += 1
            self._name(found, "page", hit.path)
            if self._first(day, f"visitor|{hit.site}|{hit.who}"):
                self._visitor(found, hit)

    def _visitor(self, found: dict[str, Any], hit: Hit) -> None:
        found["visitors"] += 1
        self._name(found, "device", device(hit.agent))
        self._name(found, "browser", browser(hit.agent))
        if self.countries is not None and hit.address is not None:
            self._name(found, "country", self.countries.of(hit.address) or "??")
        source = came_from(hit.referrer, hit.site, self.rule)
        if source is not None:
            self._name(found, *source)

    @staticmethod
    def _name(found: dict[str, Any], kind: str, name: str) -> None:
        names = found["tops"].setdefault(kind, {})
        if name in names or len(names) < MAX_NAMES:
            names[name] = names.get(name, 0) + 1

    def close(self, now: float) -> None:
        """Every day before the run began is over: its key and hashes go."""
        today = day_of(now)
        for sites in self.days.values():
            # Somebody may try many names on a server that answers to all of them: the busiest
            # sites stay, not the first.
            busiest = sorted(sites, key=lambda s: (-sites[s]["visitors"], -sites[s]["views"], s))
            for site in busiest[MAX_SITES:]:
                del sites[site]
        self.closed = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
        oldest = (date.fromisoformat(today) - timedelta(days=KEEP_DAYS)).isoformat()
        # A run over midnight has some of tomorrow; further ahead a clock was wrong.
        tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
        for held in (self._keys, self._seen):
            for day in [d for d in held if d not in (today, tomorrow)]:
                del held[day]
        for day in [d for d in self.days if d <= oldest or d > tomorrow]:
            del self.days[day]


# -- reading on in files that roll -------------------------------------------------------------


def _files(folder: Path) -> dict[str, tuple[Path | None, dict[str, Path]]]:
    """Per site log: the file of now, and the rolled ones by their time."""
    found: dict[str, tuple[Path | None, dict[str, Path]]] = {}
    for path in sorted(folder.iterdir()):
        rolled = ROLLED.fullmatch(path.name)
        if rolled is not None:
            _, old = found.setdefault(rolled["base"], (None, {}))
            # While Caddy packs a file both are there, and the packed one is not whole yet.
            if rolled["at"] not in old or path.suffix == ".log":
                old[rolled["at"]] = path
        elif path.suffix == ".log":
            old = found.get(path.stem, (None, {}))[1]
            found[path.stem] = (path, old)
    return found


def _lines(file: IO[bytes], skip: int) -> Iterator[tuple[bytes, int]]:
    """Whole lines from this place on, each with the place after it."""
    while skip_now := min(skip, 1 << 20):
        read = len(file.read(skip_now))
        if not read:
            return
        skip -= read
        yield b"", read
    while line := file.readline(MAX_LINE):
        if line.endswith(b"\n"):
            yield line, len(line)
            continue
        # Longer than a line may be: over it. Not whole yet: next time.
        size = len(line)
        while rest := file.readline(MAX_LINE):
            size += len(rest)
            if rest.endswith(b"\n"):
                yield b"", size
                break


def read_file(file: Any, skip: int, counter: Counter) -> int:
    """Counts what is new in one file; the place where it ends. All of it or nothing: a file
    that Caddy is still packing breaks off, and is read next time."""
    hits, place = [], 0
    for line, size in _lines(file, skip):
        place += size
        hit = parse(line, counter.rule) if line else None
        if hit is not None:
            hits.append(hit)
    for hit in hits:
        counter.add(hit)
    return place


def read_logs(folder: Path, places: dict[str, Any], counter: Counter) -> int:
    """Reads on in every log; how many files could not be read."""
    missed = 0
    for base, (now, old) in _files(folder).items():
        place = places.setdefault(base, {"rolled": "", "inode": 0, "at": 0})
        try:
            for at in sorted(t for t in old if t > place["rolled"]):
                # The first one that rolled since is the file that was being read.
                try:
                    with old[at].open("rb") as raw:
                        packed = old[at].suffix == ".gz"
                        file: Any = gzip.GzipFile(fileobj=raw) if packed else raw
                        read_file(file, place["at"], counter)
                except (OSError, EOFError, zlib.error):
                    place["tries"] = place.get("tries", 0) + 1
                    if place["tries"] < TRIES:
                        raise
                    missed += 1  # broken for good: over it, or the site stops here
                place.pop("tries", None)
                place.update(rolled=at, inode=0, at=0)
            if now is None:
                continue
            with now.open("rb") as raw:
                info = os.fstat(raw.fileno())
                if place["inode"] not in (0, info.st_ino) and place.get("lost", 0) < 2:
                    # Rolled just now, after the folder was read: the next run knows its name.
                    # Without a rolled file someone emptied the log another way: start again.
                    place["lost"] = place.get("lost", 0) + 1
                    continue
                if place["inode"] != info.st_ino or info.st_size < place["at"]:
                    place["at"] = 0
                place.pop("lost", None)
                place["inode"] = info.st_ino
                place["at"] = read_file(raw, place["at"], counter)
        except (OSError, EOFError, zlib.error):
            missed += 1
    return missed


# -- a run ----------------------------------------------------------------------------------------


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("version") == VERSION else {}


def shown(counter: Counter) -> dict[str, Any]:
    """The totals for MVD, with the largest of every list."""
    days: dict[str, Any] = {}
    for day, sites in sorted(counter.days.items()):
        days[day] = []
        for site, found in sorted(sites.items()):
            tops = {
                kind: sorted(found["tops"][kind].items(), key=lambda kv: (-kv[1], kv[0]))[:most]
                for kind, most in TOPS.items()
                if found["tops"].get(kind)
            }
            days[day].append({"site": site, **{c: found[c] for c in COUNTS}, "tops": tops})
    return days


def take(memory: Path) -> dict[str, Any]:
    """What the folder in memory holds, which is then empty: from here on only this process
    knows it, so whatever stops the run, no key stays behind."""
    held = _json(memory / "today.json")
    for file in memory.iterdir():
        file.unlink()
    return held


def run(
    logs: Path,
    out: Path,
    memory: Path,
    held: dict[str, Any],
    rule: Rules,
    countries: Countries | None,
    now: float,
) -> int:
    state_file, memory_file = out.with_name("state.json"), memory / "today.json"
    state = _json(state_file) or {"days": {}, "closed": "", "places": {}, "run": ""}
    if state["closed"] >= day_of(now):  # the clock was ahead
        state["closed"] = day_of(now - 86400)
    if held.get("run") != state["run"]:
        # A restart, or a run that broke off: who was counted today is not known any more.
        held = {"keys": {}, "seen": {}}
    counter = Counter(state, held, rule)
    counter.countries = countries
    try:
        missed = read_logs(logs, state["places"], counter)
    except OSError:
        missed = 1  # the folder itself; what is over still has to go
    counter.close(now)
    this = secrets.token_hex(8)
    _write(memory_file, json.dumps({"version": VERSION, "run": this, **counter.memory()}), 0o600)
    state.update(version=VERSION, run=this, closed=counter.closed)
    _write(state_file, json.dumps(state), 0o600)
    answer = {"version": VERSION, "taken_at": int(now), "days": shown(counter)}
    _write(out, json.dumps(answer), 0o640)
    return missed


def for_mvd(path: Path, sent: Mapping[str, str]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """What the agent still has to tell: per day a mark of its totals, and the body. A few
    sites at a time, as far as they fit in what MVD takes at once; one always does."""
    days = _json(path).get("days")
    if not isinstance(days, dict):
        return
    for day, sites in sorted(days.items()):
        start = 0
        while start < len(sites):
            size = SITES_AT_ONCE
            while size > 1 and len(json.dumps(sites[start : start + size])) > MAX_BODY:
                size -= 1
            part = {"day": day, "sites": sites[start : start + size]}
            name = f"{day} {start}"
            start += size
            mark = hashlib.sha256(json.dumps(part, sort_keys=True).encode()).hexdigest()
            if sent.get(name) != mark:
                yield name, mark, part


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mvd-agent-visits", description=text("visits.help"))
    parser.add_argument("--logs", type=Path, default=DEFAULT_LOGS, help=text("visits.logs.help"))
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=text("facts.out.help"))
    parser.add_argument("--memory", type=Path, default=MEMORY, help=text("visits.memory.help"))
    parser.add_argument(
        "--config", type=Path, default=DEFAULT_CONFIG, help=text("visits.config.help")
    )
    parser.add_argument(
        "--countries", type=Path, default=DEFAULT_COUNTRIES, help=text("visits.countries.help")
    )
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        held = take(args.memory)
        rule = rules(args.config)
        countries = None
        try:
            countries = Countries.load(args.countries)
        except FileNotFoundError:
            pass  # without it the page shows no countries
        except (GeoError, OSError):
            print(text("visits.countries.error", path=args.countries), file=sys.stderr)
        missed = run(args.logs, args.out, args.memory, held, rule, countries, time.time())
        if missed:
            print(text("visits.missed", count=missed), file=sys.stderr)
    except ConfigError as exc:
        print(text("visits.config.error", where=exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        print(text("visits.error", kind=type(exc).__name__), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
