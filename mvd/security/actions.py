"""The actions of the security domain and the role templates over them.

Reading or writing a secret value is ``risky``: only a grant that names the action
exactly covers it, so no wildcard and no ``*.read`` template ever hands out secrets.
Folder and item *names* are a plain read. Every vault action is scoped to a folder,
``vault:<folder>`` with each part of the folder path percent-encoded
(:func:`folder_scope`); a grant on a folder covers its subfolders.
"""

from __future__ import annotations

from mvd.core.actions import Action, Risk
from mvd.core.permissions import RoleTemplate, scope_segment

OVERVIEW_READ = "security.overview.read"
FOLDER_READ = "security.folder.read"
FOLDER_CREATE = "security.folder.create"
SECRET_READ = "security.secret.read"  # noqa: S105 (an action name)
SECRET_WRITE = "security.secret.write"  # noqa: S105 (an action name)
TOKEN_MANAGE = "security.token.manage"  # noqa: S105 (an action name)
# A GitHub token for one repository (ADR 0002, first connection), one action per level.
GITHUB_READ = "security.github.read"
GITHUB_WRITE = "security.github.write"
GITHUB_WORKFLOWS = "security.github.workflows"

ACTIONS = (
    Action(OVERVIEW_READ, Risk.READ, "action.security.overview.read"),
    Action(FOLDER_READ, Risk.READ, "action.security.folder.read"),
    Action(FOLDER_CREATE, Risk.WRITE, "action.security.folder.create"),
    Action(SECRET_READ, Risk.RISKY, "action.security.secret.read"),
    Action(SECRET_WRITE, Risk.RISKY, "action.security.secret.write"),
    # Issuing vault tokens checks the caller's own reach, so it is never proposed.
    Action(TOKEN_MANAGE, Risk.RISKY, "action.security.token.manage", proposable=False),
    # A token leaves MVD, so it is never proposed: a role without the grant asks for it.
    Action(GITHUB_READ, Risk.RISKY, "action.security.github.read", proposable=False),
    Action(GITHUB_WRITE, Risk.RISKY, "action.security.github.write", proposable=False),
    Action(GITHUB_WORKFLOWS, Risk.RISKY, "action.security.github.workflows", proposable=False),
)

ROLES = (RoleTemplate("security-viewer", "role.security_viewer", (OVERVIEW_READ, FOLDER_READ)),)

SCOPE_PREFIX = "vault:"


def folder_scope(folder: str) -> str:
    """The scope of a vault folder: ``vault:`` and each path part percent-encoded."""
    return SCOPE_PREFIX + "/".join(scope_segment(part) for part in folder.split("/"))
