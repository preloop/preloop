"""Self-hosted runner registration, listing, and control-plane WebSocket."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import socket
import secrets
import weakref
from copy import deepcopy
from datetime import datetime, timezone
from functools import partial
from string import ascii_letters, digits
from typing import Any, Dict, List, Literal, Mapping, Optional
from uuid import UUID, uuid4, uuid5

import anyio
import nats
from anyio import from_thread
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from preloop.models.crud.member_display import member_name
from preloop.agents.runner_launch import (
    prepare_runner_delivery,
)
from preloop.api.auth import get_current_active_user
from preloop.api.loop_safety import run_db_off_loop
from preloop.services.fleet_findings import evaluate_fleet_findings
from preloop.models import models, schemas
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_audit_log,
    crud_flow,
    crud_flow_execution,
    crud_flow_execution_log,
    crud_user,
)
from preloop.api.endpoints.console_work import (
    runner_router as _console_runner_router,
)
from preloop.models.crud.flow_runner import RunnerHasLeasesError, crud_flow_runner
from preloop.models.db.session import get_db_session as get_db
from preloop.models.db.session import release_transaction

from preloop.plugins.account_hooks import (
    AuthorizationContext,
    Decision,
    VISIBLE_RUNNER,
    authorize,
    filter_viewable,
    get_authorizer,
    may_start_runner_session,
)
from preloop.services.flow_pr_binding import record_runner_handoff_markers
from preloop.api.endpoints.runner_sessions import reauthorize_live_sessions
from preloop.services.runner_sessions import (
    apply_runner_session_message,
    end_sessions_for_kill_switch,
    flows_or_tools_halted,
    mark_sessions_away,
    pending_runner_messages,
)
from preloop.services.runner_workspace_credentials import (
    normalize_authorized_directories,
)
from preloop.services.herdr_inventory import (
    record_herdr_inventory,
    reconcile_cached_herdr_inventory,
)
from preloop.services.harness_inventory import (
    inventory_for_viewer,
    inventory_hash_known,
    record_harness_inventory,
    redact_harness_inventory,
    viewer_is_account_admin,
)
from preloop.services.runner_presence import derive_presence, parse_idle_seconds
from preloop.sync.services.realtime_publisher import PERSISTED_FLAG
from preloop.services.runner_service import (
    derive_execution_runner,
    emit_runner_deleted,
    emit_runner_updated,
    hash_runner_token,
    is_inventory_only_runner,
    mint_runner_token,
)
from preloop.services.private_publication import (
    PrivatePublicationController,
    trusted_private_receipt,
)
from preloop.services.trusted_publisher import PublicationError
from preloop.services.host_exec import (
    apply_runner_completion_to_execution,
    attach_interrupted_runner_result,
    finalize_runner_completion,
    normalize_host_exec_advertisements,
)
from preloop.cra.persist import (
    apply_cra_fail_closed_completion,
    apply_cra_persist_boundary,
    resolve_persist_authority,
)
from preloop.utils.permissions import ensure_permission_in_oss, require_permission
from preloop.schemas.ai_model import AIModelCreate, AIModelRead
from preloop.schemas.discovered_extension import ExtensionKind
from preloop.models.crud import crud_ai_model
from preloop.services.runner_model_proxy import RunnerModelConnection
from preloop.services.runner_mcp import RunnerMCPBridge, can_use, generation
from preloop.models.crud import crud_mcp_server
from preloop.utils.audit import log_config_change
from preloop.services.realtime_visibility import execution_scope

FlowRunner = models.FlowRunner
User = models.User

router = APIRouter()
# Runner grouping, retirement and impact (console work-02), before the
# ``/runners/{runner_id}`` routes so ``/runners/groups`` is not an id.
router.include_router(_console_runner_router)
logger = logging.getLogger(__name__)

# runner_id -> live websocket (this process only)
_live: Dict[str, WebSocket] = {}
_model_connections: Dict[str, RunnerModelConnection] = {}
_mcp_connections: dict[str, RunnerMCPBridge] = {}
# Sockets closed because their credential was revoked. The session loop
# stops reading them instead of answering on a closed channel.
_evicted: "weakref.WeakSet[WebSocket]" = weakref.WeakSet()
RUNNER_LOG_BROADCAST_TIMEOUT = 1.0

#: Error frames that end a runner session because its credential was
#: revoked. The CLI treats any error frame as fatal and exits.
RUNNER_DELETED_ERROR = "Runner was deleted"
RUNNER_TOKEN_ROTATED_ERROR = "Runner token was rotated"
RUNNER_RETIRED_ERROR = "Runner was retired"
#: How long a delete or rotate waits for the goodbye frames to a live
#: runner. A half-open socket can stall a send for minutes; past this the
#: socket is already out of ``_live`` and ends on its next frame anyway.
RUNNER_EVICT_TIMEOUT_SECONDS = 5.0


def _valid_publication_helper_image(value: object) -> bool:
    """Validate a bounded, digest-pinned reference without regex backtracking."""
    if not isinstance(value, str) or len(value) > 1024:
        return False
    name, separator, digest = value.partition("@sha256:")
    alphanumeric = ascii_letters + digits
    return (
        bool(separator)
        and bool(name)
        and name[0] in alphanumeric
        and all(character in alphanumeric + "._:/-" for character in name)
        and len(digest) == 64
        and all(character in "0123456789abcdef" for character in digest)
    )


def _release_live_runner(runner_key: str, connection: WebSocket) -> bool:
    """Drop this socket from ``_live`` only if it is still the current one."""
    if _live.get(runner_key) is connection:
        _live.pop(runner_key, None)
        return True
    return False


async def _evict_live_runner(
    runner_key: str, error: str, halted_execution_ids: Optional[List[str]] = None
) -> bool:
    """End the session of a runner whose credential was just revoked.

    Only reaches a socket held by this process. A socket on another replica
    ends on its next frame, when the loop finds the row gone or its token
    hash changed. A forced delete first names the executions it stopped so
    a runner that is still listening kills them before it exits.

    Args:
        runner_key: Runner id as stored in ``_live``.
        error: Error frame text explaining why the session ends.
        halted_execution_ids: Executions to halt before the error frame.

    Returns:
        True when a live socket in this process was closed.
    """
    connection = _live.pop(runner_key, None)
    if connection is None:
        return False
    if bridge := _mcp_connections.pop(runner_key, None):
        await bridge.close()
    model_connection = _model_connections.pop(runner_key, None)
    if model_connection is not None:
        await model_connection.close()
    _evicted.add(connection)
    try:
        if halted_execution_ids:
            await connection.send_json(
                {
                    "type": "halt",
                    "halt": True,
                    "halt_execution_id": halted_execution_ids[0],
                    "halt_execution_ids": halted_execution_ids,
                }
            )
        await connection.send_json({"type": "error", "error": error})
    except Exception:
        logger.debug("runner %s: revocation frame not delivered", runner_key)
    try:
        await connection.close(code=1008)
    except Exception:
        logger.debug("runner %s: socket already closed", runner_key)
    return True


async def _evict_live_runner_bounded(
    runner_key: str,
    error: str,
    halted_execution_ids: Optional[List[str]] = None,
) -> None:
    """``_evict_live_runner`` with a deadline, applied on the event loop.

    The worker thread waiting in ``from_thread.run`` holds a threadpool
    token until this returns, so a send to a half-open socket must not be
    allowed to hold it for the kernel's retransmit budget. The socket leaves
    ``_live`` before the first await, so a timeout only skips the goodbye
    frames.
    """
    with anyio.move_on_after(RUNNER_EVICT_TIMEOUT_SECONDS) as scope:
        await _evict_live_runner(runner_key, error, halted_execution_ids)
    if scope.cancelled_caught:
        logger.info(
            "runner %s: goodbye frames timed out; the socket ends on its next frame",
            runner_key,
        )


def _evict_live_runner_from_worker(
    runner_key: str,
    error: str,
    halted_execution_ids: Optional[List[str]] = None,
) -> None:
    """Evict a live runner socket from a sync handler's worker thread.

    The delete and rotate handlers are sync so their database work stays on
    the threadpool; the socket belongs to the event loop, so the eviction is
    handed back to it. If that is not possible the socket still ends on its
    next frame, like one on another replica.
    """
    try:
        from_thread.run(
            _evict_live_runner_bounded, runner_key, error, halted_execution_ids
        )
    except RuntimeError:
        logger.warning(
            "Could not close the live socket for runner %s from this thread; it ends on its next frame",
            runner_key,
        )


def _refresh_presence(db: Session, runner: FlowRunner) -> bool:
    """Derive presence (#1506) and store it; True when the state changed."""
    presence = derive_presence(runner)
    return crud_flow_runner.record_presence(
        db,
        runner,
        state=presence.state,
        since=presence.since or datetime.now(timezone.utc),
    )


def _can_manage_runner_fingerprints(db: Session, viewer: models.User) -> bool:
    """Fingerprint access follows manage_agents, including the implicit owner.

    The account authorizer can refuse any of them.
    """
    from preloop.utils.permissions import user_holds_permission

    context = AuthorizationContext(account_id=viewer.account_id, db=db, user=viewer)
    if not authorize(context, "manage_agents").allowed:
        return False
    account = crud_account.get(db, id=viewer.account_id)
    return (
        account is not None and str(account.primary_user_id) == str(viewer.id)
    ) or user_holds_permission(db, viewer, "manage_agents")


class RunnerDiscoveryFailure(BaseModel):
    """Bound diagnostics on a runner heartbeat without storing a response body."""

    model_config = ConfigDict(extra="forbid")
    reason: Literal[
        "Evidence application must match a reported candidate",
        "Profile completeness and error must agree",
        "Version 3 candidates must match evidence application contexts",
        "Candidate extensions must match application extensions",
        "Report must describe this runner's device",
        "Collection window is in the future",
        "Runner lacks report_discovery capability",
        "Automatic discovery disabled",
        "Invalid runner credentials",
        "Runner discovery unavailable",
        "Discovery request rejected",
        "Could not reach the discovery service",
        "Extension content upload incomplete",
        "Discovery privacy salt unavailable",
        "Workstation identity unavailable",
        "Discovery collection or reporting failed",
    ]
    http_status: int | None = Field(default=None, ge=100, le=599, strict=True)
    next_attempt: AwareDatetime


class RunnerDiscoveryCoverage(BaseModel):
    """What the runner's last successful discovery report scanned."""

    model_config = ConfigDict(extra="forbid")
    profiles: Literal["current", "all_users"]
    project_roots: int = Field(ge=0, le=100, strict=True)
    partial_kinds: list[ExtensionKind] = Field(default_factory=list, max_length=5)


class RunnerDiscoveryStatus(BaseModel):
    """The runner's discovery schedule: fixed words and times, never paths."""

    model_config = ConfigDict(extra="forbid")
    result: Literal[
        "reported",
        "failed; retry scheduled",
        "disabled on device",
        "disabled by account policy",
        "configuration unavailable; collection skipped",
    ]
    last_success: AwareDatetime | None = None
    next_attempt: AwareDatetime | None = None
    interval_seconds: int | None = Field(default=None, ge=0, le=604800, strict=True)
    trigger: Literal["startup", "schedule", "change", "session_start"] | None = None
    coverage: RunnerDiscoveryCoverage | None = None


def _merge_discovery_status(capabilities: dict[str, Any], raw: dict[str, Any]) -> bool:
    """Apply the heartbeat's discovery schedule. Ignore malformed or old ones."""
    if "discovery_status" not in raw:
        return False
    if raw["discovery_status"] is None:
        return capabilities.pop("discovery_status", None) is not None
    try:
        status = RunnerDiscoveryStatus.model_validate(raw["discovery_status"])
    except ValidationError:
        return False
    value = status.model_dump(mode="json", exclude_none=True)
    if capabilities.get("discovery_status") == value:
        return False
    capabilities["discovery_status"] = value
    return True


def _merge_discovery_failure(capabilities: dict[str, Any], raw: dict[str, Any]) -> bool:
    """Apply an explicit failure or recovery. Ignore malformed or old heartbeats."""
    if "discovery_failure" not in raw:
        return False
    if raw["discovery_failure"] is None:
        return capabilities.pop("discovery_failure", None) is not None
    try:
        failure = RunnerDiscoveryFailure.model_validate(raw["discovery_failure"])
    except ValidationError:
        return False
    value = failure.model_dump(mode="json", exclude_none=True)
    if capabilities.get("discovery_failure") == value:
        return False
    capabilities["discovery_failure"] = value
    return True


def _record_runner_fingerprint(
    db: Session, runner: models.FlowRunner, value: Any
) -> None:
    """Ignore malformed optional heartbeat metadata without dropping liveness."""
    if (
        not runner.ephemeral
        and isinstance(value, str)
        and re.fullmatch(r"[0-9a-f]{64}", value)
        and value != runner.workstation_fingerprint
    ):
        crud_flow_runner.update(
            db, db_obj=runner, obj_in={"workstation_fingerprint": value}
        )


def _to_response(
    row: FlowRunner,
    db: Optional[Session] = None,
    viewer: Optional[User] = None,
    viewer_is_admin: Optional[bool] = None,
    viewer_can_manage_agents: Optional[bool] = None,
    session_access: Optional[Decision] = None,
) -> schemas.RunnerResponse:
    from preloop.models.crud.flow_runner import runner_labels

    data = schemas.RunnerResponse.model_validate(row)
    if data.workstation_fingerprint:
        same_account = viewer is not None and str(viewer.account_id) == str(
            row.account_id
        )
        registrant = viewer is not None and str(viewer.id) == str(
            row.registered_by_user_id
        )
        allowed = False
        if viewer is not None and same_account and db is not None:
            allowed = registrant or (
                viewer_can_manage_agents
                if viewer_can_manage_agents is not None
                else _can_manage_runner_fingerprints(db, viewer)
            )
        if not allowed:
            data.workstation_fingerprint = None
    data.labels = runner_labels(row)
    presence = derive_presence(row)
    data.presence = presence.state
    data.presence_since = presence.since
    if db is not None and row.registered_by_user_id:
        user = crud_user.get(db, id=row.registered_by_user_id)
        if user is not None:
            data.registered_by_email = user.email
            data.owner_name = member_name(user)
    if (
        session_access is None
        and db is not None
        and viewer is not None
        and row.account_id == viewer.account_id
    ):
        from preloop.api.endpoints.runner_sessions import _is_account_admin

        if str(row.registered_by_user_id) != str(viewer.id):
            session_access = may_start_runner_session(
                AuthorizationContext(
                    db=db,
                    user=viewer,
                    account_id=viewer.account_id,
                    attributes={"operation": "options"},
                ),
                row,
                is_account_admin=bool(viewer_is_admin)
                if viewer_is_admin is not None
                else _is_account_admin(db, viewer),
            )
    if session_access is not None:
        data.shared_with_me = session_access.allowed and bool(session_access.rule_ids)
    if row.harness_inventory is not None:
        # Version and account host are for the owner and account admins.
        visible = (
            inventory_for_viewer(db, row, viewer, viewer_is_admin=viewer_is_admin)
            if db is not None
            else redact_harness_inventory(row.harness_inventory)
        )
        data.harness_inventory = (
            schemas.HarnessInventory.model_validate(visible) if visible else None
        )
    return data


def _may_receive_credential(
    db: Session, runner: models.FlowRunner, current_user: User
) -> bool:
    """Whether the caller may be given this runner's working token.

    The token lets a machine act as the runner its owner registered, so it
    goes to the owner or to an account administrator. A runner whose owner is
    gone has nobody to ask and follows the endpoint's permission alone.
    """
    return runner.registered_by_user_id in (
        None,
        current_user.id,
    ) or viewer_is_account_admin(db, current_user)


def _owner_details(runner: models.FlowRunner) -> dict[str, str | None]:
    """Name the runner's owner in the audit entry of a credential change."""
    owner = runner.registered_by_user_id
    return {"owner_user_id": str(owner) if owner else None}


_CREDENTIAL_REFUSED = (
    "Only the runner owner or an account administrator can get its token"
)


@router.post("/runners/register", response_model=schemas.RunnerRegisterResponse)
@require_permission("execute_flows")
def register_runner(
    body: schemas.RunnerRegisterRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Register a new runner or resume an existing one for this account.

    Resuming returns a new token, so it needs the runner's owner or an account
    administrator.
    """
    ensure_permission_in_oss(db, current_user, "execute_flows")
    advertised = body.host_exec_profiles or []
    capabilities = normalize_host_exec_advertisements(
        [profile.model_dump() for profile in advertised]
    )
    capabilities["docker_available"] = body.docker_available
    if body.mcp_proxy_version == 1:
        capabilities["mcp_proxy_version"] = 1
    if body.model_proxy_version == 1:
        capabilities["model_proxy_version"] = 1
    # Registration is the connecting process's full advertisement and
    # replaces the stored capabilities wholesale (no merge with the resumed
    # row): a CLI that omits the field (it predates remote sessions, or the
    # operator rolled back) cannot host a session, so a resumed row must not
    # keep listing directories from an earlier process. Heartbeats update
    # per key instead.
    if body.authorized_directories is not None:
        capabilities["authorized_directories"] = normalize_authorized_directories(
            body.authorized_directories
        )
    # A CI account registers a new ephemeral runner per job. Reap the ones
    # whose job died without unregistering before adding another.
    crud_flow_runner.sweep_stale_ephemeral(db, account_id=current_user.account_id)
    if body.runner_id:
        existing = crud_flow_runner.get(
            db, id=body.runner_id, account_id=str(current_user.account_id)
        )
        if not existing:
            raise HTTPException(status_code=404, detail="Runner not found")
        if is_inventory_only_runner(existing):
            # The organization's runner keeps its credential; a signed-in
            # user's runner registers as a new row and replaces it.
            raise HTTPException(
                status_code=409,
                detail="This runner was enrolled by your Claude organization",
            )
        if not _may_receive_credential(db, existing, current_user):
            raise HTTPException(status_code=403, detail=_CREDENTIAL_REFUSED)
        if (
            body.flow_execution_consent is not None
            and existing.registered_by_user_id != current_user.id
        ):
            raise HTTPException(
                status_code=403, detail="Only the runner owner can change consent"
            )
        token = mint_runner_token()
        updates = {
            "token_hash": hash_runner_token(token),
            "capabilities": capabilities,
            "status": "online",
            "last_heartbeat": datetime.now(timezone.utc),
            "ephemeral": body.ephemeral or existing.ephemeral,
        }
        if body.flow_execution_consent is not None:
            updates["flow_execution_consent"] = body.flow_execution_consent
        for field in (
            "name",
            "hostname",
            "os",
            "arch",
            "labels",
            "instance_id",
            "workstation_fingerprint",
        ):
            if value := getattr(body, field):
                updates[field] = value
        existing = crud_flow_runner.update(db, db_obj=existing, obj_in=updates)
        # A process that omits concurrency is unreported, even if an earlier
        # process left a stale report on this row (a rollback to a
        # pre-multi-slot CLI reusing the same runner_id).
        existing = crud_flow_runner.set_reported_concurrency(
            db, runner=existing, reported=body.concurrency
        )
        if existing.registered_by_user_id != current_user.id:
            crud_audit_log.log_action(
                db,
                account_id=current_user.account_id,
                user_id=current_user.id,
                action="runner_resumed",
                resource_type="flow_runner",
                resource_id=str(existing.id),
                status="success",
                details=_owner_details(existing),
            )
        if body.harness_inventory is not None:
            record_harness_inventory(db, existing, body.harness_inventory)
        evaluate_fleet_findings(db, account_id=existing.account_id)
        emit_runner_updated(existing, db)
        return schemas.RunnerRegisterResponse(
            **_to_response(existing, db, current_user).model_dump(by_alias=True),
            token=token,
        )

    token = mint_runner_token()
    name = (body.name or body.hostname or socket.gethostname() or "runner")[:200]
    row = crud_flow_runner.create(
        db,
        obj_in={
            "account_id": current_user.account_id,
            "registered_by_user_id": current_user.id,
            "flow_execution_consent": body.flow_execution_consent or "ask_me",
            "instance_id": body.instance_id,
            "name": name,
            "hostname": body.hostname,
            "workstation_fingerprint": body.workstation_fingerprint,
            "os": body.os,
            "arch": body.arch,
            "labels": body.labels or [],
            "ephemeral": body.ephemeral,
            "status": "online",
            "last_heartbeat": datetime.now(timezone.utc),
            "token_hash": hash_runner_token(token),
            "capabilities": capabilities,
        },
    )
    if body.concurrency is not None:
        row = crud_flow_runner.set_reported_concurrency(
            db, runner=row, reported=body.concurrency
        )
    if body.harness_inventory is not None:
        record_harness_inventory(db, row, body.harness_inventory)
    evaluate_fleet_findings(db, account_id=row.account_id)
    emit_runner_updated(row, db)
    return schemas.RunnerRegisterResponse(
        **_to_response(row, db, current_user).model_dump(by_alias=True), token=token
    )


class RunnerMCPRegistration(BaseModel, extra="forbid"):
    """Local consent proof, with no executable configuration fields."""

    id: UUID
    name: str = Field(pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,62}$")
    proof: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)


def _verify_runner_mcp(
    db: Session,
    current_user: User,
    runner_id: UUID,
    body: RunnerMCPRegistration,
    *,
    suffix: str = "",
) -> FlowRunner:
    """Authenticate local consent for this operation and runner."""
    runner = crud_flow_runner.get(
        db, id=runner_id, account_id=str(current_user.account_id)
    )
    if (
        not runner
        or runner.registered_by_user_id != current_user.id
        or runner.retired_at
        or is_inventory_only_runner(runner)
        or not runner.token_hash
        or not hmac.compare_digest(
            body.proof,
            hmac.new(
                runner.token_hash.encode(),
                f"mcp-v1/{runner_id}/{body.id}/{body.name}{suffix}".encode(),
                "sha256",
            ).hexdigest(),
        )
    ):
        raise HTTPException(403, "Runner owner and local consent required")
    if (runner.capabilities or {}).get("mcp_proxy_version") != 1:
        raise HTTPException(409, "Upgrade the runner for MCP v1.")
    return runner


@router.put("/runners/{runner_id}/mcp")
@require_permission("edit_mcp_servers")
def replace_runner_mcp(
    runner_id: UUID,
    body: RunnerMCPRegistration,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, UUID]:
    """Rotate local consent without importing settings or replacing tool rules."""
    ensure_permission_in_oss(db, current_user, "edit_mcp_servers", server_id=body.id)
    runner = _verify_runner_mcp(db, current_user, runner_id, body, suffix="/replace")
    server = crud_mcp_server.get(
        db, id=body.id, account_id=str(current_user.account_id), for_update=True
    )
    if (
        not server
        or server.transport != "runner"
        or not can_use(server, current_user)
        or server.owner_user_id != current_user.id
        or server.runner_id != runner_id
        or (server.runner_local_name and server.runner_local_name != body.name)
    ):
        raise HTTPException(404, "Runner server not found")
    revision = crud_mcp_server.replace_runner_settings(
        db, server, generation(runner.token_hash), body.name
    )
    log_config_change(
        db,
        user=current_user,
        config_type="mcp_server",
        action="updated",
        new_value={
            "id": str(body.id),
            "runner_id": str(runner_id),
            "rescan_required": True,
        },
    )
    return {"id": body.id, "revision": revision}


@router.post("/runners/{runner_id}/mcp")
@require_permission("create_mcp_servers")
def register_runner_mcp(
    runner_id: UUID,
    body: RunnerMCPRegistration,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, UUID]:
    """Register one entry approved with the machine's current credential."""
    ensure_permission_in_oss(db, current_user, "create_mcp_servers")
    runner = _verify_runner_mcp(db, current_user, runner_id, body)
    from .mcp_servers import require_private

    require_private(db, current_user)
    if crud_mcp_server.get_by_name(
        db, str(current_user.account_id), body.name, owner_id=current_user.id
    ) or crud_mcp_server.get(db, id=body.id):
        raise HTTPException(409, "MCP server already registered")
    server = crud_mcp_server.create(
        db,
        obj_in=dict(
            id=body.id,
            account_id=current_user.account_id,
            name=body.name,
            owner_user_id=current_user.id,
            transport="runner",
            url="",
            runner_id=runner.id,
            runner_generation=generation(runner.token_hash),
            runner_local_name=body.name,
        ),
    )
    log_config_change(
        db,
        user=current_user,
        config_type="mcp_server",
        action="created",
        new_value={
            "id": str(server.id),
            "name": server.name,
            "transport": "runner",
            "runner_id": str(runner_id),
        },
    )
    return {"id": server.id}


@router.post("/runners/{runner_id}/models", response_model=AIModelRead)
@require_permission("create_ai_models")
def register_runner_model(
    runner_id: UUID,
    body: AIModelCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> models.AIModel:
    """Register an explicitly approved local model for an account-owned runner."""
    ensure_permission_in_oss(db, current_user, "create_ai_models")
    if not crud_flow_runner.get(
        db, id=runner_id, account_id=str(current_user.account_id)
    ):
        raise HTTPException(status_code=404, detail="Runner not found")
    data = body.model_dump()
    data.update(endpoint_type="runner", runner_id=runner_id, provider_name="openai")
    metadata = dict(data.get("meta_data") or {})
    gateway = dict(metadata.get("gateway") or {})
    gateway["enabled"] = True
    metadata["gateway"] = gateway
    data["meta_data"] = metadata
    try:
        return crud_ai_model.register_runner_model(
            db, obj_in=data, account_id=current_user.account_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/runner-notices")
@require_permission("view_flows")
def runner_owner_notices(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> List[Dict[str, Any]]:
    """Owner-only notices for the console bell, including missed events."""
    from preloop.models.crud.runner_notice import recent

    return recent(db, account_id=current_user.account_id, owner_user_id=current_user.id)


def _session_runner_page(
    db: Session, user: User, *, skip: int, limit: int, is_admin: bool
) -> tuple[list[FlowRunner], dict[UUID, Decision]]:
    """Page authorized runners, evaluating each candidate's session access once."""
    rows: list[FlowRunner] = []
    decisions: dict[UUID, Decision] = {}
    offset = 0
    matched = 0
    batch_size = 100
    context = AuthorizationContext(
        db=db,
        user=user,
        account_id=user.account_id,
        attributes={"operation": "options"},
    )
    while len(rows) < limit:
        candidates = crud_flow_runner.list_for_account(
            db, account_id=user.account_id, skip=offset, limit=batch_size
        )
        for row in filter_viewable(db, user, VISIBLE_RUNNER, candidates):
            if row.ephemeral:
                continue
            decision = may_start_runner_session(context, row, is_account_admin=is_admin)
            if not decision.allowed:
                continue
            matched += 1
            if matched <= skip:
                continue
            rows.append(row)
            decisions[row.id] = decision
            if len(rows) == limit:
                break
        if len(candidates) < batch_size:
            break
        offset += batch_size
    return rows, decisions


@router.get("/runners", response_model=List[schemas.RunnerResponse])
@require_permission("view_flows")
def list_runners(
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    skip: int = 0,
    limit: int = 100,
    purpose: Optional[str] = None,
):
    # The Runners page is where a phantom would be visible, so reap lapsed
    # one-shot rows on the way in rather than showing them offline forever.
    crud_flow_runner.sweep_stale_ephemeral(db, account_id=current_user.account_id)
    decisions: dict[UUID, Decision] = {}
    if purpose == "sessions":
        from preloop.api.endpoints.runner_sessions import _is_account_admin

        rows, decisions = _session_runner_page(
            db,
            current_user,
            skip=skip,
            limit=limit,
            is_admin=_is_account_admin(db, current_user),
        )
    elif get_authorizer() is None:
        # Nothing is hidden per row, so page and count in SQL.
        response.headers["X-Total-Count"] = str(
            crud_flow_runner.count_for_account(db, account_id=current_user.account_id)
        )
        rows = crud_flow_runner.list_for_account(
            db, account_id=current_user.account_id, skip=skip, limit=limit
        )
    else:
        # Visibility is per row, so filter every candidate before paging;
        # otherwise a page comes back short while more visible runners exist.
        visible = filter_viewable(
            db,
            current_user,
            VISIBLE_RUNNER,
            crud_flow_runner.list_for_account(
                db, account_id=current_user.account_id, skip=0, limit=None
            ),
        )
        response.headers["X-Total-Count"] = str(len(visible))
        rows = visible[max(skip, 0) : max(skip, 0) + max(limit, 0)]
    # One admin check for the page, rather than two queries per runner.
    is_admin = (
        viewer_is_account_admin(db, current_user)
        if any(row.harness_inventory is not None for row in rows)
        else False
    )
    can_manage_fingerprints = (
        _can_manage_runner_fingerprints(db, current_user)
        if any(row.workstation_fingerprint for row in rows)
        else False
    )
    return [
        _to_response(
            row,
            db if row.account_id == current_user.account_id else None,
            current_user,
            viewer_is_admin=is_admin,
            viewer_can_manage_agents=can_manage_fingerprints,
            session_access=decisions.get(row.id),
        )
        for row in rows
    ]


@router.get("/runners/fleet-summary", response_model=schemas.RunnerFleetSummary)
@require_permission("view_flows")
def runner_fleet_summary(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    crud_flow_runner.sweep_stale_ephemeral(db, account_id=current_user.account_id)
    return schemas.RunnerFleetSummary(
        **crud_flow_runner.counts_for_account(db, account_id=current_user.account_id)
    )


def _check_expected_revision(row: FlowRunner, expected: Optional[int]) -> None:
    """Refuse a change previewed against an older runner revision.

    Raises:
        HTTPException: 409 ``runner_changed`` when the revision moved.
    """
    if expected is not None and int(row.revision or 1) != expected:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "runner_changed",
                "message": "This runner changed. Review the impact again.",
                "revision": int(row.revision or 1),
            },
        )


@router.patch("/runners/{runner_id}/consent", response_model=schemas.RunnerResponse)
@require_permission("execute_flows")
def update_runner_consent(
    runner_id: UUID,
    body: schemas.RunnerConsentUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> schemas.RunnerResponse:
    """Let the runner owner decide when flows may execute on their machine."""
    ensure_permission_in_oss(db, current_user, "execute_flows")
    row = crud_flow_runner.lock_for_change(
        db, id=runner_id, account_id=str(current_user.account_id)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Runner not found")
    if is_inventory_only_runner(row):
        raise HTTPException(
            status_code=403,
            detail="An organization inventory runner never runs flows",
        )
    if row.registered_by_user_id != current_user.id:
        raise HTTPException(
            status_code=403, detail="Only the runner owner can change consent"
        )
    _check_expected_revision(row, body.expected_revision)
    previous = row.flow_execution_consent
    row = crud_flow_runner.update(
        db, db_obj=row, obj_in=body.model_dump(exclude={"expected_revision"})
    )
    crud_audit_log.log_action(
        db,
        account_id=current_user.account_id,
        user_id=current_user.id,
        action="runner_consent_updated",
        resource_type="flow_runner",
        resource_id=str(row.id),
        status="success",
        details={
            "previous": previous,
            "flow_execution_consent": row.flow_execution_consent,
        },
    )
    emit_runner_updated(row, db)
    return _to_response(row, db, current_user)


@router.patch("/runners/{runner_id}/scheduling", response_model=schemas.RunnerResponse)
@require_permission("execute_flows")
def update_runner_scheduling(
    runner_id: UUID,
    body: schemas.RunnerSchedulingUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> schemas.RunnerResponse:
    """Pause new leases or opt into jobs without tags."""
    ensure_permission_in_oss(db, current_user, "execute_flows")
    row = crud_flow_runner.lock_for_change(
        db, id=runner_id, account_id=str(current_user.account_id)
    )
    if not row:
        raise HTTPException(status_code=404, detail="Runner not found")
    _check_expected_revision(row, body.expected_revision)
    updates = body.model_dump(exclude_none=True, exclude={"expected_revision"})
    row = crud_flow_runner.update(db, db_obj=row, obj_in=updates)
    emit_runner_updated(row, db)
    return _to_response(row, db, current_user)


@router.patch("/runners/{runner_id}/concurrency", response_model=schemas.RunnerResponse)
@require_permission("execute_flows")
def update_runner_concurrency(
    runner_id: UUID,
    body: schemas.RunnerConcurrencyUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Set how many executions this runner may hold at once.

    The stored value is a ceiling. A runner process started with a lower
    ``--concurrency`` still lowers it while connected; raising it here does
    not make someone's laptop run more than that process agreed to.
    """
    ensure_permission_in_oss(db, current_user, "execute_flows")
    row = crud_flow_runner.lock_for_change(
        db, id=runner_id, account_id=str(current_user.account_id)
    )
    if not row:
        raise HTTPException(status_code=404, detail="Runner not found")
    _check_expected_revision(row, body.expected_revision)
    row = crud_flow_runner.set_concurrency(db, runner=row, concurrency=body.concurrency)
    emit_runner_updated(row, db)
    return _to_response(row, db, current_user)


@router.delete("/runners/{runner_id}", response_model=schemas.RunnerDeleteResponse)
# Same tier as register and the concurrency edit, deliberately, including
# force=true. Halting another member's execution is already an execute_flows
# action: POST /flows/executions/{id}/command with "stop" is account scoped,
# not owner scoped. Force delete stops those same executions and is audited.
@require_permission("execute_flows")
def delete_runner(
    runner_id: UUID,
    force: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Delete a runner and reject its token from now on.

    A runner that holds executions is refused with 409 unless ``force`` is
    set. With ``force`` each held execution is stopped (the stop intent an
    account halt writes, settled here because the runner can no longer
    report back) and its runtime API keys are revoked. A live socket in this
    process is told which executions to halt and then closed; one on another
    replica ends on its next frame. Flows that route to the runner's labels
    see one runner fewer and fall back to their configured behaviour.
    """
    ensure_permission_in_oss(db, current_user, "execute_flows")
    account_id = current_user.account_id
    try:
        halted = crud_flow_runner.delete_runner(
            db, runner_id=runner_id, account_id=account_id, force=force
        )
    except RunnerHasLeasesError as exc:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Runner holds {len(exc.execution_ids)} active execution(s). "
                "Stop them first, or retry with force=true to halt them and "
                "delete the runner."
            ),
        ) from exc
    if halted is None:
        raise HTTPException(status_code=404, detail="Runner not found")
    crud_audit_log.log_action(
        db,
        account_id=account_id,
        user_id=current_user.id,
        action="runner_deleted",
        resource_type="flow_runner",
        resource_id=str(runner_id),
        status="success",
        details={
            "force": force,
            "halted_execution_ids": [str(value) for value in halted],
        },
    )
    emit_runner_deleted(account_id, runner_id)
    _evict_live_runner_from_worker(
        str(runner_id), RUNNER_DELETED_ERROR, [str(value) for value in halted]
    )
    return schemas.RunnerDeleteResponse(
        id=runner_id, deleted=True, halted_execution_ids=halted
    )


@router.post(
    "/runners/{runner_id}/token", response_model=schemas.RunnerRegisterResponse
)
@require_permission("execute_flows")
def rotate_runner_token(
    runner_id: UUID,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Mint a new runner token; the previous one is rejected immediately.

    Needs the runner's owner or an account administrator.

    The new token is in this response and nowhere else. A socket
    authenticated with the old token is closed: in this process now, on
    another replica at its next frame.
    """
    ensure_permission_in_oss(db, current_user, "execute_flows")
    account_id = current_user.account_id
    runner = crud_flow_runner.get(db, id=runner_id, account_id=str(account_id))
    if runner is None:
        raise HTTPException(status_code=404, detail="Runner not found")
    if not _may_receive_credential(db, runner, current_user):
        raise HTTPException(status_code=403, detail=_CREDENTIAL_REFUSED)
    token = mint_runner_token()
    row = crud_flow_runner.rotate_token(
        db,
        runner_id=runner_id,
        account_id=account_id,
        token_hash=hash_runner_token(token),
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Runner not found")
    crud_audit_log.log_action(
        db,
        account_id=account_id,
        user_id=current_user.id,
        action="runner_token_rotated",
        resource_type="flow_runner",
        resource_id=str(runner_id),
        status="success",
        details=_owner_details(row),
    )
    rotated = _to_response(row, db, current_user)
    _evict_live_runner_from_worker(str(runner_id), RUNNER_TOKEN_ROTATED_ERROR)
    response.headers["Cache-Control"] = "no-store"
    return schemas.RunnerRegisterResponse(
        **rotated.model_dump(by_alias=True), token=token
    )


@router.get("/runners/{runner_id}", response_model=schemas.RunnerResponse)
@require_permission("view_flows")
def get_runner(
    runner_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    row = crud_flow_runner.get(
        db, id=runner_id, account_id=str(current_user.account_id)
    )
    if not row or not filter_viewable(db, current_user, VISIBLE_RUNNER, [row]):
        raise HTTPException(status_code=404, detail="Runner not found")
    return _to_response(row, db, current_user)


async def _publish_flow_update(execution_id: str, payload: Dict[str, Any]) -> None:
    try:
        from preloop.sync.services.event_bus import get_nats_client

        from preloop.services.execution_realtime import stamp_execution_event_async

        payload = await stamp_execution_event_async(
            {**payload, "execution_id": execution_id}
        )
        nats_client = await get_nats_client()
        await nats_client.publish(
            f"flow-updates.{execution_id}", json.dumps(payload).encode("utf-8")
        )
    except Exception as exc:
        logger.debug("runner log NATS publish skipped: %s", type(exc).__name__)


async def persist_runner_logs(
    db: Session,
    execution_id: UUID,
    lines: list[str],
    batch_id: str | None,
) -> None:
    """Commit one bounded batch before acknowledgment; replay IDs are stable.

    Database work runs off the event loop, using this connection's session
    sequentially. Live broadcasts are best effort and share one short budget;
    clients can recover committed lines from the execution log API.
    """
    # Older runners send their bounded terminal log buffer in one frame.
    # Acknowledged peers use small batches; preserve legacy delivery without
    # permitting unbounded inserts or per-line commits.
    if batch_id is not None and not isinstance(batch_id, str):
        raise ValueError("Invalid runner log batch identity")
    limit = 128 if batch_id else 8192
    if (
        not isinstance(lines, list)
        or len(lines) > limit
        or any(
            not isinstance(line, str) or len(line.encode("utf-8")) > 66 * 1024
            for line in lines
        )
        or sum(len(line.encode("utf-8")) for line in lines) > 4 * 1024 * 1024
    ):
        raise ValueError("Invalid runner log batch")
    from preloop.models.crud.execution_credentials import for_execution

    masker = await run_in_threadpool(for_execution, db, execution_id)
    lines = masker.mask(lines)
    identity = UUID(batch_id) if batch_id else uuid4()
    entries = [
        (
            str(execution_id),
            {
                "_persistence_id": str(uuid5(execution_id, f"{identity}:{index}")),
                "type": "agent_log_line",
                "payload": {"line": line},
            },
        )
        for index, line in enumerate(lines)
    ]
    await run_in_threadpool(crud_flow_execution_log.append_logs, db, entries)

    async def broadcast() -> None:
        # Resolve once per committed batch. Older relays rely on the envelope
        # for account isolation, even for an execution-specific subject.
        scope = await execution_scope(execution_id)
        if scope is None:
            return
        account_id, flow_id = scope
        sent_at = datetime.now(timezone.utc).isoformat()
        for _, entry in entries:
            await _publish_flow_update(
                str(execution_id),
                {
                    "execution_id": str(execution_id),
                    "account_id": str(account_id),
                    "flow_id": str(flow_id),
                    "type": "agent_log_line",
                    "log_id": entry["_persistence_id"],
                    # Without a time the page sorts the line above all others.
                    "timestamp": sent_at,
                    "payload": entry["payload"],
                    # Committed above; the log persister must not store it again.
                    PERSISTED_FLAG: True,
                },
            )

    try:
        await asyncio.wait_for(broadcast(), timeout=RUNNER_LOG_BROADCAST_TIMEOUT)
    except TimeoutError:
        logger.debug("runner live log broadcast timed out for %s", execution_id)


def _org_runner_offboarding(db: Session, runner: FlowRunner) -> bool:
    """Whether an inventory-only runner's organization device must leave.

    Args:
        db: Database session.
        runner: A ``claude_org`` runner.

    Returns:
        True when its device is gone or offboarding, offboarded or opted out.
    """
    from preloop.models.crud import crud_claude_org_device

    device_id = getattr(runner, "claude_org_device_id", None)
    device = crud_claude_org_device.get(db, id=device_id) if device_id else None
    return device is None or device.bootstrap_state in (
        "offboarding",
        "offboarded",
        "opted_out",
    )


def _authenticate_runner(db: Session, runner_id: UUID, token: str) -> FlowRunner:
    row = crud_flow_runner.get(db, id=runner_id, for_connection=True)
    if not row or not hmac.compare_digest(
        str(row.token_hash or ""), hash_runner_token(token)
    ):
        raise HTTPException(status_code=401, detail="Invalid runner credentials")
    if crud_flow_runner.refuses_connection(row):
        # Retired, and nothing assigned is left to finish (work_39).
        raise HTTPException(status_code=403, detail=RUNNER_RETIRED_ERROR)
    return row


def runner_needs_lease_token(assignment: Any) -> bool:
    """True while a persisted lease has not yet started on the runner.

    Production is multi-replica: ``push_job_to_runner`` only hits the
    socket if this process holds ``_live``, so a runner with a free slot
    usually first sees a brand-new lease on the next 15s heartbeat. Mint a
    token for that unstarted lease (``reported_status`` is ``None`` or
    ``PENDING``). Skip once that job is mid-execution or terminal so
    heartbeats do not churn keys.

    Args:
        assignment: One runner assignment, or anything exposing
            ``reported_status``.

    Returns:
        True when the lease still needs a freshly minted token.
    """
    status = str(getattr(assignment, "reported_status", None) or "").strip().upper()
    return status in {"", "PENDING"}


def job_for_heartbeat_ack(
    db: Session,
    assignment: Any,
    *,
    publication_capabilities: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Job copy for a heartbeat ack; mints only while the lease is unstarted.

    Args:
        db: Database session.
        assignment: The runner assignment being replayed.
        publication_capabilities: The socket's current capability snapshot.

    Returns:
        A deliverable job copy, or None when nothing should be resent.
    """
    pending_job = getattr(assignment, "pending_job", None)
    if not pending_job:
        return None
    state = pending_job.get("_publication")
    if state and (
        state.get("phase") != "agent"
        or not runner_needs_lease_token(assignment)
        or (publication_capabilities or {}).get("helper_ready") is not True
    ):
        return None
    return job_for_runner_replay(
        db,
        pending_job=pending_job,
        mint_token=runner_needs_lease_token(assignment),
    )


def job_for_runner_replay(
    db: Session,
    *,
    pending_job: Dict[str, Any],
    mint_token: bool = False,
) -> Dict[str, Any]:
    """Copy a stored job; mint a token when the caller still needs one.

    Secrets are never persisted in ``pending_job``. Hello always mints so
    a reconnect can start the lease. Heartbeats mint only while the
    runner has not yet reported a running or terminal status; see
    ``job_for_heartbeat_ack``.
    """
    job = dict(pending_job)
    if (
        not mint_token
        or job.get("launch_version")
        or job.get("completion_protocol") == "host_exec"
    ):
        return job
    execution_id = _parse_runner_execution_id(job.get("execution_id"))
    if execution_id is None:
        return job
    execution = crud_flow_execution.get_for_runner(db, id=execution_id)
    if execution is None or getattr(execution, "flow_id", None) is None:
        return job
    flow = crud_flow.get(db, id=execution.flow_id)
    if flow is None:
        return job
    from preloop.services.flow_runtime_token import create_flow_runtime_token

    token, _ = create_flow_runtime_token(db, flow=flow, execution_id=execution.id)
    if token:
        job["account_api_token"] = token
    return job


def _parse_runner_execution_id(value: Any) -> Optional[UUID]:
    """Parse an untrusted runner execution id without breaking the WS loop."""
    try:
        return UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        return None


#: Runner -> server remote session frames (contract C, #1482). They are not
#: acknowledged: the runner re-reports live sessions on every reconnect.
RUNNER_SESSION_MESSAGE_TYPES = frozenset(
    {"session_state", "session_event", "session_turn_done"}
)


async def _deliver_session_messages(
    db: Session, websocket: WebSocket, runner: FlowRunner
) -> None:
    """Send pending remote session frames, enforcing the kill switch first."""
    from preloop.services.herdr_commands import pending_messages

    def collect() -> List[Dict[str, Any]]:
        if flows_or_tools_halted(db, runner.account_id):
            end_sessions_for_kill_switch(db, runner.account_id)
        messages = pending_runner_messages(db, runner) + pending_messages(db, runner)
        release_transaction(db)
        return messages

    for message in await run_db_off_loop(collect, session=db):
        await websocket.send_json(message)


def _record_runner_heartbeat(
    db: Session, runner: FlowRunner, raw: Dict[str, Any], connection_id: str
) -> Optional[List[UUID]]:
    """Store what a heartbeat says about the connection and its capacity.

    Args:
        db: The socket's session. Runs in a worker thread.
        runner: The connected runner.
        raw: The heartbeat frame.
        connection_id: The connection this socket was admitted with.

    Returns:
        Executions with a halt requested, or None when another connection has
        replaced this one.
    """
    capability = raw.get("publication_capabilities") or {}
    ready = (
        isinstance(capability, dict)
        and type(capability.get("version")) is int
        and capability.get("version") == 1
        and capability.get("helper_ready") is True
        and _valid_publication_helper_image(capability.get("helper_image"))
    )
    updated_capability = crud_flow_runner.set_publication_capabilities(
        db,
        runner_id=runner.id,
        expected_connection_id=connection_id,
        capabilities={
            "connection_id": connection_id,
            **(
                {
                    "version": 1,
                    "helper_ready": True,
                    "helper_image": capability["helper_image"],
                }
                if ready
                else {}
            ),
        },
    )
    if not updated_capability:
        return None
    reported = raw.get("concurrency")
    declared = (
        reported
        if isinstance(reported, int) and not isinstance(reported, bool)
        else None
    )
    crud_flow_runner.set_reported_concurrency(db, runner=runner, reported=declared)
    if raw.get("ephemeral") is True and not runner.ephemeral:
        crud_flow_runner.mark_ephemeral(db, runner_id=runner.id)
        db.refresh(runner)
    return [
        assignment.execution_id
        for assignment in list(runner.assignments or [])
        if assignment.halt_requested
    ]


def _release_finished_lease(db: Session, runner: FlowRunner, assignment: Any) -> bool:
    """Free the slot of a lease that never started and whose execution is over.

    The runner has nothing to report for such a lease, so nothing else releases
    it: it kept the slot and got a new launch, with new credentials, on every
    heartbeat.

    Args:
        db: The socket's session.
        runner: The connected runner.
        assignment: One of its assignments.

    Returns:
        True when the slot was released. The caller still names the execution
        in its halt, for a runner that is waiting for its owner's consent.
    """
    if not runner_needs_lease_token(assignment) or (assignment.pending_job or {}).get(
        "_publication"
    ):
        return False
    execution = crud_flow_execution.get_for_runner(db, id=assignment.execution_id)
    if (
        execution is None
        or execution.status not in crud_flow_execution.TERMINAL_EXECUTION_STATUSES
    ):
        return False
    crud_flow_runner.release_assignment(
        db, runner_id=runner.id, execution_id=assignment.execution_id
    )
    return True


def _build_heartbeat_reply(
    db: Session, runner: FlowRunner, raw: Dict[str, Any]
) -> tuple[Dict[str, Any], List[tuple[Dict[str, Any], bool]]]:
    """Apply the rest of a heartbeat and build its reply.

    Args:
        db: The socket's session. Runs in a worker thread.
        runner: The connected runner.
        raw: The heartbeat frame.

    Returns:
        The reply without its jobs, and each job with whether its launch still
        has to be prepared.
    """
    discovery_changed = False
    if any(
        key in raw
        for key in (
            "host_exec_profiles",
            "authorized_directories",
            "docker_available",
            "discovery_failure",
            "discovery_status",
        )
    ):
        # Each advertisement replaces only its own key: a
        # heartbeat that carries one must not drop the other.
        merged = dict(runner.capabilities or {})
        discovery_changed = _merge_discovery_failure(merged, raw)
        discovery_changed = _merge_discovery_status(merged, raw) or discovery_changed
        if "host_exec_profiles" in raw:
            merged.update(normalize_host_exec_advertisements(raw))
        if "authorized_directories" in raw:
            merged["authorized_directories"] = normalize_authorized_directories(raw)
        if "docker_available" in raw:
            merged["docker_available"] = raw["docker_available"] is True
        crud_flow_runner.update(db, db_obj=runner, obj_in={"capabilities": merged})
    _record_runner_fingerprint(db, runner, raw.get("workstation_fingerprint"))
    # Harness inventory (#1480): every heartbeat names its hash,
    # the body comes only when it changed or we asked for it.
    inventory_wanted = False
    inventory_changed = False
    if isinstance(raw.get("harness_inventory"), dict):
        inventory_changed = record_harness_inventory(
            db, runner, raw["harness_inventory"]
        )
    elif "harness_inventory_hash" in raw:
        inventory_wanted = not inventory_hash_known(
            runner, raw.get("harness_inventory_hash")
        )
    if "herdr_inventory" in raw:
        inventory_changed = (
            record_herdr_inventory(db, runner, raw["herdr_inventory"])
            or inventory_changed
        )
    else:
        inventory_changed = (
            reconcile_cached_herdr_inventory(db, runner) or inventory_changed
        )
    # Busy means no free slot, not "holds a job": a runner with
    # spare capacity must stay dispatchable while it works.
    crud_flow_runner.touch_heartbeat(
        db, runner, status="busy" if runner.free_slots <= 0 else "online"
    )
    db.refresh(runner)
    # Presence (#1506): a heartbeat means awake; OS idle time is
    # optional and only replaced when the runner sends it.
    presence_signals: Dict[str, Any] = {"sleeping": False}
    if "os_idle_seconds" in raw:
        presence_signals["os_idle_seconds"] = parse_idle_seconds(
            raw.get("os_idle_seconds")
        )
    crud_flow_runner.set_presence_signals(db, runner, **presence_signals)
    presence_changed = _refresh_presence(db, runner)
    evaluate_fleet_findings(db, account_id=runner.account_id)
    reply: Dict[str, Any] = {"type": "ack", "concurrency": runner.capacity}
    if runner.registered_by_user_id:
        from preloop.models.crud.runner_notice import recent

        reply["owner_notices"] = recent(
            db,
            account_id=runner.account_id,
            owner_user_id=runner.registered_by_user_id,
            runner_id=runner.id,
            host_only=True,
        )
    if inventory_wanted:
        reply["inventory_wanted"] = True
    if inventory_changed or presence_changed or discovery_changed:
        emit_runner_updated(runner, db)
    jobs: List[tuple[Dict[str, Any], bool]] = []
    halts = []
    for assignment in list(runner.assignments or []):
        execution_id = str(assignment.execution_id)
        if _release_finished_lease(db, runner, assignment):
            halts.append(execution_id)
            continue
        if assignment.halt_requested:
            halts.append(execution_id)
        job = job_for_heartbeat_ack(
            db,
            assignment,
            publication_capabilities=runner.publication_capabilities,
        )
        if job is not None:
            jobs.append((job, runner_needs_lease_token(assignment)))
    if halts:
        reply["halt"] = True
        reply["halt_execution_id"] = halts[0]
        reply["halt_execution_ids"] = halts
    return reply, jobs


def _finish_runner_heartbeat(db: Session, runner: FlowRunner) -> None:
    """Recheck live sessions, then end the transaction before the reply."""
    # A revoked share stops the grantee's sessions on this beat:
    # the stop frames go out with the session messages below.
    try:
        reauthorize_live_sessions(db, runner)
    except Exception:  # noqa: BLE001 - liveness must not drop
        logger.error("Runner session re-authorization failed for %s", runner.id)
        db.rollback()
    # The reply is fully built, and a stalled peer can park this
    # send for as long as the keepalive allows. Same reason as the
    # release before `receive_json`.
    release_transaction(db)


def _check_runner_connection(
    db: Session,
    runner_id: UUID,
    authenticated_hash: Optional[str],
    connection_id: str,
) -> tuple[Optional[FlowRunner], Optional[str]]:
    """Recheck, for every frame, that this socket may still speak for the runner.

    Args:
        db: The socket's session. Runs in a worker thread.
        runner_id: The connected runner.
        authenticated_hash: The credential the socket was admitted with.
        connection_id: The connection the socket was admitted with.

    Returns:
        The current runner row, or None and why the session ends.
    """
    runner = crud_flow_runner.get(db, id=runner_id, for_connection=True)
    if not runner:
        return None, "gone"
    if authenticated_hash is not None and not hmac.compare_digest(
        str(getattr(runner, "token_hash", None) or ""), authenticated_hash
    ):
        return None, RUNNER_TOKEN_ROTATED_ERROR
    if crud_flow_runner.refuses_connection(runner):
        # Retired and its assigned work has finished: end the session.
        return None, RUNNER_RETIRED_ERROR
    if (runner.publication_capabilities or {}).get("connection_id") != connection_id:
        return None, "Runner connection was replaced"
    return runner, None


def _build_runner_hello(
    db: Session, runner: FlowRunner
) -> tuple[List[tuple[UUID, Dict[str, Any]]], Dict[str, Any], List[Dict[str, Any]]]:
    """Mark the runner online and build its hello frame.

    Args:
        db: The socket's session. Runs in a worker thread.
        runner: The runner that just connected.

    Returns:
        Publication state per held execution, the hello without its jobs, and
        the held jobs whose launch still has to be prepared.
    """
    publications = [
        (assignment.execution_id, state)
        for assignment in list(runner.assignments or [])
        if (state := (assignment.pending_job or {}).get("_publication"))
    ]
    crud_flow_runner.touch_heartbeat(db, runner, status="online")
    # Reconnecting means the machine is awake again.
    crud_flow_runner.set_presence_signals(db, runner, sleeping=False)
    _refresh_presence(db, runner)
    hello: Dict[str, Any] = {
        "type": "hello",
        "runner_id": str(runner.id),
        "log_acknowledgements": True,
        # Echoed so a one-shot CI runner can tell an old control plane (which
        # would keep its row offline forever) from one that deletes it.
        "ephemeral": bool(runner.ephemeral),
    }
    db.refresh(runner)
    hello["concurrency"] = runner.capacity
    emit_runner_updated(runner, db)
    jobs = []
    halts = []
    for assignment in list(runner.assignments or []):
        execution_id = str(assignment.execution_id)
        if _release_finished_lease(db, runner, assignment):
            halts.append(execution_id)
            continue
        if assignment.halt_requested:
            halts.append(execution_id)
        job = assignment.pending_job
        if job and not job.get("_publication"):
            jobs.append(job_for_runner_replay(db, pending_job=job, mint_token=True))
    if halts:
        hello["halt"] = True
        hello["halt_execution_id"] = halts[0]
        hello["halt_execution_ids"] = halts
    return publications, hello, jobs


def _apply_runner_status(db: Session, runner: FlowRunner, raw: Dict[str, Any]) -> None:
    """Store a progress status for an execution this runner holds."""
    execution_id = _parse_runner_execution_id(raw.get("execution_id"))
    assignment = (
        runner.assignment_for(execution_id) if execution_id is not None else None
    )
    status = str(raw.get("status") or "RUNNING").upper()
    if assignment is None or status not in {"PENDING", "STARTING", "RUNNING"}:
        return
    assignment.reported_status = status
    execution = crud_flow_execution.get_for_runner(db, id=execution_id)
    if execution:
        execution.status = status
        db.add(execution)
    db.add(assignment)
    db.commit()


def _record_runner_markers(
    db: Session,
    runner: FlowRunner,
    assignment: Any,
    execution_id: Optional[UUID],
    lines: List[str],
) -> None:
    """Record what the log lines of a leased execution hand off."""
    execution = crud_flow_execution.get_for_runner(
        db, id=execution_id, account_id=str(runner.account_id)
    )
    if execution is not None:
        for line in lines:
            record_runner_handoff_markers(
                db,
                execution,
                line,
                isolated_publication=bool(
                    (assignment.pending_job or {}).get("_publication")
                ),
            )
    # Marker helpers may flush or commit. End even a read-only
    # lookup transaction before waiting on network input again.
    db.commit()


def _record_runner_sleep(db: Session, runner: FlowRunner) -> None:
    """Store that the host is about to suspend."""
    crud_flow_runner.set_presence_signals(db, runner, sleeping=True)
    if _refresh_presence(db, runner):
        emit_runner_updated(runner, db)
    _mark_sessions_away(db, runner)
    release_transaction(db)


def _record_runner_offline(db: Session, runner_id: UUID, connection_id: str) -> None:
    """Mark the runner offline unless a newer connection has replaced this one."""
    if crud_flow_runner.set_publication_capabilities(
        db,
        runner_id=runner_id,
        capabilities={},
        expected_connection_id=connection_id,
        offline=True,
    ):
        row = crud_flow_runner.get_fresh(db, runner_id=runner_id)
        if row:
            _refresh_presence(db, row)
            emit_runner_updated(row, db)


@router.websocket("/runners/{runner_id}/ws")
async def runner_ws(
    websocket: WebSocket,
    runner_id: UUID,
    db: Session = Depends(get_db),
):
    """Durable control channel: heartbeat, lease, logs, complete, halt."""
    await websocket.accept()
    token = websocket.query_params.get("token") or websocket.headers.get(
        "x-runner-token", ""
    )
    try:
        runner = await run_db_off_loop(
            lambda: _authenticate_runner(db, runner_id, token), session=db
        )
    except HTTPException:
        await websocket.send_json({"type": "error", "error": "unauthorized"})
        await websocket.close(code=1008)
        return

    if is_inventory_only_runner(runner) and await run_db_off_loop(
        partial(_org_runner_offboarding, db, runner), session=db
    ):
        await websocket.send_json({"type": "offboard"})
        await websocket.close(code=1000)
        return

    runner_key = str(runner.id)
    # The credential this session was admitted with. A rotation or a
    # re-registration replaces the hash; the session must not outlive it.
    authenticated_hash = getattr(runner, "token_hash", None)
    if not isinstance(authenticated_hash, str):
        authenticated_hash = None
    previous_models = _model_connections.pop(runner_key, None)
    if previous_models is not None:
        await previous_models.close()
    connection_id = secrets.token_hex(32)

    def claim_connection() -> tuple[UUID, bool, bool]:
        crud_flow_runner.set_publication_capabilities(
            db, runner_id=runner.id, capabilities={"connection_id": connection_id}
        )
        capabilities = getattr(runner, "capabilities", None) or {}
        return (
            runner.account_id,
            capabilities.get("model_proxy_version") == 1,
            capabilities.get("mcp_proxy_version") == 1,
        )

    account_id, proxies_models, proxies_mcp = await run_db_off_loop(
        claim_connection, session=db
    )
    model_connection = RunnerModelConnection(
        websocket,
        str(account_id),
        runner_key,
        credential_hash=authenticated_hash,
        connection_id=connection_id,
    )
    if proxies_models:
        try:
            await asyncio.wait_for(model_connection.start(), timeout=3)
        except Exception:
            logger.warning("Runner model transport unavailable")
    if previous_mcp := _mcp_connections.pop(runner_key, None):
        await previous_mcp.close()
    mcp = RunnerMCPBridge(
        websocket, account_id, runner_id, connection_id, authenticated_hash
    )
    if proxies_mcp:
        try:
            await asyncio.wait_for(mcp.start(), 3)
        except (TimeoutError, OSError, nats.errors.Error):
            logger.warning("Runner MCP transport unavailable")
    _mcp_connections[runner_key] = mcp
    _model_connections[runner_key] = model_connection
    _live[runner_key] = websocket
    # One controller per job, not per socket: a runner may hold several
    # executions at once and each publication has its own nonce, writer
    # credential and expiry task.
    publications: Dict[str, PrivatePublicationController] = {}

    def publication_for(execution_id: Any) -> PrivatePublicationController:
        """The controller for one execution on this socket, created on demand."""
        key = str(execution_id)
        controller = publications.get(key)
        if controller is None:
            controller = PrivatePublicationController(
                db,
                runner_id=runner_id,
                account_id=account_id,
                connection_id=connection_id,
            )
            publications[key] = controller
        return controller

    async def close_publication(execution_id: Any) -> None:
        """Close and forget one execution's controller."""
        controller = publications.pop(str(execution_id), None)
        if controller is not None:
            await controller.close()

    async def close_all_publications() -> None:
        """Close every controller this socket opened."""
        for key in list(publications):
            controller = publications.pop(key, None)
            if controller is not None:
                await controller.close()

    held_publications, hello, held_jobs = await run_db_off_loop(
        partial(_build_runner_hello, db, runner), session=db
    )
    for held_id, state in held_publications:
        controller = publication_for(held_id)
        controller.execution_id = held_id
        controller.nonce = state["nonce"]
    # Replay every held job. ``job`` is the first one so a single-slot CLI
    # that predates concurrency still resumes; ``jobs`` carries them all.
    replays = [await prepare_runner_delivery(db, job) for job in held_jobs]
    if replays:
        hello["job"] = replays[0]
        hello["jobs"] = replays
    # Sending is a network wait too. A runner that is connected but not reading
    # (a closed laptop) applies backpressure here, so the reads that built this
    # payload must not still be holding their locks while we block on the peer.
    await run_db_off_loop(partial(release_transaction, db), session=db)
    await websocket.send_json(hello)
    # Remote session commands written while the runner was away (or by a
    # replica that does not hold this socket). Same path as every heartbeat,
    # so the account kill switch is enforced before anything is replayed.
    await _deliver_session_messages(db, websocket, runner)

    try:
        while True:
            # A heartbeat arrives every few seconds; between two of them this
            # handler must not be "idle in transaction". The reads that build
            # the previous reply (runner, assignments, executions) would
            # otherwise keep AccessShareLock on those tables for the whole
            # quiet gap, which is long enough to block an `ALTER TABLE` during
            # a rolling upgrade and, through it, every query behind it.
            if db.in_transaction():
                await run_db_off_loop(partial(release_transaction, db), session=db)
            raw = await websocket.receive_json()
            if websocket in _evicted:
                # Closed by a delete or a token rotation while waiting.
                break
            msg_type = str(raw.get("type") or "")
            if msg_type in ("mcp_response", "mcp_ready"):
                if _live.get(runner_key) is websocket:
                    mcp.response(raw)
                continue
            if msg_type == "model_response":
                # Starts revalidate the credential and connection in CRUD;
                # revocation/replacement closes pending calls, and heartbeats
                # retain the cross-worker credential check. Token frames must
                # not each acquire a database connection.
                if _live.get(runner_key) is websocket:
                    model_connection.response(raw)
                continue
            admitted, refusal = await run_db_off_loop(
                partial(
                    _check_runner_connection,
                    db,
                    runner_id,
                    authenticated_hash,
                    connection_id,
                ),
                session=db,
            )
            if admitted is None:
                await websocket.send_json({"type": "error", "error": refusal})
                break
            runner = admitted
            if msg_type.startswith("publication_"):
                execution_id = _parse_runner_execution_id(raw.get("execution_id"))
                controller = publication_for(execution_id)
                try:
                    publication_reply = await controller.handle(raw)
                    await websocket.send_json(publication_reply)
                except (PublicationError, ValueError):
                    await close_publication(execution_id)
                    await websocket.send_json(
                        {
                            "type": "error",
                            "error": "Publication protocol rejected; recovery retained",
                        }
                    )
                continue

            if (
                msg_type == "heartbeat"
                and is_inventory_only_runner(runner)
                and await run_db_off_loop(
                    partial(_org_runner_offboarding, db, runner), session=db
                )
            ):
                # Older CLIs ignore the frame; they learn through 410 and
                # the revoked credential instead.
                await websocket.send_json({"type": "offboard"})
                break
            if msg_type == "heartbeat":
                halted = await run_db_off_loop(
                    partial(_record_runner_heartbeat, db, runner, raw, connection_id),
                    session=db,
                )
                if halted is None:
                    break
                for halted_id in halted:
                    await close_publication(halted_id)
                reply, jobs = await run_db_off_loop(
                    partial(_build_heartbeat_reply, db, runner, raw), session=db
                )
                heartbeat_jobs = [
                    await prepare_runner_delivery(db, job) if unstarted else job
                    for job, unstarted in jobs
                ]
                if heartbeat_jobs:
                    reply["job"] = heartbeat_jobs[0]
                    reply["jobs"] = heartbeat_jobs
                await run_db_off_loop(
                    partial(_finish_runner_heartbeat, db, runner), session=db
                )
                await websocket.send_json(reply)
                await _deliver_session_messages(db, websocket, runner)
                continue

            if msg_type == "herdr_prompt_result":
                from preloop.services.herdr_commands import apply_result

                await run_db_off_loop(
                    partial(apply_result, db, runner, raw), session=db
                )
                await websocket.send_json({"type": "ack"})
                continue

            if msg_type in RUNNER_SESSION_MESSAGE_TYPES:
                for session_reply in await run_db_off_loop(
                    partial(apply_runner_session_message, db, runner, raw), session=db
                ):
                    await websocket.send_json(session_reply)
                # A state change can make a queued turn deliverable.
                await _deliver_session_messages(db, websocket, runner)
                continue

            if msg_type == "status":
                await run_db_off_loop(
                    partial(_apply_runner_status, db, runner, raw), session=db
                )
                await websocket.send_json({"type": "ack"})
                continue

            if msg_type == "logs":
                execution_id = _parse_runner_execution_id(raw.get("execution_id"))
                lines = raw.get("lines") or []
                assignment = (
                    await run_db_off_loop(
                        partial(runner.assignment_for, execution_id), session=db
                    )
                    if execution_id is not None
                    else None
                )
                if assignment is not None:
                    try:
                        await persist_runner_logs(
                            db, execution_id, lines, raw.get("batch_id")
                        )
                    except (ValueError, TypeError):
                        await websocket.send_json(
                            {
                                "type": "error",
                                "error": "Invalid runner log batch",
                                "batch_id": raw.get("batch_id"),
                            }
                        )
                        continue
                    await run_db_off_loop(
                        partial(
                            _record_runner_markers,
                            db,
                            runner,
                            assignment,
                            execution_id,
                            lines,
                        ),
                        session=db,
                    )
                await run_db_off_loop(partial(release_transaction, db), session=db)
                await websocket.send_json(
                    {
                        "type": "logs_ack" if raw.get("batch_id") else "ack",
                        "execution_id": raw.get("execution_id"),
                        "batch_id": raw.get("batch_id"),
                    }
                )
                continue

            if msg_type == "unregister":
                await close_all_publications()
                if crud_flow_runner.set_publication_capabilities(
                    db,
                    runner_id=runner.id,
                    capabilities={},
                    expected_connection_id=connection_id,
                    offline=True,
                    clear_lease=True,
                ):
                    fresh_runner = crud_flow_runner.get_fresh(db, runner_id=runner_id)
                    if fresh_runner is not None:
                        emit_runner_updated(fresh_runner, db)
                        # A one-shot runner said goodbye on purpose: the
                        # process is gone, so this row goes with it instead of
                        # waiting out the heartbeat grace. Only this row: a
                        # sibling CI job in the same account may still be
                        # waiting idle for its own execution.
                        if fresh_runner.ephemeral:
                            crud_flow_runner.delete_ephemeral(
                                db, runner_id=fresh_runner.id
                            )
                await websocket.send_json({"type": "ack"})
                break

            if msg_type == "complete":
                execution_id = _parse_runner_execution_id(raw.get("execution_id"))
                assignment = (
                    runner.assignment_for(execution_id)
                    if execution_id is not None
                    else None
                )
                if assignment is None:
                    await websocket.send_json({"type": "ack"})
                    continue
                # A normalized failure is not runtime termination evidence.
                # Keep the lease and halt intent until the owner acknowledges
                # an actual terminal outcome.
                if str(raw.get("status") or "").upper() not in {
                    "SUCCEEDED",
                    "FAILED",
                    "STOPPED",
                }:
                    await websocket.send_json(
                        {"type": "error", "error": "Invalid runner completion status"}
                    )
                    continue
                # Snapshot the leased job before close/clear_lease commit so
                # evidence_direct_upload and isolated flags stay local.
                leased_job = (
                    deepcopy(assignment.pending_job)
                    if isinstance(assignment.pending_job, Mapping)
                    else None
                )
                status, completion_error, result = finalize_runner_completion(
                    raw, pending_job=leased_job
                )
                isolated = bool((leased_job or {}).get("_publication"))
                execution = crud_flow_execution.get_for_runner(
                    db, id=execution_id, account_id=str(runner.account_id), refresh=True
                )
                prompt = None
                trigger_payload = None
                flow = None
                if execution is not None:
                    trigger_payload = execution.trigger_event_details
                    flow = crud_flow.get(
                        db, id=execution.flow_id, account_id=str(runner.account_id)
                    )
                    if flow is not None:
                        prompt = flow.prompt_template
                    from preloop.services.host_exec_gateway import (
                        apply_host_gateway_metering,
                        count_gateway_requests_settled,
                    )

                    gateway_requests = await count_gateway_requests_settled(
                        db,
                        execution_id=execution_id,
                        pending_job=leased_job,
                        status=status,
                        result=result if isinstance(result, dict) else None,
                    )

                    # Server truth: count this run's gateway rows, and fail a
                    # host run that bypassed the gateway (gateway_bypassed).
                    status, completion_error, result = apply_host_gateway_metering(
                        db,
                        status=status,
                        error=completion_error,
                        result=result if isinstance(result, dict) else None,
                        pending_job=leased_job,
                        agent_config=getattr(flow, "agent_config", None),
                        execution_id=execution_id,
                        request_count=gateway_requests,
                    )
                result_artifact = result if isinstance(result, dict) else None
                approvals, authority = resolve_persist_authority(
                    result_artifact, db, execution_id, prompt=prompt
                )
                decision = apply_cra_persist_boundary(
                    result_artifact,
                    prompt=prompt,
                    trigger_payload=trigger_payload,
                    platform_approvals=approvals,
                    authority=authority,
                    execution_runner=derive_execution_runner(
                        runner_id=runner.id,
                        agent_session_reference=getattr(
                            execution, "agent_session_reference", None
                        ),
                    ),
                )
                result = decision.artifact
                status, completion_error = apply_cra_fail_closed_completion(
                    status, completion_error, decision
                )
                if isolated:
                    if status == "SUCCEEDED":
                        try:
                            trusted_private_receipt(execution)
                        except (PublicationError, AttributeError):
                            status = "FAILED"
                            completion_error = (
                                "Private publication completion was not acknowledged"
                            )
                    await close_publication(execution_id)
                # The monitor may have timed out or cancelled this execution
                # before its owner finally reports exit. Confirm termination
                # and release the lease without replacing that terminal result.
                execution = crud_flow_execution.lock_for_runner_completion(
                    db, execution_id=execution_id, account_id=runner.account_id
                )
                if execution is None:
                    db.rollback()
                    await websocket.send_json(
                        {"type": "error", "error": "Runner execution no longer exists"}
                    )
                    break
                already_terminal = execution.status in {
                    "SUCCEEDED",
                    "FAILED",
                    "STOPPED",
                    "CANCELLED",
                    "TIMEOUT",
                    "TIMED_OUT",
                    "ABORTED",
                }
                if not crud_flow_runner.set_publication_capabilities(
                    db,
                    runner_id=runner.id,
                    capabilities=runner.publication_capabilities,
                    expected_connection_id=connection_id,
                    clear_lease=True,
                    execution_id=execution_id,
                    commit=False,
                ):
                    db.rollback()
                    break
                if already_terminal:
                    crud_flow_execution.confirm_stop(
                        db, execution_id=execution_id, commit=False
                    )
                    if isinstance(result, dict):
                        attach_interrupted_runner_result(
                            db,
                            execution,
                            flow=flow,
                            result=result,
                            validated_elsewhere=not decision.validation.skipped,
                        )
                else:
                    crud_flow_execution.refresh_runner_metadata(db, execution)
                    apply_runner_completion_to_execution(
                        db,
                        execution,
                        account_id=runner.account_id,
                        status=status,
                        error=completion_error,
                        result=result if isinstance(result, dict) else None,
                        message=raw,
                        pending_job=leased_job,
                    )
                crud_api_key.deactivate_runtime_keys_for_flow_execution(
                    db,
                    account_id=runner.account_id,
                    execution_id=execution_id,
                    attempt_id=execution.runtime_attempt_id,
                    commit=False,
                )
                db.commit()
                if (leased_job or {}).get("host_exec_read_only"):
                    from preloop.services.read_only_review import (
                        revoke_delivered_read_leases,
                    )

                    await revoke_delivered_read_leases(execution_id)
                fresh_runner = crud_flow_runner.get_fresh(db, runner_id=runner_id)
                if fresh_runner is not None:
                    emit_runner_updated(fresh_runner, db)
                await websocket.send_json({"type": "ack"})
                continue

            if msg_type == "going_to_sleep":
                await mcp.close()
                # Presence (#1506): the host is about to suspend. Stored so
                # the drop that follows reads as asleep, not offline, and so
                # routing stops sending it new work right away.
                await run_db_off_loop(
                    partial(_record_runner_sleep, db, runner), session=db
                )
                await websocket.send_json({"type": "ack"})
                continue

            await websocket.send_json({"type": "error", "error": f"unknown {msg_type}"})
    except WebSocketDisconnect:
        await run_db_off_loop(db.rollback, releasing_connection=True)
        logger.info("runner %s disconnected", runner_id)
    except Exception:
        await run_db_off_loop(db.rollback, releasing_connection=True)
        raise
    finally:
        try:
            await close_all_publications()
        except PublicationError:
            logger.warning(
                "Private publication credential cleanup failed for runner %s", runner_id
            )
        finally:
            if _mcp_connections.get(runner_key) is mcp:
                _mcp_connections.pop(runner_key, None)
            await mcp.close()
            if _model_connections.get(runner_key) is model_connection:
                _model_connections.pop(runner_key, None)
            await model_connection.close()
            _release_live_runner(runner_key, websocket)
            await run_db_off_loop(
                partial(_record_runner_offline, db, runner_id, connection_id),
                session=db,
            )


def _mark_sessions_away(db: Session, runner: FlowRunner) -> None:
    """Show the runner's remote sessions as ``runner_away`` (#1509).

    Best effort: the sweep marks them within a minute or two if this fails.
    A plain disconnect is left to the sweep, so a network blip that
    reconnects at once does not flap the session state.

    Args:
        db: Database session.
        runner: A runner that just said ``going_to_sleep``.
    """
    try:
        mark_sessions_away(db, runner)
    except Exception:  # noqa: BLE001 - the sweep repeats it
        logger.error("Marking sessions away failed for runner %s", runner.id)
        db.rollback()


async def push_job_to_runner(runner_id: UUID, job: Dict[str, Any]) -> bool:
    ws = _live.get(str(runner_id))
    if not ws:
        return False
    try:
        await ws.send_json({"type": "job", "job": job})
        return True
    except Exception:
        return False
