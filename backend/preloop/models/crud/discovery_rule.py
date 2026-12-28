"""Account rule previews and optimistic writes under the discovery lock."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name, named_users
from preloop.models import models
from preloop.models.crud import extension_enforcement_policy
from preloop.models.crud.expected_device import crud_expected_device
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.schemas.discovery_rule import DiscoveryRuleDraft
from preloop.schemas.extension_policy import EnforcementOptions
from preloop.utils.permissions import user_holds_permission


def digest(*parts: Any) -> str:
    """Return a deterministic binding over the exact ordered input."""
    return hashlib.sha256(
        json.dumps(parts, sort_keys=True, default=str).encode()
    ).hexdigest()


def get(db: Session, account_id: UUID) -> models.DiscoveryRule | None:
    """Fetch fresh state including a concurrent writer's revision."""
    rule = models.DiscoveryRule
    return db.scalar(
        select(rule)
        .where(rule.account_id == account_id)
        .execution_options(populate_existing=True)
    )


def eligible(db: Session, user: models.User, permission: str = "manage_agents") -> bool:
    """Recheck both role and account policy before routing to a member."""
    return bool(
        user.is_active
        and user_holds_permission(db, user, permission)
        and authorize(
            AuthorizationContext(db=db, user=user, account_id=user.account_id),
            permission,
        ).allowed
    )


def can_view_roster(db: Session, user: models.User) -> bool:
    """Hide expected-only machines if the optional roster is unavailable."""
    from preloop.plugins.base import get_plugin_manager

    return bool(
        get_plugin_manager().get_enabled_features()["features"].get("fleet_coverage")
        and eligible(db, user, "view_device_fleet")
    )


def reviewers(
    db: Session, account_id: UUID, workflow_id: UUID | None
) -> list[models.User]:
    """Resolve named members and teams. Empty means use eligible administrators."""
    if workflow_id is None:
        return []
    w = models.ApprovalWorkflow
    route = db.scalar(
        select(w)
        .where(w.id == workflow_id, w.account_id == account_id)
        .execution_options(populate_existing=True)
    )
    if (
        route is None
        or route.workflow_type != "simple"
        or route.approvals_required != 1
        or route.require_reason
    ):
        return []
    u, t, m = models.User, models.Team, models.TeamMembership
    team_ids = (
        select(m.user_id)
        .join(t, m.team_id == t.id)
        .where(t.account_id == account_id, t.id.in_(route.approver_team_ids or []))
    )
    people = db.scalars(
        named_users([account_id])
        .where(
            u.account_id == account_id,
            u.is_active,
            u.id.in_(route.approver_user_ids or []) | u.id.in_(team_ids),
        )
        .order_by(u.id)
    )
    return [
        person
        for person in people
        if eligible(db, person) and eligible(db, person, "view_agents")
    ]


def routed(db: Session, user: models.User, rule: models.DiscoveryRule) -> bool:
    """Never allow a removed route to broaden to arbitrary account members."""
    named = reviewers(db, user.account_id, rule.workflow_id)
    return (
        user.id in {p.id for p in named}
        if named
        else eligible(db, user, "manage_account")
    )


def preview(
    db: Session, user: models.User, draft: DiscoveryRuleDraft
) -> dict[str, Any]:
    """Recompute the cost, coverage and exact queue before confirmation."""
    from . import discovery_review

    account = user.account_id
    rule = get(db, account)
    revision = rule.revision if rule else 0
    if (
        draft.workflow_id
        and not eligible(db, user, "view_approvals")
        and (not rule or rule.workflow_id != draft.workflow_id)
    ):
        raise ValueError("Choose a visible route")
    named = reviewers(db, account, draft.workflow_id)
    if draft.enabled and draft.workflow_id and not named:
        raise ValueError("Choose a route with eligible reviewers")
    policy = extension_enforcement_policy.get(
        db, account_id=account, agent_kind="claude_code"
    )
    options = EnforcementOptions.model_validate(policy.options if policy else {})
    org = models.ClaudeOrgConnection
    limits = [
        dict(fail_mode=mode, cache_seconds=age)
        for mode, age in db.execute(
            select(org.hook_fail_mode, org.decision_max_age_seconds)
            .where(org.account_id == account, org.enabled, org.discovery_enabled)
            .order_by(org.id)
        )
    ]
    current = discovery_review.inventory(db, account, draft)
    queue = discovery_review.active_keys(db, account)
    pending = set(current).intersection(queue)
    devices = {d for item in current.values() for d in item["machines"]}
    facts = dict(
        revision=revision,
        backlog=len(current) - len(pending),
        waiting=len(pending),
        machines=len(devices),
        organizations=limits,
        overlay_revision=policy.revision if policy else 0,
        options=options.model_dump(),
        reviewers=(
            [member_name(p) for p in named]
            if eligible(db, user, "view_users")
            else ["Eligible workflow reviewers"]
            if named
            else []
        ),
    )
    scoped = [
        item for key, item in current.items() if draft.include_backlog or key in pending
    ]
    supported = checkable(db, account, scoped)
    facts.update(
        checkable=len(supported),
        manual=len(scoped) - len(supported),
        examples=[
            dict(
                kind=item["extension_kind"],
                name=item["extension_id"],
                devices=item["devices"],
            )
            for item in sorted(
                supported, key=lambda i: (i["extension_kind"], i["extension_id"])
            )[:3]
        ],
    )
    # Heartbeats alone must not invalidate an otherwise identical preview.
    snapshot = {
        key: {
            k: v for k, v in item.items() if k not in ("first_seen_at", "last_seen_at")
        }
        for key, item in current.items()
    }
    return dict(
        **facts,
        token=digest(
            account,
            user.id,
            draft.model_dump(),
            facts,
            snapshot,
            sorted(pending),
            [p.id for p in named],
        ),
    )


