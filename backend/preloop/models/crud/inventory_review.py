"""Review one first inventory against its current routed evidence."""

from typing import Any
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.schemas.discovered_extension import (
    BulkExtensionApproval,
    ExtensionIdentity,
)

from . import discovery_facts, discovery_rule
from .agent_approval import crud_agent_approval
from .expected_device import crud_expected_device
from .extension_approval import crud_extension_approval
from .extension_risk_check import crud_extension_risk_check

CHANGED = "The inventory or review route changed. Open the inventory again."


def review(
    db: Session,
    user: models.User,
    review_id: UUID,
    *,
    token: str | None = None,
) -> dict[str, Any]:
    """Preview or accept exact, still-undecided versions under the report lock.

    Args:
        db: Caller-owned transaction.
        user: Signed-in reviewer.
        review_id: One current member of the group.
        token: When accepting, the digest returned with the displayed list.

    Returns:
        The preview or the number of decisions saved.

    Raises:
        ValueError: The route, evidence or decision is stale or unavailable.
    """
    account = user.account_id
    if token is not None:
        crud_expected_device.lock_account(db, account_id=account)
    rule = discovery_rule.get(db, account)
    if not (
        rule
        and rule.enabled
        and discovery_rule.eligible(db, user)
        and discovery_rule.eligible(db, user, "view_agents")
        and discovery_rule.routed(db, user, rule)
    ):
        raise ValueError(CHANGED)
    r = models.DiscoveryReview
    waiting = (
        select(r)
        .where(
            r.account_id == account,
            r.rule_id == rule.id,
            r.revision == rule.revision,
            r.state == "waiting",
        )
        .execution_options(populate_existing=True)
    )
    head = db.scalar(waiting.where(r.id == review_id))
    if not head or not (key := head.facts.get("inventory_key")):
        raise ValueError(CHANGED)
    rows = list(
        db.scalars(
            waiting.where(
                r.facts["inventory_key"].as_string() == key,
                r.agent_kind == head.agent_kind,
            ).order_by(r.kind, r.subject, r.id)
        )
    )
    # The bulk writer pins the complete current set for each identity. Never
    # include a sibling version, an unknown hash or a decision already made.
    d, stored = models.DiscoveredExtension, models.ExtensionContent
    identities = [(row.kind, row.subject) for row in rows if row.kind != "agent"]
    versions: dict[tuple[str, str], set[str | None]] = {}
    for kind, subject, content, hidden, verification, withheld in db.execute(
        select(
            d.extension_kind,
            d.extension_id,
            d.content_hash,
            d.id_hashed,
            stored.verification,
            stored.withheld_count,
        )
        .outerjoin(
            stored,
            (stored.account_id == d.account_id)
            & (stored.extension_kind == d.extension_kind)
            & (stored.content_hash == d.content_hash),
        )
        .where(
            d.account_id == account,
            d.agent_kind == head.agent_kind,
            d.present,
            tuple_(d.extension_kind, d.extension_id).in_(identities),
        )
    ):
        # Match extension_review.apply_review's bulk checks for uploaded files.
        unreadable = verification not in (None, "verified") or withheld
        versions.setdefault((kind, subject), set()).add(
            None if hidden or unreadable else content
        )
    items = []
    extensions = []
    agent = None
    scope = None
    for row in rows:
        facts = row.facts
        content = facts.get("content_hash")
        ready = False
        if row.kind == "agent":
            scope = crud_agent_approval.type_scope(
                db,
                account_id=account,
                agent_kind=row.agent_kind,
                actor=user.id,
                review_id=row.id,
            )
            if (
                not scope["decision"]
                and len(scope["impact"]) == 1
                and facts["versions"]
                and scope["impact"][0]["version"] == facts["versions"][0]
            ):
                agent = row
                ready = True
        elif (
            content
            and not facts.get("evidence_only")
            and not facts["decision_revision"]
            and versions.get((row.kind, row.subject)) == {content}
            and "/" not in row.subject
        ):
            extensions.append(
                ExtensionIdentity(
                    agent_kind=row.agent_kind,
                    extension_kind=row.kind,
                    extension_id=row.subject,
                )
            )
            ready = True
        items.append(
            dict(
                review_id=str(row.id),
                extension_kind=row.kind,
                extension_id=row.subject,
                name=facts.get("name") or row.agent_kind,
                versions=facts["versions"],
                sources=facts["sources"],
                devices=facts["devices"],
                content_hash=content,
                ready=ready,
            )
        )
    discovery_facts.add_text(db, account, items)
    crud_extension_risk_check.add_checks(db, account, items)
    blocked = {row.id for row in discovery_rule.refusals(db, account)}
    for item in items:
        item["blocked"] = UUID(item["review_id"]) in blocked
    signature = discovery_rule.digest(
        account,
        user.id,
        review_id,
        rule.revision,
        items,
        scope["evidence_revision"] if scope else None,
    )
    if token is None:
        return dict(items=items, token=signature)
    if signature != token:
        raise ValueError(CHANGED)
    approved = 0
    for start in range(0, len(extensions), 500):
        selected = extensions[start : start + 500]
        changed = crud_extension_approval.set_bulk_state(
            db,
            account_id=account,
            decided_by_user_id=user.id,
            payload=BulkExtensionApproval(
                extensions=selected, approval_state="approved", only_undecided=True
            ),
        )
        if len(changed) != len(selected):
            raise ValueError(CHANGED)
        approved += len(changed)
    if agent and scope:
        crud_agent_approval.set_state(
            db,
            account_id=account,
            agent_kind=agent.agent_kind,
            approval_state="approved",
            exact_version=agent.facts["versions"][0],
            min_version=None,
            blocked_versions=[],
            note=None,
            decided_by_user_id=user.id,
            expected_revision=0,
            review_id=agent.id,
            evidence_revision=scope["evidence_revision"],
        )
        approved += 1
    return dict(approved=approved)
