"""GitHub as a connection (ADR 0002, first connection): short-lived tokens per role.

One GitHub App belongs to this MVD. Its App ID is a server setting and its private key a
write-only secret (the vault folder ``mvd/``, or a file or systemd credential on the server);
neither the key nor the App assertion signed with it ever leaves this module. What a caller
gets is an installation access token for one repository and one level of access, which GitHub
itself limits and ends after an hour. MVD keeps no copy of it.

Each level is an action of its own (``mvd.security.actions``) on the scope
``github:<owner>/<repository>``, in lower case and percent-encoded (:func:`scope_of`), because
GitHub does not tell capitals apart and a scope does.
"""

from __future__ import annotations

import base64
import json
import re
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from mvd.core.permissions import scope_segment
from mvd.core.settings import Kind, Setting, SettingError, TopicStatus
from mvd.core.settings import Settings as ServerSettings
from mvd.security import actions
from mvd.security.service import ENV_CREDENTIALS, read_private
from mvd.security.vault import VaultError

API = "https://api.github.com"
API_VERSION = "2022-11-28"
APP_ID = "security.github.app_id"
KEY = "security.github.app_key"
TOPIC = "github"
CREDENTIAL = "github-app-key"
SCOPE_TYPE = "github"
TIMEOUT = 10.0
# Ending a token gets its own time, also when the rest ran out.
REVOKE_TIMEOUT = 5.0
MAX_ANSWER = 1024 * 1024
# A list of a hundred pull requests or runs is a few megabytes.
MAX_LIST = 16 * 1024 * 1024
MAX_KEY_FILE = 16_384
# GitHub ends an installation token after an hour; a little room for clocks that differ.
LONGEST = timedelta(minutes=65)

# Tests put a stand-in for GitHub here; None is the real one.
TRANSPORT: httpx.BaseTransport | None = None

_READ = {
    "metadata": "read",
    "contents": "read",
    "issues": "read",
    "pull_requests": "read",
    "actions": "read",
    "checks": "read",
    "statuses": "read",
}
_WRITE = {**_READ, "contents": "write", "issues": "write", "pull_requests": "write"}
# The whole of what each level may hold (the table in ADR 0002): a change here is a change
# to that ADR.
LEVELS: Mapping[str, Mapping[str, str]] = {
    "read": _READ,
    "write": _WRITE,
    "workflows": {**_WRITE, "workflows": "write"},
}
ACTION_OF = {
    "read": actions.GITHUB_READ,
    "write": actions.GITHUB_WRITE,
    "workflows": actions.GITHUB_WORKFLOWS,
}
# What MVD itself uses to watch a repository (ADR 0002): no code, no writing. Not a level:
# nobody can ask for it and the token never leaves this module.
_WATCH = {
    "metadata": "read",
    "actions": "read",
    "checks": "read",
    "pull_requests": "read",
    "vulnerability_alerts": "read",
    "secret_scanning_alerts": "read",
}
_WATCH_NEEDS = ("actions", "checks", "pull_requests")
# What a copy of a repository reads (``mvd.security.github_copy``); not a level either.
_COPY = {"metadata": "read", "contents": "read", "issues": "read", "pull_requests": "read"}
# Making a repository. Unlike every other token this one cannot be tied to one repository, so it
# holds nothing else; GitHub adds the reading of names itself.
_CREATE = {"repository_creation": "write"}
_RANK = {"read": 1, "write": 2, "admin": 3}

_OWNER = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}")
_NAME = re.compile(r"[a-z0-9._-]{1,100}")


# A method, a path below the repository and a body: GitHub's code and its answer.
Manage = Callable[[str, str, Mapping[str, Any] | None], tuple[int, Any]]


