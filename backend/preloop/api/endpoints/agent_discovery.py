"""Opt-in agent discovery reporting.

``preloop agents discover --report`` (or ``PRELOOP_DISCOVERY_REPORT=1``)
fetches the account's discovery salt, keys a workstation fingerprint and
per-agent config path hashes with it, and posts the result here. Reports may
include the hostname and OS username for default agent names. Turning off
inventory collection clears these reported naming details. Machine IDs and
clear configuration paths are omitted. New candidates fire
``agent.discovered``. Repeat reports refresh last seen and enrollment status.

Reporting needs ``report_discovery``. That permission is meant to be held by
a device-scoped API key (scopes ``["report_discovery"]``) which can reach
nothing but the two reporting routes, so an MDM job can run the report
without a token that could do anything else in the account.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.auth.key_scopes import DISCOVERY_REPORT_SCOPE
from preloop.api.common import get_account_for_user
from preloop.api.endpoints.connected_mcp_clients import directory_router
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_account_discovery_salt,
    crud_audit_log,
    crud_claude_org_connection,
    crud_claude_org_device,
    crud_discovered_agent_candidate,
    crud_discovered_extension,
    crud_discovery_device,
    crud_discovery_observation,
    crud_flow_runner,
    crud_user,
)
from preloop.models.crud.discovered_agent_candidate import (
    CANDIDATE_RETENTION_DAYS,
    ReportedCandidate,
)
from preloop.models.crud.discovery_observation import ObservationConflictError
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import resolve_runner_policy
from preloop.plugins.base import get_plugin_manager
from preloop.schemas.agent_discovery import (
    DiscoveredAgentCandidateList,
    DiscoveredAgentCandidateSummary,
    DiscoveredAgentCandidateUpdate,
    DiscoveryReportRequest,
    DiscoveryReportResponse,
    DiscoverySaltResponse,
    ExtensionInventorySettings,
)
from preloop.services import extension_content
from preloop.services.event_webhooks.emitters import emit_agent_discovered
from preloop.services.fleet_findings import evaluate_fleet_findings
from preloop.services.member_scope import ensure_can_manage_candidate
from preloop.services.runner_service import (
    hash_runner_token,
    is_inventory_only_runner,
)
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

logger = logging.getLogger(__name__)

router = APIRouter()
router.include_router(directory_router)
runner_router = APIRouter()

REPORT_PERMISSION = "report_discovery"
INVENTORY_SETTINGS_KEY = "extension_inventory"
INVENTORY_DISABLED = "extension_inventory_disabled"


def inventory_collection_enabled(account: models.Account) -> bool:
    """Read the account setting, with collection on for existing accounts."""
    return (account.meta_data or {}).get(INVENTORY_SETTINGS_KEY) is not False


def lock_inventory_collection(db: Session, account_id: UUID) -> models.Account:
    """Serialize inventory writes with changes to the account switch."""
    account = crud_account.lock_for_update(db, account_id=account_id)
    if not inventory_collection_enabled(account):
        raise HTTPException(
            status_code=403,
            detail={
                "code": INVENTORY_DISABLED,
                "message": "This account does not collect extension inventory.",
            },
        )
    return account


def _require_report_access(db: Session, current_user: Any) -> None:
    """Enforce ``report_discovery`` for the caller, key scopes included.

    Role check: :func:`ensure_permission_in_oss` (the decorator covers EE).
    Key check: an API key that carries scopes must carry this one (or
    ``*``). Personal keys without scopes fall back to the role check.

    Raises:
        HTTPException: 403 when either check fails.
    """
    api_key = getattr(current_user, "_auth_api_key", None)
    scopes = getattr(api_key, "scopes", None) if api_key is not None else None
    if isinstance(scopes, (list, tuple)) and scopes:
        if DISCOVERY_REPORT_SCOPE not in scopes and "*" not in scopes:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions. Required: {REPORT_PERMISSION}",
            )
    ensure_permission_in_oss(db, current_user, REPORT_PERMISSION)


def _summary(candidate: Any) -> DiscoveredAgentCandidateSummary:
    return DiscoveredAgentCandidateSummary(
        id=candidate.id,
        agent_kind=candidate.agent_kind,
        display_name=candidate.display_name,
        hostname=candidate.hostname,
        agent_version=candidate.agent_version,
        workstation_fingerprint=candidate.workstation_fingerprint,
        config_path_hash=candidate.config_path_hash,
        mcp_server_count=candidate.mcp_server_count,
        enrolled=bool(candidate.reported_enrolled),
        os_family=candidate.os_family,
        status=candidate.status,
        managed_agent_id=candidate.managed_agent_id,
        first_seen_at=candidate.first_seen_at,
        last_seen_at=candidate.last_seen_at,
    )


@router.get("/agents/discovery-salt", response_model=DiscoverySaltResponse)
@require_permission(REPORT_PERMISSION)
def get_discovery_salt(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DiscoverySaltResponse:
    """Return the account's discovery salt, issuing it on first use."""
    _require_report_access(db, current_user)
    salt = crud_account_discovery_salt.get_or_create(db, account_id=account.id)
    return DiscoverySaltResponse(
        salt=salt,
        retention_days=CANDIDATE_RETENTION_DAYS,
        inventory_enabled=inventory_collection_enabled(account),
        extension_content_enabled=extension_content.is_enabled(account),
    )


