"""Discovery progress, device summaries and pending setup for the new console."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.api.endpoints import extension_policy
from preloop.api.endpoints.agent_enrollment import _no_cache
from preloop.api.endpoints.discovery_rules import _frame
from preloop.models import models
from preloop.models.crud import (
    crud_claude_org_device,
    discovery_progress,
    discovery_rule,
    pending_setup,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.agent_discovery import HEX_SHA256_PATTERN
from preloop.schemas.discovery_progress import (
    Destination,
    PendingKeyChange,
    ProgressQuery,
)
from preloop.services.discovery_coverage import (
    FleetCoverage,
    fleet_coverage,
    runner_presence,
)
from preloop.services.member_scope import ensure_can_manage_agent
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter(prefix="/agents", tags=["Discovery"], dependencies=[Depends(_frame)])


def _read(
    db: Session, user: models.User, account: models.Account, q: ProgressQuery
) -> dict[str, Any]:
    """Recheck visibility on every read, including warmed links and counts."""
    ensure_permission_in_oss(db, user, "view_agents")
    if user.account_id != account.id or not discovery_rule.eligible(
        db, user, "view_agents"
    ):
        raise HTTPException(403, "Discovery is unavailable.")
    if q.decision_key and not (q.count and q.installation_id):
        raise HTTPException(
            422, "Select a reviewed installation and request its count."
        )
    roster = discovery_rule.can_view_roster(db, user)
    # Runner presence follows the runner list's own permission; findings follow
    # the fleet's. Either filter without it is refused, never read as empty.
    runners = (
        runner_presence(db, user)
        if discovery_rule.eligible(db, user, "view_flows")
        else None
    )
    findings = roster
    if (q.runner and runners is None) or (q.findings and not findings):
        raise HTTPException(403, "This filter is unavailable.")
    fleet = fleet_coverage(db, user) if roster else FleetCoverage()
    roster = roster and not fleet.unavailable
    if not roster and q.scope != "all":
        raise HTTPException(
            503 if fleet.unavailable else 403, "Device roster unavailable."
        )
    now = datetime.now(UTC)
    since = now - timedelta(days=discovery_progress.WINDOW_DAYS)
    if q.since:
        if q.since > now:
            raise HTTPException(422, "Choose a start time in the past.")
        since = max(since, q.since)
    policy = extension_policy._policy(db, account)
    hashes = (
        extension_policy._current_hashes(db, account, policy)
        if policy.options.deliver_to_devices
        else {}
    )
    blocked = (
        crud_claude_org_device.verified_block_fingerprints(db, account_id=account.id)
        if hashes
        else set()
    )
    try:
        result = discovery_progress.progress(
            db,
            user,
            roster=roster,
            hashes=hashes,
            blocked=blocked,
            channels=fleet.channels,
            since=since,
            q=q,
            runner_state=runners.state if runners else None,
            runner_offline=runners.with_offline if runners else None,
            findings=findings,
        )
    except LookupError as exc:
        raise HTTPException(404, "Installation not found.") from exc
    except ValueError as exc:
        raise HTTPException(400, "Invalid discovery cursor.") from exc
    result.update(
        window_start=since,
        window_end=now,
        revision=policy.revision,
        roster_unavailable=fleet.unavailable,
    )
    if q.count:
        result.update(
            roster_source=fleet.source if result["expected"] is not None else None,
            unlinked=fleet.unlinked,
        )
    for row in result.get("items", []):
        row["fleet_key"] = fleet.keys.get(row["fingerprint"])
    return result


@router.get("/discovery-progress")
@require_permission("view_agents")
def read_discovery_progress(
    query: Annotated[ProgressQuery, Query()],
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Compare machine inventory and managed settings without inferring use."""
    return _read(db, current_user, account, query)


