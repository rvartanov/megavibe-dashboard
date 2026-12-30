"""Managing a repository at GitHub (ADR 0002, first connection, decisions 8 and 9): runners, branch
rules, secrets, variables, environments, settings, workflow runs and alerts.

MVD does each operation itself and hands out no token for it, because GitHub's permission for
this ("administration") also covers deleting a repository and making it public. What is possible
is the table :data:`OPERATIONS`: its paths and fields are fixed here, so what is not in it cannot
be asked. The big steps (deleting, public or private, another name, who gets in) name in
``asks`` the action that takes a person's yes for each one. Left out: moving a repository to
another owner, which GitHub lets no App do, and paying: plans, budgets and paid features.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from mvd.security import actions, github_copy
from mvd.security.github import Github, GithubError, Manage, repository

_ADMIN_READ = {"administration": "read"}
_ADMIN = {"administration": "write"}
_ACTIONS_READ = {"actions": "read"}
_ACTIONS = {"actions": "write"}
_SECRETS_READ = {"secrets": "read"}
_SECRETS = {"secrets": "write"}
_VARIABLES_READ = {"actions_variables": "read"}
_VARIABLES = {"actions_variables": "write"}
_ENVIRONMENTS_READ = {"environments": "read"}
_ENVIRONMENTS = {"environments": "write"}

_HOOKS_READ = {"repository_hooks": "read"}
_HOOKS = {"repository_hooks": "write"}

_SEALED = frozenset({"encrypted_value", "key_id"})
_PAIR = frozenset({"name", "value"})
_RULES = frozenset({"name", "target", "enforcement", "bypass_actors", "conditions", "rules"})
_CHECKS = frozenset({"strict", "contexts", "checks"})
# Not here: name, private, visibility, allow_forking, security_and_analysis (can cost money).
_SETTINGS = frozenset(
    {
        "allow_auto_merge",
        "allow_merge_commit",
        "allow_rebase_merge",
        "allow_squash_merge",
        "allow_update_branch",
        "archived",
        "default_branch",
        "delete_branch_on_merge",
        "description",
        "has_issues",
        "has_projects",
        "has_wiki",
        "homepage",
        "merge_commit_message",
        "merge_commit_title",
        "squash_merge_commit_message",
        "squash_merge_commit_title",
        "web_commit_signoff_required",
    }
)
_PROTECTION = frozenset(
    {
        "allow_deletions",
        "allow_force_pushes",
        "allow_fork_syncing",
        "block_creations",
        "enforce_admins",
        "lock_branch",
        "required_conversation_resolution",
        "required_linear_history",
        "required_pull_request_reviews",
        "required_status_checks",
        "restrictions",
    }
)


@dataclass(frozen=True)
class Operation:
    """One thing that can be done. ``path`` is below the repository's own address and names the
    arguments it takes (``name``, ``environment``, ``number``); ``fields`` are the only ones the
    body may have, ``must`` those it needs."""

    method: str
    path: str
    needs: Mapping[str, str]
    fields: frozenset[str] = field(default_factory=frozenset)
    must: frozenset[str] = field(default_factory=frozenset)
    # The action of a big step, which takes a person's yes each time.
    asks: str | None = None
    # It lets somebody in: a yes for it counts only when it was given in MVD (:func:`only_in_mvd`).
    lets_in: bool = False
    # The action of what has one of its own without that yes.
    own: str | None = None

    @property
    def action(self) -> str:
        return self.asks or self.own or actions.GITHUB_MANAGE

    @property
    def takes(self) -> tuple[str, ...]:
        return tuple(a for a in ("name", "environment", "number") if f"{{{a}}}" in self.path)


_LIST = "?per_page=100"
_BRANCH = "/branches/{name}/protection"
_ENV = "/environments/{environment}"

_HOOK = frozenset({"config", "events", "active"})
CREATE = "repository.create"
COPY = "repository.copy"
DELETE = "repository.delete"
VISIBILITY = "repository.visibility"
RENAME = "repository.rename"

OPERATIONS: Mapping[str, Operation] = {
    # the repository as a whole
    # A new one has no address yet: :meth:`mvd.security.github.Github.create` asks for it.
    CREATE: Operation(
        "POST",
        "",
        {"repository_creation": "write"},
        frozenset({"description", "auto_init"}),
        own=actions.GITHUB_CREATE,
    ),
    COPY: Operation("GET", "", {"contents": "read", "issues": "read", "pull_requests": "read"}),
    DELETE: Operation(
        "DELETE",
        "",
        _ADMIN,
        frozenset({"copy", "without"}),
        must=frozenset({"copy"}),
        asks=actions.GITHUB_DELETE,
    ),
    VISIBILITY: Operation(
        "PATCH",
        "",
        _ADMIN,
        frozenset({"visibility"}),
        must=frozenset({"visibility"}),
        asks=actions.GITHUB_VISIBILITY,
    ),
    RENAME: Operation(
        "PATCH",
        "",
        _ADMIN,
        frozenset({"name"}),
        must=frozenset({"name"}),
        asks=actions.GITHUB_RENAME,
    ),
    # who else gets in: people, keys and addresses that hear what happens
    "person.list": Operation("GET", "/collaborators" + _LIST, {}),
    "person.give": Operation(
        "PUT",
        "/collaborators/{name}",
        _ADMIN,
        frozenset({"permission"}),
        asks=actions.GITHUB_ACCESS,
        lets_in=True,
    ),
    "person.remove": Operation(
        "DELETE", "/collaborators/{name}", _ADMIN, asks=actions.GITHUB_ACCESS
    ),
    "invitation.list": Operation("GET", "/invitations" + _LIST, _ADMIN_READ),
    "invitation.remove": Operation(
        "DELETE", "/invitations/{number}", _ADMIN, asks=actions.GITHUB_ACCESS
    ),
    "key.list": Operation("GET", "/keys" + _LIST, _ADMIN_READ),
    "key.give": Operation(
        "POST",
        "/keys",
        _ADMIN,
        # ``public`` goes to GitHub as ``key``: under that name MVD would hide it from the
        # person who has to say yes to it.
        frozenset({"title", "public", "read_only"}),
        must=frozenset({"title", "public", "read_only"}),
        asks=actions.GITHUB_ACCESS,
        lets_in=True,
    ),
    "key.remove": Operation("DELETE", "/keys/{number}", _ADMIN, asks=actions.GITHUB_ACCESS),
    "hook.list": Operation("GET", "/hooks" + _LIST, _HOOKS_READ),
    "hook.give": Operation(
        "POST",
        "/hooks",
        _HOOKS,
        _HOOK,
        must=frozenset({"config"}),
        asks=actions.GITHUB_ACCESS,
        lets_in=True,
    ),
    # Its address may change, so somebody else may hear from then on.
    "hook.change": Operation(
        "PATCH", "/hooks/{number}", _HOOKS, _HOOK, asks=actions.GITHUB_ACCESS, lets_in=True
    ),
    "hook.remove": Operation("DELETE", "/hooks/{number}", _HOOKS, asks=actions.GITHUB_ACCESS),
    # settings of the repository
    "settings.read": Operation("GET", "", _ADMIN_READ),
    "settings.change": Operation("PATCH", "", _ADMIN, _SETTINGS),
    "topics.set": Operation(
        "PUT", "/topics", _ADMIN, frozenset({"names"}), must=frozenset({"names"})
    ),
    "alerts.on": Operation("PUT", "/vulnerability-alerts", _ADMIN),
    "fixes.on": Operation("PUT", "/automated-security-fixes", _ADMIN),
    "fixes.off": Operation("DELETE", "/automated-security-fixes", _ADMIN),
    # branch rules and required checks
    "protection.read": Operation("GET", _BRANCH, _ADMIN_READ),
    "protection.set": Operation(
        "PUT",
        _BRANCH,
        _ADMIN,
        _PROTECTION,
        must=frozenset(
            {
                "enforce_admins",
                "required_pull_request_reviews",
                "required_status_checks",
                "restrictions",
            }
        ),
    ),
    "protection.remove": Operation("DELETE", _BRANCH, _ADMIN),
    "checks.set": Operation("PATCH", _BRANCH + "/required_status_checks", _ADMIN, _CHECKS),
    "ruleset.list": Operation("GET", "/rulesets" + _LIST, _ADMIN_READ),
    "ruleset.read": Operation("GET", "/rulesets/{number}", _ADMIN_READ),
    "ruleset.add": Operation(
        "POST", "/rulesets", _ADMIN, _RULES, must=frozenset({"name", "enforcement"})
    ),
    "ruleset.change": Operation("PUT", "/rulesets/{number}", _ADMIN, _RULES),
    "ruleset.remove": Operation("DELETE", "/rulesets/{number}", _ADMIN),
    # own runners
    "runner.list": Operation("GET", "/actions/runners" + _LIST, _ADMIN_READ),
    "runner.code": Operation("POST", "/actions/runners/registration-token", _ADMIN),
    "runner.remove": Operation("DELETE", "/actions/runners/{number}", _ADMIN),
    # what GitHub Actions may do here
    "actions.read": Operation("GET", "/actions/permissions", _ADMIN_READ),
    "actions.set": Operation(
        "PUT",
        "/actions/permissions",
        _ADMIN,
        frozenset({"enabled", "allowed_actions", "sha_pinning_required"}),
        must=frozenset({"enabled"}),
    ),
    "actions.token.read": Operation("GET", "/actions/permissions/workflow", _ADMIN_READ),
    "actions.token.set": Operation(
        "PUT",
        "/actions/permissions/workflow",
        _ADMIN,
        frozenset({"default_workflow_permissions", "can_approve_pull_request_reviews"}),
    ),
    # workflows and runs
    "workflow.list": Operation("GET", "/actions/workflows" + _LIST, _ACTIONS_READ),
    "workflow.start": Operation(
        "POST",
        "/actions/workflows/{number}/dispatches",
        _ACTIONS,
        frozenset({"ref", "inputs"}),
        must=frozenset({"ref"}),
    ),
    "workflow.on": Operation("PUT", "/actions/workflows/{number}/enable", _ACTIONS),
    "workflow.off": Operation("PUT", "/actions/workflows/{number}/disable", _ACTIONS),
    "run.again": Operation("POST", "/actions/runs/{number}/rerun", _ACTIONS),
    "run.again.failed": Operation("POST", "/actions/runs/{number}/rerun-failed-jobs", _ACTIONS),
    "run.cancel": Operation("POST", "/actions/runs/{number}/cancel", _ACTIONS),
    # secrets (GitHub never shows a value) and variables
    "secret.list": Operation("GET", "/actions/secrets" + _LIST, _SECRETS_READ),
    "secret.key": Operation("GET", "/actions/secrets/public-key", _SECRETS_READ),
    "secret.set": Operation("PUT", "/actions/secrets/{name}", _SECRETS, _SEALED, must=_SEALED),
    "secret.remove": Operation("DELETE", "/actions/secrets/{name}", _SECRETS),
    "variable.list": Operation("GET", "/actions/variables" + _LIST, _VARIABLES_READ),
    "variable.add": Operation("POST", "/actions/variables", _VARIABLES, _PAIR, must=_PAIR),
    "variable.change": Operation(
        "PATCH",
        "/actions/variables/{name}",
        _VARIABLES,
        frozenset({"value"}),
        must=frozenset({"value"}),
    ),
    "variable.remove": Operation("DELETE", "/actions/variables/{name}", _VARIABLES),
    # environments, with secrets and variables of their own
    "environment.list": Operation("GET", "/environments" + _LIST, _ACTIONS_READ),
    "environment.set": Operation(
        "PUT",
        _ENV,
        _ADMIN,
        frozenset(
            {"wait_timer", "prevent_self_review", "reviewers", "deployment_branch_policy"},
        ),
    ),
    "environment.remove": Operation("DELETE", _ENV, _ADMIN),
    "environment.secret.list": Operation("GET", _ENV + "/secrets" + _LIST, _ENVIRONMENTS_READ),
    "environment.secret.key": Operation("GET", _ENV + "/secrets/public-key", _ENVIRONMENTS_READ),
    "environment.secret.set": Operation(
        "PUT", _ENV + "/secrets/{name}", _ENVIRONMENTS, _SEALED, must=_SEALED
    ),
    "environment.secret.remove": Operation("DELETE", _ENV + "/secrets/{name}", _ENVIRONMENTS),
    "environment.variable.list": Operation("GET", _ENV + "/variables" + _LIST, _ENVIRONMENTS_READ),
    "environment.variable.add": Operation(
        "POST", _ENV + "/variables", _ENVIRONMENTS, _PAIR, must=_PAIR
    ),
    "environment.variable.change": Operation(
        "PATCH",
        _ENV + "/variables/{name}",
        _ENVIRONMENTS,
        frozenset({"value"}),
        must=frozenset({"value"}),
    ),
    "environment.variable.remove": Operation("DELETE", _ENV + "/variables/{name}", _ENVIRONMENTS),
    # alerts
    "alert.list": Operation(
        "GET", "/dependabot/alerts" + _LIST + "&state=open", {"vulnerability_alerts": "read"}
    ),
    "alert.set": Operation(
        "PATCH",
        "/dependabot/alerts/{number}",
        {"vulnerability_alerts": "write"},
        frozenset({"state", "dismissed_reason", "dismissed_comment"}),
        must=frozenset({"state"}),
    ),
    "leak.list": Operation(
        "GET",
        "/secret-scanning/alerts" + _LIST + "&state=open&hide_secret=true",
        {"secret_scanning_alerts": "read"},
    ),
    "leak.set": Operation(
        "PATCH",
        "/secret-scanning/alerts/{number}",
        {"secret_scanning_alerts": "write"},
        frozenset({"state", "resolution", "resolution_comment"}),
        must=frozenset({"state"}),
    ),
}

# Every permission the App needs at GitHub for all of the above, at its highest.
NEEDS: Mapping[str, str] = {
    permission: "write"
    if any(o.needs.get(permission) == "write" for o in OPERATIONS.values())
    else "read"
    for permission in sorted({p for o in OPERATIONS.values() for p in o.needs})
}

# The token of a workflow can be held back here, never given more: a workflow that needs more
# asks for it in its own file, where a review sees it.
_TIGHT = {"default_workflow_permissions": "read", "can_approve_pull_request_reviews": False}

_LOGIN = re.compile(r"[A-Za-z0-9](?:-?[A-Za-z0-9]){0,38}")
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")
_LINE = re.compile(r"[^\x00-\x1f\x7f]{1,255}")
# Values GitHub puts in an answer that nobody asked for: a leaked key in an alert, and a token to
# clone a private repository in its settings.
_HOOK_SHOWN = ("url", "content_type", "insecure_ssl")
_HIDDEN = ("secret", "temp_clone_token")


@dataclass(frozen=True)
class Asked:
    """One checked request."""

    operation: str
    path: str
    body: Mapping[str, Any] | None
    # What the audit log says: the operation, its target and which fields, never a value, but
    # for what a repository becomes (its new name, public or private).
    summary: str


def _segment(text: str, what: str) -> str:
    if not _LINE.fullmatch(text) or text in (".", ".."):
        raise ValueError(f"{what} is not a name GitHub knows")
    return quote(text, safe="")


_COPY = re.compile(r"[A-Za-z0-9._-]{1,255}")
_MAY_BE_EMPTY = ("environment.set", "person.give", CREATE)
_PUBLIC_KEY = re.compile(
    r"(?:ssh|ecdsa|sk)-[a-z0-9@.-]{1,60} [A-Za-z0-9+/]{16,8000}={0,2}(?: .{1,200})?"
)


def _check_step(operation: str, sent: Mapping[str, Any]) -> None:
    """The values of the big steps, where a wrong one does harm."""
    if OPERATIONS[operation].asks and not json.dumps(sent, ensure_ascii=False).isprintable():
        # A person reads this before the yes: nothing in it may hide or turn the text around.
        raise ValueError("only visible characters here")
    if operation == CREATE:
        about = sent.get("description", "")
        if not isinstance(about, str) or len(about) > 350 or not about.isprintable():
            raise ValueError("description is one line of at most 350 characters")
        if not isinstance(sent.get("auto_init", False), bool):
            raise ValueError("auto_init is true or false")
    if operation == DELETE and not (
        isinstance(sent["copy"], str) and _COPY.fullmatch(sent["copy"])
    ):
        raise ValueError("copy is the name of a copy, from repository.copy")
    if operation == VISIBILITY and sent["visibility"] not in ("public", "private"):
        raise ValueError("visibility is public or private")
    if operation == RENAME:
        if not isinstance(sent["name"], str):
            raise ValueError("name is a text")
        repository(f"x/{sent['name']}")
    if operation == DELETE and "without" in sent:
        without = sent["without"]
        if not isinstance(without, list) or not all(isinstance(one, str) for one in without):
            raise ValueError("without is a list of names")
    if operation == "key.give":
        if not isinstance(sent["read_only"], bool):
            raise ValueError("read_only is true or false")
        if not isinstance(sent["public"], str) or not _PUBLIC_KEY.fullmatch(sent["public"]):
            raise ValueError("public is a public SSH key on one line")
    if operation in ("hook.give", "hook.change") and "config" in sent:
        config = sent["config"]
        if not isinstance(config, dict) or set(config) - {"url", "content_type", "secret"}:
            raise ValueError("config has url, content_type and secret")
        if not all(isinstance(one, str) for one in config.values()):
            raise ValueError("config holds texts")
        url = config.get("url")
        if not isinstance(url, str) or urlsplit(url).scheme != "https":
            raise ValueError("config needs a url that starts with https")
        if "@" in urlsplit(url).netloc:
            raise ValueError("no name in the url: it hides where it goes")
    events = sent.get("events", [])
    if not isinstance(events, list) or not all(isinstance(one, str) for one in events):
        raise ValueError("events is a list of names")
    for key in ("permission", "title"):
        if not isinstance(sent.get(key, ""), str) or len(sent.get(key, "")) > 200:
            raise ValueError(f"{key} is a short text")


def only_in_mvd(wanted: Asked) -> bool:
    """Whether a yes for this step counts only when the person gave it in MVD, because it is hard
    to undo: deleting, anything but private, and letting somebody in."""
    if wanted.operation == VISIBILITY:
        return (wanted.body or {}).get("visibility") != "private"
    return wanted.operation == DELETE or OPERATIONS[wanted.operation].lets_in


def asked(
    operation: str,
    name: str | None = None,
    environment: str | None = None,
    number: int | None = None,
    body: Mapping[str, Any] | None = None,
) -> Asked:
    """The request behind an operation, or ``ValueError`` with what is wrong with it."""
    known = OPERATIONS.get(operation)
    try:
        json.dumps(body, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise ValueError("body is not JSON") from None
    if known is None:
        raise ValueError(f"operation is one of: {', '.join(OPERATIONS)}")
    given = {"name": name, "environment": environment, "number": number}
    for argument, value in given.items():
        if (value is None) == (argument in known.takes):
            raise ValueError(
                f"{operation} needs {argument}" if value is None else f"no {argument} here"
            )
    parts: dict[str, str] = {}
    if name is not None:
        # A secret or a variable has a stricter name than a branch.
        if known.path.startswith(_BRANCH):
            parts["name"] = _segment(name, "name")
        elif known.path.startswith("/collaborators"):
            if not _LOGIN.fullmatch(name):
                raise ValueError("name is an account at GitHub")
            parts["name"] = name
        elif _KEY.fullmatch(name):
            parts["name"] = name
        else:
            raise ValueError("name holds letters, digits and underscores only")
    if environment is not None:
        parts["environment"] = _segment(environment, "environment")
    if number is not None:
        if number < 1:
            raise ValueError("number is 1 or more")
        parts["number"] = str(number)
    sent = dict(body or {})
    if extra := sorted(set(sent) - known.fields):
        may = ", ".join(sorted(known.fields)) or "nothing"
        raise ValueError(f"{', '.join(extra)[:200]} cannot be set here; possible: {may}")
    if missing := sorted(known.must - set(sent)):
        raise ValueError(f"{operation} needs {', '.join(missing)}")
    if known.fields and not sent and operation not in _MAY_BE_EMPTY:
        raise ValueError(f"{operation} needs one of: {', '.join(sorted(known.fields))}")
    if operation == "actions.token.set" and json.dumps(sent, sort_keys=True) != json.dumps(
        {k: _TIGHT[k] for k in sent}, sort_keys=True
    ):
        raise ValueError(f"only the safe values can be set here: {json.dumps(_TIGHT)}")
    _check_step(operation, sent)
    target = "".join(f" {k}={parts[k]}" for k in ("environment", "name", "number") if k in parts)
    fields = f" fields={','.join(sorted(sent))}" if sent else ""
    if operation in (VISIBILITY, RENAME):
        fields = " to=" + str(*sent.values())
    if operation == DELETE:
        fields = f" copy={sent['copy']}"
    if operation == "key.give":
        sent["key"] = sent.pop("public")
    return Asked(
        operation,
        known.path.format(**parts),
        sent if known.fields else None,
        f"{operation}{target}{fields}",
    )


def _said(answer: Any) -> str:
    """GitHub's own reason, short and on one line: it says what is wrong with the request."""
    text = answer.get("message") if isinstance(answer, dict) else None
    return " ".join(str(text or "no reason given").split())[:300]


