"""The actions of the security domain and the role templates over them.

Reading or writing a secret value is ``risky``: only a grant that names the action
exactly covers it, so no wildcard and no ``*.read`` template ever hands out secrets.
Folder and item *names* are a plain read. Every vault action is scoped to a folder,
``vault:<folder>`` with each part of the folder path percent-encoded
(:func:`folder_scope`); a grant on a folder covers its subfolders and items. One item has a
scope of its own inside its folder's (:func:`item_scope`, ADR 0012).
"""

from __future__ import annotations

import re
from urllib.parse import unquote

from mvd.core.actions import Action, Risk
from mvd.core.permissions import RoleTemplate, scope_segment
from mvd.security.vault import check_folder

OVERVIEW_READ = "security.overview.read"
FOLDER_READ = "security.folder.read"
FOLDER_CREATE = "security.folder.create"
SECRET_READ = "security.secret.read"  # noqa: S105 (an action name)
SECRET_WRITE = "security.secret.write"  # noqa: S105 (an action name)
# To the bin and back; an empty folder too.
SECRET_REMOVE = "security.secret.remove"  # noqa: S105 (an action name)
SECRET_ERASE = "security.secret.erase"  # noqa: S105 (an action name)
SECRET_MOVE = "security.secret.move"  # noqa: S105 (an action name)
# Every value one may read at once, in an encrypted file.
VAULT_EXPORT = "security.vault.export"
ALIAS_REMOVE = "security.alias.remove"
TOKEN_MANAGE = "security.token.manage"  # noqa: S105 (an action name)
# A GitHub token for one repository (ADR 0002, first connection), one action per level.
GITHUB_READ = "security.github.read"
GITHUB_WRITE = "security.github.write"
GITHUB_WORKFLOWS = "security.github.workflows"
# Runners, branch rules, secrets, settings and alerts: MVD does it, no token leaves.
GITHUB_MANAGE = "security.github.manage"
# A new one, always private: nobody else gets in and nothing goes, so it takes no yes of its own.
GITHUB_CREATE = "security.github.create"
# The steps there that cannot be undone or that let others in: a person's yes for each one.
GITHUB_DELETE = "security.github.delete"
GITHUB_VISIBILITY = "security.github.visibility"
GITHUB_RENAME = "security.github.rename"
GITHUB_ACCESS = "security.github.access"

ACTIONS = (
    Action(OVERVIEW_READ, Risk.READ, "action.security.overview.read"),
    Action(FOLDER_READ, Risk.READ, "action.security.folder.read"),
    Action(FOLDER_CREATE, Risk.WRITE, "action.security.folder.create"),
    Action(SECRET_READ, Risk.RISKY, "action.security.secret.read"),
    Action(SECRET_WRITE, Risk.RISKY, "action.security.secret.write"),
    # A move shows no value, but the plan behind it is what a person decides on: not proposed.
    Action(SECRET_MOVE, Risk.RISKY, "action.security.secret.move", proposable=False),
    # As with a move, a proposal could not show which item it is about.
    Action(SECRET_REMOVE, Risk.RISKY, "action.security.secret.remove", proposable=False),
    # The value is gone for good: always a person's word. Whoever lacks the right may only ask for
    # it, and only for the earlier values of an item (:mod:`mvd.security.versions`): a proposal
    # about the bin could not show which item it is about.
    Action(SECRET_ERASE, Risk.RISKY, "action.security.secret.erase", person_decides=True),
    # All of it at once, outside the vault: always a person's word.
    Action(
        VAULT_EXPORT,
        Risk.RISKY,
        "action.security.vault.export",
        person_decides=True,
        proposable=False,
    ),
    # From then on whoever still uses the old address gets nothing: always a person's word.
    Action(
        ALIAS_REMOVE,
        Risk.RISKY,
        "action.security.alias.remove",
        person_decides=True,
        proposable=False,
    ),
    # Issuing vault tokens checks the caller's own reach, so it is never proposed.
    Action(TOKEN_MANAGE, Risk.RISKY, "action.security.token.manage", proposable=False),
    # A token leaves MVD, so it is never proposed: a role without the grant asks for it.
    Action(GITHUB_READ, Risk.RISKY, "action.security.github.read", proposable=False),
    Action(GITHUB_WRITE, Risk.RISKY, "action.security.github.write", proposable=False),
    Action(GITHUB_WORKFLOWS, Risk.RISKY, "action.security.github.workflows", proposable=False),
    Action(GITHUB_MANAGE, Risk.RISKY, "action.security.github.manage", proposable=False),
    Action(GITHUB_CREATE, Risk.RISKY, "action.security.github.create", proposable=False),
    Action(GITHUB_DELETE, Risk.RISKY, "action.security.github.delete", proposable=False),
    Action(GITHUB_VISIBILITY, Risk.RISKY, "action.security.github.visibility", proposable=False),
    Action(GITHUB_RENAME, Risk.RISKY, "action.security.github.rename", proposable=False),
    Action(GITHUB_ACCESS, Risk.RISKY, "action.security.github.access", proposable=False),
)

ROLES = (RoleTemplate("security-viewer", "role.security_viewer", (OVERVIEW_READ, FOLDER_READ)),)

# What somebody can do with one item; a move keeps these as they are.
ITEM_ACTIONS = (FOLDER_READ, SECRET_READ, SECRET_WRITE)

SCOPE_TYPE = "vault"
SCOPE_PREFIX = SCOPE_TYPE + ":"
# The last part of an item's scope: an encoded slash, which no part of a folder path ever
# holds, and the item's mark (Vault.item_mark), so grants and the audit log do not name it.
_ITEM = re.compile(r"%2F[0-9a-f]{16}")


def folder_scope(folder: str) -> str:
    """The scope of a vault folder: ``vault:`` and each path part percent-encoded."""
    return SCOPE_PREFIX + "/".join(scope_segment(part) for part in folder.split("/"))


def item_scope(folder: str, mark: str) -> str:
    """The scope of one item: inside its folder's, and never the scope of a subfolder."""
    return f"{folder_scope(folder)}/%2F{mark}"


def split_scope(scope: str) -> tuple[str, str | None] | None:
    """The folder and, for an item, the mark behind a vault scope; None when it is not in
    the one form :func:`folder_scope` and :func:`item_scope` give."""
    if not scope.startswith(SCOPE_PREFIX):
        return None
    parts = scope.removeprefix(SCOPE_PREFIX).split("/")
    mark = parts.pop().removeprefix("%2F") if _ITEM.fullmatch(parts[-1]) else None
    try:
        folder = check_folder("/".join(unquote(p, errors="strict") for p in parts))
    except ValueError:
        return None
    again = folder_scope(folder) if mark is None else item_scope(folder, mark)
    return (folder, mark) if again == scope else None


def scope_ok(scope: str) -> bool:
    return split_scope(scope) is not None