class GithubError(Exception):
    """No token: ``code`` for a program, the message for a person. Neither ever holds the
    key, the assertion or a token."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


NOT_SET_UP = ("github_not_set_up", "GitHub is not set up: Settings, GitHub")
UNUSABLE = ("github_settings_invalid", "the GitHub App settings do not work: Settings, GitHub")


# -- names and scopes ---------------------------------------------------------------------------


def repository(text: object) -> tuple[str, str]:
    """``owner/name`` in lower case, or ``ValueError``."""
    # Some other letters turn into a plain one in lower case (the Kelvin sign into k).
    if not isinstance(text, str) or not text.isascii():
        raise ValueError("a repository is owner/name")
    owner, slash, name = text.lower().partition("/")
    if (
        not slash
        or not _OWNER.fullmatch(owner)
        or not _NAME.fullmatch(name)
        or name in (".", "..")
        or name.endswith(".git")
    ):
        raise ValueError("a repository is owner/name")
    return owner, name


def scope_of(owner: str, name: str) -> str:
    return f"{SCOPE_TYPE}:{scope_segment(owner)}/{scope_segment(name)}"


def scope_ok(scope: str) -> bool:
    """Whether a grant's scope is in the form :func:`scope_of` checks: an owner, or an owner
    and one repository."""
    _, _, path = scope.partition(":")
    parts = [unquote(p) for p in path.split("/")]
    if len(parts) == 1:
        return bool(_OWNER.fullmatch(parts[0])) and path == scope_segment(parts[0])
    try:
        return scope == scope_of(*repository("/".join(parts)))
    except ValueError:
        return False


# -- the App's settings -------------------------------------------------------------------------


def _load(text: str) -> rsa.RSAPrivateKey:
    key = serialization.load_pem_private_key(text.encode("utf-8"), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("not an RSA key")
    return key


def check_key(text: str) -> str:
    """A pasted App key: a PEM RSA private key without a password, stored in one standard
    form (a one-line field drops the line ends). The message never repeats the key."""
    try:
        key = _load(text)
    except TypeError:
        raise SettingError("the key needs a password: paste a key without one") from None
    except (ValueError, UnicodeError):
        raise SettingError("not a PEM RSA private key") from None
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


SETTINGS = (
    Setting(
        APP_ID,
        Kind.NUMBER,
        "settings.github.app_id",
        TOPIC,
        env=("MVD_GITHUB_APP_ID",),
        minimum=1,
        required=True,
        hint="settings.github.app_id.hint",
    ),
    Setting(
        KEY,
        Kind.SECRET,
        "settings.github.app_key",
        TOPIC,
        env=("MVD_GITHUB_APP_KEY_FILE",),
        credential=CREDENTIAL,
        required=True,
        hint="settings.github.app_key.hint",
        check=check_key,
    ),
)


@dataclass(frozen=True, repr=False)
class App:
    """The App's identity for one request; never printed."""

    id: int
    key: rsa.RSAPrivateKey


def app_from(server: ServerSettings) -> App:
    """The App from the settings in force, or :class:`GithubError`."""
    if server.invalid(TOPIC):
        raise GithubError(*UNUSABLE)
    app_id = server.value(APP_ID)
    if app_id is None or not server.resolved(KEY).present:
        raise GithubError(*NOT_SET_UP)
    path = server.path(KEY)
    try:
        if path is not None:
            raw = read_private(path, server.environ.get(ENV_CREDENTIALS), MAX_KEY_FILE)
            text = raw.decode("utf-8")
        else:
            text = server.secret(KEY) or ""
        return App(int(app_id), _load(text))
    except (VaultError, TypeError, ValueError):
        raise GithubError(*UNUSABLE) from None


def status(server: ServerSettings) -> TopicStatus:
    """The status line of the GitHub card; never asks GitHub."""
    invalid = server.invalid(TOPIC)
    if invalid:
        return TopicStatus(TOPIC, "problem", "settings.status.github.invalid", invalid)
    missing = server.missing(TOPIC)
    if len(missing) == len(SETTINGS):
        return TopicStatus(TOPIC, "not_used", "settings.status.github.none")
    if missing:
        return TopicStatus(TOPIC, "not_set_up", "settings.status.github.missing", missing)
    try:
        app_from(server)
    except GithubError:
        return TopicStatus(TOPIC, "problem", "settings.status.github.invalid")
    return TopicStatus(TOPIC, "works", "settings.status.github.ready")


# -- asking GitHub ------------------------------------------------------------------------------


@dataclass(frozen=True, repr=False)
class Issued:
    """One installation token, on its way to the caller; never printed or kept."""

    token: str
    expires_at: str
    repository: str
    access: str
    permissions: Mapping[str, str]
    left_out: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "token": self.token,
            "expires_at": self.expires_at,
            "repository": self.repository,
            "access": self.access,
            "permissions": dict(self.permissions),
            # What the level holds but the App itself does not have at GitHub.
            "left_out": list(self.left_out),
        }


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def assertion(app: App, now: float) -> str:
    """The App assertion GitHub asks for: RS256, a minute back for clocks that differ, and
    well under its limit of ten minutes."""
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = {"iat": int(now) - 60, "exp": int(now) + 300, "iss": str(app.id)}
    signed = f"{head}.{_b64(json.dumps(claims).encode())}"
    signature = app.key.sign(signed.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signed}.{_b64(signature)}"