def _clean(answer: Any) -> Any:
    if isinstance(answer, list):
        return [_clean(one) for one in answer]
    if isinstance(answer, dict):
        return {k: _clean(v) for k, v in answer.items() if k not in _HIDDEN}
    return answer


def _where(answer: Any) -> Any:
    """Webhooks without the rest of their address: its path or query is often the secret itself."""
    if isinstance(answer, list):
        return [_where(one) for one in answer]
    if not isinstance(answer, dict) or not isinstance(answer.get("config"), dict):
        return answer
    config = {k: v for k, v in answer["config"].items() if k in _HOOK_SHOWN}
    if "url" in config:
        try:
            parts = urlsplit(str(config["url"]))
            config["url"] = f"{parts.scheme}://{parts.hostname or '?'}/…"
        except ValueError:
            config["url"] = "…"
    return {**answer, "config": config}


def _copy(data: Path, owner: str, name: str, wanted: Asked) -> tuple[Path, dict[str, Any]]:
    body = wanted.body or {}
    return github_copy.ready(data, owner, name, str(body.get("copy")), body.get("without"))


def _still(call: Manage, wanted: Asked, ident: int | None, marks: Mapping[str, Any]) -> None:
    """Whether a big step may go on: it is still the repository the person says yes to, and what
    GitHub does not check itself."""
    code, about = call("GET", "", None)
    if code != 200 or not isinstance(about, dict) or type(about.get("id")) is not int:
        raise GithubError("github_unavailable", f"GitHub answered {code}")
    if wanted.operation == DELETE:
        if any(about.get(key) != marks[key] for key in ("id", "pushed_at")):
            raise GithubError(
                "github_copy_first", "the repository changed after the copy: make a new one"
            )
    elif ident is None:
        raise GithubError("github_id_first", f"name it in repository_id as well: {about['id']}")
    elif ident != about["id"]:
        raise GithubError("github_id_first", "another repository has this name now")
    if wanted.operation == VISIBILITY and (wanted.body or {}).get("visibility") == "public":
        code, own = call("GET", "/actions/runners?per_page=1", None)
        if code != 200 or not isinstance(own, dict) or own.get("total_count") != 0:
            raise GithubError(
                "github_public_runner",
                "take its own runners away first: in public anyone could run code on them",
            )


