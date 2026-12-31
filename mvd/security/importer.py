"""Import Secrets Service tokens into core: one principal and its grants per token.

Gate point 1 of ``docs/migration/secrets-service.md``. Each token keeps its bearer digest,
label, expiry and revocation and reaches exactly the folders it reached in the Secrets
Service, nothing more: no group, no role, no other domain. The import runs in one
transaction; a dry run (the default) shows what would happen and changes nothing.

How the Secrets Service rights become core grants (all under ``vault:<folder>``):

- an agent token on folders (or every folder) gets ``security.secret.read`` and, for
  search, ``security.folder.read`` where it reads, and ``security.secret.write`` plus
  ``security.folder.create`` (a subfolder of a folder it writes) where it writes;
- a policy token gets, for each place a rule (or the default) gives a right, a grant at that
  place that leaves out the nearest deeper rules that take the right away;
- an admin token gets ``security.folder.read``, ``security.folder.create`` and
  ``security.token.manage`` on every folder, never a value.

The grants are made by the domain's own principal ``vault``, which holds every security
action; the import gives it those once (it is the operator's command, like ``mvd init``).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime

from mvd.core.context import Core
from mvd.core.identity import Kind, Principal, Sort
from mvd.core.permissions import MAX_EXCLUDED
from mvd.core.storage import Migration, Schema
from mvd.security import actions, places, reads
from mvd.security import bin as vault_bin
from mvd.security.actions import folder_scope
from mvd.security.vault import TokenRow, Vault

SERVICE_PRINCIPAL = "vault"
PREFIX = "vault-"

SCHEMA = Schema(
    "security",
    (
        Migration(
            1,
            "imported vault tokens",
            (
                # Which principal an imported Secrets Service token became, and what it
                # kept that core has no column for (its kind, issuer and creation time).
                """CREATE TABLE vault_token (
                    ss_id       TEXT PRIMARY KEY,
                    principal   TEXT NOT NULL UNIQUE REFERENCES principal(id),
                    token       TEXT NOT NULL REFERENCES token(id),
                    kind        TEXT NOT NULL CHECK (kind IN ('agent', 'policy', 'admin')),
                    issuer      TEXT,
                    created_at  INTEGER NOT NULL,
                    imported_at TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX vault_token_by_issuer ON vault_token (issuer)",
            ),
        ),
        reads.MIGRATION,
        places.MIGRATION,
        vault_bin.MIGRATION,
    ),
)

_ALL_SECURITY = (
    actions.FOLDER_READ,
    actions.FOLDER_CREATE,
    actions.SECRET_READ,
    actions.SECRET_WRITE,
    actions.TOKEN_MANAGE,
)


class ImportError_(ValueError):
    """The vault cannot be imported as it is; nothing was written."""


@dataclass(frozen=True)
class GrantPlan:
    pattern: str
    scope: str | None
    excluded: tuple[str, ...] = ()


@dataclass
class TokenPlan:
    row: TokenRow
    name: str
    grants: list[GrantPlan] = field(default_factory=list)


@dataclass
class Report:
    """What an import did, or would do. Counts only: no names, labels or values."""

    tokens: Counter[str] = field(default_factory=Counter)
    live: int = 0
    grants: int = 0
    applied: bool = False

    def to_json(self) -> dict[str, object]:
        return {
            "applied": self.applied,
            "tokens": dict(self.tokens),
            "live": self.live,
            "grants": self.grants,
        }


def _covers(outer: str, inner: str) -> bool:
    return inner == outer or inner.startswith(outer + "/")


def _rights(access: str) -> set[str]:
    return {"read_write": {"read", "write"}, "read": {"read"}, "write": {"write"}}.get(
        access, set()
    )


def _grants_for(
    capability: str,
    place: str | None,
    excluded: tuple[str, ...] = (),
    tops: tuple[str, ...] = (),
) -> list[GrantPlan]:
    """The grants that give ``capability`` at ``place`` (None is every folder) except
    ``excluded``. Writing also allows a new subfolder, as in the Secrets Service, where only
    an admin token makes a top-level folder: so a writer on every folder may create inside
    each existing top-level folder (``tops``), not at the top."""
    scope = folder_scope(place) if place is not None else None
    if capability == "read":
        return [
            GrantPlan(actions.SECRET_READ, scope, excluded),
            GrantPlan(actions.FOLDER_READ, scope, excluded),
        ]
    plans = [GrantPlan(actions.SECRET_WRITE, scope, excluded)]
    if scope is not None:
        plans.append(GrantPlan(actions.FOLDER_CREATE, scope, excluded))
        return plans
    for top in tops:
        top_scope = folder_scope(top)
        if top_scope in excluded:
            continue
        inside = tuple(e for e in excluded if e.startswith(top_scope + "/"))
        plans.append(GrantPlan(actions.FOLDER_CREATE, top_scope, inside))
    return plans


