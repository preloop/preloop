"""Account-scoped extension review and transactional decision receipts."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.schemas.discovered_extension import (
    ExtensionApprovalSummary,
    ExtensionApprovalUpdate,
    ExtensionIdentity,
)
from preloop.schemas.extension_capabilities import extension_capabilities
from preloop.schemas.extension_policy import EnforcementPolicy
from preloop.services.extension_enforcement_status import RUNTIME_KINDS, explain

from . import discovery_rule
from .discovered_extension import needs_decision_sql
from .expected_device import crud_expected_device
from .extension_approval import (
    PinConflictError,
    PinStateError,
    approval_join,
    crud_extension_approval,
    effective_state_sql,
)
from .extension_enforcement_policy import get as get_policy


def _digest(value: Any) -> str:
    """Bind the complete reviewed scope, even when two hashes share a label."""
    return hashlib.sha256(
        json.dumps(value, default=str, sort_keys=True).encode()
    ).hexdigest()


def matches(model: Any, account_id: UUID, identity: ExtensionIdentity) -> Any:
    """Constrain the natural key including the owning account."""
    return and_(
        model.account_id == account_id,
        model.agent_kind == identity.agent_kind,
        model.extension_kind == identity.extension_kind,
        model.extension_id == identity.extension_id,
    )


def installation_digest(row: Any) -> str:
    """Bind the reviewed installation independently of subsequent heartbeats."""
    return _digest(
        [
            row.id,
            row.workstation_fingerprint,
            row.content_hash,
            row.content_hash_status,
            row.version,
            row.scope,
            row.source_kind,
        ]
    )


def review(
    db: Session,
    account_id: UUID,
    identity: ExtensionIdentity,
    *,
    current: set[str] | None = None,
    installation_digests: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Preflight the whole identity. Project file counts without reading text."""
    installation, load, delivery = (
        models.DiscoveredExtension,
        models.ExtensionLoadEvidence,
        models.ExtensionPolicyDelivery,
    )
    fields = identity.model_dump()
    approval = crud_extension_approval.get(db, account_id=account_id, **fields)
    summary = crud_extension_approval.summary(db, [approval])[0] if approval else None
    pins = [p["content_hash"] for p in summary["pins"]] if summary else []
    rows = db.execute(
        select(
            installation.id,
            installation.workstation_fingerprint,
            installation.content_hash,
            installation.content_hash_status,
            installation.id_hashed,
            installation.last_observation_id,
            installation.version,
            installation.scope,
            installation.source_kind,
            delivery.state,
            delivery.policy_revision_hash,
            delivery.reported_at,
            needs_decision_sql(
                account_id, effective_state_sql(require_evidence=True)
            ).label("waiting"),
        )
        .select_from(installation)
        .outerjoin(models.ExtensionApproval, approval_join())
        .outerjoin(
            delivery,
            and_(
                delivery.account_id == installation.account_id,
                delivery.workstation_fingerprint
                == installation.workstation_fingerprint,
                delivery.agent_kind == installation.agent_kind,
            ),
        )
        .where(matches(installation, account_id, identity), installation.present)
        .order_by(installation.id)
    ).all()
    if installation_digests is not None:
        installation_digests.update(
            {str(row.id): installation_digest(row) for row in rows}
        )
    devices = sorted({r.workstation_fingerprint for r in rows})
    loads = db.execute(
        select(
            func.count(load.id),
            func.min(load.first_loaded_at),
            func.max(load.last_loaded_at),
            func.sum(load.session_count),
            func.count(func.distinct(func.coalesce(load.seat_email, ""))),
            func.max(load.updated_at),
        ).where(
            matches(load, account_id, identity),
            load.last_loaded_at >= datetime.now(UTC) - timedelta(days=90),
        )
    ).one()
    hashes = sorted({r.content_hash for r in rows if r.content_hash})
    content = models.ExtensionContent
    files = [
        dict(row)
        for row in db.execute(
            select(
                content.content_hash,
                content.verification,
                content.stored_count,
                content.entry_count,
                content.withheld_count,
                content.withheld_reason,
                content.redaction_count,
                content.updated_at,
            )
            .where(
                content.account_id == account_id,
                content.extension_kind == identity.extension_kind,
                content.content_hash.in_(hashes + pins),
            )
            .order_by(content.content_hash)
        ).mappings()
    ]
    policy_row = get_policy(db, account_id=account_id, agent_kind=identity.agent_kind)
    policy = (
        EnforcementPolicy.model_validate(policy_row)
        if policy_row
        else EnforcementPolicy()
    )
    effect = explain(
        **fields,
        approval_state="unapproved",
        options=policy.options,
        installed_on=set(devices),
        delivered_current=current or set(),
    )
    latest = (
        db.execute(
            select(
                installation.details,
                installation.last_seen_at,
                installation.content_hash,
                installation.source_kind,
                installation.version,
            )
            .where(matches(installation, account_id, identity), installation.present)
            .order_by(installation.last_seen_at.desc(), installation.id.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )
    revision = approval.revision if approval else 0
    rule = discovery_rule.get(db, account_id)
    scoped_refusal = bool(
        rule
        and rule.enabled
        and rule.mode == "refuse"
        and identity.agent_kind == "claude_code"
        and any(
            row.kind == identity.extension_kind
            for row in discovery_rule.refusals(
                db, account_id, name=identity.extension_id
            )
        )
    )
    return dict(
        **fields,
        revision=revision,
        approval=summary,
        needs_decision=any(r.waiting for r in rows) if rows else not approval,
        hashes=hashes,
        files=files,
        evidence_revision=_digest(
            [
                account_id,
                fields,
                revision,
                pins,
                [tuple(r) for r in rows],
                tuple(loads),
                files,
                policy.revision,
                *([(rule.revision, scoped_refusal)] if rule else []),
            ]
        ),
        decidable=bool(rows or loads[0] or approval)
        and "/" not in identity.extension_id
        and identity.extension_id.strip().casefold()
        not in ("redacted", "unknown", "[redacted]", "")
        and not any(r.id_hashed for r in rows),
        missing_hashes=sum(r.content_hash is None for r in rows),
        verification_reason=(
            "No accepted hashes"
            if summary and summary["content_scope"] == "exact" and not pins
            else "Missing content hash"
            if any(not r.content_hash for r in rows)
            else None
        ),
        capabilities=extension_capabilities(identity.extension_kind, latest["details"])
        if latest
        else [],
        latest=dict(latest) if latest else None,
        failures=sorted(
            {r.workstation_fingerprint for r in rows if r.state == "not_delivered"}
        ),
        failed=len(
            {r.workstation_fingerprint for r in rows if r.state == "not_delivered"}
        ),
        delivered=len(set(devices) & (current or set())),
        devices=devices,
        installations=len(rows),
        policy_revision=policy.revision,
        versions=sorted({r.version for r in rows if r.version}),
        sources=sorted({r.source_kind for r in rows}),
        scopes=sorted({r.scope for r in rows}),
        sessions=loads[3],
        seats=loads[4],
        first_load=loads[1],
        last_load=loads[2],
        delivery_enabled=policy.options.deliver_to_devices,
        scoped_refusal=scoped_refusal,
        runtime=scoped_refusal
        or (
            policy.options.deny_unapproved_at_runtime
            and identity.extension_kind in RUNTIME_KINDS
            and identity.agent_kind == "claude_code"
        ),
        denial=effect.model_dump(),
    )


def apply_review(
    db: Session,
    *,
    account_id: UUID,
    actor_id: UUID,
    identity: ExtensionIdentity,
    decision: ExtensionApprovalUpdate,
    bulk: bool = False,
) -> tuple[ExtensionApprovalSummary, str | None, bool]:
    """Commit only reviewed evidence. The caller owns commit and audit.

    Returns:
        The original receipt, previous state and whether this was a new write.

    Raises:
        PinConflictError: The decision, evidence or request key changed.
        PinStateError: An unreadable or ambiguous scope requires another review.
    """
    if decision.idempotency_key is None:
        raise PinStateError("Review this definition before saving")
    crud_expected_device.lock_account(db, account_id=account_id)
    event = models.ExtensionDecisionEvent
    digest = _digest(
        [
            identity.model_dump(),
            decision.model_dump(
                exclude={"review_id"} if decision.review_id is None else set()
            ),
        ]
    )
    prior = db.scalar(
        select(event).where(
            event.account_id == account_id,
            event.decided_by_user_id == actor_id,
            event.request_key == decision.idempotency_key,
        )
    )
    if prior:
        if prior.request_digest != digest or not prior.receipt:
            raise PinConflictError("This request key belongs to a different decision")
        return (
            ExtensionApprovalSummary.model_validate(prior.receipt["result"]),
            prior.previous_state,
            False,
        )
    routed_hash: str | None = None
    if decision.review_id:
        from . import discovery_review

        routed = discovery_review.require_waiting(
            db,
            account_id,
            actor_id,
            decision.review_id,
            (identity.agent_kind, identity.extension_kind, identity.extension_id),
        )
        if (
            decision.approval_state == "approved"
            and decision.content_scope != "any"
            and (
                decision.remove_pin
                or not routed.facts.get("content_hash")
                or decision.hashes != [routed.facts["content_hash"]]
            )
        ):
            raise PinConflictError("Check the content for this review")
        routed_hash = routed.facts.get("content_hash")
    installations: dict[str, str] = {}
    scope = review(db, account_id, identity, installation_digests=installations)
    if (
        scope["revision"] != decision.expected_revision
        or scope["evidence_revision"] != decision.evidence_revision
    ):
        raise PinConflictError("The decision or evidence changed. Review it again.")
    if not scope["decidable"]:
        raise PinStateError("A named definition or saved decision is required")
    old = scope["approval"]
    before = [p["content_hash"] for p in old["pins"]] if old else []
    wanted = set(decision.hashes or [])
    if decision.remove_pin:
        if (
            not old
            or old["approval_state"] != "approved"
            or decision.remove_pin not in before
            or wanted != set(before) - {decision.remove_pin}
            or len(wanted) != len(decision.hashes or [])
        ):
            raise PinStateError("Check the remaining pins")
    elif not wanted.issubset(scope["hashes"]):
        raise PinStateError("Only current reported hashes can be pinned")
    # What one decision in a batch is about: the versions nobody approved yet,
    # or the current one when it is approved already.
    reported = set(scope["hashes"])
    approved = set(before) if old and old["approval_state"] == "approved" else set()
    subject = (reported - approved) or reported
    if bulk and (
        # A routed review names its one version itself, checked above.
        (len(subject) != 1 and not (routed_hash and wanted == {routed_hash}))
        or not wanted <= subject
        or (
            wanted
            and approved & (reported - wanted)
            and not decision.keep_existing_pins
        )
        or scope["missing_hashes"]
        or decision.remove_pin
        or decision.content_scope == "any"
        or decision.approval_state == "unknown"
        or any(
            f["verification"] != "verified" or f["withheld_count"]
            for f in scope["files"]
            if f["content_hash"] in (wanted or subject)
        )
    ):
        raise PinStateError("Review mixed or unreadable content individually")
    row = crud_extension_approval.set_state(
        db,
        account_id=account_id,
        decided_by_user_id=actor_id,
        **identity.model_dump(),
        payload=decision,
    )
    result = ExtensionApprovalSummary.model_validate(
        {**crud_extension_approval.summary(db, [row])[0], "previous_hashes": before}
    )
    change = db.execute(
        select(event).where(
            matches(event, account_id, identity),
            event.revision == row.revision,
            event.action == "state_changed",
        )
    ).scalar_one()
    # Keep actor ids for the audit. Resolve display labels at read time.
    for pin in result.pins:
        pin.pinned_by = None
    change.request_key = decision.idempotency_key
    change.request_digest = digest
    change.receipt = {
        "result": result.model_dump(mode="json"),
        "devices": scope["devices"],
        "installations": installations,
        "evidence_revision": scope["evidence_revision"],
    }
    db.flush()
    return result, change.previous_state, True