def ready(hub: Github, data: Path, owner: str, name: str, wanted: Asked, ident: int | None) -> None:
    """Refuse a big step that cannot be done, before a person is asked for a yes and again before
    that yes is used up: it counts once, whatever GitHub does with the step after that."""
    marks: Mapping[str, Any] = {}
    if wanted.operation == DELETE:
        copy = _copy(data, owner, name, wanted)
        with hub.copying(owner, name) as read:
            github_copy.still_good(read, copy)
        marks = copy[1]["marks"]
    with hub.managing(owner, name, OPERATIONS[wanted.operation].needs) as call:
        _still(call, wanted, ident, marks)


def _create(hub: Github, owner: str, name: str, wanted: Asked) -> dict[str, Any]:
    """A new repository, private whatever the request says; what it is, not all GitHub tells."""
    code, answer = hub.create(owner, name, {**(wanted.body or {}), "private": True})
    if code >= 500:
        raise GithubError("github_unsure", f"GitHub answered {code}; look whether it was done")
    if code == 403:
        # GitHub calls a missing permission a rate limit here.
        raise GithubError(
            "github_no_permission",
            "GitHub refuses: most likely the App lacks repository_creation (write);"
            f" it says: {_said(answer)}",
        )
    if code == 422 and "already exists" in json.dumps(answer):
        raise GithubError("github_exists", "a repository with this name exists already")
    if code != 201:
        raise GithubError("github_refused", f"GitHub refused ({code}): {_said(answer)}")
    if (
        not isinstance(answer, dict)
        or answer.get("private") is not True
        or str(answer.get("full_name")).lower() != f"{owner}/{name}"
    ):
        raise GithubError(
            "github_not_as_asked",
            "GitHub made something else than a private repository with this name: look there now",
        )
    return {key: answer.get(key) for key in ("id", "full_name", "private", "default_branch")}