class Github:
    """The few calls MVD makes to GitHub, for one request. No redirects (a repository that
    moved is refused, never followed) and no proxy from the environment."""

    def __init__(
        self,
        app: App,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        seconds: float | None = None,
    ) -> None:
        self._app = app
        self._transport = transport
        self._clock = clock
        # All calls together end by then (a look at a repository is many); None: no such limit.
        self._end = None if seconds is None else time.monotonic() + seconds
        # One connection for a look of many calls (:meth:`watching`); else one per call.
        self._http: httpx.Client | None = None

    def _client(self) -> httpx.Client:
        return httpx.Client(follow_redirects=False, trust_env=False, transport=self._transport)

    def _patience(self) -> float:
        if self._end is None:
            return TIMEOUT
        left = self._end - time.monotonic()
        if left <= 0:
            raise GithubError("github_slow", "GitHub answers too slowly")
        return min(TIMEOUT, left)

    def _call(
        self,
        method: str,
        path: str,
        bearer: str,
        body: Mapping[str, Any] | None = None,
        most: int = MAX_ANSWER,
        patience: float | None = None,
    ) -> tuple[int, Any]:
        try:
            with (
                self._client() if self._http is None else nullcontext(self._http) as http,
                http.stream(
                    method,
                    API + path,
                    json=body,
                    timeout=self._patience() if patience is None else patience,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {bearer}",
                        "X-GitHub-Api-Version": API_VERSION,
                        "User-Agent": "megavibe-dashboard",
                    },
                ) as answer,
            ):
                raw = bytearray()
                for chunk in answer.iter_bytes():
                    raw += chunk
                    if patience is None:
                        self._patience()  # an answer that trickles in counts too
                    if len(raw) > most:
                        raise GithubError("github_unavailable", "GitHub's answer is too large")
                code = answer.status_code
        except httpx.HTTPError:
            raise GithubError("github_unavailable", "GitHub cannot be reached") from None
        if not raw:
            return code, None
        try:
            return code, json.loads(raw)
        except (ValueError, RecursionError):
            return code, None

    def _asked(self, code: int, wanted: int, what: str) -> None:
        if code == wanted:
            return
        if code == 401:
            raise GithubError("github_app_refused", "GitHub refuses the App: check its ID and key")
        raise GithubError("github_unavailable", f"GitHub answered {code} for {what}")

    def installed(self) -> dict[str, Any]:
        """The App's name and the accounts it is installed on: shows that the ID and key work."""
        bearer = assertion(self._app, self._clock())
        code, app = self._call("GET", "/app", bearer)
        self._asked(code, 200, "the App")
        code, found = self._call("GET", "/app/installations?per_page=100", bearer)
        self._asked(code, 200, "the installations")
        accounts = [
            str(i["account"]["login"])
            for i in (found if isinstance(found, list) else [])
            if isinstance(i, dict)
            and isinstance(i.get("account"), dict)
            and "login" in i["account"]
            and not i.get("suspended_at")
        ]
        name = app.get("name") if isinstance(app, dict) else None
        return {"app": str(name or ""), "accounts": sorted(accounts, key=str.lower)}

    def issue(self, owner: str, name: str, access: str) -> Issued:
        """An installation token for one repository and one level, or :class:`GithubError`."""
        return self._issue(owner, name, access, LEVELS[access], ("contents",))

    def _issue(
        self,
        owner: str,
        name: str,
        access: str,
        level: Mapping[str, str],
        needs: tuple[str, ...],
        *,
        whole: bool = False,
    ) -> Issued:
        """``whole``: all of ``level`` or nothing, instead of leaving out what the App lacks."""
        bearer = assertion(self._app, self._clock())
        code, found = self._call("GET", f"/repos/{owner}/{name}/installation", bearer)
        if code in (301, 302, 307, 308):
            raise GithubError("github_moved", "the repository moved: ask for its new name")
        if code == 404:
            raise GithubError("github_not_installed", "the App is not installed on this repository")
        self._asked(code, 200, "the installation")
        installation = found.get("id") if isinstance(found, dict) else None
        holds = found.get("permissions") if isinstance(found, dict) else None
        if type(installation) is not int or not isinstance(holds, dict):
            raise GithubError("github_unavailable", "GitHub's answer cannot be read")
        if found.get("suspended_at"):
            raise GithubError("github_suspended", "the App is suspended at GitHub")
        wanted = {}
        for permission, most in level.items():
            has = _RANK.get(str(holds.get(permission)), 0)
            if has:
                wanted[permission] = most if has >= _RANK[most] else str(holds[permission])
        left_out = tuple(sorted(p for p, most in level.items() if wanted.get(p) != most))
        lacks = [p for p in needs if p not in wanted]
        if lacks:
            raise GithubError("github_no_permission", f"the App may not read {lacks[0]} at GitHub")
        if whole and left_out:
            lacking = ", ".join(f"{p} ({level[p]})" for p in left_out)
            raise GithubError("github_no_permission", f"the App lacks at GitHub: {lacking}")
        code, given = self._call(
            "POST",
            f"/app/installations/{installation}/access_tokens",
            bearer,
            {"repositories": [name], "permissions": wanted},
        )
        self._asked(code, 201, "the token")
        token = given.get("token") if isinstance(given, dict) else None
        if not isinstance(token, str) or not token:
            raise GithubError("github_unavailable", "GitHub's answer has no token")
        if not self._as_asked(given, owner, name, wanted):
            self.revoke(token)
            raise GithubError(
                "github_not_as_asked", "GitHub gave another token than asked; it is not used"
            )
        return Issued(
            token,
            str(given["expires_at"]),
            f"{owner}/{name}",
            access,
            {str(p): str(v) for p, v in given["permissions"].items()},
            left_out,
        )

    def _as_asked(
        self, given: Mapping[str, Any], owner: str, name: str, wanted: Mapping[str, str]
    ) -> bool:
        """Whether the token reaches this repository only, holds nothing beyond ``wanted``
        and ends within the hour. Anything unreadable is a no."""
        repositories = given.get("repositories")
        if (
            given.get("repository_selection") != "selected"
            or not isinstance(repositories, list)
            or len(repositories) != 1
            or not isinstance(repositories[0], dict)
            or str(repositories[0].get("full_name")).lower() != f"{owner}/{name}"
        ):
            return False
        return self._no_more(given, wanted)

    def _no_more(self, given: Mapping[str, Any], wanted: Mapping[str, str]) -> bool:
        """Whether the token holds nothing beyond ``wanted`` and ends within the hour."""
        permissions = given.get("permissions")
        if not isinstance(permissions, dict):
            return False
        for permission, value in permissions.items():
            if _RANK.get(str(value), 99) > _RANK.get(wanted.get(permission, ""), 0):
                return False
        try:
            ends = datetime.fromisoformat(str(given.get("expires_at")))
        except ValueError:
            return False
        now = datetime.fromtimestamp(self._clock(), UTC)
        return ends.tzinfo is not None and ends <= now + LONGEST

    def revoke(self, token: str) -> None:
        """Best effort: the token is refused either way and ends within its hour."""
        try:
            self._call("DELETE", "/installation/token", token, patience=REVOKE_TIMEOUT)
        except GithubError:
            return

    @contextmanager
    def watching(self, owner: str, name: str) -> Iterator[Watcher]:
        """Read this repository's builds, pull requests and alerts; the token ends with it."""
        with self._client() as self._http:
            try:
                issued = self._issue(owner, name, "watch", _WATCH, _WATCH_NEEDS)
                try:
                    yield Watcher(self, issued)
                finally:
                    self.revoke(issued.token)
            finally:
                self._http = None

    @contextmanager
    def managing(self, owner: str, name: str, needs: Mapping[str, str]) -> Iterator[Manage]:
        """Ask GitHub things below this repository's own address (``mvd.security.github_manage``)
        with exactly these permissions; the token stays here and ends with it."""
        level = {"metadata": "read", **needs}
        with self._client() as self._http:
            try:
                issued = self._issue(owner, name, "manage", level, (), whole=True)

                def call(method: str, path: str, body: Mapping[str, Any] | None) -> tuple[int, Any]:
                    return self._call(
                        method, f"/repos/{owner}/{name}{path}", issued.token, body, MAX_LIST
                    )

                try:
                    yield call
                finally:
                    self.revoke(issued.token)
            finally:
                self._http = None

    def create(self, owner: str, name: str, body: Mapping[str, Any]) -> tuple[int, Any]:
        """Ask GitHub for a new repository of a person's account: its code and its answer. The
        token stays here and ends with it."""
        bearer = assertion(self._app, self._clock())
        with self._client() as self._http:
            try:
                code, found = self._call("GET", f"/users/{owner}/installation", bearer)
                if code == 404:
                    raise GithubError(
                        "github_not_installed", "the App is not installed on this account"
                    )
                self._asked(code, 200, "the installation")
                account = found.get("account") if isinstance(found, dict) else None
                if not isinstance(account, dict) or type(found.get("id")) is not int:
                    raise GithubError("github_unavailable", "GitHub's answer cannot be read")
                if str(account.get("login")).lower() != owner or account.get("type") != "User":
                    raise GithubError(
                        "github_not_personal", "only for the personal account the App is on"
                    )
                if found.get("suspended_at"):
                    raise GithubError("github_suspended", "the App is suspended at GitHub")
                code, given = self._call(
                    "POST",
                    f"/app/installations/{found['id']}/access_tokens",
                    bearer,
                    {"permissions": _CREATE},
                )
                if code == 422:
                    raise GithubError(
                        "github_no_permission",
                        "the App lacks at GitHub: repository_creation (write)",
                    )
                self._asked(code, 201, "the token")
                token = given.get("token") if isinstance(given, dict) else None
                if not isinstance(token, str) or not token:
                    raise GithubError("github_unavailable", "GitHub's answer has no token")
                try:
                    if not self._no_more(given, {"metadata": "read", **_CREATE}):
                        raise GithubError(
                            "github_not_as_asked",
                            "GitHub gave another token than asked; it is not used",
                        )
                    try:
                        return self._call("POST", "/user/repos", token, {**body, "name": name})
                    except GithubError:
                        raise GithubError(
                            "github_unsure",
                            "GitHub did not answer; look whether it was done before you retry",
                        ) from None
                finally:
                    self.revoke(token)
            finally:
                self._http = None

    @contextmanager
    def copying(self, owner: str, name: str) -> Iterator[Reader]:
        """Read all of a repository for a copy (``mvd.security.github_copy``); the token stays
        in MVD and ends with it."""
        with self._client() as self._http:
            try:
                issued = self._issue(owner, name, "copy", _COPY, (), whole=True)
                try:
                    yield Reader(self, issued)
                finally:
                    self.revoke(issued.token)
            finally:
                self._http = None

    def download(self, issued: Issued, path: str, to: Path, size: int) -> None:
        """One file of a release. GitHub sends to its storage: that is followed once, to
        GitHub's own names only, and without the token."""
        wrong = GithubError("github_copy_failed", "no copy made: a file of a release is not whole")
        headers = {
            "Accept": "application/octet-stream",
            "Authorization": f"Bearer {issued.token}",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "megavibe-dashboard",
        }
        url = f"{API}/repos/{issued.repository}{path}"
        try:
            with self._client() as http:
                for _ in range(2):
                    with http.stream("GET", url, headers=headers, timeout=TIMEOUT) as answer:
                        if answer.status_code == 302:
                            there = httpx.URL(answer.headers.get("location", ""))
                            if there.scheme != "https" or not there.host.endswith(
                                ".githubusercontent.com"
                            ):
                                raise wrong
                            url = str(there)
                            headers = {"User-Agent": "megavibe-dashboard"}
                            continue
                        if answer.status_code != 200:
                            raise wrong
                        got = 0
                        with to.open("xb") as file:
                            for chunk in answer.iter_bytes():
                                got += len(chunk)
                                if got > size:
                                    raise wrong
                                file.write(chunk)
                        if got != size:
                            raise wrong
                        return
        except (httpx.HTTPError, httpx.InvalidURL):
            raise wrong from None
        raise wrong

    def read(self, issued: Issued, path: str) -> tuple[int, Any]:
        return self._call("GET", f"/repos/{issued.repository}{path}", issued.token, most=MAX_LIST)


