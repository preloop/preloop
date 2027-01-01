"""Installed extensions, account-wide approvals and their content pins."""

import hashlib
import logging
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.api.endpoints.extension_policy import _delivered_current, _policy
from preloop.models import models
from preloop.models.crud import (
    crud_discovered_extension,
    crud_extension_approval,
    crud_extension_decision_event,
    crud_extension_load_evidence,
    extension_directory,
    extension_review,
)
from preloop.models.crud.extension_approval import (
    PinConflictError,
    PinStateError,
    decode_cursor,
    encode_cursor,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.agent_discovery import AGENT_KIND_PATTERN, HEX_SHA256_PATTERN
from preloop.schemas.discovered_extension import (
    IDENTIFIER_PATTERN,
    BulkExtensionApproval,
    CurrentContent,
    CurrentContentList,
    DeviceExtensionCountList,
    DiscoveredExtensionList,
    EffectiveState,
    ExtensionApprovalList,
    ExtensionApprovalSummary,
    ExtensionApprovalUpdate,
    ExtensionDecisionList,
    ExtensionDirectoryQuery,
    ExtensionIdentity,
    ExtensionKind,
    ExtensionPinCreate,
    ExtensionPinSummary,
    ExtensionPolicyEntry,
    ExtensionPolicyFile,
    ExtensionReportIdentity,
    ExtensionStateCounts,
    ExtensionVerdict,
    ReviewedBulk,
    SourceKind,
)
from preloop.schemas.extension_capabilities import CapabilityKey
from preloop.services.fleet_findings import evaluate_fleet_findings
from preloop.utils.audit import decision_actor, log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/agents/discovery-extensions/directory")
@require_permission("view_agents")
def extension_directory_page(
    request: Request,
    response: Response,
    filters: Annotated[ExtensionDirectoryQuery, Query()],
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Page authorized summaries or count them independently of the cursor."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    if filters.person_id:
        ensure_permission_in_oss(db, current_user, "view_users")
    if account.id != current_user.account_id:
        raise HTTPException(403, "Account changed")
    try:
        current: set[str] = set()
        if (
            not filters.count
            and filters.view in ("installations", "review")
            and filters.agent_kind == "claude_code"
        ):
            _, current = _delivered_current(db, account, _policy(db, account))
        if filters.view == "review":
            key = ExtensionReportIdentity.model_validate(
                filters.model_dump(
                    include={"agent_kind", "extension_kind", "extension_id"}
                )
            )
            if filters.review_id:
                from preloop.api.endpoints.discovery_rules import _frame, operator_id
                from preloop.models.crud import discovery_review

                _frame(current_user, operator_id(request, response, current_user), db)
                routed = discovery_review.require_waiting(
                    db,
                    account.id,
                    current_user.id,
                    filters.review_id,
                    (key.agent_kind, key.extension_kind, key.extension_id),
                )
                if routed.facts.get("content_hash") != filters.content_hash:
                    raise PinConflictError("Check the content for this review")
            result = extension_review.review(db, account.id, key, current=current)
            return {
                **result,
                "account": account.organization_name
                or extension_policy_account_ref(account.id),
            }
        return extension_directory.directory(db, current_user, filters, current)
    except PinConflictError as exc:
        raise HTTPException(409, "This discovery changed. Refresh Inbox.") from exc
    except PermissionError as exc:
        raise HTTPException(403, "This agent is unavailable") from exc
    except ValueError as exc:
        raise HTTPException(422, "Invalid identity or cursor") from exc


@router.get("/agents/discovery-extensions/count")
@require_permission("view_agents")
def count_extensions(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, int]:
    """Return the account inventory count for the Agents page entry point."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    return {
        "count": crud_discovered_extension.count_for_account(db, account_id=account.id)
    }


@router.get(
    "/agents/discovery-extensions/state-counts", response_model=ExtensionStateCounts
)
@require_permission("view_agents")
def count_extensions_by_state(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ExtensionStateCounts:
    """Count present extension identities by their account decision."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    return ExtensionStateCounts.model_validate(
        crud_discovered_extension.count_by_decision(db, account_id=account.id)
    )


@router.get(
    "/agents/discovery-extensions/device-counts",
    response_model=DeviceExtensionCountList,
)
@require_permission("view_agents")
def count_extensions_by_device(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DeviceExtensionCountList:
    """Count each device's present extensions by verdict, in one query.

    Backs the Device fleet list, which shows every device's summary without
    one inventory request per device.
    """
    ensure_permission_in_oss(db, current_user, "view_agents")
    return DeviceExtensionCountList.model_validate(
        {"items": crud_discovered_extension.device_counts(db, account_id=account.id)}
    )


@router.get("/agents/extension-decisions", response_model=ExtensionDecisionList)
@require_permission("view_agents")
def list_extension_decisions(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    limit: int = Query(default=50, ge=1, le=500),
    agent_kind: str | None = Query(default=None, pattern=AGENT_KIND_PATTERN),
    extension_kind: ExtensionKind | None = None,
    extension_id: str | None = Query(default=None, pattern=IDENTIFIER_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ExtensionDecisionList:
    """Return recent approve, unapprove and pin changes, newest first.

    With ``agent_kind``, ``extension_kind`` and ``extension_id`` together the
    list is one extension's history; any one of them alone is rejected.
    """
    ensure_permission_in_oss(db, current_user, "view_agents")
    parts = (agent_kind, extension_kind, extension_id)
    if any(parts) and not all(parts):
        raise HTTPException(
            status_code=422,
            detail="agent_kind, extension_kind and extension_id go together",
        )
    identity = (
        (str(agent_kind), str(extension_kind), str(extension_id))
        if all(parts)
        else None
    )
    return ExtensionDecisionList.model_validate(
        {
            "items": crud_extension_decision_event.list_recent(
                db, account_id=account.id, limit=limit, identity=identity
            )
        }
    )


def _audit_decision(
    db: Session,
    user: models.User,
    action: str,
    identity: dict[str, Any],
    old_state: str | None,
    new_value: dict[str, Any],
) -> None:
    """Write an ``extension_approval`` audit row; a failure never fails the call."""
    try:
        log_config_change(
            db,
            user=user,
            config_type="extension_approval",
            action=action,
            old_value={**identity, "approval_state": old_state},
            new_value={
                **identity,
                **new_value,
                "decided_by": decision_actor(user),
            },
        )
    except Exception as exc:
        logger.warning(
            "Extension decision audit row was not written: %s", type(exc).__name__
        )


#: Prefix of a cursor into the telemetry-only rows; never valid base64.
EVIDENCE_CURSOR_PREFIX = "ev."


def _evidence_cursor(row: dict[str, Any] | None) -> str:
    """Cursor to the telemetry-only rows after ``row``, or to their start."""
    if row is None:
        return EVIDENCE_CURSOR_PREFIX
    return EVIDENCE_CURSOR_PREFIX + encode_cursor(
        [row["extension_kind"], row["extension_id"], row["agent_kind"]]
    )


def _decode_evidence_cursor(cursor: str) -> tuple[str, str, str] | None:
    """Keyset of an evidence cursor; ``None`` for the start. Raises ValueError."""
    payload = cursor[len(EVIDENCE_CURSOR_PREFIX) :]
    if not payload:
        return None
    values = decode_cursor(payload, 3, max_value_length=300)
    assert values is not None
    return values[0], values[1], values[2]


def _with_load_evidence(
    db: Session,
    account_id: UUID,
    items: list[dict[str, Any]],
    next_cursor: str | None,
    *,
    evidence_only: bool,
    evidence_after: tuple[str, str, str] | None,
    limit: int,
    agent_kind: str | None,
    extension_kind: str | None,
    extension_id: str | None,
    q: str | None,
    state: str | None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Add telemetry ``loaded`` to each item and, when asked, evidence-only rows.

    ``loaded`` stays null when the account has no evidence at all, and is
    ``{"seats": 0, "last_loaded_at": null}`` for an extension without any.
    Evidence-only rows follow the last device page, fill what is left of
    ``limit``, and continue through an evidence cursor.

    Returns:
        Items and the next cursor.
    """
    if not crud_extension_load_evidence.has_any(db, account_id=account_id):
        return items, next_cursor
    keys = [
        (row["agent_kind"], row["extension_kind"], row["extension_id"]) for row in items
    ]
    loaded = crud_extension_load_evidence.loaded_by_key(
        db, account_id=account_id, keys=keys
    )
    empty = {"seats": 0, "last_loaded_at": None}
    out = [
        {**row, "loaded": loaded.get(key, empty)}
        for row, key in zip(items, keys, strict=False)
    ]
    if not evidence_only or next_cursor is not None:
        return out, next_cursor
    budget = limit - len(out)
    rows = crud_extension_load_evidence.evidence_only(
        db,
        account_id=account_id,
        agent_kind=agent_kind,
        extension_kind=extension_kind,
        extension_id=extension_id,
        q=q,
        state=state,
        after=evidence_after,
        limit=max(budget, 0) + 1,
    )
    if len(rows) > budget:
        # A full device page leaves no budget: point at the start.
        rows = rows[:budget]
        next_cursor = _evidence_cursor(rows[-1] if rows else None)
    for row in rows:
        out.append(
            {
                "agent_kind": row["agent_kind"],
                "extension_kind": row["extension_kind"],
                "extension_id": row["extension_id"],
                "device_count": 0,
                "versions": row["versions"],
                "source_kinds": [],
                "approval_state": row["approval_state"],
                "effective_state": row["approval_state"],
                "first_seen_at": row["first_loaded_at"],
                "last_seen_at": row["last_loaded_at"],
                "loaded": {
                    "seats": row["seats"],
                    "last_loaded_at": row["last_loaded_at"],
                },
                "evidence_only": True,
            }
        )
    return out, next_cursor


@router.get("/agents/discovery-extensions", response_model=DiscoveredExtensionList)
@require_permission("view_agents")
def list_extensions(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    fingerprint: str | None = Query(default=None, pattern=HEX_SHA256_PATTERN),
    agent_kind: str | None = Query(default=None, pattern=AGENT_KIND_PATTERN),
    state: EffectiveState | None = None,
    source_kind: SourceKind | None = None,
    group: Literal["extension"] | None = None,
    q: str | None = Query(default=None, max_length=300),
    extension_kind: ExtensionKind | None = None,
    extension_id: str | None = Query(default=None, pattern=IDENTIFIER_PATTERN),
    capability: CapabilityKey | None = None,
    person_id: UUID | None = None,
    verdict: ExtensionVerdict | None = Query(
        default=None,
        description=(
            "Filter by verdict. Without a discovery rule, needs_decision excludes "
            "initial inventory unless an approval no longer matches. Use state for "
            "the full compliance inventory."
        ),
    ),
    approval_mode: Literal["legacy_any_version"] | None = Query(
        default=None,
        description="Only extensions approved by name before Approve pinned content",
    ),
    limit: int = Query(default=50, ge=1, le=500),
    cursor: str | None = Query(default=None, max_length=8192),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DiscoveredExtensionList:
    """List present extensions with their account decisions, unknown by default.

    Every item carries ``loaded``: seats whose Claude Code telemetry reported
    loading it in the last 90 days, null when the account has no telemetry
    evidence at all. The account view (``group=extension``) also lists,
    after its device rows and through the same cursor, extensions seen only
    in telemetry (``evidence_only``).
    """
    ensure_permission_in_oss(db, current_user, "view_agents")
    # Extensions only telemetry has seen have no device, source, capability
    # or reporter, so they join the account view only when no such filter
    # is set, after its last device page.
    evidence_view = (
        group == "extension"
        and fingerprint is None
        and source_kind is None
        and capability is None
        and person_id is None
        and approval_mode is None
        and verdict is None
    )
    evidence_after: tuple[str, str, str] | None = None
    items: list[dict[str, Any]]
    next_cursor: str | None
    try:
        if cursor is not None and cursor.startswith(EVIDENCE_CURSOR_PREFIX):
            if not evidence_view:
                raise ValueError("Invalid cursor")
            evidence_after = _decode_evidence_cursor(cursor)
            items, next_cursor = [], None
        else:
            items, next_cursor = crud_discovered_extension.list_for_account(
                db,
                account_id=account.id,
                fingerprint=fingerprint,
                agent_kind=agent_kind,
                state=state,
                source_kind=source_kind,
                group=group,
                q=q,
                extension_kind=extension_kind,
                extension_id=extension_id,
                capability=capability,
                person_id=person_id,
                approval_mode=approval_mode,
                verdict=verdict,
                limit=limit,
                cursor=cursor,
            )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid cursor") from exc
    items, next_cursor = _with_load_evidence(
        db,
        account.id,
        items,
        next_cursor,
        evidence_only=evidence_view,
        evidence_after=evidence_after,
        limit=limit,
        agent_kind=agent_kind,
        extension_kind=extension_kind,
        extension_id=extension_id,
        q=q,
        state=state,
    )
    coverage = crud_discovered_extension.coverage(
        db, account_id=account.id, fingerprint=fingerprint
    )
    return DiscoveredExtensionList.model_validate(
        {
            "items": items,
            "next_cursor": next_cursor,
            "completeness": crud_discovered_extension.coverage_completeness(coverage),
            "coverage": coverage,
        }
    )


@router.get("/agents/extension-approvals", response_model=ExtensionApprovalList)
@require_permission("view_agents")
def list_approvals(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    limit: int = Query(default=50, ge=1, le=500),
    cursor: str | None = Query(default=None, max_length=1024),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ExtensionApprovalList:
    """List durable decisions, including extensions no longer installed."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    try:
        rows, next_cursor = crud_extension_approval.list(
            db, account_id=account.id, limit=limit, cursor=cursor
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid cursor") from exc
    return ExtensionApprovalList(
        items=[
            ExtensionApprovalSummary.model_validate(item)
            for item in crud_extension_approval.summary(db, rows)
        ],
        next_cursor=next_cursor,
    )


def extension_policy_account_ref(account_id: UUID) -> str:
    """Hash the canonical account id; the file keeps only the first 16 hex digits."""
    return hashlib.sha256(str(account_id).encode("utf-8")).hexdigest()[:16]


@router.get(
    "/agents/extension-approvals/export",
    response_model=ExtensionPolicyFile,
    response_model_exclude_unset=True,
    response_model_by_alias=True,
)
@require_permission("view_agents")
def export_approvals(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    content_scope: bool = Query(
        default=False,
        description=(
            "Add each entry's content_scope. Off by default: CLIs before this "
            "field reject unknown fields."
        ),
    ),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ExtensionPolicyFile:
    """Download every account decision as an offline policy file.

    ``content_hashes`` lists that approval's pinned hashes, oldest first.
    An approval with no pins exports an empty list. With ``content_scope``
    each entry also says whether it covers exact content (``exact``), any
    version (``any``), or is a name approval from before pinning (null).
    The file has no notes, user ids, credentials, or device data.
    """
    ensure_permission_in_oss(db, current_user, "view_agents")
    rows = crud_extension_approval.list_all(db, account_id=account.id)
    pins = crud_extension_approval.pins_for(db, approval_ids=[row.id for row in rows])
    return ExtensionPolicyFile(
        schema="preloop.extension-policy.v1",
        account_ref=extension_policy_account_ref(account.id),
        generated_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        entries=[
            ExtensionPolicyEntry.model_validate(
                {
                    "agent_kind": row.agent_kind,
                    "extension_kind": row.extension_kind,
                    "extension_id": row.extension_id,
                    "approval_state": row.approval_state,
                    "version_constraint": row.version_constraint,
                    "content_hashes": [
                        pin["content_hash"] for pin in pins.get(row.id, [])
                    ],
                    **({"content_scope": row.content_scope} if content_scope else {}),
                }
            )
            for row in rows
        ],
    )


@router.get(
    "/agents/extension-approvals/{agent_kind}/{extension_kind}/{extension_id}",
    response_model=ExtensionApprovalSummary,
    responses={404: {"description": "Extension approval not found"}},
)
@require_permission("view_agents")
def get_approval(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    agent_kind: str = Path(pattern=AGENT_KIND_PATTERN),
    extension_kind: ExtensionKind = Path(),
    extension_id: str = Path(pattern=IDENTIFIER_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ExtensionApprovalSummary:
    """Read one account decision without traversing unrelated approvals."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    if len(extension_id.encode()) > 128:
        raise HTTPException(
            status_code=422, detail="Extension identifier exceeds 128 bytes"
        )
    row = crud_extension_approval.get(
        db,
        account_id=account.id,
        agent_kind=agent_kind,
        extension_kind=extension_kind,
        extension_id=extension_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Extension approval not found")
    return ExtensionApprovalSummary.model_validate(
        crud_extension_approval.summary(db, [row])[0]
    )


@router.get(
    "/agents/extension-approvals/{agent_kind}/{extension_kind}/{extension_id}"
    "/current-hashes"
)
@require_permission("view_agents")
def current_hashes(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    agent_kind: str = Path(pattern=AGENT_KIND_PATTERN),
    extension_kind: ExtensionKind = Path(),
    extension_id: str = Path(pattern=IDENTIFIER_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> CurrentContentList:
    """List what an Approve would pin right now, for the dialog."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    if len(extension_id.encode()) > 128:
        raise HTTPException(
            status_code=422, detail="Extension identifier exceeds 128 bytes"
        )
    probe = models.ExtensionApproval(
        account_id=account.id,
        agent_kind=agent_kind,
        extension_kind=extension_kind,
        extension_id=extension_id,
    )
    hashes = crud_extension_approval.current_hashes(db, approval=probe)
    return CurrentContentList(
        content_hashes=hashes,
        contents=[
            CurrentContent(**content)
            for content in crud_extension_approval.current_contents(
                db, approval=probe, hashes=hashes
            )
        ],
    )


@router.post("/agents/extension-approvals/bulk")
@require_permission("manage_agents")
def bulk_set_approvals(
    request: Request,
    response: Response,
    payload: BulkExtensionApproval | ReviewedBulk,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Apply account-wide name decisions and evaluate findings once after commit."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    if isinstance(payload, ReviewedBulk):
        if any(i.decision.review_id for i in payload.decisions):
            from preloop.api.endpoints.discovery_rules import _frame, operator_id

            _frame(current_user, operator_id(request, response, current_user), db)
        results = []
        changed = []
        if current_user.account_id != account.id:
            raise HTTPException(403, "Account changed")
        for reviewed in payload.decisions:
            key = ExtensionIdentity.model_validate(
                reviewed.model_dump(exclude={"decision"})
            )
            try:
                with db.begin_nested():
                    result, previous, saved = extension_review.apply_review(
                        db,
                        account_id=account.id,
                        actor_id=current_user.id,
                        identity=key,
                        decision=reviewed.decision,
                        bulk=True,
                    )
                results.append(dict(**key.model_dump(), status="saved", result=result))
                if saved:
                    changed.append((key, previous, result))
            except (PinConflictError, PinStateError) as exc:
                results.append(
                    dict(
                        **key.model_dump(),
                        status="conflicted"
                        if isinstance(exc, PinConflictError)
                        else "skipped",
                        reason=str(exc),
                    )
                )
        db.commit()
        for key, previous, result in changed:
            _audit_decision(
                db,
                current_user,
                "updated",
                key.model_dump(),
                previous,
                {
                    "approval_state": result.approval_state,
                    "revision": result.revision,
                    "content_hashes": [p.content_hash for p in result.pins],
                },
            )
        if changed:
            evaluate_fleet_findings(db, account_id=account.id)
        return {"count": len(changed), "items": results}
    try:
        applied = crud_extension_approval.set_bulk_state(
            db,
            account_id=account.id,
            decided_by_user_id=current_user.id,
            payload=payload,
        )
    except (PinConflictError, PinStateError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    for item, previous_state in applied.items():
        _audit_decision(
            db,
            current_user,
            "updated",
            item.model_dump(),
            previous_state,
            {"approval_state": payload.approval_state},
        )
    if applied:
        evaluate_fleet_findings(db, account_id=account.id)
    return {"count": len(applied)}


@router.put(
    "/agents/extension-approvals/{agent_kind}/{extension_kind}/{extension_id}",
    response_model=ExtensionApprovalSummary,
)
@require_permission("manage_agents")
def set_approval(
    request: Request,
    response: Response,
    payload: ExtensionApprovalUpdate,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    agent_kind: str = Path(pattern=AGENT_KIND_PATTERN),
    extension_kind: ExtensionKind = Path(),
    extension_id: str = Path(pattern=IDENTIFIER_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ExtensionApprovalSummary:
    """Replace an account decision without modifying anything on the device."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    if len(extension_id.encode()) > 128:
        raise HTTPException(
            status_code=422, detail="Extension identifier exceeds 128 bytes"
        )
    identity = {
        "agent_kind": agent_kind,
        "extension_kind": extension_kind,
        "extension_id": extension_id,
    }
    if payload.idempotency_key is not None:
        if payload.review_id:
            from preloop.api.endpoints.discovery_rules import _frame, operator_id

            _frame(current_user, operator_id(request, response, current_user), db)
        if current_user.account_id != account.id:
            raise HTTPException(403, "Account changed")
        try:
            result, old_state, saved = extension_review.apply_review(
                db,
                account_id=account.id,
                actor_id=current_user.id,
                identity=ExtensionIdentity.model_validate(identity),
                decision=payload,
            )
        except (PinConflictError, PinStateError) as exc:
            db.rollback()
            raise HTTPException(
                409 if isinstance(exc, PinConflictError) else 422, str(exc)
            ) from exc
        db.commit()
        if saved:
            _audit_decision(
                db,
                current_user,
                "updated",
                identity,
                old_state,
                {
                    "approval_state": result.approval_state,
                    "revision": result.revision,
                    "note": payload.note,
                    "content_scope": result.content_scope,
                    "version_constraint": result.version_constraint,
                    "content_hashes": [p.content_hash for p in result.pins],
                },
            )
            evaluate_fleet_findings(db, account_id=account.id)
        return result
    existing = crud_extension_approval.get(db, account_id=account.id, **identity)
    old_state = existing.approval_state if existing is not None else None
    try:
        row = crud_extension_approval.set_state(
            db,
            account_id=account.id,
            agent_kind=agent_kind,
            extension_kind=extension_kind,
            extension_id=extension_id,
            decided_by_user_id=current_user.id,
            payload=payload,
        )
    except (PinConflictError, PinStateError) as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    result = ExtensionApprovalSummary.model_validate(
        crud_extension_approval.summary(db, [row])[0]
    )
    db.commit()
    _audit_decision(
        db,
        current_user,
        "updated",
        identity,
        old_state,
        {
            "approval_state": payload.approval_state,
            "version_constraint": payload.version_constraint,
            "note": payload.note,
            "content_scope": result.content_scope,
            "content_hashes": [pin.content_hash for pin in result.pins],
        },
    )
    evaluate_fleet_findings(db, account_id=account.id)
    return result


def _identity(approval: models.ExtensionApproval) -> dict[str, Any]:
    """The natural key of an approval, for audit rows."""
    return {
        "agent_kind": approval.agent_kind,
        "extension_kind": approval.extension_kind,
        "extension_id": approval.extension_id,
    }


def _approval_or_404(
    db: Session,
    account: models.Account,
    agent_kind: str,
    extension_kind: str,
    extension_id: str,
) -> models.ExtensionApproval:
    """Resolve an approval inside the caller's account or raise 404."""
    if len(extension_id.encode()) > 128:
        raise HTTPException(
            status_code=422, detail="Extension identifier exceeds 128 bytes"
        )
    row = crud_extension_approval.get(
        db,
        account_id=account.id,
        agent_kind=agent_kind,
        extension_kind=extension_kind,
        extension_id=extension_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Extension approval not found")
    return row


@router.post(
    "/agents/extension-approvals/{agent_kind}/{extension_kind}/{extension_id}/pins",
    response_model=ExtensionPinSummary,
    status_code=201,
    responses={
        404: {"description": "Extension approval not found"},
        409: {"description": "Hash already pinned or pin limit reached"},
        422: {"description": "Approval is not approved or hash is malformed"},
    },
)
@require_permission("manage_agents")
def add_pin(
    payload: ExtensionPinCreate,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    agent_kind: str = Path(pattern=AGENT_KIND_PATTERN),
    extension_kind: ExtensionKind = Path(),
    extension_id: str = Path(pattern=IDENTIFIER_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ExtensionPinSummary:
    """Approve one exact content hash under an approved extension."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    approval = _approval_or_404(db, account, agent_kind, extension_kind, extension_id)
    try:
        pin = crud_extension_approval.add_pin(
            db, approval=approval, pin=payload, pinned_by_user_id=current_user.id
        )
    except PinStateError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PinConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    pins = crud_extension_approval.pins_for(db, approval_ids=[approval.id])
    result = ExtensionPinSummary.model_validate(
        next(item for item in pins[approval.id] if item["id"] == pin.id)
    )
    db.commit()
    _audit_decision(
        db,
        current_user,
        "pin_added",
        _identity(approval),
        approval.approval_state,
        {"approval_state": approval.approval_state, "content_hash": pin.content_hash},
    )
    evaluate_fleet_findings(db, account_id=account.id)
    return result


@router.delete(
    "/agents/extension-approvals/{agent_kind}/{extension_kind}/{extension_id}"
    "/pins/{pin_id}",
    status_code=204,
    responses={404: {"description": "Pin not found under this approval"}},
)
@require_permission("manage_agents")
def delete_pin(
    pin_id: UUID,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    agent_kind: str = Path(pattern=AGENT_KIND_PATTERN),
    extension_kind: ExtensionKind = Path(),
    extension_id: str = Path(pattern=IDENTIFIER_PATTERN),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Unpin a hash; an exact approval with no pins approves no content yet."""
    ensure_permission_in_oss(db, current_user, "manage_agents")
    approval = _approval_or_404(db, account, agent_kind, extension_kind, extension_id)
    if not crud_extension_approval.delete_pin(
        db, approval=approval, pin_id=pin_id, removed_by_user_id=current_user.id
    ):
        raise HTTPException(status_code=404, detail="Pin not found")
    db.commit()
    _audit_decision(
        db,
        current_user,
        "pin_removed",
        _identity(approval),
        approval.approval_state,
        {"approval_state": approval.approval_state, "pin_id": str(pin_id)},
    )
    evaluate_fleet_findings(db, account_id=account.id)