@router.get("/discovery-devices/{fingerprint}/summary")
@require_permission("view_agents")
def discovery_device_summary(
    fingerprint: Annotated[str, Path(pattern=HEX_SHA256_PATTERN)],
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Resolve a visible fingerprint without exposing credential or file metadata."""
    page = _read(db, current_user, account, ProgressQuery(fingerprint=[fingerprint]))
    if not page["items"]:
        raise HTTPException(404, "Device not found.")
    return dict(
        page["items"][0],
        window_start=page["window_start"],
        window_end=page["window_end"],
        policy_revision=page["revision"],
        roster_unavailable=page["roster_unavailable"],
    )


SETUP = "/{agent_id}/enrollments/{enrollment_id}/setup"


def _setup(
    db: Session,
    user: models.User,
    agent_id: UUID,
    enrollment_id: UUID,
    destination: Destination,
    *,
    lock: bool,
) -> pending_setup.PendingSetup:
    """Check current management authority, including ownership under the lock."""
    ensure_permission_in_oss(db, user, "manage_own_agents")
    ensure_can_manage_agent(db, user, str(agent_id))
    try:
        setup = pending_setup.read(
            db, user, agent_id, enrollment_id, destination, lock=lock
        )
    except LookupError as exc:
        raise HTTPException(404, "Setup not found.") from exc
    except ValueError as exc:
        raise HTTPException(
            409,
            "Check this pending setup again.",
            headers={"Cache-Control": "no-store"},
        ) from exc
    if not discovery_rule.eligible(db, user, "manage_own_agents"):
        raise HTTPException(403, "Cannot manage this setup.")
    ensure_can_manage_agent(db, user, str(agent_id))
    return setup


@router.get(SETUP)
@require_permission("manage_own_agents")
def pending_setup_preflight(
    agent_id: UUID,
    enrollment_id: UUID,
    response: Response,
    destination: Destination = "unknown",
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Preview local writability or explicit manual paste before issuing a key."""
    _no_cache(response)
    return _setup(
        db, current_user, agent_id, enrollment_id, destination, lock=False
    ).preview


@router.post(SETUP)
@require_permission("manage_own_agents")
def change_pending_key(
    agent_id: UUID,
    enrollment_id: UUID,
    payload: PendingKeyChange,
    response: Response,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Cancel or issue once. A lost reply requires another scoped preview."""
    _no_cache(response)
    try:
        setup = _setup(
            db, current_user, agent_id, enrollment_id, payload.destination, lock=True
        )
        result = pending_setup.apply(
            db,
            current_user,
            setup,
            action=payload.action,
            preview=payload.preview,
            credential_id=payload.credential_id,
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            409,
            "Check this pending setup again.",
            headers={"Cache-Control": "no-store"},
        ) from exc
    except Exception:
        db.rollback()
        raise
    response.status_code = 200 if payload.action == "cancel" else 201
    return result


@router.get("/discovery-setup")
@require_permission("manage_own_agents")
def discovery_setup(
    source: Literal["cli", "organization", "mdm"],
    response: Response,
    destination: Destination = "unknown",
    connection_id: UUID | None = None,
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Preview discovery independently from local application enrollment."""
    from preloop.api.auth.router import _is_account_admin
    from preloop.api.endpoints.agent_discovery import (
        _runner_discovery_policy,
        inventory_collection_enabled,
    )

    _no_cache(response)
    ensure_permission_in_oss(db, current_user, "manage_own_agents")
    if account.id != current_user.account_id or not discovery_rule.eligible(
        db, current_user, "manage_own_agents"
    ):
        raise HTTPException(403, "Cannot start discovery.")
    if source != "cli" and not discovery_rule.eligible(db, current_user):
        raise HTTPException(403, "Cannot manage this rollout.")
    if connection_id and source != "organization":
        raise HTTPException(422, "Choose an organization rollout.")
    info: dict[str, Any] = dict(
        source=source,
        destination=destination,
        inventory=inventory_collection_enabled(account),
        automatic_reporting=_runner_discovery_policy(account).model_dump(),
        manual_fallback=destination == "read_only",
        managed_handoff=destination == "locked",
        changes_routing=False,
        changes_telemetry=False,
        collect_content=False,
        can_report=discovery_rule.eligible(db, current_user, "report_discovery"),
        issues_key=False,
    )
    if source == "organization":
        if not _is_account_admin(db, current_user):
            raise HTTPException(403, "Account administrator required.")
        info["connections"] = "/api/v1/account/claude-org-connections"
        if connection_id:
            org = discovery_progress.organization_setup(db, account.id, connection_id)
            if org is None:
                raise HTTPException(404, "Organization not found.")
            info["organization"] = org
    elif source == "cli":
        info["command"] = "preloop agents discover --report --no-extension-content"
    else:
        info["handoff"] = "device_management"
    return info