def policy_grants(
    default: str | None, rules: tuple[tuple[str, str], ...], tops: tuple[str, ...] = ()
) -> list[GrantPlan]:
    """Core grants with the same allow and deny answers as a Secrets Service policy: the
    most specific rule covering a folder wins, otherwise the default."""
    access: dict[str | None, str] = dict(rules)
    if default is not None:
        access[None] = default

    def under(outer: str | None, inner: str) -> bool:
        """``inner`` lies strictly below ``outer`` (None is the root)."""
        return inner != outer and (outer is None or _covers(outer, inner))

    plans: list[GrantPlan] = []
    for capability in ("read", "write"):
        denials = [
            place
            for place, right in access.items()
            if place is not None and capability not in _rights(right)
        ]
        for place, right in access.items():
            if capability not in _rights(right):
                continue
            # Leave out every place below this one where a rule takes the right away,
            # also below a deeper rule that keeps it: core allows when any grant covers
            # a folder, so each grant must stop where the policy says no. Only the
            # topmost such places (exceptions do not nest); a rule giving the right back
            # further down has its own grant.
            inside = [d for d in denials if under(place, d)]
            below = tuple(
                sorted(
                    folder_scope(d)
                    for d in inside
                    if not any(o != d and _covers(o, d) for o in inside)
                )
            )
            plans.extend(_grants_for(capability, place, below, tops))
    return plans


def plan_for(row: TokenRow, tops: tuple[str, ...] = ()) -> TokenPlan:
    """The principal and grants for one token; ``tops`` are the vault's top-level folders."""
    plan = TokenPlan(row, PREFIX + row.id[:8])
    if row.kind == "admin":
        plan.grants = [
            GrantPlan(actions.FOLDER_READ, None),
            GrantPlan(actions.FOLDER_CREATE, None),
            GrantPlan(actions.TOKEN_MANAGE, None),
        ]
    elif row.kind == "policy":
        plan.grants = policy_grants(row.default, row.rules, tops)
    else:
        places: list[str | None] = [None] if row.folders is None else list(row.folders)
        for capability in ("read", "write"):
            if capability in _rights(row.access):
                for place in places:
                    plan.grants.extend(_grants_for(capability, place, (), tops))
    return plan


def _when(seconds: int | None) -> datetime | None:
    return None if seconds is None else datetime.fromtimestamp(seconds, UTC)


def _service_principal(core: Core) -> Principal:
    """Make the domain's own principal: new, tokenless, holding every security action.
    ``run_import`` has checked that the name is free, so no existing identity is reused."""
    found = core.identities.add(SERVICE_PRINCIPAL, Kind.AGENT, sort=Sort.PROGRAM, beside_role=True)
    for pattern in _ALL_SECURITY:
        core.permissions.grant(found, by=found, pattern=pattern, bootstrap=True)
    return found


def run_import(core: Core, vault: Vault, *, apply: bool = False) -> Report:
    """Import every token of ``vault``. Refuses, before writing anything, a vault whose
    rows fail their seal, a name already in use, or a token imported before."""
    rows = vault.token_rows()
    tops = tuple(f for f in vault.folders() if "/" not in f)
    plans = [plan_for(row, tops) for row in rows]
    if any(len(g.excluded) > MAX_EXCLUDED for p in plans for g in p.grants):
        # Core keeps a grant's exceptions short; such a policy must be split by hand first.
        raise ImportError_(
            f"a policy token denies more than {MAX_EXCLUDED} folders below one rule;"
            " split it into narrower tokens in the Secrets Service first"
        )
    report = Report(applied=apply)
    now = datetime.now(UTC).timestamp()
    for p in plans:
        report.tokens[p.row.kind] += 1
        report.grants += len(p.grants)
        if p.row.revoked_at is None and (p.row.expires_at is None or p.row.expires_at > now):
            report.live += 1
    names = [p.name for p in plans]
    if len(set(names)) != len(names):
        raise ImportError_("two tokens share the first eight characters of their id")
    with core.store.reading() as conn:
        taken = [
            n
            for n in names
            if conn.execute("SELECT 1 FROM principal WHERE name = ?", (n,)).fetchone()
        ]
        seen = conn.execute("SELECT COUNT(*) FROM vault_token").fetchone()[0]
    if seen:
        raise ImportError_("vault tokens were imported before; this import runs once")
    if taken:
        raise ImportError_(f"{len(taken)} principal name(s) are in use already")
    if core.identities.by_name(SERVICE_PRINCIPAL) is not None:
        # Never hand every vault right to an identity someone else made under this name.
        raise ImportError_(f"the name {SERVICE_PRINCIPAL!r} is in use already")
    if not apply:
        return report
    with core.store.atomic() as conn:
        service = _service_principal(core)
        for p in plans:
            who = core.identities.add(
                p.name,
                Kind.AGENT,
                created_by=service.id,
                sort=Sort.PROGRAM,
                beside_role=True,
            )
            token_id = core.identities.import_token_hash(
                who.id,
                p.row.digest,
                p.row.label[:100] or "vault token",
                _when(p.row.expires_at),
                _when(p.row.revoked_at),
            )
            for g in p.grants:
                core.permissions.grant(
                    who, by=service, pattern=g.pattern, scope=g.scope, excluded=g.excluded
                )
            conn.execute(
                "INSERT INTO vault_token (ss_id, principal, token, kind, issuer, created_at,"
                " imported_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    p.row.id,
                    who.id,
                    token_id,
                    p.row.kind,
                    p.row.issuer,
                    p.row.created_at,
                    datetime.now(UTC).isoformat(timespec="seconds"),
                ),
            )
        core.audit.append(
            service.actor,
            actions.TOKEN_MANAGE,
            f"vault import tokens={len(plans)} grants={report.grants}",
            "ok",
        )
    return report
