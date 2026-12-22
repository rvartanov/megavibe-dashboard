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
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
MAX_ANSWER = 1024 * 1024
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
_RANK = {"read": 1, "write": 2, "admin": 3}

_OWNER = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}")
_NAME = re.compile(r"[a-z0-9._-]{1,100}")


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
    if not isinstance(text, str):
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
    ) -> None:
        self._app = app
        self._transport = transport
        self._clock = clock

    def _call(
        self, method: str, path: str, bearer: str, body: Mapping[str, Any] | None = None
    ) -> tuple[int, Any]:
        try:
            with (
                httpx.Client(
                    timeout=TIMEOUT,
                    follow_redirects=False,
                    trust_env=False,
                    transport=self._transport,
                ) as http,
                http.stream(
                    method,
                    API + path,
                    json=body,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "Authorization": f"Bearer {bearer}",
                        "X-GitHub-Api-Version": API_VERSION,
                        "User-Agent": "megavibe-dashboard",
                    },
                ) as answer,
            ):
                raw = b""
                for chunk in answer.iter_bytes():
                    raw += chunk
                    if len(raw) > MAX_ANSWER:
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
        level = LEVELS[access]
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
        if "contents" not in wanted:
            raise GithubError("github_no_permission", "the App may not read code at GitHub")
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
        permissions = given.get("permissions")
        if (
            given.get("repository_selection") != "selected"
            or not isinstance(repositories, list)
            or len(repositories) != 1
            or not isinstance(repositories[0], dict)
            or str(repositories[0].get("full_name")).lower() != f"{owner}/{name}"
            or not isinstance(permissions, dict)
        ):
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
            self._call("DELETE", "/installation/token", token)
        except GithubError:
            return