def read(db: Session, user: models.User) -> dict[str, Any]:
    """Read the typed rule, safe options and independent open counts."""
    rule = get(db, user.account_id)
    draft = (
        DiscoveryRuleDraft.model_validate(rule, from_attributes=True)
        if rule
        else DiscoveryRuleDraft()
    )
    w = models.ApprovalWorkflow
    workflows = db.execute(
        select(w.id, w.name)
        .where(
            w.account_id == user.account_id,
            w.approvals_required == 1,
            w.workflow_type == "simple",
            ~w.require_reason,
        )
        .order_by(w.name, w.id)
    )
    d = models.DiscoveredExtension
    a = models.DiscoveredAgentCandidate
    kinds = (
        select(d.agent_kind)
        .where(d.account_id == user.account_id, d.present)
        .union(
            select(a.agent_kind).where(
                a.account_id == user.account_id, a.status != "ignored"
            )
        )
    )
    r = models.DiscoveryReview
    waiting = db.scalar(
        select(func.count())
        .select_from(r)
        .where(
            r.account_id == user.account_id,
            r.state == "waiting",
            r.rule_id.is_not(None),
        )
    )
    delivery = models.ExtensionPolicyDelivery
    e = models.ExpectedDevice
    failed = db.scalar(
        select(func.count())
        .select_from(delivery)
        .where(
            delivery.account_id == user.account_id,
            delivery.agent_kind == "claude_code",
            delivery.state == "not_delivered",
        )
    )
    roster = can_view_roster(db, user)
    missing = (
        db.scalar(
            select(func.count())
            .select_from(e)
            .where(e.account_id == user.account_id, e.last_reported_at.is_(None))
        )
        if roster
        else None
    )
    gap = (
        db.scalar(
            select(delivery.workstation_fingerprint)
            .where(
                delivery.account_id == user.account_id,
                delivery.agent_kind == "claude_code",
                delivery.state == "not_delivered",
            )
            .order_by(delivery.workstation_fingerprint)
            .limit(1)
        )
        if failed
        else None
    )
    absent = (
        db.scalar(
            select(e.device_ref_hash)
            .where(e.account_id == user.account_id, e.last_reported_at.is_(None))
            .order_by(e.device_ref_hash)
            .limit(1)
        )
        if missing
        else None
    )
    return dict(
        failed=failed,
        missing=missing,
        failed_device=gap,
        missing_device=absent,
        draft=draft.model_dump(),
        revision=rule.revision if rule else 0,
        started_at=rule.started_at if rule else None,
        waiting=waiting,
        agent_kinds=sorted(
            set(db.scalars(kinds)).union(draft.agent_kinds, {"claude_code"})
        ),
        workflows=[dict(id=i, name=n) for i, n in workflows]
        if eligible(db, user, "view_approvals")
        else [],
    )


def save(
    db: Session, user: models.User, draft: DiscoveryRuleDraft, token: str
) -> models.DiscoveryRule:
    """Apply a confirmed revision without modifying the independent overlay."""
    from . import discovery_review

    account = user.account_id
    crud_expected_device.lock_account(db, account_id=account)
    if preview(db, user, draft)["token"] != token:
        raise ValueError("The scope or revision changed. Review it again.")
    rule = get(db, account)
    if rule is None:
        rule = models.DiscoveryRule(account_id=account, revision=0)
        db.add(rule)
    if draft.enabled and not rule.enabled:
        rule.started_at = datetime.now(UTC)
    for field, value in draft.model_dump().items():
        setattr(rule, field, value)
    rule.revision += 1
    rule.updated_by = user.id
    db.flush()
    discovery_review.refresh(db, account, configure=True, actor=user.id)
    return rule