@router.post(
    "/agents/discovery-reports",
    response_model=DiscoveryReportResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={403: {"description": "Caller or account may not report inventory"}},
)
@require_permission(REPORT_PERMISSION)
def create_discovery_report(
    payload: DiscoveryReportRequest,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DiscoveryReportResponse:
    """Record one workstation's discovery report.

    New candidate rows emit ``agent.discovered`` in the same transaction;
    known rows only get a fresh ``last_seen_at``.
    """
    _require_report_access(db, current_user)
    account = lock_inventory_collection(db, account.id)
    return record_discovery_report(db, payload, account, current_user)


def workstation_fingerprint(salt: str, machine_id: str) -> str:
    """Return the salted fingerprint the CLI derives from a machine id.

    Args:
        salt: The account discovery salt.
        machine_id: The raw machine id.

    Returns:
        Hex HMAC-SHA256 in the CLI's ``preloop-workstation:v1:`` namespace.
    """
    return hmac.new(
        salt.encode(),
        ("preloop-workstation:v1:" + machine_id.strip()).encode(),
        hashlib.sha256,
    ).hexdigest()


def record_discovery_report(
    db: Session,
    payload: DiscoveryReportRequest,
    account: models.Account,
    current_user: models.User,
    *,
    source_ref: Optional[UUID] = None,
    reported_by_user_id: Optional[UUID] = None,
    org_device: models.ClaudeOrgDevice | None = None,
    org_runner_device: models.ClaudeOrgDevice | None = None,
) -> DiscoveryReportResponse:
    """Ingest manual and runner reports with identical events and first-seen rules.

    ``reported_by_user_id`` names the person behind a sourced report (a
    Claude organization device's linked member); runner reports leave it
    unset and name nobody.
    """
    manager = get_plugin_manager()
    authorizer = manager.get_service("discovery_report_authorizer")
    key = getattr(current_user, "_auth_api_key", None)
    context = getattr(key, "context_data", None)
    if authorizer is None and isinstance(context, dict) and "device_report" in context:
        # A credential with persisted identity restrictions must not silently
        # become an unrestricted reporter if its authorization plugin is absent.
        raise HTTPException(status_code=503, detail="Report authorization unavailable")
    if authorizer is not None:
        authorizer.authorize_report(
            db, account_id=account.id, current_user=current_user, payload=payload
        )
    if payload.evidence is not None:
        service = get_plugin_manager().get_service("discovery_evidence")
        if service is None and payload.evidence.schema_version < 3:
            raise HTTPException(
                status_code=503, detail="Discovery evidence service unavailable"
            )
        try:
            if payload.evidence.schema_version >= 3:
                # Core owns v3+ observations, including machine-wide configuration
                # and runner attribution. The legacy writer owns v1/v2.
                now = datetime.now(UTC)
                if payload.evidence.ended_at > now + timedelta(minutes=5):
                    raise HTTPException(422, "Collection window is in the future")
                if service is not None:
                    # Preserve eager cleanup for legacy installations. The
                    # discovery sweeper enforces retention for every account.
                    crud_discovery_observation.purge_expired(
                        db, account_id=account.id, now=now
                    )
                observation = crud_discovery_observation.record(
                    db,
                    account_id=account.id,
                    workstation_fingerprint=payload.workstation_fingerprint,
                    source_ref=source_ref
                    or (key.id if key is not None else current_user.id),
                    evidence=payload.evidence.model_dump(mode="json"),
                    owner_user_id=reported_by_user_id,
                    seat_email=org_device.seat_email.lower()
                    if org_device and org_device.seat_email
                    else None,
                )
                crud_discovered_extension.upsert_from_report(
                    db,
                    account_id=account.id,
                    workstation_fingerprint=payload.workstation_fingerprint,
                    evidence=payload.evidence,
                    observation_id=observation.id,
                )
            else:
                service.record(
                    db,
                    account_id=account.id,
                    current_user=current_user,
                    payload=payload,
                )
        except ObservationConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Observation identifier already contains different evidence",
            ) from exc
    naming_device = org_device or org_runner_device
    hostname = payload.device.hostname if payload.device else None
    os_user = payload.device.os_user if payload.device else None
    if naming_device is not None:
        hostname = naming_device.enrollment_hostname or hostname
        os_user = naming_device.enrollment_os_user or os_user
    outcomes = crud_discovered_agent_candidate.record_report(
        db,
        account_id=account.id,
        workstation_fingerprint=payload.workstation_fingerprint,
        os_family=payload.os,
        cli_version=payload.cli_version,
        hostname=hostname,
        os_user=os_user,
        candidates=[
            ReportedCandidate(
                agent_kind=item.agent_kind,
                config_path_hash=item.config_path_hash,
                agent_version=item.agent_version,
                mcp_server_count=item.mcp_server_count,
                enrolled=item.enrolled,
            )
            for item in payload.candidates
        ],
    )
    if org_device is not None:
        from preloop.models.crud.claude_org_seat import link_reported_agent

        for outcome in outcomes:
            link_reported_agent(db, org_device, outcome.candidate)
    crud_discovery_device.record_report(
        db,
        account_id=account.id,
        fingerprint=payload.workstation_fingerprint,
        device=payload.device.model_dump() if payload.device else None,
        cli_version=payload.cli_version,
        reported_by_org_device_id=org_device.id if org_device else None,
        # Runner reports carry the runner as their source and name nobody.
        reported_by_user_id=(
            reported_by_user_id
            if source_ref is not None
            else getattr(current_user, "id", None)
        ),
    )
    linked_profiles = False
    if org_device is None:
        # A bootstrapped machine's runner now reports what its plugin did.
        linked_profiles = crud_discovery_device.fold_linked_plugin_profiles(
            db,
            account_id=account.id,
            fingerprint=payload.workstation_fingerprint,
            reporting_device=org_runner_device,
        )
    restricted = isinstance(context, dict) and "device_report" in context
    if payload.replaces_workstation_id and not restricted:
        # Only the holder of the earlier id can name its fingerprint, so a
        # reporter cannot fold a colleague's device into theirs. A
        # credential bound to one device never folds another into it.
        salt = crud_account_discovery_salt.get_or_create(db, account_id=account.id)
        crud_discovery_device.absorb_replaced(
            db,
            account_id=account.id,
            replaced=workstation_fingerprint(salt, payload.replaces_workstation_id),
            current=payload.workstation_fingerprint,
        )
    created = 0
    for outcome in outcomes:
        if outcome.created:
            created += 1
            emit_agent_discovered(db, outcome.candidate)
    # A heartbeat records contact without changing the review inventory.
    # Any evidence can carry an authoritative empty scope or a removal.
    folded = bool(payload.replaces_workstation_id or org_runner_device)
    if (
        payload.evidence is not None
        or payload.candidates
        or outcomes
        or linked_profiles
        or folded
    ):
        from preloop.models.crud import discovery_review

        discovery_review.reported(
            db, account.id, payload.workstation_fingerprint, folded=folded
        )
    if (
        payload.evidence is not None
        and payload.evidence.schema_version >= 3
        and payload.evidence.completeness == "complete"
    ):
        from preloop.models.crud import device_evidence

        device_evidence.received(
            db, account.id, payload.workstation_fingerprint, observation=observation
        )
    db.commit()
    evaluate_fleet_findings(db, account_id=account.id)
    return DiscoveryReportResponse(
        received=len(outcomes), created=created, updated=len(outcomes) - created
    )