def run(
    hub: Github, data: Path, owner: str, name: str, wanted: Asked, ident: int | None = None
) -> dict[str, Any]:
    """Do it, a big step after :func:`ready`: with a token for this repository that holds only
    what the operation needs and is ended right after; raises :class:`GithubError`."""
    known = OPERATIONS[wanted.operation]
    if wanted.operation == COPY:
        made = github_copy.make(hub, data, owner, name)
        return {"repository": f"{owner}/{name}", "operation": COPY, "answer": made}
    if wanted.operation == CREATE:
        new = _create(hub, owner, name, wanted)
        return {"repository": f"{owner}/{name}", "operation": CREATE, "answer": new}
    body, marks = wanted.body, {}
    if wanted.operation == DELETE:
        marks, body = _copy(data, owner, name, wanted)[1]["marks"], None
    with hub.managing(owner, name, known.needs) as call:
        if wanted.operation == "runner.code":
            code, about = call("GET", "", None)
            if code != 200 or not isinstance(about, dict):
                raise GithubError("github_unavailable", f"GitHub answered {code}")
            if about.get("private") is not True:
                raise GithubError(
                    "github_public_runner",
                    "no own runner for a public repository: anyone could run code on it",
                )
        if known.asks is not None:
            # Once more with this token, right before the step.
            _still(call, wanted, ident, marks)
        try:
            code, answer = call(known.method, wanted.path, body)
        except GithubError:
            if known.method == "GET":
                raise
            raise GithubError(
                "github_unsure", "GitHub did not answer; look whether it was done before you retry"
            ) from None
    if not 200 <= code < 300:
        if code >= 500 and known.method != "GET":
            raise GithubError("github_unsure", f"GitHub answered {code}; look whether it was done")
        raise GithubError("github_refused", f"GitHub refused ({code}): {_said(answer)}")
    answer = _clean(answer)
    return {
        "repository": f"{owner}/{name}",
        "operation": wanted.operation,
        "answer": _where(answer) if wanted.operation.startswith("hook.") else answer,
    }