def checkable(
    db: Session, account: UUID, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Only independent, stable third-party names representable in both formats."""
    from preloop.schemas.discovery_rule import SUPPORTED

    d = models.DiscoveredExtension
    allowed_sources = {
        "local",
        "git",
        "third_party_marketplace",
        "official_marketplace",
    }
    eligible_items = [
        item
        for item in items
        if item["agent_kind"] == "claude_code"
        and item["extension_kind"] in SUPPORTED
        and not item.get("evidence_only")
        and not item.get("missing_hash")
        and item["extension_id"] not in ("preloop", "help", "general-purpose")
        and not item["extension_id"].startswith("plugin_")
        and ":" not in item["extension_id"]
        and not (
            item["extension_kind"] == "mcp_server" and "__" in item["extension_id"]
        )
        and not any(char.isspace() or ord(char) < 32 for char in item["extension_id"])
        and set(item["sources"]) <= allowed_sources
    ]
    if not eligible_items:
        return []
    # A call uses mcp__server__tool. A reported name with the separator
    # would also match a shorter sibling, so leave both for manual review.
    server_names = {
        item["extension_id"]
        for item in eligible_items
        if item["extension_kind"] == "mcp_server"
    }
    prefix = func.split_part(d.extension_id, "__", 1)
    ambiguous = (
        set(
            db.scalars(
                select(prefix).where(
                    d.account_id == account,
                    d.agent_kind == "claude_code",
                    d.extension_kind == "mcp_server",
                    d.present,
                    d.extension_id != prefix,
                    prefix.in_(server_names),
                )
            )
        )
        if server_names
        else set()
    )
    groups: dict[tuple[str, str], set[tuple[str, str | None]]] = {}
    for kind, ident, content, source, hidden in db.execute(
        select(
            d.extension_kind, d.extension_id, d.content_hash, d.source_kind, d.id_hashed
        ).where(
            d.account_id == account,
            d.agent_kind == "claude_code",
            d.present,
            d.extension_id.in_({item["extension_id"] for item in eligible_items}),
        )
    ):
        groups.setdefault(("skill" if kind == "command" else kind, ident), set()).add(
            (
                kind if source in allowed_sources and not hidden else "unsupported",
                content,
            )
        )
    return [
        item
        for item in eligible_items
        if not (
            item["extension_kind"] == "mcp_server" and item["extension_id"] in ambiguous
        )
        and groups.get(
            (
                "skill"
                if item["extension_kind"] == "command"
                else item["extension_kind"],
                item["extension_id"],
            )
        )
        == {(item["extension_kind"], item["content_hash"])}
    ]


def refusals(
    db: Session, account: UUID, *, name: str | None = None
) -> list[models.DiscoveryReview]:
    """Use one predicate for online and organization checks.

    A name denial would also refuse a reviewed sibling. Mixed names, sources
    or hashes remain manual. Explicit denials continue after Inbox closure.
    """
    from preloop.schemas.discovery_rule import SUPPORTED

    r, a = models.DiscoveryReview, models.ExtensionApproval
    rule = get(db, account)
    if (
        not rule
        or not rule.enabled
        or rule.mode != "refuse"
        or "claude_code" not in rule.agent_kinds
    ):
        return []
    denied = (
        select(a.id)
        .where(
            a.account_id == account,
            a.agent_kind == r.agent_kind,
            a.extension_kind == r.kind,
            a.extension_id == r.subject,
            a.approval_state == "unapproved",
        )
        .exists()
    )
    query = select(r).where(
        r.account_id == account,
        r.rule_id == rule.id,
        ((r.state == "waiting") & (r.revision == rule.revision))
        | ((r.state == "decided") & denied),
        r.agent_kind == "claude_code",
        r.kind.in_(SUPPORTED.intersection(rule.extension_kinds)),
    )
    if name is not None:
        query = query.where(r.subject == name)
    rows = list(db.scalars(query.order_by(r.opened_at)))
    allowed = {
        item["identity"] for item in checkable(db, account, [r.facts for r in rows])
    }
    return list(
        {
            (row.kind, row.subject): row
            for row in rows
            if row.facts["identity"] in allowed
        }.values()
    )