class Reader:
    """Reads below one repository's own address for a copy of it."""

    def __init__(self, hub: Github, issued: Issued) -> None:
        self._hub = hub
        self._issued = issued

    @property
    def token(self) -> str:
        """For git, which fetches the code itself."""
        return self._issued.token

    def get(self, path: str) -> tuple[int, Any]:
        return self._hub.read(self._issued, path)

    def download(self, path: str, to: Path, size: int) -> None:
        self._hub.download(self._issued, path, to, size)


class Watcher:
    """Reads below one repository's own address, with the watch permissions only."""

    def __init__(self, hub: Github, issued: Issued) -> None:
        self._hub = hub
        self._issued = issued

    def get(self, path: str) -> tuple[int, Any]:
        if (path and not path.startswith("/")) or ".." in path:
            raise ValueError("a path below the repository")
        return self._hub.read(self._issued, path)

    def permits(self, permission: str) -> bool:
        return permission in self._issued.permissions


@contextmanager
def watching(server: ServerSettings, name: str, seconds: float) -> Iterator[Watcher]:
    """Look at one repository as MVD itself (the monitoring domain, through the app); raises
    :class:`GithubError`. No grant is involved: the operator's registry names the repository."""
    hub = Github(app_from(server), transport=TRANSPORT, seconds=seconds)
    with hub.watching(*repository(name)) as watcher:
        yield watcher