@router.get(
    "/agents/discovery-candidates",
    response_model=DiscoveredAgentCandidateList,
)
@require_permission("view_agents")
def list_discovery_candidates(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    status_filter: Optional[list[str]] = Query(default=None, alias="status"),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DiscoveredAgentCandidateList:
    """List reported candidates, most recently seen first.

    The row list is capped. ``total`` is the full matching count and
    ``truncated`` is true when some rows are not in ``items``.
    """
    page = crud_discovered_agent_candidate.list_for_account(
        db, account_id=account.id, statuses=status_filter
    )
    return DiscoveredAgentCandidateList(
        items=[_summary(row) for row in page.items],
        total=page.total,
        truncated=page.truncated,
    )


@router.patch(
    "/agents/discovery-candidates/{candidate_id}",
    response_model=DiscoveredAgentCandidateSummary,
)
@require_permission("manage_own_agents")
def update_discovery_candidate(
    candidate_id: UUID,
    payload: DiscoveredAgentCandidateUpdate,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> DiscoveredAgentCandidateSummary:
    """Mark a candidate ignored, or put an ignored one back to ``new``."""
    ensure_permission_in_oss(db, current_user, "manage_own_agents")
    ensure_can_manage_candidate(
        db, current_user, account_id=account.id, candidate_id=candidate_id
    )
    before = crud_discovered_agent_candidate.get_for_account(
        db, account_id=account.id, candidate_id=candidate_id
    )
    previous = before.status if before is not None else None
    candidate = crud_discovered_agent_candidate.set_status(
        db,
        account_id=account.id,
        candidate_id=candidate_id,
        status=payload.status,
    )
    if candidate is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Discovery candidate not found",
        )
    if previous != candidate.status:
        _audit_candidate_status(db, current_user, candidate, previous)
    evaluate_fleet_findings(db, account_id=account.id)
    return _summary(candidate)


def _audit_candidate_status(
    db: Session,
    user: models.User,
    candidate: models.DiscoveredAgentCandidate,
    previous: Optional[str],
) -> None:
    """Record an ignore or restore decision; a failure never fails the call.

    Args:
        db: Active database session.
        user: The person who made the decision.
        candidate: The candidate after the change.
        previous: Its status before the change.
    """
    identity = {"candidate_id": str(candidate.id), "agent_kind": candidate.agent_kind}
    try:
        log_config_change(
            db,
            user=user,
            config_type="discovered_agent",
            action="ignored" if candidate.status == "ignored" else "restored",
            old_value={**identity, "status": previous},
            new_value={**identity, "status": candidate.status},
        )
    except Exception as exc:
        logger.warning(
            "Discovered agent audit row was not written: %s", type(exc).__name__
        )


class RunnerDiscoveryPolicy(BaseModel):
    """Account controls for automatic discovery; null interval uses device config."""

    enabled: bool = True
    interval_seconds: Optional[int] = Field(default=None, ge=3600, le=604800)


class RunnerDiscoveryConfiguration(RunnerDiscoveryPolicy):
    """Reporting policy and the salt, present only when reporting is allowed."""

    salt: Optional[str] = None


def _runner_discovery_policy(account: models.Account) -> RunnerDiscoveryPolicy:
    """Read the account's validated discovery policy."""
    return RunnerDiscoveryPolicy.model_validate(
        (account.meta_data or {}).get("runner_discovery", {})
    )


def _org_runner_report_context(
    db: Session,
    runner: models.FlowRunner,
    account: Optional[models.Account],
    user: Optional[models.User],
) -> tuple[models.FlowRunner, models.Account, models.User]:
    """Report context for an inventory-only runner a Claude org enrolled.

    The organization connection's discovery switch replaces the registrant's
    runner policy (#2866), so an organization whose seats have no member
    accounts still gets reports. A device being offboarded answers 410 with
    ``{"action": "offboard"}``; the runner removes itself on it.
    """
    device = (
        crud_claude_org_device.get(db, id=runner.claude_org_device_id)
        if runner.claude_org_device_id
        else None
    )
    if device is None or device.bootstrap_state in (
        "offboarding",
        "offboarded",
        "opted_out",
    ):
        raise HTTPException(status_code=410, detail={"action": "offboard"})
    connection = crud_claude_org_connection.get(db, id=device.connection_id)
    if (
        account is None
        or not account.is_active
        or user is None
        or not user.is_active
        or user.account_id != account.id
        or connection is None
        or not connection.enabled
        or not connection.discovery_enabled
    ):
        raise HTTPException(status_code=403, detail="Runner discovery unavailable")
    return runner, account, user


def _runner_report_context(
    runner_id: UUID,
    authorization: Annotated[str, Header()] = "",
    db: Session = Depends(get_db_session),
) -> tuple[models.FlowRunner, models.Account, models.User]:
    """Grant report_discovery only to an active runner with inventory capability.

    Runner credentials remain separate from user/API-key authentication. Only
    the reporting routes below, the extension content upload routes and the
    runner's own enforcement delivery report accept them, so they cannot list
    or read any reports.
    """
    runner = crud_flow_runner.get(db, id=runner_id)
    scheme, _, token = authorization.partition(" ")
    if (
        runner is None
        or scheme.lower() != "bearer"
        or not token
        or not hmac.compare_digest(
            str(runner.token_hash or ""), hash_runner_token(token)
        )
    ):
        raise HTTPException(status_code=401, detail="Invalid runner credentials")
    account = crud_account.get(db, id=runner.account_id)
    user = crud_user.get(db, id=runner.registered_by_user_id)
    if is_inventory_only_runner(runner):
        return _org_runner_report_context(db, runner, account, user)
    if (
        account is None
        or not account.is_active
        or user is None
        or not user.is_active
        or user.account_id != account.id
        or runner.ephemeral
    ):
        raise HTTPException(status_code=403, detail="Runner discovery unavailable")
    policy = resolve_runner_policy(db, user)
    if policy.get("requirement") == "forbidden" or "inventory" not in policy.get(
        "capabilities", []
    ):
        raise HTTPException(
            status_code=403, detail="Runner lacks report_discovery capability"
        )
    return runner, account, user


@runner_router.get(
    "/runners/{runner_id}/discovery-policy", response_model=RunnerDiscoveryConfiguration
)
def get_runner_discovery_configuration(
    context: Annotated[
        tuple[models.FlowRunner, models.Account, models.User],
        Depends(_runner_report_context),
    ],
    db: Session = Depends(get_db_session),
) -> RunnerDiscoveryConfiguration:
    """Return automatic reporting controls using only the runner credential."""
    _, account, _ = context
    policy = _runner_discovery_policy(account)
    policy.enabled = policy.enabled and inventory_collection_enabled(account)
    salt = (
        crud_account_discovery_salt.get_or_create(db, account_id=account.id)
        if policy.enabled
        else None
    )
    return RunnerDiscoveryConfiguration(**policy.model_dump(), salt=salt)


@runner_router.post(
    "/runners/{runner_id}/discovery-reports",
    response_model=DiscoveryReportResponse,
    status_code=202,
    responses={403: {"description": "Runner or account may not report inventory"}},
)
def create_runner_discovery_report(
    payload: DiscoveryReportRequest,
    context: Annotated[
        tuple[models.FlowRunner, models.Account, models.User],
        Depends(_runner_report_context),
    ],
    db: Session = Depends(get_db_session),
) -> DiscoveryReportResponse:
    """Accept the runner's device report with no enrollment or read authority."""
    runner, account, user = context
    account = lock_inventory_collection(db, account.id)
    if not _runner_discovery_policy(account).enabled:
        raise HTTPException(status_code=403, detail="Automatic discovery disabled")
    if not crud_flow_runner.bind_discovery_fingerprint(
        db, runner_id=runner.id, fingerprint=payload.workstation_fingerprint
    ):
        raise HTTPException(
            status_code=403, detail="Report must describe this runner's device"
        )
    from preloop.models.crud.claude_org_seat import device_owner_id

    org_device = None
    if is_inventory_only_runner(runner) and runner.claude_org_device_id is not None:
        org_device = crud_claude_org_device.get(db, id=runner.claude_org_device_id)
    return record_discovery_report(
        db,
        payload,
        account,
        user,
        source_ref=runner.id,
        reported_by_user_id=device_owner_id(db, org_device) if org_device else None,
        org_runner_device=org_device,
    )


@router.get("/account/extension-inventory/settings")
@require_permission("view_agents")
def get_extension_inventory_settings(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ExtensionInventorySettings:
    """Read the inventory switch alongside the reported fleet."""
    ensure_permission_in_oss(db, current_user, "view_agents")
    return ExtensionInventorySettings(
        collect_enabled=inventory_collection_enabled(account)
    )


@router.put(
    "/account/extension-inventory/settings",
    responses={403: {"description": "Caller may not manage account settings"}},
)
@require_permission("manage_account")
def update_extension_inventory_settings(
    payload: ExtensionInventorySettings,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ExtensionInventorySettings:
    """Change and audit collection policy, leaving stored inventory to expire."""
    ensure_permission_in_oss(db, current_user, "manage_account")
    account = crud_account.lock_for_update(db, account_id=account.id)
    before = inventory_collection_enabled(account)
    if before != payload.collect_enabled:
        crud_account.save_metadata(
            db,
            account=account,
            meta_data={
                **(account.meta_data or {}),
                INVENTORY_SETTINGS_KEY: payload.collect_enabled,
            },
        )
        crud_audit_log.log_action(
            db,
            account_id=account.id,
            user_id=current_user.id,
            action="extension_inventory.settings_updated",
            resource_type="account_settings",
            resource_id=INVENTORY_SETTINGS_KEY,
            status="success",
            details={
                "changed": {
                    "collect_enabled": {"from": before, "to": payload.collect_enabled}
                }
            },
            commit=False,
        )
        if not payload.collect_enabled:
            # Machine details identify a person's computer; they go at once
            # rather than at the end of the retention window.
            crud_discovery_device.clear_reported_for_account(db, account_id=account.id)
        db.commit()
    return payload


@router.get("/account/runner-discovery", response_model=RunnerDiscoveryPolicy)
@require_permission("manage_policies")
def get_runner_discovery_policy(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RunnerDiscoveryPolicy:
    """Read account-wide automatic reporting controls."""
    ensure_permission_in_oss(db, current_user, "manage_policies")
    return _runner_discovery_policy(account)


@router.put("/account/runner-discovery", response_model=RunnerDiscoveryPolicy)
@require_permission("manage_policies")
def update_runner_discovery_policy(
    payload: RunnerDiscoveryPolicy,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RunnerDiscoveryPolicy:
    """Set account-wide reporting controls without changing other settings."""
    ensure_permission_in_oss(db, current_user, "manage_policies")
    crud_account.set_runner_discovery_policy(
        db, account_id=account.id, policy=payload.model_dump()
    )
    return payload
