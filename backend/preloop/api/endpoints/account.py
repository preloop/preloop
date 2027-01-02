"""Account-related endpoints."""

import re
import asyncio
import logging
import threading
import time
import secrets
import anyio.from_thread
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from uuid import UUID
from typing import Annotated, Any, Literal, Optional

from preloop.models.crud.member_display import member_name, names_for_ids
from preloop.api.endpoints import agent_access, connection_note
from preloop.services.agent_offboard_flows import offboard_flows
from preloop.services.fleet_findings import evaluate_fleet_findings
from preloop.schemas.ai_model import (
    ANTHROPIC_CLAUDE_CODE_OAUTH_TYPE,
    OPENAI_CODEX_OAUTH_TYPE,
)
from preloop.services.built_in_models import (
    built_in_models_enabled,
    is_available_built_in_model,
)

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Body,
    Depends,
    HTTPException,
    Path,
    Query,
    Response,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr, Field, ValidationError, field_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import (
    get_current_active_user,
    get_current_active_user_optional,
)
from preloop.api.common import get_account_for_user
from preloop.api.loop_safety import run_db_off_loop
from preloop.config import settings
from preloop.models.crud import (
    crud_discovered_agent_candidate,
    crud_account,
    crud_ai_model,
    crud_api_key,
    crud_refused_credential,
    crud_api_usage,
    crud_attention_dismissal,
    crud_audit_log,
    crud_approval_request,
    crud_approval_workflow,
    crud_flow,
    crud_managed_agent,
    crud_managed_agent_ai_model_binding,
    crud_managed_agent_credential,
    crud_managed_agent_enrollment,
    crud_runtime_session,
    crud_runtime_session_activity,
    crud_runtime_session_artifact,
    crud_user,
    server_access,
    tool_sets,
)
from preloop.models.db.session import get_db_session, get_session_factory
from preloop.models.crud.approval_request import local_prompt_outcome
from preloop.models.crud.billing import billing
from preloop.models.crud.console_inbox_usage import (
    answered_models,
    zero_price_item_id,
)
from preloop.models import models
from preloop.models.models.account import Account
from preloop.models.models.attention_dismissal import AttentionDismissal
from preloop.models.models.user import User as UserModel
from preloop.plugins.account_hooks import (
    VISIBLE_FLOW,
    VISIBLE_MANAGED_AGENT,
    filter_viewable,
    get_authorizer,
)
from preloop.schemas.attention import (
    ExtensionAttentionItem,
    AttentionDismissalListResponse,
    AttentionDismissalResponse,
    AttentionDismissalUpsertRequest,
    ZeroPriceModel,
)
from preloop.schemas.resource_share import SharedResourceRead
from preloop.schemas.spend import (
    TrafficCountResponse,
    TrafficCoverageResponse,
    TrafficPageResponse,
    TrafficRequest,
)
from preloop.schemas.weekly_report import (
    WeeklyReportPreferences,
    WeeklyReportPreferencesUpdate,
)

from preloop.schemas.gateway_usage import (
    OffboardFlowPlan,
    AccountManagedAgentListResponse,
    AccountGatewayUsageSearchResponse,
    AccountGatewayUsageSummaryResponse,
    AccountRateLimitReportResponse,
    AccountRuntimeSessionDetailResponse,
    AccountRuntimeSessionListResponse,
    GatewayTokenUsage,
    ManagedAgentCredentialCreateRequest,
    ManagedAgentCredentialCreateResponse,
    ManagedAgentCredentialFirstUse,
    ManagedAgentCredentialSummary,
    ManagedAgentDetailResponse,
    ManagedAgentPrivateServers,
    ManagedAgentToolSetup,
    ManagedAgentEnrollmentCancelRequest,
    ManagedAgentEnrollmentCancelResponse,
    ManagedAgentEnrollmentCreateRequest,
    ManagedAgentManualSetupPending,
    ManagedAgentManualSetupResponse,
    ManagedAgentOnboardingRollbackRequest,
    ManagedAgentOnboardingRollbackResponse,
    RuntimeSessionSubscriptionUsage,
    RuntimeSessionInteractions,
    OnboardingCleanupRemoved,
    OnboardingCreatedResources,
    ManagedAgentEnrollmentRestoreRequest,
    ManagedAgentEnrollmentSummary,
    ManagedAgentModelBindingSummary,
    ManagedAgentModelBindingSyncRequest,
    ManagedAgentDeviceLinkFields,
    ManagedAgentEnrollmentValidateRequest,
    ManagedAgentIdentityMutationCounts,
    ManagedAgentMergeRequest,
    ManagedAgentMergeResponse,
    ManagedAgentRegisterRequest,
    ManagedAgentRekeyRequest,
    ManagedAgentRekeyResponse,
    ManagedAgentServerActivitySummary,
    ManagedAgentSummary,
    ManagedAgentToolActivitySummary,
    ManagedAgentUpdateRequest,
    ManagedAgentUsageAggregate,
    ManagedAgentUsageByModel,
    RuntimeSessionActivityListResponse,
    RuntimeSessionInteractionSummary,
    RuntimeSessionCacheSummary,
    RuntimeSessionRequestCache,
    RuntimeSessionRequestItem,
    RuntimeSessionRequestListResponse,
    RuntimeSessionRequestTool,
    RuntimeSessionSummaryInsight,
    RuntimeSessionSummary,
    RuntimeSessionEndAgent,
    RuntimeSessionEndEffect,
    RuntimeSessionUpdateRequest,
    DashboardTelemetryResponse,
)
from preloop.schemas.subject_governance import (
    CLAUDE_CODE_PROMPTS_ASK,
    AccountGovernanceDefaults,
    AccountGovernanceDefaultsResponse,
    FlowGovernanceResponse,
    SubjectGovernanceConfig,
    AgentToolLimitView,
    SubjectGovernanceResponse,
)
from preloop.services.analytics_history import (
    history_cutoff,
    require_session_history,
)
from preloop.services.approval_review import EMAIL_CONTENT_SETTING
from preloop.services.account_realtime import (
    ACCOUNT_TOPIC_MANAGED_AGENTS,
    ACCOUNT_TOPIC_AUDIT,
    ACCOUNT_TOPIC_RUNTIME_SESSIONS,
    build_account_event,
    emit_account_event,
)
from preloop.services.agent_control_presence import control_heartbeat_is_fresh
from preloop.services.gateway_event_history import elide_replayed_history
from preloop.services.account_governance_cache import (
    invalidate_account_governance_cache,
)
from preloop.services import (
    delivery_report_views,
    operator_notes,
    question_defaults,
)
from preloop.services.event_webhooks.emitters import emit_session_ended
from preloop.services.spend_outliers import (
    record_dismissal as record_spend_outlier_dismissal,
)
from preloop.services.cache_accounting import (
    build_request_cache_accounting,
    summarize_session_cache,
)
from preloop.services.artifact_media import ARTIFACT_KINDS
from preloop.services.aux_model_retry import call_with_aux_retry
from preloop.models.crud.model_alias import alias_renames, current_alias
from preloop.models.crud.managed_agent_enrollment import (
    ENROLLMENT_STATUS_CANCELLED,
    ENROLLMENT_STATUS_EXPIRED,
    ENROLLMENT_STATUS_PENDING_LOCAL_CONFIG,
)
from preloop.services.agent_connection_state import (
    _enrollment_section,
    _managed_agent_onboarding_flags,
    onboarding_with_calls,
    _managed_agent_live_validation_state,
)
from preloop.services import managed_agent_onboarding_cleanup as onboarding_cleanup
from preloop.services.managed_agent_manual_setup import (
    build_manual_setup_baseline,
    resume_command,
)
from preloop.services.managed_agent_identity import (
    ManagedAgentIdentityError,
    PrincipalIdentity,
    merge_managed_agents,
    rekey_managed_agent,
)
from preloop.services.model_credentials import (
    build_aux_kwargs,
    check_reasoning_model_empty_content,
    resolve_model_call_credentials,
)
from preloop.services.gateway_usage_access import gateway_usage_scope
from preloop.services.model_gateway_usage import ModelGatewayUsageService
from preloop.services.runtime_session_explorer import RuntimeSessionExplorerService
from preloop.services.session_summary_read import read_control_summary, summary_from_row
from preloop.services.runtime_session_visibility import (
    can_view_session_cost,
    gateway_metadata,
    include_opening_prompts,
    private_session_response,
    project_session_list,
    require_session_reader,
)
from preloop.services.session_reader import require_active_member
from preloop.services.policy.defaults import POLICY_DEFAULTS_META_KEY, parse_defaults
from preloop.services.model_access import agent_model_access
from preloop.services.model_policy_audit import audit_model_policy_change
from preloop.services.outbound import model_call
from preloop.services.subject_governance import (
    ACCOUNT_DEFAULTS_KEY,
    keep_omitted_fields,
    SUBJECT_TYPE_FLOWS,
    SUBJECT_TYPE_MANAGED_AGENTS,
    claude_code_prompts_value,
    get_account_governance_defaults,
    get_subject_governance,
    governance_revision,
    normalize_subject_governance_store,
    set_account_governance_defaults,
    set_subject_governance,
)
from preloop.services.agent_visibility import (
    AgentAccess,
    agent_fact_allowed,
    agent_write_summary,
    require_agent_reader,
)
from preloop.services.member_scope import (
    can_manage_any_agent,
    own_work_user_id,
    restrict_session_list,
    visible_session_ids,
    ensure_can_manage_agent,
    ensure_rules_preserved,
    ensure_can_manage_agents,
)
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission
from preloop.utils.redaction import redact_dict
from preloop.schemas.gateway_usage import GatewayUsageBreakdown
from preloop.api.heavy_routes import heavy_route
from preloop.api.permission_dependencies import permission_checked

from preloop.schemas.approval_readiness import ApprovalReadiness
from preloop.services.approval_readiness import describe_readiness, native_workflow
from preloop.services.agent_control_dispatch import (
    build_control_capabilities,
    offline_reason_code,
    reported_choices,
)

logger = logging.getLogger(__name__)

router = APIRouter()
router.include_router(agent_access.router)
router.include_router(connection_note.router)
public_router = APIRouter()  # Public endpoints (no auth required)

AGENT_CONTROL_INPUT_MODES = ["text", "voice_transcript"]
AGENT_CONTROL_OUTPUT_MODES = ["event", "status", "text"]
AGENT_CONTROL_SUPPORTED_AGENT_KINDS = {
    "hermes",
    "openclaw",
    "claude_code",
    "opencode",
    "pi",
    "deepseek",
    "nanobot",
    "codex",
}
AGENT_CONTROL_STATE_UNSUPPORTED = "unsupported"
AGENT_CONTROL_STATE_INSTALL_PENDING = "install_pending"
AGENT_CONTROL_STATE_PLUGIN_CONFIGURED = "plugin_configured"
AGENT_CONTROL_STATE_PLUGIN_CONNECTED = "plugin_connected"


def _managed_agent_model_routing_disabled(
    latest_enrollment: Optional[dict], model_gateway_configured: bool
) -> bool:
    """Return True when model routing was turned off on purpose at onboarding.

    The CLI records ``model_routing_disabled`` when the operator chose a level
    without model routing (native, tools, ``--no-model-routing``). Such an
    agent keeps its own model login; it is not missing a gateway.

    Args:
        latest_enrollment: The agent's latest enrollment summary.
        model_gateway_configured: Whether traffic is routed after all.

    Returns:
        Whether the console should present routing as declined.
    """
    if model_gateway_configured or not latest_enrollment:
        return False
    validation = _enrollment_section(latest_enrollment, "validation_result")
    return validation.get("model_routing_disabled") is True


def _lookup_nested_string(root: dict, *path: str) -> Optional[str]:
    current = root
    for key in path[:-1]:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    if not isinstance(current, dict):
        return None
    value = current.get(path[-1])
    return value.strip() if isinstance(value, str) and value.strip() else None


def _normalize_gateway_model_alias(alias: Optional[str]) -> Optional[str]:
    from preloop.services.model_pricing import normalize_gateway_model_alias

    return normalize_gateway_model_alias(alias)


def _managed_agent_configured_model_alias(
    latest_enrollment: Optional[dict],
) -> Optional[str]:
    if not latest_enrollment:
        return None

    managed_config = (
        latest_enrollment.get("managed_config")
        if isinstance(latest_enrollment.get("managed_config"), dict)
        else {}
    )
    candidates = [
        _lookup_nested_string(managed_config, "env", "ANTHROPIC_MODEL"),
        _lookup_nested_string(managed_config, "model"),
        _lookup_nested_string(managed_config, "model", "name"),
        _lookup_nested_string(managed_config, "agents", "defaults", "model"),
        _lookup_nested_string(managed_config, "agents", "defaults", "model", "primary"),
    ]
    for candidate in candidates:
        normalized = _normalize_gateway_model_alias(candidate)
        if normalized:
            return normalized
    return None


def _ai_model_meta_lookup(ai_model: Any, *path: str) -> Optional[str]:
    meta_data = ai_model.meta_data if isinstance(ai_model.meta_data, dict) else {}
    current: Any = meta_data
    for key in path[:-1]:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    if not isinstance(current, dict):
        return None
    value = current.get(path[-1])
    return value.strip() if isinstance(value, str) and value.strip() else None


def _gateway_model_names(ai_model: Any) -> list[str]:
    """Return the configured alias, then the names it had before a rename."""
    from preloop.services.model_runtime_resolver import renamed_from

    current = _ai_model_meta_lookup(ai_model, "gateway", "model_alias")
    names = (
        _normalize_gateway_model_alias(name)
        for name in ([current] if current else []) + renamed_from(ai_model)
    )
    return [name for name in names if name]


def _models_by_gateway_name(models: list[Any], alias: Optional[str]) -> list[Any]:
    """Return the models a stored alias names; a current name comes first."""
    named = [
        (ai_model, _ai_model_meta_lookup(ai_model, "gateway", "model_alias"))
        for ai_model in models
        if alias in _gateway_model_names(ai_model)
    ]
    current = [
        ai_model
        for ai_model, name in named
        if _normalize_gateway_model_alias(name) == alias
    ]
    return current or [ai_model for ai_model, _ in named]


def _managed_agent_configured_model_id_from_models(
    models: list[Any],
    *,
    agent_id: str,
    configured_model_alias: Optional[str],
) -> Optional[str]:
    """Resolve configured model id from a preloaded account model list."""
    normalized_alias = _normalize_gateway_model_alias(configured_model_alias)

    best_match: Optional[Any] = None
    for ai_model in models:
        managed_agent_id = _ai_model_meta_lookup(ai_model, "managed_agent_id")
        names = _gateway_model_names(ai_model) or [None]
        if managed_agent_id == agent_id and normalized_alias in names:
            return str(ai_model.id)
        if managed_agent_id == agent_id and best_match is None:
            best_match = ai_model

    if best_match is not None:
        return str(best_match.id)

    if normalized_alias is None:
        return None

    alias_matches = _models_by_gateway_name(models, normalized_alias)
    if len(alias_matches) == 1:
        return str(alias_matches[0].id)
    return None


def _managed_agent_configured_model_id(
    db: Session,
    *,
    account_id: str,
    agent_id: str,
    configured_model_alias: Optional[str],
) -> Optional[str]:
    models = crud_ai_model.get_by_account(db, account_id=account_id)
    return _managed_agent_configured_model_id_from_models(
        models,
        agent_id=agent_id,
        configured_model_alias=configured_model_alias,
    )


def _managed_agent_binding_summary(binding: Any) -> ManagedAgentModelBindingSummary:
    """Normalize one explicit binding row for API responses."""
    ai_model = getattr(binding, "ai_model", None)
    return ManagedAgentModelBindingSummary(
        id=str(binding.id),
        ai_model_id=str(binding.ai_model_id) if binding.ai_model_id else None,
        binding_type=binding.binding_type,
        config_key=binding.config_key,
        gateway_alias=binding.gateway_alias,
        is_primary=binding.is_primary,
        status=binding.status,
        provider_name=getattr(ai_model, "provider_name", None),
        model_identifier=getattr(ai_model, "model_identifier", None),
        ai_model_name=getattr(ai_model, "name", None),
        first_seen_at=binding.first_seen_at,
        last_seen_at=binding.last_seen_at,
    )


def _managed_agent_configured_models_from_cache(
    *,
    agent_id: str,
    binding_rows: list[Any],
    latest_enrollment: Optional[dict],
    account_models: list[Any],
) -> list[ManagedAgentModelBindingSummary]:
    """Return configured-model bindings using preloaded rows and models."""
    if binding_rows:
        return [_managed_agent_binding_summary(binding) for binding in binding_rows]

    if latest_enrollment:
        validation = _enrollment_section(latest_enrollment, "validation_result")
        if validation.get("model_routing_disabled") is True:
            return []

    configured_alias = _managed_agent_configured_model_alias(latest_enrollment)
    configured_model_id = _managed_agent_configured_model_id_from_models(
        account_models,
        agent_id=agent_id,
        configured_model_alias=configured_alias,
    )
    if configured_alias is None and configured_model_id is None:
        return []

    ai_model = None
    if configured_model_id is not None:
        for candidate in account_models:
            if str(candidate.id) == configured_model_id:
                ai_model = candidate
                break

    return [
        ManagedAgentModelBindingSummary(
            id=f"legacy-{agent_id}-{configured_alias or 'configured'}",
            ai_model_id=configured_model_id,
            binding_type="configured",
            config_key="legacy.configured_model",
            gateway_alias=configured_alias or "",
            is_primary=True,
            status="gateway_ready" if configured_model_id else "configured",
            provider_name=getattr(ai_model, "provider_name", None),
            model_identifier=getattr(ai_model, "model_identifier", None),
            ai_model_name=getattr(ai_model, "name", None),
        )
    ]


def _managed_agent_configured_models(
    db: Session,
    *,
    account_id: str,
    agent_id: str,
    latest_enrollment: Optional[dict],
) -> list[ManagedAgentModelBindingSummary]:
    """Return configured-model bindings with compatibility fallback."""
    binding_rows = crud_managed_agent_ai_model_binding.list_for_agent(
        db,
        account_id=account_id,
        agent_id=agent_id,
        include_inactive=False,
    )
    account_models = crud_ai_model.get_by_account(db, account_id=account_id)
    configured = _managed_agent_configured_models_from_cache(
        agent_id=agent_id,
        binding_rows=binding_rows,
        latest_enrollment=latest_enrollment,
        account_models=account_models,
    )
    renames = alias_renames(db, account_id) if configured else []
    for item in configured:
        item.gateway_alias = (
            current_alias(renames, item.gateway_alias, item.ai_model_id) or ""
        )
    return configured


def _managed_agent_control_config_flags(
    latest_enrollment: Optional[dict],
) -> tuple[bool, bool]:
    if not latest_enrollment:
        return False, False

    validation = (
        latest_enrollment.get("validation_result")
        if isinstance(latest_enrollment.get("validation_result"), dict)
        else {}
    )
    managed_config = (
        latest_enrollment.get("managed_config")
        if isinstance(latest_enrollment.get("managed_config"), dict)
        else {}
    )

    validation_control_ready = bool(
        validation.get("control_channel_configured")
        or (
            validation.get("control_plugin_verified")
            and validation.get("control_ws_url_ok")
            and validation.get("control_bearer_token_ok")
        )
    )
    control_config = _managed_agent_control_config_from_managed_config(managed_config)
    managed_control_ready = bool(
        control_config.get("enabled") is True
        and isinstance(control_config.get("control_ws_url"), str)
        and control_config["control_ws_url"].strip()
    )

    return validation_control_ready, managed_control_ready


def _managed_agent_control_config_from_managed_config(managed_config: dict) -> dict:
    """Return Agent Control config from legacy and runtime-plugin locations."""
    preloop_config = (
        managed_config.get("preloop")
        if isinstance(managed_config.get("preloop"), dict)
        else {}
    )
    control_config = (
        preloop_config.get("control")
        if isinstance(preloop_config.get("control"), dict)
        else {}
    )
    if control_config:
        return control_config

    plugins = (
        managed_config.get("plugins")
        if isinstance(managed_config.get("plugins"), dict)
        else {}
    )
    entries = plugins.get("entries") if isinstance(plugins.get("entries"), dict) else {}
    for plugin_id in (
        "preloop-plugin",
        "openclaw-plugin",
        "@preloop-ai/openclaw-plugin",
        "@preloop/openclaw-plugin",
    ):
        entry = (
            entries.get(plugin_id) if isinstance(entries.get(plugin_id), dict) else {}
        )
        config = entry.get("config") if isinstance(entry.get("config"), dict) else {}
        if config:
            return config
    return {}


def _managed_agent_control_fields(
    summary: dict,
    latest_enrollment: Optional[dict],
    control_enrollment: Optional[dict] = None,
    *,
    ws_connected: Optional[bool] = None,
) -> dict:
    """Expose Agent Control only after an explicit runtime control enrollment."""
    agent_kind = str(
        summary.get("agent_kind") or summary.get("session_source_type") or ""
    ).lower()
    validation_control_ready, managed_control_ready = (
        _managed_agent_control_config_flags(latest_enrollment)
    )
    runtime_validation_ready, runtime_managed_ready = (
        _managed_agent_control_config_flags(control_enrollment)
    )
    validation_control_ready = validation_control_ready or runtime_validation_ready
    managed_control_ready = managed_control_ready or runtime_managed_ready
    supported_agent_kind = agent_kind in AGENT_CONTROL_SUPPORTED_AGENT_KINDS
    control_configured = bool(supported_agent_kind and validation_control_ready)
    control_enabled = bool(
        summary.get("lifecycle_state") == "active" and control_configured
    )
    snapshot: dict = {}
    agent_id = str(summary.get("id") or "")
    heartbeat_at = summary.get("control_last_heartbeat_at")
    if ws_connected is None and agent_id:
        try:
            from preloop.api.endpoints.agent_control import agent_control_snapshot

            snapshot = agent_control_snapshot(agent_id)
        except (ImportError, AttributeError, RuntimeError):
            snapshot = {}
        # This process may not be the one holding the agent's WebSocket: cloud
        # runs more than one api replica. The socket writes a heartbeat
        # timestamp on every frame, so every replica reaches the same verdict
        # instead of the badge toggling with whichever pod answered.
        #
        # The local registry only counts when the heartbeat agrees or has never
        # been written (an old socket from before the column existed). A stale
        # heartbeat with a live registry entry means the socket stopped talking:
        # this replica must not keep claiming online while the others say
        # offline.
        ws_connected = control_heartbeat_is_fresh(heartbeat_at) or (
            bool(snapshot.get("online")) and heartbeat_at is None
        )
    control_online = bool(control_enabled and ws_connected)
    if control_online:
        control_state = AGENT_CONTROL_STATE_PLUGIN_CONNECTED
    elif control_enabled:
        control_state = AGENT_CONTROL_STATE_PLUGIN_CONFIGURED
    elif supported_agent_kind and managed_control_ready:
        control_state = AGENT_CONTROL_STATE_INSTALL_PENDING
    else:
        control_state = AGENT_CONTROL_STATE_UNSUPPORTED
    active_session_only = agent_kind in {"pi", "deepseek"}
    supports_interrupt = bool(
        control_enabled and snapshot.get("supports_interrupt", active_session_only)
    )
    if snapshot.get("online"):
        session_mode = str(snapshot.get("session_mode") or "")
    else:
        session_mode = str(summary.get("control_session_mode") or "")
    if not control_online:
        session_mode = "offline"
    elif session_mode not in {"local", "remote", "queued"}:
        session_mode = "remote"
    validation = (control_enrollment or {}).get("validation_result")
    validation = validation if isinstance(validation, dict) else {}
    capabilities: list[str] = []
    if control_enabled:
        # Built from the ids the plugin reports on its capabilities frame.
        capabilities = build_control_capabilities(
            snapshot.get("capability_ids", validation.get("control_capability_ids")),
            excluded=frozenset({"start_new_session", "send_voice_transcript"})
            if active_session_only
            else frozenset(),
            supports_interrupt=supports_interrupt,
            approvals_through_preloop=True,
        )
    can_set_model = "set_model" in capabilities
    can_set_mode = "set_mode" in capabilities
    return {
        "control_feature_name": "Agent Control",
        "control_capabilities": capabilities,
        "control_offline_reason": offline_reason_code(
            agent_kind=agent_kind,
            online=control_online,
            configured=control_configured,
            active=summary.get("lifecycle_state") == "active",
            last_heartbeat_at=heartbeat_at,
        ),
        "control_models": reported_choices(
            snapshot.get("models"),
            validation.get("control_models"),
            current=snapshot.get("current_model"),
        )
        if can_set_model
        else [],
        "control_current_model": (
            str(snapshot.get("current_model"))[:200]
            if can_set_model and isinstance(snapshot.get("current_model"), str)
            else None
        ),
        "control_current_mode": (
            str(snapshot.get("current_mode"))[:200]
            if can_set_mode and isinstance(snapshot.get("current_mode"), str)
            else None
        ),
        "control_modes": reported_choices(
            snapshot.get("modes"),
            validation.get("control_modes"),
            current=snapshot.get("current_mode"),
        )
        if can_set_mode
        else [],
        "control_state": control_state,
        "control_enabled": control_enabled,
        "control_online": control_online,
        "supports_new_session": control_enabled and not active_session_only,
        "supports_existing_session": control_enabled,
        "supports_voice": control_enabled and not active_session_only,
        "supports_interrupt": supports_interrupt,
        "desktop": (
            snapshot.get("desktop")
            if snapshot.get("desktop") in ("vnc", "rdp")
            else "none"
        ),
        "desktop_display": (
            snapshot.get("desktop_display")
            if snapshot.get("desktop") in ("vnc", "rdp")
            and isinstance(snapshot.get("desktop_display"), str)
            else None
        ),
        "control_session_mode": session_mode,
        "control_last_heartbeat_at": heartbeat_at,
        "supported_input_modes": (
            (["text"] if active_session_only else list(AGENT_CONTROL_INPUT_MODES))
            if control_enabled
            else []
        ),
        "supported_output_modes": (
            list(AGENT_CONTROL_OUTPUT_MODES) if control_enabled else []
        ),
    }


def _enrich_managed_agent_summaries(
    db: Session, *, account_id: str, summaries: list[dict]
) -> list[dict]:
    """Enrich many managed-agent summaries with enrollment and model fields.

    Loads enrollments, model bindings, and account AI models in batch so list
    endpoints avoid per-agent round trips while preserving the same response
    fields as :func:`_enrich_managed_agent_summary`.

    Args:
        db: Active database session.
        account_id: Owning account identifier.
        summaries: Raw managed-agent summary dicts to enrich in place.

    Returns:
        The same summaries list with enrichment fields applied.
    """
    all_summaries = summaries
    summaries = [summary for summary in summaries if not summary.get("is_shared")]
    if not summaries:
        return all_summaries

    agent_ids = [str(summary["id"]) for summary in summaries]
    enrollments_by_agent = crud_managed_agent_enrollment.list_latest_by_agents(
        db, account_id=account_id, agent_ids=agent_ids
    )
    bindings_by_agent = crud_managed_agent_ai_model_binding.list_for_agents(
        db,
        account_id=account_id,
        agent_ids=agent_ids,
        include_inactive=False,
    )

    # Only agents without explicit bindings need the legacy AI-model catalog
    # lookup. Scope that load to this page's agents/aliases instead of every
    # model on the account.
    agents_needing_models: set[str] = set()
    aliases_needed: list[str] = []
    enrollment_summaries: dict[str, tuple[Optional[dict], Optional[dict]]] = {}
    for summary in summaries:
        agent_id = str(summary["id"])
        picks = enrollments_by_agent.get(
            agent_id,
            {
                "cli_managed_config": None,
                "runtime_plugin_control": None,
                "any": None,
            },
        )
        cli_enrollment = picks.get("cli_managed_config")
        control_enrollment = picks.get("runtime_plugin_control")
        latest_enrollment = cli_enrollment or control_enrollment or picks.get("any")
        latest_enrollment_summary = (
            crud_managed_agent_enrollment._to_summary(latest_enrollment)
            if latest_enrollment is not None
            else None
        )
        control_enrollment_summary = (
            crud_managed_agent_enrollment._to_summary(control_enrollment)
            if control_enrollment is not None
            else None
        )
        enrollment_summaries[agent_id] = (
            latest_enrollment_summary,
            control_enrollment_summary,
        )
        if bindings_by_agent.get(agent_id):
            continue
        agents_needing_models.add(agent_id)
        alias = _managed_agent_configured_model_alias(latest_enrollment_summary)
        if alias:
            aliases_needed.append(alias)

    account_models = (
        crud_ai_model.get_for_managed_agent_enrichment(
            db,
            account_id=account_id,
            agent_ids=list(agents_needing_models),
            gateway_aliases=aliases_needed,
        )
        if agents_needing_models
        else []
    )

    verified_enrollments = crud_managed_agent_enrollment.gateway_verified_enrollments(
        db,
        account_id=account_id,
        enrollment_ids=[
            str(latest["id"])
            for latest, _ in enrollment_summaries.values()
            if latest is not None
        ],
    )
    unresolved_model_summaries: list[tuple[dict, str, str]] = []
    renames = alias_renames(db, account_id)
    onboarding = {
        str(summary["id"]): _managed_agent_onboarding_flags(
            enrollment_summaries[str(summary["id"])][0],
            session_source_type=summary.get("session_source_type"),
            gateway_traffic_verified=bool(
                (latest := enrollment_summaries[str(summary["id"])][0])
                and str(latest["id"]) in verified_enrollments
            ),
        )
        for summary in summaries
    }
    recorded_routes = crud_managed_agent_enrollment.recorded_routes(
        db,
        account_id=account_id,
        agent_ids=[
            agent_id
            for agent_id, flags in onboarding.items()
            if flags[2] == "incomplete"
        ],
    )
    for summary in summaries:
        agent_id = str(summary["id"])
        latest_enrollment_summary, control_enrollment_summary = enrollment_summaries[
            agent_id
        ]
        (
            summary["mcp_proxy_configured"],
            summary["model_gateway_configured"],
            summary["onboarding_state"],
        ) = onboarding_with_calls(onboarding[agent_id], recorded_routes.get(agent_id))
        summary["model_routing_disabled"] = _managed_agent_model_routing_disabled(
            latest_enrollment_summary, summary["model_gateway_configured"]
        )
        (
            summary["live_validation_supported"],
            summary["live_validation_passed"],
            summary["live_validation_status"],
            summary["last_validated_at"],
        ) = _managed_agent_live_validation_state(latest_enrollment_summary)
        summary["configured_model_alias"] = _managed_agent_configured_model_alias(
            latest_enrollment_summary
        )
        summary["configured_models"] = [
            binding.model_dump(mode="json")
            for binding in _managed_agent_configured_models_from_cache(
                agent_id=agent_id,
                binding_rows=bindings_by_agent.get(agent_id, []),
                latest_enrollment=latest_enrollment_summary,
                account_models=account_models,
            )
        ]
        for named in summary["configured_models"]:
            named["gateway_alias"] = current_alias(
                renames, named.get("gateway_alias"), named.get("ai_model_id")
            )
        summary["configured_model_alias"] = current_alias(
            renames, summary["configured_model_alias"]
        )
        primary_binding = next(
            (
                binding
                for binding in summary["configured_models"]
                if binding.get("is_primary")
            ),
            None,
        )
        if primary_binding and primary_binding.get("gateway_alias"):
            summary["configured_model_alias"] = primary_binding["gateway_alias"]
        if primary_binding and primary_binding.get("ai_model_id"):
            summary["configured_model_id"] = primary_binding["ai_model_id"]
        elif agent_id in agents_needing_models:
            summary["configured_model_id"] = (
                _managed_agent_configured_model_id_from_models(
                    account_models,
                    agent_id=agent_id,
                    configured_model_alias=summary["configured_model_alias"],
                )
            )
            # Enrichment subset may miss models that are neither agent-tagged
            # nor alias-matched in meta_data; fall back to the full account
            # catalog in one batch after this loop so correctness does not
            # reintroduce per-agent full-catalog loads.
            if summary["configured_model_id"] is None and summary.get(
                "configured_model_alias"
            ):
                unresolved_model_summaries.append(
                    (summary, agent_id, str(summary["configured_model_alias"]))
                )
        else:
            summary["configured_model_id"] = None
        summary.update(
            _managed_agent_control_fields(
                summary,
                latest_enrollment_summary,
                control_enrollment_summary,
            )
        )
        summary["supports_operator_notes"] = operator_notes.agent_supports_notes(
            agent_kind=summary.get("agent_kind") or summary.get("session_source_type"),
            model_gateway_configured=bool(summary.get("model_gateway_configured")),
            control_enabled=bool(summary.get("control_enabled")),
            total_requests=int(
                summary.get("total_requests") or bool(summary.get("last_request_at"))
            ),
        )

    if unresolved_model_summaries:
        full_account_models = crud_ai_model.get_by_account(db, account_id=account_id)
        models_by_id = {str(ai_model.id): ai_model for ai_model in full_account_models}
        for summary, agent_id, configured_model_alias in unresolved_model_summaries:
            configured_model_id = _managed_agent_configured_model_id_from_models(
                full_account_models,
                agent_id=agent_id,
                configured_model_alias=configured_model_alias,
            )
            summary["configured_model_id"] = configured_model_id
            primary_binding = next(
                (
                    binding
                    for binding in summary.get("configured_models", [])
                    if binding.get("is_primary")
                ),
                None,
            )
            if primary_binding and configured_model_id:
                ai_model = models_by_id.get(configured_model_id)
                primary_binding["ai_model_id"] = configured_model_id
                primary_binding["status"] = "gateway_ready"
                primary_binding["provider_name"] = getattr(
                    ai_model, "provider_name", None
                )
                primary_binding["model_identifier"] = getattr(
                    ai_model, "model_identifier", None
                )
                primary_binding["ai_model_name"] = getattr(ai_model, "name", None)
    return all_summaries


def _enrich_managed_agent_summary(
    db: Session, *, account_id: str, summary: dict
) -> dict:
    return _enrich_managed_agent_summaries(
        db, account_id=account_id, summaries=[summary]
    )[0]


#: Optional sections of the agent detail response. Lightweight reads let
#: identity, session pages and range usage load independently. Legacy reads
#: retain their all-time summary and always include the range aggregate.
MANAGED_AGENT_DETAIL_SECTIONS = frozenset(
    {"usage_by_model", "activity", "sessions", "aggregate"}
)


def _parse_detail_sections(include: Optional[str]) -> frozenset[str]:
    """``None`` keeps every section (the old response); ``""`` asks for none."""
    if include is None:
        return MANAGED_AGENT_DETAIL_SECTIONS
    requested = {part.strip() for part in include.split(",") if part.strip()}
    unknown = requested - MANAGED_AGENT_DETAIL_SECTIONS
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"Unknown include section(s): {', '.join(sorted(unknown))}. "
                f"Known: {', '.join(sorted(MANAGED_AGENT_DETAIL_SECTIONS))}"
            ),
        )
    return frozenset(requested)


#: Spend keys an account event never carries. Every subscriber of the topic
#: gets the same payload whatever its own view_cost, so cost is left to each
#: reader's own scoped read of the agent. Matching by name also drops spend
#: fields added to the summary later.
_AGENT_EVENT_COST_KEY = re.compile(
    r"cost|spend|price|pricing|subscription|billing|budget|credit", re.IGNORECASE
)


def _agent_event_payload(summary: dict) -> dict:
    """Return an agent summary for an account event, without any spend.

    Args:
        summary: Managed-agent summary dict.

    Returns:
        A copy without keys that name cost, price or subscription spend.
    """
    return {
        key: value
        for key, value in summary.items()
        if not _AGENT_EVENT_COST_KEY.search(key)
    }


def _agent_tool_setup(
    db: Session, user: UserModel, agent: models.ManagedAgent
) -> ManagedAgentToolSetup | None:
    """The address and state of a tools-only agent, for whoever may manage it.

    Args:
        db: Request session.
        user: The reader.
        agent: The agent on the page.

    Returns:
        The setup details, or None for another kind of agent or a reader who
        may only look at it.
    """
    from preloop.models.crud import agent_access as store

    own = agent.owner_user_id is not None and agent.owner_user_id == user.id
    if not own and not can_manage_any_agent(db, user):
        return None
    found = store.tool_setup(db, user, agent)
    if found is None:
        return None
    slug = found.pop("slug")
    return ManagedAgentToolSetup(
        endpoint=f"/mcp/v1/sets/{slug}" if slug else None, **found
    )


def _agent_private_servers(
    db: Session, user: UserModel, agent: models.ManagedAgent
) -> ManagedAgentPrivateServers | None:
    """Whether the agent reaches the reader's own private servers, and why not.

    Args:
        db: Request session.
        user: The reader.
        agent: The agent on the page.

    Returns:
        The state, or None for anyone but the agent's owner and for an owner
        without a private server.
    """
    if (
        agent.owner_user_id is None
        or agent.owner_user_id != user.id
        or not server_access.owns_private(db, user)
    ):
        return None
    if not server_access.allowed(db, user):
        return ManagedAgentPrivateServers(
            available=False,
            reason="An administrator turned off private servers for members.",
        )
    found = server_access.agent_member(db, agent.account_id, agent.id, None)
    return ManagedAgentPrivateServers(
        available=found.member_id == user.id,
        reason=found.reason,
        can_confirm=found.refusal == "unconfirmed",
    )


def _build_managed_agent_detail_response(
    db: Session,
    *,
    account_id: str,
    agent_id: str,
    start_date: Optional[datetime] = None,
    end_date: Optional[datetime] = None,
    background_tasks: Optional[BackgroundTasks] = None,
    sections: frozenset[str] = MANAGED_AGENT_DETAIL_SECTIONS,
    lightweight: bool = False,
    session_limit: int = 20,
    session_offset: int = 0,
    current_user: UserModel,
) -> Optional[ManagedAgentDetailResponse]:
    if start_date and start_date.tzinfo:
        start_date = start_date.astimezone(UTC).replace(tzinfo=None)
    if end_date and end_date.tzinfo:
        end_date = end_date.astimezone(UTC).replace(tzinfo=None)
    agent_row = crud_managed_agent.get_for_account(
        db, account_id=account_id, agent_id=agent_id
    )
    if agent_row is None:
        return None
    # Decide identity enrichment from the original request. A denied tab
    # must not turn a lightweight read into a credentials/enrollments read.
    include_identity = not lightweight or not sections
    access = AgentAccess.for_reader(db, current_user, include_sessions=True)
    in_scope = access.in_scope(agent_row.owner_user_id)
    can_see_cost = access.cost and in_scope
    can_see_sessions = access.sessions and in_scope
    # The agent's sessions are resolved once and shared by the summary, the
    # windowed aggregate and the per-model rows below.
    ownership = crud_managed_agent.session_ownership(
        db, account_id=account_id, agent=agent_row
    )
    summary = crud_managed_agent.get_summary_for_account(
        db,
        account_id=account_id,
        agent_id=agent_id,
        ownership=ownership,
        include_usage=not lightweight and can_see_cost,
    )
    if summary is None:
        return None
    if not filter_viewable(db, current_user, VISIBLE_MANAGED_AGENT, [summary]):
        raise HTTPException(404, "Managed agent not found")
    can_see_sessions = can_see_sessions and access.in_scope(
        summary.get("owner_user_id")
    )
    if include_identity:
        summary = _enrich_managed_agent_summary(
            db, account_id=account_id, summary=summary
        )
    summary = access.summary(summary)
    can_see_cost = can_see_cost and not summary.get("cost_withheld")
    aggregate = (
        crud_managed_agent.get_usage_aggregate_for_account(
            db,
            account_id=account_id,
            agent_id=agent_id,
            start_date=start_date,
            end_date=end_date,
            ownership=ownership,
        )
        if can_see_cost and (not lightweight or "aggregate" in sections)
        else None
    )
    usage_by_model = (
        crud_managed_agent.get_usage_by_model_for_account(
            db,
            account_id=account_id,
            agent_id=agent_id,
            start_date=start_date,
            end_date=end_date,
            ownership=ownership,
        )
        if can_see_cost and "usage_by_model" in sections
        else []
    )
    # Apply the same owner check as direct session reads before ranking,
    # counting and grouping activity. A source may identify another agent.
    visible_ids = None
    if (
        access.own is not None
        and can_see_sessions
        and sections.intersection({"sessions", "activity"})
    ):
        principal = (summary["session_source_type"], summary["session_source_id"])
        owners = crud_runtime_session.owner_user_ids_for(
            db,
            account_id=account_id,
            session_ids=ownership.sessions_by_principal.get(principal, []),
        )
        visible_ids = [key for key, owner in owners.items() if access.in_scope(owner)]
    activity_by_server: list[dict[str, Any]] = []
    activity_by_tool: list[dict[str, Any]] = []
    if can_see_sessions and "activity" in sections:
        activity_by_server = (
            crud_runtime_session_activity.get_server_summary_for_principal(
                db,
                account_id=account_id,
                runtime_principal_type=summary["session_source_type"],
                runtime_principal_id=summary["session_source_id"],
                session_ids=visible_ids,
            )
        )
        activity_by_tool = crud_runtime_session_activity.get_tool_summary_for_principal(
            db,
            account_id=account_id,
            runtime_principal_type=summary["session_source_type"],
            runtime_principal_id=summary["session_source_id"],
            session_ids=visible_ids,
        )
    sessions: dict[str, Any] = {"items": [], "total": None}
    if can_see_sessions and "sessions" in sections:
        sessions = crud_runtime_session.list_account_sessions(
            db,
            account_id=account_id,
            # Use the scoped ranking probes for direct and legacy requests.
            principals=[(summary["session_source_type"], summary["session_source_id"])],
            min_requests=1,
            session_ids=visible_ids,
            status="all",
            limit=session_limit,
            offset=session_offset,
        )
        RuntimeSessionExplorerService(db).schedule_missing_session_titles(
            account_id=account_id,
            rows=sessions["items"],
            background_tasks=background_tasks,
        )
    from preloop.services.agent_device_links import agent_device_links

    return ManagedAgentDetailResponse(
        agent=ManagedAgentSummary(**summary),
        refused_attempts=(
            crud_refused_credential.for_agent(
                db, account_id=account_id, managed_agent_id=agent_id
            )
            if summary.get("lifecycle_state") != "active"
            else None
        ),
        devices=(
            agent_device_links(db, user=current_user, agent_id=agent_id)
            if include_identity
            else []
        ),
        aggregate=(
            ManagedAgentUsageAggregate(
                session_count=aggregate["session_count"],
                total_requests=aggregate["total_requests"],
                successful_requests=aggregate["successful_requests"],
                failed_requests=aggregate["failed_requests"],
                token_usage=GatewayTokenUsage.from_row(aggregate),
                estimated_cost=aggregate["estimated_cost"],
                unpriced_requests=aggregate.get("unpriced_requests"),
                latest_model_alias=aggregate["latest_model_alias"],
                latest_provider_name=aggregate["latest_provider_name"],
                last_request_at=aggregate["last_request_at"],
                subscription_usage=aggregate.get("subscription_usage"),
            )
            if aggregate is not None
            else None
        ),
        usage_by_model=[
            ManagedAgentUsageByModel.model_validate(
                {**row, "token_usage": GatewayTokenUsage.from_row(row)}
            )
            for row in usage_by_model
        ],
        activity_by_server=[
            ManagedAgentServerActivitySummary(**row) for row in activity_by_server
        ],
        activity_by_tool=[
            ManagedAgentToolActivitySummary(**row) for row in activity_by_tool
        ],
        sessions=[
            summary_from_row(
                {**item, "cost_is_known": False}
                if item.get("unpriced_requests")
                else item
            ).with_cost_visibility(can_view_cost=can_see_cost)
            for item in sessions["items"]
        ],
        session_total=sessions.get("total"),
        sessions_withheld=not can_see_sessions,
        tool_setup=(
            _agent_tool_setup(db, current_user, agent_row) if include_identity else None
        ),
        private_servers=(
            _agent_private_servers(db, current_user, agent_row)
            if include_identity
            else None
        ),
        credentials=[
            ManagedAgentCredentialSummary(**item)
            for item in (
                crud_managed_agent_credential.list_for_agent(
                    db, account_id=account_id, agent_id=agent_id
                )
                if include_identity
                else []
            )
        ],
        enrollments=[
            ManagedAgentEnrollmentSummary(**item)
            for item in (
                crud_managed_agent_enrollment.list_for_agent(
                    db, account_id=account_id, agent_id=agent_id
                )
                if include_identity
                else []
            )
        ],
    )


class AccountDetailsResponse(BaseModel):
    """Account details response."""

    id: str
    organization_name: Optional[str] = None
    default_runner_pool: Optional[str] = Field(
        default=None,
        description=(
            "Account default runner pool: a runner id, name, or label; "
            "the literal 'server' for Preloop hosted; null for any "
            "online private runner."
        ),
    )
    approval_email_held_content: bool = False
    hosted_minutes_remaining: Optional[int] = Field(
        default=None,
        description=(
            "Hosted runner minutes remaining for this account. "
            "Null when quota is not configured."
        ),
    )
    created_at: str
    updated_at: str


class SessionArtifactUsageByKind(BaseModel):
    """Available plaintext bytes by artifact kind (zero when unused)."""

    screenshot: int = 0
    recording: int = 0
    screencast: int = 0
    audio: int = 0
    transcript: int = 0
    document: int = 0
    generated_file: int = 0
    trace: int = 0


class SessionArtifactUsageResponse(BaseModel):
    """Account session-artifact usage against the storage budget."""

    used_bytes: int
    budget_bytes: int
    by_kind: SessionArtifactUsageByKind
    evicted_count_30d: int


class FlowArtifactKindUsage(BaseModel):
    """Retained ciphertext bytes and row count for one flow-artifact kind."""

    bytes: int = 0
    count: int = 0


class FlowArtifactUsageResponse(BaseModel):
    """Account flow-artifact retained bytes against the quota (#1339).

    A separate pool from session artifacts: this is what a checkpoint or
    evidence capture is admitted against.
    """

    retained_bytes: int = Field(
        description=(
            "Retained ciphertext bytes, the total a capture is admitted against."
        )
    )
    quota_bytes: int = Field(description="Configured account flow-artifact quota.")
    by_kind: dict[str, FlowArtifactKindUsage] = Field(
        description="Retained bytes and row counts per kind (workspace, evidence...)."
    )
    expired_pending_cleanup: int = Field(
        description=(
            "Rows past their expiry whose payload is not cleared yet; "
            "their bytes still count."
        )
    )
    next_expiry_at: Optional[datetime] = Field(
        default=None,
        description=(
            "Earliest time cleanup may clear a payload: expiry, or a later lease "
            "end, among rows not under a legal hold. A past value means a "
            "payload is due and awaits cleanup."
        ),
    )


class AccountDetailsUpdate(BaseModel):
    """Account details update request."""

    organization_name: Optional[str] = None
    default_runner_pool: Optional[str] = Field(
        default=None,
        max_length=200,
        description=(
            "Account default runner pool: a runner id, name, or label; "
            "the literal 'server' for Preloop hosted; null for any "
            "online private runner."
        ),
    )

    approval_email_held_content: Optional[bool] = Field(
        default=None,
        description="Include hold excerpts in approval emails to eligible approvers.",
    )

    @field_validator("default_runner_pool", mode="before")
    @classmethod
    def normalize_default_runner_pool(cls, value: Any) -> Optional[str]:
        """Strip whitespace and treat an empty string as unset."""
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        raise TypeError("default_runner_pool must be a string or null")


class AccountDeletionRequest(BaseModel):
    """Account deletion request.

    Signed in, the account, username and address come from the session and
    ``email``, ``username``, ``account_id`` and ``org_name`` are ignored.
    Signed out, ``email`` names the address that receives the confirmation
    link, and ``reason`` is ignored: it is given on the confirmation page so
    it never travels in the emailed link. The ignored fields stay accepted so
    older clients keep working.
    """

    email: Optional[EmailStr] = None
    username: Optional[str] = Field(None, max_length=255)
    account_id: Optional[str] = Field(None, max_length=255)
    org_name: Optional[str] = Field(None, max_length=255)
    reason: Optional[str] = Field(None, max_length=1000)

    @field_validator("email", mode="before")
    @classmethod
    def blank_email_is_none(cls, value: Any) -> Any:
        """Treat an empty address (signed-in form) as absent."""
        if isinstance(value, str) and not value.strip():
            return None
        return value


class AccountDeletionConfirmRequest(BaseModel):
    """Body of the emailed deletion confirmation link.

    The reason for a signed-out request is given here, on the confirmation
    page, so it never travels in the link.
    """

    token: str = Field(..., min_length=1, max_length=4096)
    reason: Optional[str] = Field(None, max_length=1000)


class AccountDeletionResponse(BaseModel):
    """Outcome of a deletion request.

    ``status`` is ``received`` (signed in, operators notified),
    ``confirmation_sent`` (signed out; the same answer whether or not the
    address belongs to anyone) or ``sign_in_required`` (signed out on a server
    that cannot send email).
    """

    status: Literal["received", "confirmation_sent", "sign_in_required"]
    message: str


class AccountDeletionConfirmResponse(BaseModel):
    """Outcome of following a deletion confirmation link.

    ``status`` is ``received`` (operators notified) or ``not_owner`` (the
    address is confirmed but holds no account it may ask to delete).
    """

    status: Literal["received", "not_owner"]
    message: str


@router.get("/account/details", response_model=AccountDetailsResponse)
async def get_account_details(
    account: Annotated[Account, Depends(get_account_for_user)],
):
    """Get current account details.

    Returns:
        Account details including organization name
    """
    return AccountDetailsResponse(
        id=str(account.id),
        organization_name=account.organization_name,
        approval_email_held_content=(account.meta_data or {}).get(EMAIL_CONTENT_SETTING)
        is True,
        default_runner_pool=getattr(account, "default_runner_pool", None),
        hosted_minutes_remaining=getattr(account, "hosted_minutes_remaining", None),
        created_at=account.created_at.isoformat(),
        updated_at=account.updated_at.isoformat(),
    )


@router.get(
    "/account/session-artifacts/usage",
    response_model=SessionArtifactUsageResponse,
)
def get_session_artifact_usage(
    account: Annotated[Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
) -> SessionArtifactUsageResponse:
    """Return session-artifact bytes used, the budget, and recent evictions."""
    from preloop.services.session_artifact_budget import account_usage

    return SessionArtifactUsageResponse.model_validate(
        account_usage(db, account_id=account.id)
    )


@router.get(
    "/account/flow-artifacts/usage",
    response_model=FlowArtifactUsageResponse,
)
def get_flow_artifact_usage(
    account: Annotated[Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
) -> FlowArtifactUsageResponse:
    """Return retained flow-artifact bytes against the account quota (#1339)."""
    from preloop.models.crud import flow_artifact

    usage = flow_artifact.usage(db, account_id=account.id)
    return FlowArtifactUsageResponse(
        quota_bytes=settings.flow_artifact_account_quota_bytes, **usage
    )


class SessionArtifactSettingsResponse(BaseModel):
    """Account artifact storage settings (#1102)."""

    audio_storage_enabled: bool = Field(
        description="Store raw audio deposited by agents. Off by default."
    )
    audio_retention_days: int = Field(
        description="Days raw audio is kept before its bytes expire."
    )
    audio_retention_max_days: int = Field(
        description="Longest allowed audio retention (the session retention)."
    )
    updated_by_user_id: Optional[str] = None
    updated_at: Optional[str] = None


class SessionArtifactSettingsUpdate(BaseModel):
    """Change artifact storage settings; omitted fields are left as they are."""

    audio_storage_enabled: Optional[bool] = None
    audio_retention_days: Optional[int] = Field(default=None, ge=1)


def _artifact_settings_response(account: Account) -> SessionArtifactSettingsResponse:
    from preloop.services import audio_storage

    resolved = audio_storage.resolve(account.meta_data)
    return SessionArtifactSettingsResponse(**resolved.__dict__)


@router.get(
    "/account/session-artifacts/settings",
    response_model=SessionArtifactSettingsResponse,
)
@require_permission("view_policies")
def get_session_artifact_settings(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionArtifactSettingsResponse:
    """Return whether raw audio is stored, and for how long."""
    return _artifact_settings_response(account)


@router.put(
    "/account/session-artifacts/settings",
    response_model=SessionArtifactSettingsResponse,
    responses={
        403: {"description": "Caller may not manage account policies"},
        422: {"description": "audio_retention_days_invalid"},
    },
)
@require_permission("manage_policies")
def update_session_artifact_settings(
    payload: SessionArtifactSettingsUpdate,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SessionArtifactSettingsResponse:
    """Opt the account in or out of raw audio storage; admin only, audited.

    Uses ``manage_policies`` like the retention settings: it governs what
    the account keeps. Every change writes an ``artifact_settings_updated``
    audit row with the before and after value of each changed field; a
    request that changes nothing writes no row.
    """
    ensure_permission_in_oss(db, current_user, "manage_policies")
    from sqlalchemy.orm.attributes import flag_modified

    from preloop.services import audio_storage

    before = audio_storage.resolve(account.meta_data)
    try:
        updated = audio_storage.apply_update(
            account.meta_data,
            audio_storage_enabled=payload.audio_storage_enabled,
            audio_retention_days=payload.audio_retention_days,
            user_id=current_user.id,
            now=datetime.now(UTC),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    after = audio_storage.resolve(updated)
    changed = {
        field: {"from": getattr(before, field), "to": getattr(after, field)}
        for field in ("audio_storage_enabled", "audio_retention_days")
        if getattr(before, field) != getattr(after, field)
    }
    if not changed:
        # A no-op request neither logs nor restamps who changed it.
        return _artifact_settings_response(account)
    account.meta_data = updated
    flag_modified(account, "meta_data")
    db.add(account)
    crud_audit_log.log_action(
        db,
        account_id=account.id,
        user_id=current_user.id,
        action=audio_storage.AUDIT_ACTION,
        resource_type="account_settings",
        resource_id="artifacts",
        status="success",
        details={"changed": changed},
        commit=False,
    )
    db.commit()
    db.refresh(account)
    return _artifact_settings_response(account)


@router.patch("/account/details", response_model=AccountDetailsResponse)
@require_permission("manage_account")
async def update_account_details(
    update_data: AccountDetailsUpdate,
    account: Annotated[Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
    current_user: UserModel = Depends(get_current_active_user),
) -> AccountDetailsResponse:
    """Update current account details.

    Args:
        update_data: Account update data
        account: Current user's account
        db: Database session
        current_user: Authenticated account manager

    Returns:
        Updated account details
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_account")
    )
    # Update account
    update_dict = update_data.model_dump(exclude_unset=True)
    include_content = update_dict.pop(EMAIL_CONTENT_SETTING, None)
    if include_content is not None:
        account = crud_account.lock_for_update(db, account_id=account.id)
        update_dict["meta_data"] = {
            **(account.meta_data or {}),
            EMAIL_CONTENT_SETTING: include_content,
        }
    updated_account = crud_account.update(db=db, db_obj=account, obj_in=update_dict)
    db.commit()
    db.refresh(updated_account)

    return AccountDetailsResponse(
        id=str(updated_account.id),
        organization_name=updated_account.organization_name,
        approval_email_held_content=(updated_account.meta_data or {}).get(
            EMAIL_CONTENT_SETTING
        )
        is True,
        default_runner_pool=getattr(updated_account, "default_runner_pool", None),
        hosted_minutes_remaining=getattr(
            updated_account, "hosted_minutes_remaining", None
        ),
        created_at=updated_account.created_at.isoformat(),
        updated_at=updated_account.updated_at.isoformat(),
    )


@router.get(
    "/account/gateway-usage/summary",
    response_model=AccountGatewayUsageSummaryResponse,
)
@heavy_route
@require_permission("view_cost")
def get_account_gateway_usage_summary(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    runtime_principal_id: Optional[str] = Query(None),
    include_breakdown: bool = Query(
        True,
        description=(
            "When true, include per-model/flow/session/tool/day breakdowns "
            "(and per-agent totals when breakdown=agents is selected). "
            "Default true preserves the historical response shape for API "
            "clients; lightweight card callers (Overview/Agents) should pass "
            "false. Prefer /cost/summary for full cost analytics."
        ),
    ),
    breakdown: Optional[list[GatewayUsageBreakdown]] = Query(
        None,
        description=(
            "Selected breakdowns, repeated for multiple sections. Omitted "
            "preserves the historical sections (models, flows, sessions, "
            "tools, days); 'agents' is opt-in and returns usage_by_agent, "
            "account-wide only (empty when runtime_principal_id is set). "
            "'tool_invocations' returns up to 100 invocation counts by tool name in "
            "usage_by_tool, with no schema costs or agent breakdowns. "
            "'tools' takes precedence when both are selected. "
            "Ignored when include_breakdown=false."
        ),
    ),
    session_limit: Optional[int] = Query(
        None,
        ge=1,
        le=200,
        description=(
            "Page the session breakdown: every model row of this many "
            "sessions, most recent first. Omitted keeps the historical 250 "
            "most recent rows. The first page also returns total_sessions."
        ),
    ),
    session_offset: int = Query(
        0, ge=0, description="Sessions to skip when session_limit is set."
    ),
    attributed_flows_only: bool = False,
    defer_agent_estimates: bool = False,
) -> AccountGatewayUsageSummaryResponse:
    """Get account-scoped model gateway usage summary.

    With attributed_flows_only, omit only the unassigned flow group.
    Account totals still include every eligible request.
    With defer_agent_estimates, the agents breakdown returns subscription
    counts in place of API-equivalent estimates. Metered spend is unchanged.
    """
    sections: set[str] | None = set(breakdown) if isinstance(breakdown, list) else None
    session_scope = gateway_usage_scope(
        db,
        account,
        current_user,
        include_sessions=include_breakdown
        and (sections is None or bool(sections & {"sessions", "tools"})),
    )
    return ModelGatewayUsageService(db).get_account_summary(
        account=account,
        start_date=start_date,
        end_date=end_date,
        runtime_principal_id=runtime_principal_id,
        include_breakdown=include_breakdown,
        breakdowns=sections,
        session_scope=session_scope,
        session_limit=session_limit,
        session_offset=session_offset,
        attributed_flows_only=attributed_flows_only,
        defer_agent_estimates=defer_agent_estimates,
    )


@router.get(
    "/account/gateway-usage/export",
    response_class=Response,
    responses={
        200: {"content": {"text/csv": {"schema": {"type": "string"}}}},
        413: {"description": "Choose a shorter date range; export exceeds 10,000 rows"},
    },
)
@heavy_route
@require_permission("view_cost")
def export_account_gateway_usage(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
) -> Response:
    """Download usage and effective upstream controls as a content-free CSV."""
    from preloop.services.gateway_usage_export import export_gateway_usage

    content = export_gateway_usage(
        db,
        account=account,
        start_date=start_date,
        end_date=end_date,
    )
    return Response(
        content,
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="preloop-gateway-usage.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/account/gateway-usage/search",
    response_model=AccountGatewayUsageSearchResponse,
)
@require_permission("view_cost")
def search_account_gateway_usage(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    query: Optional[str] = Query(None, min_length=1),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    provider_name: Optional[str] = Query(None),
    model_alias: Optional[str] = Query(None),
    flow_id: Optional[str] = Query(None),
    runtime_session_id: Optional[str] = Query(None),
    runtime_principal_id: Optional[str] = Query(None),
    api_key_id: Optional[str] = Query(None),
    session_source_type: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    include_total: bool = Query(
        True,
        description=(
            "False skips counting every match in the window (the slow part "
            "on a busy account); `total` is then null and `has_more` says "
            "whether another page exists."
        ),
    ),
    result: Optional[Literal["allowed", "failed", "rate_limited", "unpriced"]] = Query(
        None,
        description=(
            "Only allowed requests, failed requests (other than rate limits), "
            "rate-limited requests, or successful requests with no price."
        ),
    ),
) -> AccountGatewayUsageSearchResponse:
    """Search or list indexed gateway interactions for the current account."""
    session_scope = gateway_usage_scope(
        db, account, current_user, include_sessions=True
    )
    return ModelGatewayUsageService(db).search_account_interactions(
        account=account,
        session_scope=session_scope,
        query=query,
        start_date=start_date,
        end_date=end_date,
        provider_name=provider_name,
        model_alias=model_alias,
        flow_id=flow_id,
        runtime_session_id=runtime_session_id,
        runtime_principal_id=runtime_principal_id,
        api_key_id=api_key_id,
        session_source_type=session_source_type,
        limit=limit,
        offset=offset,
        include_total=include_total,
        result=result,
    )


@router.get(
    "/account/gateway-usage/coverage",
    response_model=TrafficCoverageResponse,
)
@heavy_route
@require_permission("view_cost")
def get_account_gateway_coverage(
    response: Response,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
) -> TrafficCoverageResponse:
    """Requests, failures, rate limits and price coverage for a window.

    Carries the models with no rate and where to fix each, so Gateway
    traffic can name the gap in its header and put Fix price beside it.
    """
    response.headers["Cache-Control"] = "private, no-store"
    from preloop.services import work_cost
    from preloop.services.analytics_history import restrict_history_window
    from preloop.services.model_gateway_usage import normalize_usage_period

    start, end = normalize_usage_period(start_date, end_date)
    restricted_start, restricted_end = restrict_history_window(
        db, account=account, start_date=start, end_date=end
    )
    assert restricted_start is not None and restricted_end is not None
    return work_cost.traffic_coverage(
        db,
        account_id=str(account.id),
        start=restricted_start,
        end=restricted_end,
    )


TrafficResultFilter = Optional[Literal["allowed", "failed", "rate_limited", "unpriced"]]


def _traffic_window(
    db: Session,
    account: Account,
    start_date: Optional[datetime],
    end_date: Optional[datetime],
) -> tuple[datetime, datetime]:
    """Resolve and clamp the Gateway traffic window to the history allowance."""
    from preloop.services.analytics_history import restrict_history_window
    from preloop.services.model_gateway_usage import normalize_usage_period

    start, end = normalize_usage_period(start_date, end_date)
    restricted_start, restricted_end = restrict_history_window(
        db, account=account, start_date=start, end_date=end
    )
    assert restricted_start is not None and restricted_end is not None
    return restricted_start, restricted_end


@router.get("/account/gateway-usage/requests", response_model=TrafficPageResponse)
@heavy_route
@require_permission("view_cost")
def list_account_gateway_requests(
    response: Response,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    search: Optional[str] = Query(None, min_length=1, max_length=200),
    result: TrafficResultFilter = Query(None),
    model_alias: Optional[str] = Query(None),
    provider_name: Optional[str] = Query(None),
    api_key_id: Optional[str] = Query(None),
    agent_id: Optional[str] = Query(None, max_length=200),
    flow_id: Optional[str] = Query(None, max_length=64),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> TrafficPageResponse:
    """List reportable gateway requests, newest first, without content.

    Reads the usage rows, so requests whose content was never captured are
    listed too. Search matches model, provider, agent, flow, key name or the
    request id; captured content stays on the interaction search.
    """
    response.headers["Cache-Control"] = "private, no-store"
    from preloop.models.crud import spend_groups

    start, end = _traffic_window(db, account, start_date, end_date)
    items, has_more = spend_groups.list_traffic(
        db,
        session_scope=gateway_usage_scope(
            db, account, current_user, include_sessions=True
        ),
        account_id=str(account.id),
        start=start,
        end=end,
        search=search,
        result=result,
        model_alias=model_alias,
        provider_name=provider_name,
        api_key_id=api_key_id,
        agent_id=agent_id,
        flow_id=flow_id,
        limit=limit,
        offset=offset,
    )
    return TrafficPageResponse(
        period_start=start,
        period_end=end,
        items=[TrafficRequest(**item) for item in items],
        offset=offset,
        limit=limit,
        has_more=has_more,
    )


@router.get(
    "/account/gateway-usage/requests/count", response_model=TrafficCountResponse
)
@heavy_route
@require_permission("view_cost")
def count_account_gateway_requests(
    response: Response,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    search: Optional[str] = Query(None, min_length=1, max_length=200),
    result: TrafficResultFilter = Query(None),
    model_alias: Optional[str] = Query(None),
    provider_name: Optional[str] = Query(None),
    api_key_id: Optional[str] = Query(None),
    agent_id: Optional[str] = Query(None, max_length=200),
    flow_id: Optional[str] = Query(None, max_length=64),
) -> TrafficCountResponse:
    """Count the requests of a Gateway traffic selection, as its own read."""
    response.headers["Cache-Control"] = "private, no-store"
    from preloop.models.crud import spend_groups

    start, end = _traffic_window(db, account, start_date, end_date)
    return TrafficCountResponse(
        count=spend_groups.count_traffic(
            db,
            session_scope=gateway_usage_scope(
                db, account, current_user, include_sessions=True
            ),
            account_id=str(account.id),
            start=start,
            end=end,
            search=search,
            result=result,
            model_alias=model_alias,
            provider_name=provider_name,
            api_key_id=api_key_id,
            agent_id=agent_id,
            flow_id=flow_id,
        )
    )


@router.get(
    "/account/gateway-usage/rate-limits",
    response_model=AccountRateLimitReportResponse,
)
@heavy_route
@require_permission("view_cost")
def get_account_rate_limit_report(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    runtime_principal_id: Optional[str] = Query(None),
    include_breakdown: Annotated[
        bool,
        Query(description="Include model and session breakdowns and latest snapshots."),
    ] = True,
) -> AccountRateLimitReportResponse:
    """Get observed rate-limit telemetry and subscription headroom (#136).

    All figures are echoes of real upstream provider responses: 429 counts,
    provider-advised blocked time, and the latest observed rate-limit header
    snapshots per provider/model, each with its observation timestamp.
    """
    return ModelGatewayUsageService(db).get_account_rate_limit_report(
        account=account,
        start_date=start_date,
        end_date=end_date,
        runtime_principal_id=runtime_principal_id,
        include_breakdown=include_breakdown,
    )


def _seat_route_installed(request: Request) -> bool:
    """Check the installed GET route, independently of plugin declarations."""
    from fastapi import routing

    app = request.app
    if not hasattr(app.state, "copilot_seat_route"):
        # Extension routes are fixed when the application starts.
        contexts = getattr(routing, "iter_route_contexts", iter)
        app.state.copilot_seat_route = any(
            getattr(route, "path_format", "") == "/api/v1/cost/copilot/seat-activity"
            and "GET" in (route.methods or ())
            for route in contexts(app.routes)
        )
    return bool(app.state.copilot_seat_route)


@router.get("/agents/directory")
@require_permission("view_agents")
def agent_directory_page(
    request: Request,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    count: bool = False,
    limit: int = Query(50, ge=1, le=50),
    cursor: str | None = Query(None, max_length=8192),
    query: str = Query("", max_length=256),
    kind: str = "",
    source: str = "",
    state: str = "",
    owner: str = "",
    coverage: str = "",
    seen: str = "",
    sort: str = "-seen",
    group: bool = False,
    identify: str = "",
) -> dict[str, Any]:
    """List visible agents and isolated discovery reports, or count that scope."""
    from preloop.models.crud import agent_directory
    from preloop.services.harness_inventory import viewer_is_account_admin

    require_agent_reader(db, current_user, account.id)
    access = AgentAccess.for_reader(db, current_user)
    try:
        page = agent_directory.agents(
            db,
            current_user,
            count=count,
            limit=limit,
            cursor=cursor,
            query=query,
            kind=kind,
            source=source,
            state=state,
            owner=owner,
            coverage=coverage,
            seen=seen,
            sort=sort,
            group=group,
            identify=identify,
            manage_all=can_manage_any_agent(db, current_user),
            admin=viewer_is_account_admin(db, current_user),
            cost_access=access,
        )
    except ValueError as exc:
        raise HTTPException(400, "Invalid agent filter or cursor") from exc
    if count:
        from preloop.models.crud import crud_copilot_import_connection
        from preloop.utils.permissions import user_holds_permission

        # A paused import still has useful snapshots. The extension enforces
        # entitlement and rechecks access when serving the actual evidence.
        page["copilot_seat_activity"] = (
            _seat_route_installed(request)
            and user_holds_permission(db, current_user, "view_cost")
            and crud_copilot_import_connection.get_for_account(
                db, account_id=account.id
            )
            is not None
        )
    selected = {row["id"]: row for row in page.get("items", []) if row["agent_id"]}
    if selected:
        result = crud_managed_agent.list_for_account(
            db, account_id=str(account.id), page_ids=list(selected), limit=limit
        )
        for summary in _enrich_managed_agent_summaries(
            db, account_id=str(account.id), summaries=result["items"]
        ):
            selected[str(summary["id"])]["agent"] = access.list_item(summary)
    return page


@router.get("/agents", response_model=AccountManagedAgentListResponse)
@require_permission("view_agents")
def list_account_managed_agents(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    query: Optional[str] = Query(None, min_length=1),
    name_only: bool = False,
    agent_kind: Optional[str] = Query(None),
    last_seen_after: Optional[datetime] = Query(None),
    status: str = Query("all", pattern="^(all|active|ended)$"),
    owner_username: Optional[str] = Query(None),
    owner: Optional[str] = Query(
        None,
        max_length=512,
        description="The owner's exact username, email or shown name",
    ),
    tags: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> AccountManagedAgentListResponse:
    """List enrolled agents. With name_only, rank exact display names first."""
    require_agent_reader(db, current_user, account.id)
    parsed_tags = None
    if tags:
        import json

        try:
            parsed_tags = json.loads(tags)
        except json.JSONDecodeError:
            # Fallback for simple key=value pairs or generic strings not properly json encoded if passed directly from some clients, although we expect valid JSON.
            pass

    filters: dict[str, Any] = {
        "account_id": str(account.id),
        "query": query,
        "agent_kind": agent_kind,
        "last_seen_after": last_seen_after,
        "status": status,
        "owner_username": owner_username,
        "owner": owner,
        "tags": parsed_tags,
    }
    if name_only:
        filters["name_only"] = True
    if get_authorizer() is None:
        # Nothing is hidden, so the database pages and counts directly.
        result = crud_managed_agent.list_for_account(
            db, limit=limit, offset=offset, **filters
        )
        total = int(result["total"])
        page = [dict(item) for item in result["items"]]
    else:
        # Visibility is per row: filter every candidate before paging so a
        # page is full while visible agents remain, and count only those.
        result = crud_managed_agent.list_for_account(
            db, limit=None, offset=0, **filters
        )
        visible = filter_viewable(
            db,
            current_user,
            VISIBLE_MANAGED_AGENT,
            [dict(item) for item in result["items"]],
        )
        total = len(visible)
        page = visible[offset : offset + limit]
    access = AgentAccess.for_reader(db, current_user)
    return AccountManagedAgentListResponse(
        query=query,
        agent_kind=agent_kind,
        last_seen_after=last_seen_after,
        status=status,
        total=total,
        limit=limit,
        offset=offset,
        items=[
            access.list_item(row)
            for row in _enrich_managed_agent_summaries(
                db, account_id=str(account.id), summaries=page
            )
        ],
    )


@router.get("/agents/control", response_model=AccountManagedAgentListResponse)
@require_permission("view_agents")
def list_account_controllable_agents(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    online_only: bool = Query(False),
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> AccountManagedAgentListResponse:
    """List agents that expose the Agent Control product surface.

    Visibility and the control filters are per row, so they run over every
    candidate before ``offset``/``limit`` are applied; ``total`` counts the
    matching agents, not just the returned page.
    """
    require_agent_reader(db, current_user, account.id)
    result = crud_managed_agent.list_for_account(
        db,
        account_id=str(account.id),
        status="all",
        limit=None,
        offset=0,
    )
    items = _enrich_managed_agent_summaries(
        db,
        account_id=str(account.id),
        summaries=filter_viewable(
            db,
            current_user,
            VISIBLE_MANAGED_AGENT,
            [dict(item) for item in result["items"]],
        ),
    )
    items = [
        item
        for item in items
        if item.get("control_enabled")
        or item.get("control_state") == AGENT_CONTROL_STATE_INSTALL_PENDING
    ]
    if online_only:
        items = [item for item in items if item.get("control_online")]
    access = AgentAccess.for_reader(db, current_user)
    return AccountManagedAgentListResponse(
        status="active",
        total=len(items),
        limit=limit,
        offset=offset,
        items=[access.list_item(row) for row in items[offset : offset + limit]],
    )


class AgentNameExtractionRequest(BaseModel):
    """Request to extract an agent's name from IDENTITY.md content."""

    identity_content: str


class AgentNameExtractionResponse(BaseModel):
    """Extracted agent name."""

    name: str


@router.post("/agents/extract-name", response_model=AgentNameExtractionResponse)
@require_permission("manage_agents")
async def extract_agent_name(
    request: AgentNameExtractionRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """Extract agent name from IDENTITY.md content using LLM.

    If the CLI regex parsing fails, it falls back to this endpoint which uses
    the account's default configured AI model to intelligently infer the name.
    """
    import asyncio
    import litellm

    default_model = crud_ai_model.get_default_active_model(
        db, account_id=str(account.id)
    )
    if not default_model:
        all_models = crud_ai_model.get_by_account(db, account_id=str(account.id))
        if not all_models:
            raise HTTPException(status_code=400, detail="No AI models configured")
        default_model = sorted(all_models, key=lambda m: m.created_at, reverse=True)[0]

    from preloop.services.litellm_routing import to_litellm_model

    litellm_model = to_litellm_model(default_model)
    creds_kwargs = resolve_model_call_credentials(default_model, db=db)

    call_site_kwargs = {
        "model": litellm_model,
        "messages": [
            {
                "role": "system",
                "content": "You are a helpful assistant. Extract the name of the AI agent from the provided markdown identity file content. Return ONLY the agent's name as plain text, nothing else. If you cannot determine the name, return 'Unknown Agent'.",
            },
            {"role": "user", "content": request.identity_content},
        ],
        "temperature": 0.0,
        "max_tokens": 100,
    }
    kwargs = build_aux_kwargs(
        default_model, creds_kwargs, call_site_kwargs=call_site_kwargs
    )

    def _call():
        def _complete():
            response = model_call(litellm.completion, **kwargs)
            check_reasoning_model_empty_content(response)
            return response.choices[0].message.content.strip()

        return call_with_aux_retry(
            _complete,
            operation_name="extract_agent_name",
            provider=getattr(default_model, "provider_name", None),
        )

    try:
        name = await asyncio.to_thread(_call)
    except Exception as exc:
        logger.warning(f"Failed to extract agent name via LLM: {type(exc).__name__}")
        name = "Unknown Agent"

    # Remove any markdown wrapping if the LLM added it
    name = name.strip("`").strip("*").strip('"').strip("'").strip()
    return AgentNameExtractionResponse(name=name)


@router.get(
    "/agents/{agent_id}", response_model=SharedResourceRead | ManagedAgentDetailResponse
)
@require_permission("view_agents")
def get_account_managed_agent(
    agent_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    background_tasks: BackgroundTasks,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    include: Optional[str] = Query(
        None,
        description=(
            "Comma list of optional sections: usage_by_model, activity, "
            "sessions, aggregate. Omitted returns all sections; an empty value "
            "returns identity. Legacy reads always include the aggregate. "
            "Lightweight section reads omit unrelated identity enrichment, "
            "devices, credentials and enrollments."
        ),
    ),
    lightweight: bool = Query(
        False,
        description=(
            "Return identity and recency without all-time usage totals. "
            "Aggregate is null unless its section is included. Identity totals "
            "are not computed (agent.usage_computed=false)."
        ),
    ),
    session_limit: int = Query(20, ge=1, le=100),
    session_offset: int = Query(0, ge=0),
) -> SharedResourceRead | ManagedAgentDetailResponse:
    """Return one enrolled external agent for the current account."""
    from preloop.models.crud.resource_share import crud_resource_share

    # Validated before the shared-resource branch, so a mistyped section is a
    # 422 on every path (a shared read ignores the sections).
    require_agent_reader(db, current_user, account.id)
    sections = _parse_detail_sections(include)

    shared = crud_resource_share.public_read(
        db, account_id=account.id, resource_type="managed_agent", resource_id=agent_id
    )
    if shared is not None:
        if not filter_viewable(db, current_user, VISIBLE_MANAGED_AGENT, [shared]):
            raise HTTPException(404, "Resource not found")
        return shared.model_copy(update={"price": None})
    response = _build_managed_agent_detail_response(
        db,
        account_id=str(account.id),
        agent_id=agent_id,
        start_date=start_date,
        end_date=end_date,
        background_tasks=background_tasks,
        sections=sections,
        lightweight=lightweight,
        session_limit=session_limit,
        session_offset=session_offset,
        current_user=current_user,
    )
    if response is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    return response


def _require_managed_agent_view(
    db: Session, current_user: UserModel, *, account_id: str, agent_id: str
) -> dict[str, Any]:
    """Use the same raw summary fields as the agent inventory H4 check.

    Who may see the agent does not depend on what it used, so no usage is
    summed here: every read of the agent page passes this check.
    """
    summary = crud_managed_agent.get_summary_for_account(
        db, account_id=account_id, agent_id=agent_id, include_usage=False
    )
    if summary is None or not filter_viewable(
        db, current_user, VISIBLE_MANAGED_AGENT, [summary]
    ):
        raise HTTPException(404, "Managed agent not found")
    return summary


class AgentRangeTotals(BaseModel):
    """Range facts of one agent beside its windowed usage aggregate."""

    sessions: int | None
    tool_calls: int | None
    held: int | None
    denied: int | None
    estimated_cost: float | None = None
    last_seen: Optional[datetime] = None


class AgentRecentCase(BaseModel):
    """One approval case raised by the agent, as the agent page lists it."""

    id: str
    kind: Literal["approval"] = "approval"
    api_key_id: UUID | None = None
    tool_name: str
    server_name: Optional[str] = None
    summary: Optional[str] = None
    status: str
    did_not_run: bool = False
    awaiting_poll: bool = False
    #: The agent asked again at its own prompt after nobody answered: ``ran``
    #: when it reported the call, ``unknown`` when it did not.
    local_prompt: Optional[Literal["ran", "unknown"]] = None
    approver: Optional[str] = None
    approver_hidden: bool = False
    decided_by_rule: bool = False
    #: Set when no person decided: a setting, a bypass or the deadline did.
    auto_approved_reason: Optional[str] = None
    decided_by_ai: bool = False
    #: The command and the agent's own words for it, which name a case as the
    #: Inbox names it. Other arguments stay in the summary.
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Why it was denied, when the person who decided said so.
    denial_reason: Optional[str] = None
    requested_at: datetime
    resolved_at: Optional[datetime] = None
    href: str


def _case_title_arguments(arguments: Any) -> dict[str, Any]:
    """The command of a case and what the agent said it is for, if both exist."""
    from preloop.services.sensitive_data.reference import strip_sealed_original

    if not isinstance(arguments, dict):
        return {}
    visible, _sealed = strip_sealed_original(arguments)
    if not visible.get("command") or not isinstance(visible.get("description"), str):
        return {}
    return {key: visible[key] for key in ("command", "description")}


class AgentActivityResponse(BaseModel):
    """Range facts and one page of recent cases for the agent page.

    ``cases_visible`` is False when the caller may read the agent but not its
    approval cases. Counts from unavailable sources are null.
    """

    totals: AgentRangeTotals
    case_count: int | None = None
    cases: list[AgentRecentCase] = Field(default_factory=list)
    cases_visible: bool = True
    next_cursor: Optional[str] = None
    #: What was read. The rest is empty because nobody asked, not because
    #: there is nothing.
    parts: list[Literal["facts", "cost", "cases"]] = Field(default_factory=list)


#: Each part of the activity answer and what it costs: counting the calls of a
#: busy agent takes seconds, its last cases take milliseconds.
ACTIVITY_PARTS = ("facts", "cost", "cases")


def _activity_parts(value: Optional[str]) -> list[str]:
    """Read the comma list of parts; an unknown one is a 422."""
    if value is None:
        return list(ACTIVITY_PARTS)
    asked = {item.strip() for item in value.split(",") if item.strip()}
    if not asked or asked - set(ACTIVITY_PARTS):
        raise HTTPException(422, "Choose parts from: " + ", ".join(ACTIVITY_PARTS))
    return [part for part in ACTIVITY_PARTS if part in asked]


def _case_cursor(value: Optional[str]) -> Optional[tuple[datetime, UUID]]:
    """Decode ``<iso time>|<uuid>``; a malformed cursor is a 422."""
    if not value:
        return None
    try:
        at, row_id = value.rsplit("|", 1)
        return datetime.fromisoformat(at), UUID(row_id)
    except ValueError:
        raise HTTPException(422, "Invalid cursor") from None


@router.get("/agents/{agent_id}/activity", response_model=AgentActivityResponse)
@require_permission("view_agents")
def read_agent_activity(
    request: Request,
    agent_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    limit: int = Query(10, ge=1, le=50),
    cursor: Optional[str] = Query(None),
    credential_id: UUID | None = None,
    count_only: bool = False,
    case_status: Optional[
        Literal["pending", "approved", "declined", "expired", "cancelled"]
    ] = Query(None),
    parts: Optional[str] = Query(
        None,
        description=(
            "Comma list of facts, cost and cases. All three when omitted. "
            "The answer names the parts it holds."
        ),
    ),
) -> AgentActivityResponse:
    """Return one agent's range facts and recent cases, newest first.

    Args:
        agent_id: The managed agent.
        account: The caller's account.
        current_user: The caller.
        db: Database session.
        start_date: Range start; 30 days before ``end_date`` when omitted.
        end_date: Range end; now when omitted.
        limit: Cases per page.
        cursor: ``next_cursor`` of the previous page.
        case_status: Keep only cases in this state.
        request: Verified console operator context.
        credential_id: Filter cases by this agent credential.
        count_only: Include totals without loading a case page.
        parts: The parts to read, so that a slow one does not hold the others.

    Returns:
        The facts and a page of cases. Cases name an approver only when the
        caller may read other people's work.

    Raises:
        HTTPException: 404 for an agent the caller cannot see.
    """
    from preloop.models.crud import agent_activity
    from preloop.models.crud import crud_work_case
    from preloop.services.session_reader import reader_scope

    asked = _activity_parts(parts)
    account_id = str(account.id)
    summary = crud_managed_agent.get_summary_for_account(
        db, account_id=account_id, agent_id=agent_id, include_usage=False
    )
    if summary is None or not filter_viewable(
        db, current_user, VISIBLE_MANAGED_AGENT, [summary]
    ):
        raise HTTPException(404, "Managed agent not found")
    try:
        agent_uuid = UUID(str(summary["id"]))
    except ValueError:
        raise HTTPException(404, "Managed agent not found") from None
    until = end_date or datetime.now(UTC)
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    since = start_date or until - timedelta(days=30)
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    if since >= until:
        raise HTTPException(422, "Choose an end after the start.")
    own = own_work_user_id(db, current_user)
    in_scope = own is None or str(summary.get("owner_user_id")) == str(own)
    cases_visible = in_scope and agent_fact_allowed(db, current_user, "view_approvals")
    sessions_visible = in_scope and agent_fact_allowed(
        db, current_user, "view_runtime_sessions"
    )
    from preloop.models.crud import console_preference

    operator = getattr(request.state, "impersonated_by", None)
    frame = console_preference.get(
        db, current_user, UUID(str(operator)) if operator else None
    ).frame
    enhanced = bool(frame and frame.new_console)
    if (credential_id or count_only) and not enhanced:
        raise HTTPException(404, "Open the new console to filter this view.")
    scope = reader_scope(db, current_user) if sessions_visible else None
    facts = agent_activity.AgentRangeFacts(None, None, None, None, None)
    if "facts" in asked:
        facts = agent_activity.range_facts(
            db,
            include_key_calls=enhanced,
            account_id=account.id,
            agent_id=agent_uuid,
            scope=scope,
            cases_visible=cases_visible,
            since=since,
            until=until,
        )
    cost = None
    if (
        "cost" in asked
        and enhanced
        and scope
        and agent_fact_allowed(db, current_user, "view_cost")
    ):
        from preloop.models.crud import session_collection

        cost = session_collection.agent_range_cost(db, scope, agent_uuid, since, until)
    totals = AgentRangeTotals(
        estimated_cost=cost,
        sessions=facts.sessions,
        tool_calls=facts.tool_calls,
        held=facts.held,
        denied=facts.denied,
        last_seen=facts.last_seen,
    )
    if not cases_visible:
        return AgentActivityResponse(totals=totals, cases_visible=False, parts=asked)
    if "cases" not in asked:
        return AgentActivityResponse(totals=totals, parts=asked)
    rows = agent_activity.recent_cases(
        db,
        account_id=account.id,
        agent_id=agent_uuid,
        since=since,
        until=until,
        limit=limit,
        before=_case_cursor(cursor),
        status=case_status,
        credential_id=credential_id,
        count_only=count_only,
    )
    if isinstance(rows, int):
        return AgentActivityResponse(totals=totals, case_count=rows, parts=asked)
    more = len(rows) > limit
    rows = rows[:limit]
    voters: list[Any] = []
    for row in rows:
        for vote in row.responses or []:
            if isinstance(vote, dict) and vote.get("decision") in {
                "approved",
                "declined",
            }:
                voters.append(vote.get("user_id"))
    visible_voters = [
        voter for voter in voters if own is None or str(voter) == str(current_user.id)
    ]
    people = crud_work_case.users(db, account_id=account.id, user_ids=visible_voters)
    cases: list[AgentRecentCase] = []
    states = crud_approval_request.call_states(db, rows)
    for row in rows:
        did_not_run, awaiting_poll = states.get(row.id, (False, False))
        decisive = next(
            (
                vote
                for vote in reversed(row.responses or [])
                if isinstance(vote, dict)
                and vote.get("decision") in {"approved", "declined"}
            ),
            None,
        )
        person = people.get(str(decisive.get("user_id"))) if decisive else None
        name = member_name(person) if person is not None else None
        requested = row.requested_at
        cases.append(
            AgentRecentCase(
                id=str(row.id),
                api_key_id=row.api_key_id if enhanced else None,
                tool_name=row.tool_name,
                server_name=row.server_name,
                summary=row.summary,
                status=str(row.status),
                did_not_run=did_not_run,
                awaiting_poll=awaiting_poll,
                local_prompt=local_prompt_outcome(row),
                approver=name,
                approver_hidden=decisive is not None and person is None,
                decided_by_rule=bool(row.decided_by_ai or row.auto_approved_reason),
                auto_approved_reason=row.auto_approved_reason,
                decided_by_ai=bool(row.decided_by_ai),
                arguments=_case_title_arguments(row.tool_args),
                denial_reason=(row.approver_comment or "").strip() or None
                if str(row.status) == "declined"
                else None,
                requested_at=(
                    requested if requested.tzinfo else requested.replace(tzinfo=UTC)
                ),
                resolved_at=(
                    row.resolved_at.replace(tzinfo=UTC)
                    if row.resolved_at and row.resolved_at.tzinfo is None
                    else row.resolved_at
                ),
                href=f"/console/approval/{row.id}",
            )
        )
    next_cursor = None
    if more and rows:
        last = rows[-1]
        next_cursor = f"{last.requested_at.isoformat()}|{last.id}"
    return AgentActivityResponse(
        totals=totals,
        cases=cases,
        cases_visible=True,
        next_cursor=next_cursor,
        parts=asked,
    )


@router.get("/agents/{agent_id}/shared-sessions")
@require_permission("view_agents")
def list_owned_agent_shared_sessions(
    agent_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[dict[str, Any]]:
    """Show the parent the sessions its shared agent ran for consumers."""
    from preloop.models.crud.resource_share import (
        ShareConflictError,
        crud_resource_share,
    )

    require_agent_reader(db, current_user, account.id)
    summary = _require_managed_agent_view(
        db, current_user, account_id=str(account.id), agent_id=agent_id
    )
    own = own_work_user_id(db, current_user)
    if (
        own is not None and str(summary.get("owner_user_id")) != str(own)
    ) or not agent_fact_allowed(db, current_user, "view_runtime_sessions"):
        return []
    try:
        return crud_resource_share.owner_agent_sessions(
            db, owner_account_id=account.id, agent_id=agent_id
        )
    except ShareConflictError:
        raise HTTPException(404, "Managed agent not found") from None


@router.get(
    "/agents/{agent_id}/model-bindings",
    response_model=list[ManagedAgentModelBindingSummary],
)
@require_permission("view_agents")
def list_account_managed_agent_model_bindings(
    agent_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """List explicit AI model bindings for one managed agent."""
    _require_managed_agent_view(
        db, current_user, account_id=str(account.id), agent_id=agent_id
    )
    return _managed_agent_configured_models(
        db,
        account_id=str(account.id),
        agent_id=agent_id,
        latest_enrollment=None,
    )


@router.put(
    "/agents/{agent_id}/model-bindings",
    response_model=list[ManagedAgentModelBindingSummary],
)
@require_permission("manage_own_agents")
async def replace_account_managed_agent_model_bindings(
    agent_id: str,
    payload: ManagedAgentModelBindingSyncRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """Replace explicit AI model bindings for one managed agent."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(lambda: ensure_can_manage_agent(db, current_user, agent_id))
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(account.id), agent_id=agent_id
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )

    hosted_models = built_in_models_enabled()
    for binding in payload.bindings:
        ai_model = crud_ai_model.get(db, id=binding.ai_model_id)
        # Account-owned models, plus the deployment built-ins the model
        # picker offers when hosted models are enabled (onboarding wizard).
        bindable = ai_model is not None and (
            str(ai_model.account_id) == str(account.id)
            or (hosted_models and is_available_built_in_model(ai_model))
        )
        if not bindable:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"AI model {binding.ai_model_id} does not belong to the current account",
            )
        if ai_model.model_kind != "llm":
            raise HTTPException(400, "Choose a language model for this agent.")
        if (
            ai_model.credential_type == OPENAI_CODEX_OAUTH_TYPE
            or ai_model.provider_name == "openai-codex"
        ) and agent.agent_kind != "codex":
            raise HTTPException(400, "A ChatGPT login can only be used by Codex.")
        if (
            ai_model.credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_TYPE
            and agent.agent_kind not in {"claude_code", "claude_desktop"}
        ):
            raise HTTPException(
                400, "A Claude Code login can only be used by Claude Code or Desktop."
            )

    rows = crud_managed_agent_ai_model_binding.replace_for_agent(
        db,
        account_id=str(account.id),
        agent_id=agent_id,
        bindings=[binding.model_dump() for binding in payload.bindings],
        commit=True,
    )
    return [_managed_agent_binding_summary(binding) for binding in rows]


def _governance_defaults_response(
    db: Session,
    account: Account,
) -> AccountGovernanceDefaultsResponse:
    """Build the defaults response including per-agent override ids.

    Overrides left behind by deleted agents are omitted: the console resolves
    each id to a name, and an id with no agent behind it is a guaranteed 404.
    """
    store = normalize_subject_governance_store(account.meta_data or {})
    agents_bucket = store.get(SUBJECT_TYPE_MANAGED_AGENTS) or {}
    configs = {k: v for k, v in agents_bucket.items() if isinstance(v, dict)}
    override_agent_ids = sorted(
        agent_id
        for agent_id, config in configs.items()
        if config.get("native_tool_approvals") is not None
        or config.get("approval_workflow_id")
    )
    follow_override_ids = sorted(
        agent_id
        for agent_id, config in configs.items()
        if config.get("follow_new_releases") is not None
    )
    if override_agent_ids or follow_override_ids:
        existing = crud_managed_agent.existing_ids_for_account(
            db,
            account_id=str(account.id),
            agent_ids=sorted({*override_agent_ids, *follow_override_ids}),
        )
        override_agent_ids = [i for i in override_agent_ids if i in existing]
        follow_override_ids = [i for i in follow_override_ids if i in existing]
    try:
        policy = parse_defaults((account.meta_data or {}).get(POLICY_DEFAULTS_META_KEY))
        mcp_default = (
            "approve_first_use"
            if policy.require_approval_for_new_tools
            else policy.unknown_tools
        )
    except ValidationError:
        # Keep the native defaults readable without promising an MCP outcome.
        mcp_default = None
    from preloop.services.approval_window import (
        account_window_cap,
        resolve_approval_window,
    )

    return AccountGovernanceDefaultsResponse(
        window_cap_seconds=account_window_cap(account),
        default_approval_seconds=resolve_approval_window().seconds,
        mcp_default=mcp_default,
        defaults=AccountGovernanceDefaults.model_validate(
            dict(
                get_account_governance_defaults(account.meta_data or {}),
                prefix_builtin_tools=account.prefix_builtin_tools,
            )
        ),
        override_agent_ids=override_agent_ids,
        follow_override_agent_ids=follow_override_ids,
    )


@router.get(
    "/account/governance-defaults",
    response_model=AccountGovernanceDefaultsResponse,
)
@require_permission("view_policies")
def get_account_governance_defaults_endpoint(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AccountGovernanceDefaultsResponse:
    """Account-wide native tool-approval defaults every agent inherits."""
    return _governance_defaults_response(db, account)


@router.put(
    "/account/governance-defaults",
    response_model=AccountGovernanceDefaultsResponse,
)
@require_permission("manage_policies")
async def update_account_governance_defaults_endpoint(
    payload: AccountGovernanceDefaults,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AccountGovernanceDefaultsResponse:
    """Update account-wide native tool-approval defaults."""
    from preloop.utils.permissions import user_permission_names

    windows = {"approval_window_seconds", "question_window_seconds"}
    if windows.intersection(payload.model_fields_set):
        if "manage_account" not in await run_db_off_loop(
            lambda: user_permission_names(db, current_user)
        ):
            raise HTTPException(403, "Managing the account is required")
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_policies")
    )
    if payload.approval_workflow_id:
        try:
            workflow_id = UUID(payload.approval_workflow_id)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid approval route id",
            )
        workflow = crud_approval_workflow.get(
            db, id=workflow_id, account_id=str(account.id)
        )
        if workflow is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Approval route not found in this account",
            )

    def save_defaults() -> Account:
        """Merge only fields the editor owns under the account write lock."""
        locked = crud_account.lock_for_update(db, account_id=account.id)
        defaults = get_account_governance_defaults(locked.meta_data)
        before = dict(defaults)
        changes = payload.model_dump(exclude_unset=True)
        update = {}
        if "prefix_builtin_tools" in changes:
            update["prefix_builtin_tools"] = changes.pop("prefix_builtin_tools")
        if changes:
            defaults.update(changes)
            update["meta_data"] = set_account_governance_defaults(
                locked.meta_data, defaults=defaults
            )
        saved = crud_account.update(db, db_obj=locked, obj_in=update)
        audit_model_policy_change(
            db,
            user=current_user,
            subject_type=ACCOUNT_DEFAULTS_KEY,
            subject_id=str(saved.id),
            before=before,
            after=get_account_governance_defaults(saved.meta_data),
        )
        if windows.intersection(changes):
            log_config_change(
                db,
                user=current_user,
                config_type="account_settings",
                action="answer_windows_changed",
                old_value={key: before.get(key) for key in windows},
                new_value={key: defaults.get(key) for key in windows},
            )
        allowed = get_account_governance_defaults(saved.meta_data).get(
            question_defaults.SETTING
        )
        if before.get(question_defaults.SETTING) != allowed:
            log_config_change(
                db,
                user=current_user,
                config_type="account_settings",
                action="question_defaults_changed",
                old_value={
                    question_defaults.SETTING: before.get(question_defaults.SETTING)
                },
                new_value={question_defaults.SETTING: allowed},
            )
        return saved

    account = await run_db_off_loop(save_defaults)
    invalidate_account_governance_cache(str(account.id))
    return _governance_defaults_response(db, account)


def _validate_governance_workflow(
    db: Session, account: Account, approval_workflow_id: Optional[str]
) -> None:
    """Reject a governance workflow pin that is malformed or foreign."""
    if not approval_workflow_id:
        return
    try:
        workflow_id = UUID(approval_workflow_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid approval route id",
        )
    workflow = crud_approval_workflow.get(
        db, id=workflow_id, account_id=str(account.id)
    )
    if workflow is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Approval route not found in this account",
        )


def _require_account_flow(
    db: Session,
    account: Account,
    flow_id: str,
    *,
    current_user: Optional[UserModel] = None,
) -> None:
    """404 unless ``flow_id`` names a flow owned by this account."""
    try:
        UUID(flow_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Flow not found"
        )
    flow = crud_flow.get(db, id=flow_id, account_id=str(account.id))
    if flow is None or (
        current_user is not None
        and not filter_viewable(db, current_user, VISIBLE_FLOW, [flow])
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Flow not found"
        )


def _flow_governance_response(account: Account, flow_id: str) -> FlowGovernanceResponse:
    """Build the per-flow governance response (override + inherited defaults)."""
    meta = account.meta_data or {}
    config = get_subject_governance(
        meta, subject_type=SUBJECT_TYPE_FLOWS, subject_id=flow_id
    )
    return FlowGovernanceResponse(
        subject_type=SUBJECT_TYPE_FLOWS,
        subject_id=flow_id,
        config=SubjectGovernanceConfig.model_validate(config),
        revision=governance_revision(config),
        has_override=bool(config),
        account_defaults=AccountGovernanceDefaults.model_validate(
            get_account_governance_defaults(meta)
        ),
    )


@router.get(
    "/account/governance/flows/{flow_id}",
    response_model=FlowGovernanceResponse,
)
@require_permission("view_flows")
def get_account_flow_governance(
    flow_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> FlowGovernanceResponse:
    """Per-flow governance override for every execution of one flow.

    Sync on purpose: FastAPI runs it in the threadpool, so the sync DB
    session never blocks the event loop.
    """
    _require_account_flow(db, account, flow_id, current_user=current_user)
    return _flow_governance_response(account, flow_id)


def _store_subject_governance(
    db: Session,
    account: Account,
    user: UserModel,
    *,
    subject_type: str,
    subject_id: str,
    payload: SubjectGovernanceConfig | None,
    expected_revision: str | None = None,
) -> Account:
    """Save one whole config, unless somebody else changed it since it was read.

    The account row is locked first: two saves at the same moment are compared
    one after the other, and settings of other agents are never written back.
    Edits of the model rules are audited.

    Args:
        db: Active session.
        account: Account that owns the config.
        user: The person saving it.
        subject_type: Governance bucket of the subject.
        subject_id: Subject within the bucket.
        payload: Update as received, or None to drop the config.
        expected_revision: The revision the update is based on, if known.

    Returns:
        The account with the saved config.

    Raises:
        HTTPException: 409 when ``expected_revision`` is no longer stored.
    """
    subject = {"subject_type": subject_type, "subject_id": subject_id}
    locked = crud_account.lock_for_update(db, account_id=account.id)
    stored = get_subject_governance(locked.meta_data or {}, **subject)
    if (
        expected_revision is not None
        and governance_revision(stored) != expected_revision
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Somebody else changed these settings. Read them again, "
            "then make your change.",
        )
    meta_data = set_subject_governance(
        locked.meta_data or {},
        **subject,
        config=None
        if payload is None
        else keep_omitted_fields(
            locked.meta_data or {},
            **subject,
            config=payload.model_dump(),
            sent=payload.model_fields_set,
        ),
    )
    crud_account.save_metadata(db, account=locked, meta_data=meta_data)
    db.commit()
    db.refresh(locked)
    invalidate_account_governance_cache(str(locked.id))
    audit_model_policy_change(
        db,
        user=user,
        **subject,
        before=stored,
        after=get_subject_governance(locked.meta_data or {}, **subject),
    )
    return locked


_ExpectedRevision = Annotated[
    str | None,
    Query(
        max_length=64,
        description=(
            "The revision this change is based on. The change is refused with "
            "409 when the stored settings are no longer that revision."
        ),
    ),
]


@router.put(
    "/account/governance/flows/{flow_id}",
    response_model=FlowGovernanceResponse,
)
@require_permission("edit_flows")
def update_account_flow_governance(
    flow_id: str,
    payload: SubjectGovernanceConfig,
    account: Annotated[Account, Depends(get_account_for_user)],
    expected_revision: _ExpectedRevision = None,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> FlowGovernanceResponse:
    """Store a governance override for one flow's executions."""
    ensure_permission_in_oss(db, current_user, "edit_flows")
    ensure_permission_in_oss(db, current_user, "manage_policies")
    _require_account_flow(db, account, flow_id)
    _validate_governance_workflow(db, account, payload.approval_workflow_id)
    account = _store_subject_governance(
        db,
        account,
        current_user,
        subject_type=SUBJECT_TYPE_FLOWS,
        subject_id=flow_id,
        payload=payload,
        expected_revision=expected_revision,
    )
    return _flow_governance_response(account, flow_id)


@router.delete(
    "/account/governance/flows/{flow_id}",
    response_model=FlowGovernanceResponse,
)
@require_permission("edit_flows")
def reset_account_flow_governance(
    flow_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> FlowGovernanceResponse:
    """Drop the flow's override so it inherits the account policy again."""
    ensure_permission_in_oss(db, current_user, "edit_flows")
    ensure_permission_in_oss(db, current_user, "manage_policies")
    _require_account_flow(db, account, flow_id)
    account = _store_subject_governance(
        db,
        account,
        current_user,
        subject_type=SUBJECT_TYPE_FLOWS,
        subject_id=flow_id,
        payload=None,
    )
    return _flow_governance_response(account, flow_id)


def _agent_tool_limit(
    db: Session, user: UserModel, agent: models.ManagedAgent
) -> tuple[AgentToolLimitView | None, bool]:
    """Read the tools the agent's sets leave it, for a reader who may see tools.

    Args:
        db: Active session.
        user: The caller; servers they may not see are left out.
        agent: The agent, already visible to the caller.

    Returns:
        The limit, or None, and whether a limit exists that cannot be shown.
    """
    from preloop.api.auth.permissions import has_permission
    from preloop.models.crud import access_samples, agent_access
    from preloop.services.effective_access import agent_tool_limit

    may_see = has_permission(user, "view_tools", db)
    visible: set[UUID] = set()
    if may_see:
        inventory = access_samples.inventory(db, agent.account_id, viewer=user)
        visible = agent_access.visible_servers(
            db, user, {row.server_id for row in inventory}
        )
    try:
        limit = agent_tool_limit(
            db,
            agent.account_id,
            agent.id,
            lambda server: server in visible,
            viewer=user,
        )
    except LookupError:
        return None, True
    if limit is None or not may_see:
        # The owner's and teams' sets limit the agent as much as its own.
        return None, limit is not None
    return AgentToolLimitView.model_validate(asdict(limit)), False


def _agent_governance_response(
    db: Session, account: Account, agent_id: str
) -> SubjectGovernanceResponse:
    """Build an agent's config with the model access it results in."""
    from preloop.models.crud.resource_share import crud_resource_share

    follow, access = agent_model_access(
        db,
        account=account,
        agent_id=agent_id,
        owner_config=crud_resource_share.shared_agent_governance(
            db, account_id=account.id, agent_id=agent_id
        ),
    )
    config = get_subject_governance(
        account.meta_data or {},
        subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
        subject_id=agent_id,
    )
    return SubjectGovernanceResponse(
        subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
        subject_id=agent_id,
        config=SubjectGovernanceConfig.model_validate(config),
        revision=governance_revision(config),
        follow_new_releases_effective=follow,
        model_access=access,
    )


@router.get(
    "/agents/{agent_id}/governance",
    response_model=SubjectGovernanceResponse,
)
@require_permission("view_agents")
def get_account_managed_agent_governance(
    agent_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    agent = crud_managed_agent.get_visible_target(
        db, account_id=str(account.id), agent_id=agent_id
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    _require_managed_agent_view(
        db, current_user, account_id=str(agent.account_id), agent_id=agent_id
    )
    tool_limit, tool_limit_unknown = _agent_tool_limit(db, current_user, agent)
    response = _agent_governance_response(db, account, agent_id)
    response.tool_limit = tool_limit
    response.tool_limit_unknown = tool_limit_unknown
    return response


@router.put(
    "/agents/{agent_id}/governance",
    response_model=SubjectGovernanceResponse,
)
@require_permission("manage_own_agents")
async def update_account_managed_agent_governance(
    agent_id: str,
    payload: SubjectGovernanceConfig,
    account: Annotated[Account, Depends(get_account_for_user)],
    expected_revision: _ExpectedRevision = None,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(lambda: ensure_can_manage_agent(db, current_user, agent_id))
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_policies")
    )
    agent = crud_managed_agent.get_visible_target(
        db, account_id=str(account.id), agent_id=agent_id
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    _validate_governance_workflow(db, account, payload.approval_workflow_id)

    def save() -> SubjectGovernanceResponse:
        saved = _store_subject_governance(
            db,
            account,
            current_user,
            subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
            subject_id=agent_id,
            payload=payload,
            expected_revision=expected_revision,
        )
        return _agent_governance_response(db, saved, agent_id)

    return await run_db_off_loop(save)


@router.post(
    "/agents",
    response_model=ManagedAgentSummary,
    status_code=status.HTTP_201_CREATED,
)
@require_permission("manage_own_agents")
async def create_account_managed_agent(
    payload: ManagedAgentRegisterRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ManagedAgentSummary:
    """Register a custom managed agent the discovery CLI cannot find.

    Creates a durable ManagedAgent row under the reserved ``custom`` source
    type with a generated ``session_source_id`` and ``lifecycle_state`` of
    ``active`` so the operator can immediately mint a gateway credential for it
    via ``POST /agents/{agent_id}/credentials``.

    Pass ``agent_kind`` (for example ``cursor``) to record which product the
    agent is; it defaults to ``custom``. The kind is what usage import resolves
    a default attribution target by, so an API-created Cursor agent can now be
    the implicit target of ``POST /usage/import``.

    Duplicate ``display_name`` values are allowed within an account: each custom
    agent is keyed by a unique generated ``session_source_id``, so two agents
    sharing a display name remain distinct registry entries. Operators may
    legitimately run several copies of the same agent, so we do not reject this.

    Args:
        payload: Display name and optional description for the new agent.
        account: Resolved account for the authenticated user.
        current_user: Authenticated active user performing the registration.
        db: Database session.

    Returns:
        The managed-agent summary for the newly registered agent.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    owner_id = payload.owner_user_id or current_user.id
    if owner_id != current_user.id or payload.tool_set_id is not None:
        if not tool_sets.can_manage(db, current_user):
            raise HTTPException(403, "Account administrator required")
        owner = crud_user.get(db, id=owner_id, account_id=account.id)
        if owner is None or not owner.is_active:
            raise HTTPException(404, "Owner unavailable")
        if payload.tool_set_id is not None:
            try:
                tool_sets.locked_set(db, account.id, payload.tool_set_id)
            except LookupError as exc:
                raise HTTPException(404, "Tool set unavailable") from exc
    agent = crud_managed_agent.create_custom_agent(
        db,
        account_id=account.id,
        display_name=payload.display_name,
        description=payload.description,
        owner_user_id=owner_id,
        tool_set_id=payload.tool_set_id,
        agent_kind=payload.agent_kind,
        commit=True,
    )
    await run_db_off_loop(
        lambda: log_config_change(
            db,
            user=current_user,
            config_type="agent",
            action="created",
            new_value={"id": str(agent.id), "name": agent.display_name},
        )
    )
    summary = crud_managed_agent.get_summary_for_account(
        db, account_id=str(account.id), agent_id=str(agent.id)
    )
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to load registered managed agent",
        )
    summary = _enrich_managed_agent_summary(
        db, account_id=str(account.id), summary=summary
    )
    emit_account_event(
        build_account_event(
            account_id=str(account.id),
            topic=ACCOUNT_TOPIC_AUDIT,
            event_type="audit_event",
            payload={
                "action": "managed_agent_registered",
                "agent_id": str(agent.id),
                "display_name": agent.display_name,
                "session_source_type": agent.session_source_type,
                "agent_kind": agent.agent_kind,
                "registered_by_user_id": str(current_user.id),
            },
        )
    )
    projected = await run_db_off_loop(
        lambda: agent_write_summary(db, current_user, summary)
    )
    return ManagedAgentSummary(**projected)


@router.get(
    "/agents/{agent_id}/credentials",
    response_model=list[ManagedAgentCredentialSummary],
)
@require_permission("view_agents")
def list_account_managed_agent_credentials(
    agent_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """List durable credentials for one managed agent."""
    _require_managed_agent_view(
        db, current_user, account_id=str(account.id), agent_id=agent_id
    )
    return [
        ManagedAgentCredentialSummary(**item)
        for item in crud_managed_agent_credential.list_for_agent(
            db, account_id=str(account.id), agent_id=agent_id
        )
    ]


@router.get(
    "/agents/{agent_id}/credentials/{credential_id}/first-use",
    response_model=ManagedAgentCredentialFirstUse,
    responses={403: {"description": "Credential setup unavailable"}},
)
@require_permission("view_agents")
@require_permission("manage_own_agents")
def get_managed_agent_credential_first_use(
    agent_id: UUID,
    credential_id: UUID,
    response: Response,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ManagedAgentCredentialFirstUse:
    """Check the issuing member's custom setup without returning traffic details."""
    unavailable = HTTPException(403, "Credential setup unavailable")
    if (
        not isinstance(current_user, UserModel)
        or getattr(current_user, "_auth_api_key", None) is not None
        or current_user.account_id != account.id
        or not current_user.is_active
    ):
        raise unavailable
    ensure_permission_in_oss(db, current_user, "view_agents")
    ensure_permission_in_oss(db, current_user, "manage_own_agents")
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(account.id), agent_id=str(agent_id)
    )
    if agent is None or not filter_viewable(
        db, current_user, VISIBLE_MANAGED_AGENT, [agent]
    ):
        raise unavailable
    ensure_can_manage_agent(db, current_user, agent_id)
    result = crud_managed_agent_credential.first_use(
        db,
        account_id=account.id,
        user_id=current_user.id,
        agent_id=agent_id,
        credential_id=credential_id,
    )
    if result is None:
        raise unavailable
    response.headers["Cache-Control"] = "no-store"
    return ManagedAgentCredentialFirstUse(**result)


@router.post(
    "/agents/{agent_id}/credentials",
    response_model=ManagedAgentCredentialCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
@require_permission("manage_own_agents")
async def create_account_managed_agent_credential(
    agent_id: str,
    payload: ManagedAgentCredentialCreateRequest,
    response: Response,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """Create a durable credential for one managed agent."""
    response.headers["Cache-Control"] = "no-store"
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(lambda: ensure_can_manage_agent(db, current_user, agent_id))
    # Match decommission and membership issuance lock order before reading state.
    billing.lock_account(db, str(account.id))
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(account.id), agent_id=agent_id, for_update=True
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    if agent.lifecycle_state != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Durable credentials can only be created for active agents",
        )
    existing_names = {
        item["name"]
        for item in crud_managed_agent_credential.list_for_agent(
            db, account_id=str(account.id), agent_id=agent_id
        )
    }
    if payload.name in existing_names:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Managed agent credential with this name already exists",
        )

    expires_at = None
    if payload.expires_in_days is not None:
        expires_at = datetime.now(UTC) + timedelta(days=payload.expires_in_days)
    token_value = f"agt_{secrets.token_urlsafe(32)}"
    from preloop.api.auth.router import _normalize_runtime_session_scopes

    normalized_scopes = _normalize_runtime_session_scopes(payload.scopes)
    api_key, presented_token = crud_api_key.create_runtime_key(
        db,
        name=f"Managed Agent Credential: {agent.display_name} / {payload.name}",
        account_id=current_user.account_id,
        user_id=current_user.id,
        scopes=normalized_scopes,
        expires_at=expires_at,
        key_value=token_value,
        commit=False,
        context_data={
            "managed_agent_id": str(agent.id),
            "credential_kind": "managed_agent_durable",
            "allowed_mcp_servers": agent.managed_mcp_servers,
            "runtime_principal": {
                "type": agent.session_source_type,
                "id": agent.session_source_id,
                "name": agent.display_name,
                "user_id": str(current_user.id),
                "username": current_user.username,
            },
            **server_access.signed_in_context(current_user),
        },
    )
    credential = crud_managed_agent_credential.create_for_agent(
        db,
        account_id=account.id,
        agent_id=agent.id,
        api_key_id=api_key.id,
        created_by_user_id=current_user.id,
        name=payload.name,
        description=payload.description,
        scopes=normalized_scopes,
        key_prefix=api_key.key_prefix,
        commit=True,
    )
    emit_account_event(
        build_account_event(
            account_id=str(account.id),
            topic=ACCOUNT_TOPIC_AUDIT,
            event_type="audit_event",
            payload={
                "action": "managed_agent_credential_created",
                "agent_id": str(agent.id),
                "credential_id": str(credential.id),
                "credential_name": credential.name,
            },
            runtime_session_id=str(agent.runtime_session_id)
            if agent.runtime_session_id
            else None,
        )
    )
    return ManagedAgentCredentialCreateResponse(
        credential=ManagedAgentCredentialSummary(
            **crud_managed_agent_credential._row_to_summary(credential, api_key)
        ),
        token=presented_token,
    )


@router.post(
    "/agents/{agent_id}/private-servers",
    response_model=ManagedAgentPrivateServers,
)
@require_permission("manage_own_agents")
def confirm_account_managed_agent_private_servers(
    agent_id: UUID,
    request: Request,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ManagedAgentPrivateServers:
    """Confirm an agent as your own, so it can use your private servers.

    For agents onboarded before Preloop recorded the sign-in behind their key.
    Only the owner can confirm, from a console sign-in. An agent that is shared,
    has a second key or was set up by anyone else stays refused.
    """
    from preloop.services.key_reveal import require_person

    ensure_permission_in_oss(db, current_user, "manage_own_agents")
    require_person(request, current_user)
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(current_user.account_id), agent_id=str(agent_id)
    )
    if agent is None or agent.owner_user_id != current_user.id:
        raise HTTPException(404, "Managed agent not found")
    found = server_access.confirm_agent(db, current_user, agent.id)
    if found.member_id != current_user.id:
        db.rollback()
        raise HTTPException(409, found.reason)
    db.commit()
    log_config_change(
        db,
        user=current_user,
        config_type="managed_agent_private_servers",
        action="confirmed",
        new_value={"id": str(agent_id)},
    )
    # The same answer as the page, also when an administrator turned private
    # servers off meanwhile. None means the owner has no private server now.
    return _agent_private_servers(db, current_user, agent) or (
        ManagedAgentPrivateServers(available=True)
    )


@router.delete(
    "/agents/{agent_id}/credentials/{credential_id}",
    response_model=ManagedAgentCredentialSummary,
)
@require_permission("manage_own_agents")
async def revoke_account_managed_agent_credential(
    agent_id: str,
    credential_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """Revoke one durable credential for a managed agent."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(lambda: ensure_can_manage_agent(db, current_user, agent_id))
    credential = crud_managed_agent_credential.revoke_for_agent(
        db,
        account_id=str(account.id),
        agent_id=agent_id,
        credential_id=credential_id,
        reason="revoked by operator",
        commit=True,
    )
    if credential is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Managed agent credential not found",
        )
    emit_account_event(
        build_account_event(
            account_id=str(account.id),
            topic=ACCOUNT_TOPIC_AUDIT,
            event_type="audit_event",
            payload={
                "action": "managed_agent_credential_revoked",
                "agent_id": agent_id,
                "credential_id": credential_id,
            },
        )
    )
    return ManagedAgentCredentialSummary(
        **crud_managed_agent_credential._row_to_summary(credential, credential.api_key)
    )


@router.get(
    "/agents/{agent_id}/enrollments",
    response_model=list[ManagedAgentEnrollmentSummary],
)
@require_permission("view_agents")
def list_account_managed_agent_enrollments(
    agent_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """List durable enrollment records for one managed agent."""
    _require_managed_agent_view(
        db, current_user, account_id=str(account.id), agent_id=agent_id
    )
    return [
        ManagedAgentEnrollmentSummary(**item)
        for item in crud_managed_agent_enrollment.list_for_agent(
            db, account_id=str(account.id), agent_id=agent_id
        )
    ]


@router.post(
    "/agents/{agent_id}/enrollments",
    response_model=ManagedAgentEnrollmentSummary,
    status_code=status.HTTP_201_CREATED,
)
@require_permission("manage_own_agents")
async def create_account_managed_agent_enrollment(
    agent_id: str,
    payload: ManagedAgentEnrollmentCreateRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """Persist one enrollment record for a managed agent."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(lambda: ensure_can_manage_agent(db, current_user, agent_id))
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(account.id), agent_id=agent_id
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    managed_config, backup_metadata = payload.managed_config, payload.backup_metadata
    if payload.status == ENROLLMENT_STATUS_PENDING_LOCAL_CONFIG:
        managed_config, backup_metadata = _pending_enrollment_payload(payload)
    enrollment = crud_managed_agent_enrollment.create_for_agent(
        db,
        account_id=account.id,
        agent_id=agent.id,
        created_by_user_id=current_user.id,
        enrollment_type=payload.enrollment_type,
        adapter_key=payload.adapter_key,
        status=payload.status,
        target_config_path=payload.target_config_path,
        discovered_config=payload.discovered_config,
        managed_config=managed_config,
        backup_metadata=backup_metadata,
        validation_result=payload.validation_result,
        restore_available=payload.restore_available,
        last_applied_at=payload.last_applied_at,
        # A row born ``validated`` carries a validation time, so it counts as
        # a prior onboarding when the agent is re-linked later.
        last_validated_at=(
            payload.last_validated_at
            or (
                datetime.now(UTC)
                if payload.status == ENROLLMENT_STATUS_VALIDATED
                else None
            )
        ),
        last_restored_at=payload.last_restored_at,
        commit=False,
    )
    # A row normally arrives ``applied`` and is onboarded by the validate
    # call. One that arrives already ``validated`` is onboarded now, or it
    # would never emit: the validate endpoint skips an already-validated row.
    if enrollment.status == ENROLLMENT_STATUS_VALIDATED:
        _emit_agent_onboarded(
            db,
            account_id=str(account.id),
            enrollment=enrollment,
            actor_user_id=current_user.id,
        )
    db.commit()
    db.refresh(enrollment)
    _link_discovery_candidates(
        db,
        account=account,
        agent_id=str(agent.id),
        payload=payload,
        status_value=payload.status,
    )
    emit_account_event(
        build_account_event(
            account_id=str(account.id),
            topic=ACCOUNT_TOPIC_AUDIT,
            event_type="audit_event",
            payload={
                "action": "managed_agent_enrollment_created",
                "agent_id": str(agent.id),
                "enrollment_id": str(enrollment.id),
                "enrollment_type": enrollment.enrollment_type,
                "status": enrollment.status,
            },
            runtime_session_id=str(agent.runtime_session_id)
            if agent.runtime_session_id
            else None,
        )
    )
    return ManagedAgentEnrollmentSummary(
        **crud_managed_agent_enrollment._to_summary(enrollment)
    )


ENROLLMENT_STATUS_VALIDATED = "validated"
# A restore removes Preloop's management; it is not evidence of a device link.
ENROLLMENT_STATUSES_WITHOUT_DEVICE_LINK = frozenset({"restored"})
CLOSED_PENDING_ENROLLMENT_MESSAGES = {
    ENROLLMENT_STATUS_CANCELLED: (
        "This pending setup was cancelled; run onboarding again"
    ),
    ENROLLMENT_STATUS_EXPIRED: "This pending setup expired; run onboarding again",
}


def _pending_enrollment_payload(
    payload: ManagedAgentEnrollmentCreateRequest,
) -> tuple[dict, dict]:
    """Check and sanitise the JSON a ``pending_local_config`` enrollment stores.

    ``backup_metadata.created_resources`` drives the later cleanup, so a
    malformed one is refused now instead of being silently ignored then.
    ``managed_config.manual_apply`` is shown to the user again, so anything in
    it that looks like a real agent key is replaced by ``<AGENT_KEY>``.

    Args:
        payload: The enrollment create request.

    Returns:
        The ``managed_config`` and ``backup_metadata`` to store.

    Raises:
        HTTPException: 422 when either object has the wrong shape.
    """

    managed_config = dict(payload.managed_config)
    backup_metadata = dict(payload.backup_metadata)
    if "created_resources" in backup_metadata:
        try:
            created = OnboardingCreatedResources.model_validate(
                backup_metadata["created_resources"]
            )
        except ValidationError:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="backup_metadata.created_resources is malformed",
            ) from None
        backup_metadata["created_resources"] = created.model_dump()
    if "manual_apply" in managed_config:
        if not isinstance(managed_config["manual_apply"], dict):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="managed_config.manual_apply must be an object",
            )
        managed_config["manual_apply"] = onboarding_cleanup.redact_agent_keys(
            managed_config["manual_apply"]
        )
    return managed_config, backup_metadata


def _refuse_closed_pending_enrollment(enrollment: Any) -> None:
    """Refuse to act on a cancelled or expired pending enrollment.

    Its credential and models are gone, so it can no longer be validated or
    restored.

    Raises:
        HTTPException: 409 with the reason and what to do next.
    """
    message = CLOSED_PENDING_ENROLLMENT_MESSAGES.get(enrollment.status)
    if message is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=message)


def _link_discovery_candidates(
    db: Session,
    *,
    account: Account,
    agent_id: str,
    payload: ManagedAgentDeviceLinkFields,
    status_value: str,
) -> None:
    """Attach the managed agent to the workstation it was enrolled from.

    Runs for any enrollment write that carries the salted workstation
    fingerprint, except a restore: an agent applied, or onboarded but failing
    validation, still runs on that device, and MCP-only or IDE-config agents
    are often never ``validated``. Linking is best effort: a failure here must
    not fail the enrollment it decorates. Call it after the enrollment
    transaction commits so a link failure cannot roll back ``agent.onboarded``.
    """
    if status_value in ENROLLMENT_STATUSES_WITHOUT_DEVICE_LINK or (
        not payload.workstation_fingerprint
    ):
        return
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(account.id), agent_id=agent_id
    )
    if agent is None:
        return
    try:
        linked = crud_discovered_agent_candidate.link_onboarded(
            db,
            account_id=account.id,
            workstation_fingerprint=payload.workstation_fingerprint,
            agent_kind=agent.agent_kind,
            managed_agent_id=agent.id,
            config_path_hash=payload.config_path_hash,
            os_user=agent.enrollment_os_user,
            os_family=payload.os_family,
            cli_version=payload.cli_version,
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("Linking discovery candidates failed for agent %s", agent_id)
        return
    if linked:
        evaluate_fleet_findings(db, account_id=account.id)
        logger.info("Linked %s discovery candidate(s) to agent %s", linked, agent_id)


def _emit_agent_onboarded(
    db: Session,
    *,
    account_id: str,
    enrollment: Any,
    actor_user_id: Any,
) -> None:
    """Enqueue ``agent.onboarded`` for an enrollment that just validated."""
    from preloop.services.event_webhooks.emitters import (
        agent_onboarded_outcome,
        emit_agent_onboarded,
    )

    agent_id = str(enrollment.managed_agent_id)
    agent = crud_managed_agent.get_for_account(
        db, account_id=account_id, agent_id=agent_id
    )
    if agent is None:
        return
    outcome = agent_onboarded_outcome(
        prior_onboarding_at=crud_managed_agent_enrollment.latest_prior_onboarding_at(
            db,
            account_id=account_id,
            agent_id=agent_id,
            exclude_enrollment_id=str(enrollment.id),
        ),
        latest_merge_at=crud_managed_agent.latest_merge_into_at(
            db, account_id=account_id, survivor_id=agent_id
        ),
    )
    mcp_rewritten, gateway_routed, _ = _managed_agent_onboarding_flags(
        crud_managed_agent_enrollment._to_summary(enrollment)
    )
    emit_agent_onboarded(
        db,
        agent,
        enrollment,
        outcome=outcome,
        actor_user_id=actor_user_id,
        gateway_routed=gateway_routed,
        mcp_rewritten=mcp_rewritten,
    )


async def _retry_usage_receipt(
    account_id: str,
    agent_id: str,
    enrollment_id: str,
    actor: UUID,
    checked_at: datetime,
    marker: str,
    alias: str,
    principal: str,
) -> None:
    """Retry accounting after the response. Never send another model request."""

    def confirm() -> bool:
        with get_session_factory()() as db:
            row = crud_managed_agent_enrollment.confirm_pending_receipt(
                db,
                account_id=account_id,
                agent_id=agent_id,
                enrollment_id=enrollment_id,
                checked_at=checked_at,
                marker=marker,
                alias=alias,
                principal=principal,
            )
            if row is None:
                return False
            _emit_agent_onboarded(
                db, account_id=account_id, enrollment=row, actor_user_id=actor
            )
            db.commit()
            return True

    for delay in (2, 10, 30):
        await asyncio.sleep(delay)
        try:
            if await run_db_off_loop(confirm):
                return
        except SQLAlchemyError:
            logger.warning(
                "Usage confirmation unavailable for enrollment %s", enrollment_id
            )


@router.post(
    "/agents/{agent_id}/enrollments/{enrollment_id}/validate",
    response_model=ManagedAgentEnrollmentSummary,
)
@require_permission("manage_own_agents")
async def validate_account_managed_agent_enrollment(
    agent_id: str,
    enrollment_id: str,
    payload: ManagedAgentEnrollmentValidateRequest,
    background_tasks: BackgroundTasks,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """Persist validation state for one managed-agent enrollment.

    The first time an enrollment reaches ``validated`` the agent counts as
    onboarded and ``agent.onboarded`` is enqueued in the same transaction.
    This is also how ``preloop agents onboard --resume`` completes a
    ``pending_local_config`` enrollment; a resume that does not validate
    leaves it pending. A cancelled or expired one is refused with 409.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(lambda: ensure_can_manage_agent(db, current_user, agent_id))
    # Locked so a resume cannot interleave with a cancel or the expiry sweep.
    existing = crud_managed_agent_enrollment.get_for_agent(
        db,
        account_id=str(account.id),
        agent_id=agent_id,
        enrollment_id=enrollment_id,
        for_update=True,
    )
    if existing is not None:
        _refuse_closed_pending_enrollment(existing)
    already_validated = (
        existing is not None and existing.status == ENROLLMENT_STATUS_VALIDATED
    )
    evidence = payload.validation_result
    receipt = (
        crud_managed_agent_enrollment.receipt_fields(evidence, "live_validation_token")
        if payload.status == "validation_inconclusive"
        else None
    )
    # The config sanitizer redacts *_token. Persist only this strict non-secret
    # probe identifier and never reuse a marker from a previous check.
    if (
        receipt
        or "usage_receipt_marker" in evidence
        or (existing and (existing.validation_result or {}).get("usage_receipt_marker"))
    ):
        evidence = {**evidence, "usage_receipt_marker": receipt[0] if receipt else None}
    enrollment = crud_managed_agent_enrollment.mark_validated(
        db,
        account_id=str(account.id),
        agent_id=agent_id,
        enrollment_id=enrollment_id,
        validation_result=evidence,
        status=payload.status,
        commit=False,
    )
    if enrollment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Managed agent enrollment not found",
        )
    if enrollment.status == ENROLLMENT_STATUS_VALIDATED and not already_validated:
        _emit_agent_onboarded(
            db,
            account_id=str(account.id),
            enrollment=enrollment,
            actor_user_id=current_user.id,
        )
    db.commit()
    db.refresh(enrollment)
    if (
        receipt
        and enrollment.status == "validation_inconclusive"
        and enrollment.last_validated_at is not None
    ):
        marker, alias, principal = receipt
        background_tasks.add_task(
            _retry_usage_receipt,
            str(account.id),
            agent_id,
            enrollment_id,
            current_user.id,
            enrollment.last_validated_at,
            marker,
            alias,
            principal,
        )
    _link_discovery_candidates(
        db,
        account=account,
        agent_id=agent_id,
        payload=payload,
        status_value=payload.status,
    )
    emit_account_event(
        build_account_event(
            account_id=str(account.id),
            topic=ACCOUNT_TOPIC_AUDIT,
            event_type="audit_event",
            payload={
                "action": "managed_agent_enrollment_validated",
                "agent_id": agent_id,
                "enrollment_id": enrollment_id,
                "status": enrollment.status,
            },
        )
    )
    summary = ManagedAgentEnrollmentSummary(
        **crud_managed_agent_enrollment._to_summary(enrollment)
    )
    if receipt:
        # Release the read transaction before the background task sleeps.
        await run_db_off_loop(db.rollback, releasing_connection=True)
    return summary


@router.post(
    "/agents/{agent_id}/enrollments/{enrollment_id}/restore",
    response_model=ManagedAgentEnrollmentSummary,
)
@require_permission("manage_own_agents")
async def restore_account_managed_agent_enrollment(
    agent_id: str,
    enrollment_id: str,
    payload: ManagedAgentEnrollmentRestoreRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """Persist restore state for one managed-agent enrollment."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(lambda: ensure_can_manage_agent(db, current_user, agent_id))
    existing = crud_managed_agent_enrollment.get_for_agent(
        db,
        account_id=str(account.id),
        agent_id=agent_id,
        enrollment_id=enrollment_id,
    )
    if existing is not None:
        # Nothing was applied locally, so there is nothing to restore.
        _refuse_closed_pending_enrollment(existing)
        if existing.status == ENROLLMENT_STATUS_PENDING_LOCAL_CONFIG:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This setup is still pending; cancel it instead",
            )
    enrollment = crud_managed_agent_enrollment.mark_restored(
        db,
        account_id=str(account.id),
        agent_id=agent_id,
        enrollment_id=enrollment_id,
        backup_metadata=payload.backup_metadata,
        validation_result=payload.validation_result,
        status=payload.status,
        commit=True,
    )
    if enrollment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Managed agent enrollment not found",
        )
    emit_account_event(
        build_account_event(
            account_id=str(account.id),
            topic=ACCOUNT_TOPIC_AUDIT,
            event_type="audit_event",
            payload={
                "action": "managed_agent_enrollment_restored",
                "agent_id": agent_id,
                "enrollment_id": enrollment_id,
                "status": enrollment.status,
            },
        )
    )
    return ManagedAgentEnrollmentSummary(
        **crud_managed_agent_enrollment._to_summary(enrollment)
    )


@router.get("/agents/{agent_id}/offboard-flows")
@require_permission("manage_own_agents")
def preview_agent_offboard_flows(
    agent_id: UUID,
    agent_cursor: UUID | None = None,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> OffboardFlowPlan:
    """List affected flows and eligible replacements before offboarding."""
    ensure_permission_in_oss(db, current_user, "manage_own_agents")
    ensure_can_manage_agent(db, current_user, str(agent_id))
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(current_user.account_id), agent_id=str(agent_id)
    )
    if agent is None:
        raise HTTPException(404, "Managed agent not found")
    return offboard_flows(db, current_user, agent, agent_cursor=agent_cursor)


@router.patch("/agents/{agent_id}", response_model=ManagedAgentSummary)
@require_permission("manage_own_agents")
async def update_account_managed_agent(
    agent_id: str,
    update: ManagedAgentUpdateRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    request: Request,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ManagedAgentSummary:
    """Update managed-agent ownership or lifecycle controls."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(lambda: ensure_can_manage_agent(db, current_user, agent_id))
    manages_any_agent = await run_db_off_loop(
        lambda: can_manage_any_agent(db, current_user)
    )
    # Match credential issuance and the CRUD lifecycle transition lock order.
    billing.lock_account(db, str(account.id))
    # Locked for the whole handler: ``lifecycle_state`` is read here and the
    # credential restore/revoke decision below is made from that read, so a
    # concurrent operator action (a resume racing a decommission) must not
    # land in between and leave keys reactivated on a decommissioned agent.
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(account.id), agent_id=agent_id, for_update=True
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    if update.access_revision is not None:
        if "owner_user_id" in update.model_fields_set and not update.owner_user_id:
            raise HTTPException(422, "Choose an owner.")
        agent_access.check_update(
            request,
            db,
            current_user,
            agent,
            update.access_revision,
            update.owner_user_id,
        )
    if update.offboard_flows is not None:
        if update.lifecycle_action not in {None, "decommission"}:
            raise HTTPException(422, "Flow choices apply only to offboarding")
        offboard_flows(db, current_user, agent, update.offboard_flows)
    elif (
        update.lifecycle_action == "decommission"
        and crud_flow.has_unsupported_dependency(
            db, account_id=account.id, agent_id=agent.id
        )
    ):
        raise HTTPException(409, "The agent is still in use.")
    prior_lifecycle_state = agent.lifecycle_state
    previous_owner_user_id = str(agent.owner_user_id) if agent.owner_user_id else None
    previous_display_name = agent.display_name
    previous_lifecycle_reason = agent.lifecycle_reason
    previous_tags = dict(agent.tags or {})
    previous_session_consent = agent.others_may_start_sessions
    if "others_may_start_sessions" in update.model_fields_set:
        if str(agent.owner_user_id) != str(current_user.id):
            raise HTTPException(403, "Only the agent owner can change session consent")
        if update.others_may_start_sessions is None:
            raise HTTPException(422, "Session consent cannot be null")

    set_owner = "owner_user_id" in update.model_fields_set
    set_display_name = "display_name" in update.model_fields_set
    set_tags = "tags" in update.model_fields_set
    owner_user_id = None
    if set_owner and not manages_any_agent:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only members who manage all agents can change an agent's owner",
        )
    if set_owner and update.owner_user_id:
        owner = crud_user.get(db, id=update.owner_user_id)
        if owner is None or str(owner.account_id) != str(account.id):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Owner must belong to the current account",
            )
        owner_user_id = owner.id

    lifecycle_state = None
    if (
        "lifecycle_action" in update.model_fields_set
        and update.lifecycle_action is not None
    ):
        lifecycle_map = {
            "suspend": "suspended",
            "suspend_block": "suspended",
            "resume": "active",
            "decommission": "decommissioned",
            "reenroll": "active",
        }
        lifecycle_state = lifecycle_map.get(update.lifecycle_action)
        if lifecycle_state is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid lifecycle_action",
            )

    bound_runtime_session_id = (
        str(agent.runtime_session_id) if agent.runtime_session_id is not None else None
    )
    # Pause (``suspended``) is a REVERSIBLE lifecycle flag: every auth path
    # re-reads ``lifecycle_state`` from the database on every request
    # (model_gateway_auth.authenticate_bearer_token, jwt._authenticate_with_api_key,
    # runtime token issuance), so a paused agent is rejected without touching
    # its credentials. Deactivating keys made pause irreversible, because
    # resume had no inverse and every later gateway call 401'd before any
    # usage row was written. Hard credential revocation now belongs to the
    # terminal states only: decommission (offboard) and delete.
    should_revoke_runtime_access = lifecycle_state == "decommissioned"
    # Resume/reenroll heal agents whose keys a previous release revoked on
    # suspend, and un-archive decommissioned agents. Restoration is narrow
    # (see crud_api_key.reactivate_runtime_keys_for_managed_agent): only this
    # agent's own unexpired, non-operator-revoked keys.
    should_restore_runtime_access = (
        lifecycle_state == "active" and prior_lifecycle_state != "active"
    )
    updated = crud_managed_agent.update_operator_state(
        db,
        account_id=str(account.id),
        agent_id=agent_id,
        owner_user_id=owner_user_id,
        others_may_start_sessions=update.others_may_start_sessions,
        set_owner=set_owner,
        display_name=update.display_name,
        set_display_name=set_display_name,
        lifecycle_state=lifecycle_state,
        retain_subscription_ownership=should_revoke_runtime_access,
        lifecycle_reason=update.reason,
        tags=update.tags,
        set_tags=set_tags,
        commit=False,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    if lifecycle_state is not None:
        crud_api_key.set_native_hook_lifecycle(
            db,
            account_id=account.id,
            managed_agent_id=str(agent.id),
            action=(
                None
                if lifecycle_state == "active"
                else "block"
                if update.lifecycle_action == "suspend_block"
                else lifecycle_state
            ),
        )
    revoked_managed_credentials = 0
    if should_revoke_runtime_access:
        # Shared with the onboarding cleanup, which decommissions an agent
        # left without a usable key.
        revoked_managed_credentials = onboarding_cleanup.revoke_agent_runtime_access(
            db,
            account_id=account.id,
            agent=agent,
            reason=update.reason or "agent decommissioned",
            bound_runtime_session_id=bound_runtime_session_id,
        )
    if should_restore_runtime_access:
        crud_api_key.reactivate_runtime_keys_for_managed_agent(
            db,
            account_id=account.id,
            managed_agent_id=str(agent.id),
            commit=False,
        )
        crud_refused_credential.clear_agent(
            db, account_id=account.id, managed_agent_id=agent.id
        )
        # A previous release ended the bound session on suspend and nothing
        # ever reopened it, which kept session-bound runtime keys rejected
        # after resume. Reopen the agent's own session so the inverse of a
        # pause is a genuine round trip.
        crud_runtime_session.reopen_for_managed_agent(
            db,
            account_id=str(account.id),
            session_source_type=agent.session_source_type,
            session_source_id=agent.session_source_id,
            commit=False,
        )
    owner_id_after = str(updated.owner_user_id) if updated.owner_user_id else None
    has_changes = (
        prior_lifecycle_state != updated.lifecycle_state
        or previous_lifecycle_reason != updated.lifecycle_reason
        or previous_owner_user_id != owner_id_after
        or previous_display_name != updated.display_name
        or previous_tags != dict(updated.tags or {})
        or previous_session_consent != updated.others_may_start_sessions
    )
    # Explicit lifecycle requests may restore/revoke access even when the
    # visible state is unchanged, and still deserve an operator action record.
    if has_changes or update.lifecycle_action is not None:
        crud_audit_log.log_action(
            db,
            account_id=account.id,
            user_id=current_user.id,
            action="managed_agent_updated",
            resource_type="managed_agent",
            resource_id=agent_id,
            status="success",
            ip_address=request.client.host if request.client else None,
            user_agent=request.headers.get("user-agent"),
            details=redact_dict(
                {
                    "agent_id": agent_id,
                    "session_source_type": updated.session_source_type,
                    "session_source_id": updated.session_source_id,
                    "lifecycle_action": update.lifecycle_action,
                    "revoked_count": revoked_managed_credentials,
                    "previous_lifecycle_state": prior_lifecycle_state,
                    "lifecycle_state": updated.lifecycle_state,
                    "previous_lifecycle_reason": previous_lifecycle_reason,
                    "lifecycle_reason": updated.lifecycle_reason,
                    "previous_session_consent": previous_session_consent,
                    "others_may_start_sessions": updated.others_may_start_sessions,
                    "previous_tags": previous_tags,
                    "tags": dict(updated.tags or {}),
                    "previous_display_name": previous_display_name,
                    "display_name": updated.display_name,
                    "previous_owner_user_id": previous_owner_user_id,
                    "owner_user_id": str(updated.owner_user_id)
                    if updated.owner_user_id
                    else None,
                }
            ),
            commit=False,
        )
    db.commit()
    db.refresh(updated)

    summary = crud_managed_agent.get_summary_for_account(
        db, account_id=str(account.id), agent_id=agent_id
    )
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )

    summary = _enrich_managed_agent_summary(
        db, account_id=str(account.id), summary=summary
    )
    projected = await run_db_off_loop(
        lambda: agent_write_summary(db, current_user, summary)
    )
    agent_summary = ManagedAgentSummary(**projected)
    emit_account_event(
        build_account_event(
            account_id=str(account.id),
            topic=ACCOUNT_TOPIC_MANAGED_AGENTS,
            event_type=(
                "managed_agent_updated"
                if updated.lifecycle_state == "active"
                else f"managed_agent_{updated.lifecycle_state}"
            ),
            payload=_agent_event_payload(agent_summary.model_dump(mode="json")),
            runtime_session_id=agent_summary.runtime_session_id,
        )
    )
    emit_account_event(
        build_account_event(
            account_id=str(account.id),
            topic=ACCOUNT_TOPIC_AUDIT,
            event_type="audit_event",
            payload={
                "action": "managed_agent_updated",
                "agent_id": agent_summary.id,
                "display_name": agent_summary.display_name,
                "owner_user_id": agent_summary.owner_user_id,
                "owner_username": agent_summary.owner_username,
                "lifecycle_state": agent_summary.lifecycle_state,
                "lifecycle_reason": agent_summary.lifecycle_reason,
            },
            runtime_session_id=agent_summary.runtime_session_id,
        )
    )
    return agent_summary


@router.delete("/agents/{agent_id}", status_code=status.HTTP_200_OK)
@require_permission("manage_own_agents")
async def delete_account_managed_agent(
    agent_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    request: Request,
    detach_subscriptions: Annotated[
        bool,
        Query(
            description="Detach the agent and retain its subscription models and logins."
        ),
    ] = False,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, str]:
    """Remove one managed-agent registry entry without touching the actual agent."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(lambda: ensure_can_manage_agent(db, current_user, agent_id))
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(account.id), agent_id=agent_id, for_update=True
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )

    await run_db_off_loop(
        lambda: ensure_rules_preserved(db, current_user, agent_id=agent.id)
    )
    subscriptions = crud_ai_model.agent_subscription_models(
        db, account_id=account.id, agent_id=agent.id, for_update=detach_subscriptions
    )
    if crud_flow.has_unsupported_dependency(
        db,
        account_id=account.id,
        agent_id=agent.id,
        model_ids={str(row.id) for row in subscriptions},
    ):
        raise HTTPException(409, "The agent or one of its models is still in use.")
    if subscriptions and not detach_subscriptions:
        raise HTTPException(
            409,
            detail="This agent holds a subscription login. Run preloop agents "
            "offboard <agent> --remove-model yes on the enrolled machine "
            "before removing the agent. If flows still use this login, "
            "choose --flow-action disable or --flow-action retarget. "
            "To keep the models and login in Preloop, retry removal with "
            "detach_subscriptions=true.",
        )

    if any(
        model.credentials_secret.subscription_return_started for model in subscriptions
    ):
        raise HTTPException(
            409,
            detail="Finish the pending subscription hand-back on the enrolled machine.",
        )
    crud_ai_model.detach_agent_subscription_tags(
        agent_id=agent.id, subscriptions=subscriptions
    )

    display_name = agent.display_name
    session_source_type = agent.session_source_type
    session_source_id = agent.session_source_id
    previous_lifecycle_state = agent.lifecycle_state
    # Revokes only this agent's keys (plus legacy keys with no agent binding).
    # Shared with the onboarding cleanup, which removes an agent an unfinished
    # onboarding created.
    crud_api_key.set_native_hook_lifecycle(
        db, account_id=account.id, managed_agent_id=str(agent.id), action="removed"
    )
    revoked_keys = onboarding_cleanup.deactivate_agent_keys(
        db, account_id=account.id, agent=agent
    )
    crud_audit_log.log_action(
        db,
        account_id=account.id,
        user_id=current_user.id,
        action="managed_agent_removed",
        resource_type="managed_agent",
        resource_id=agent_id,
        status="success",
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        details={
            "agent_id": agent_id,
            "display_name": display_name,
            "session_source_type": session_source_type,
            "session_source_id": session_source_id,
            "previous_lifecycle_state": previous_lifecycle_state,
            "revoked_credentials": revoked_keys,
            "retained_subscription_models": [str(model.id) for model in subscriptions],
            "session_history_retained": True,
            "local_configuration_restored": False,
        },
        commit=False,
    )
    # After the audit row: an unavailable audit store must not leave an
    # unaudited removal.
    removed_agent_id = str(agent.id)
    crud_managed_agent.remove_registry_entry(db, agent=agent, commit=False)
    # Keys of earlier enrollments or other devices of this agent go with it;
    # only the keys carrying the removal instruction for a local hook stay.
    crud_api_key.delete_retired_keys_for_managed_agent(
        db, account_id=account.id, managed_agent_id=removed_agent_id
    )
    db.commit()

    emit_account_event(
        build_account_event(
            account_id=str(account.id),
            topic=ACCOUNT_TOPIC_MANAGED_AGENTS,
            event_type="managed_agent_removed",
            payload={
                "agent_id": agent_id,
                "session_source_type": session_source_type,
                "session_source_id": session_source_id,
            },
        )
    )
    if subscriptions:
        return {
            "message": (
                "Managed agent removed. Subscription models and their flow "
                "selections were retained."
            )
        }
    return {"message": "Managed agent removed"}


def _finish_onboarding_cleanup(
    db: Session,
    *,
    account_id: str,
    result: onboarding_cleanup.OnboardingCleanupResult,
    action: str,
    enrollment_id: Optional[str] = None,
) -> OnboardingCleanupRemoved:
    """Publish the realtime events of a committed onboarding cleanup.

    Args:
        db: Database session, after the cleanup was committed.
        account_id: Account the agent belongs to.
        result: The cleanup result.
        action: Audit action name.
        enrollment_id: The cancelled enrollment, if any.

    Returns:
        The ``removed`` object of the response.
    """
    onboarding_cleanup.emit_onboarding_cleanup_events(
        account_id=account_id,
        result=result,
        action=action,
        enrollment_id=enrollment_id,
    )
    if result.agent == onboarding_cleanup.AGENT_DECOMMISSIONED:
        onboarding_cleanup.emit_agent_decommissioned(
            db, account_id=account_id, agent_id=result.agent_id
        )
    return OnboardingCleanupRemoved(**result.as_dict())


@router.post(
    "/agents/{agent_id}/enrollments/{enrollment_id}/cancel",
    response_model=ManagedAgentEnrollmentCancelResponse,
)
@require_permission("manage_own_agents")
def cancel_account_managed_agent_enrollment(
    agent_id: str,
    enrollment_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    request: Request,
    payload: Optional[ManagedAgentEnrollmentCancelRequest] = None,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ManagedAgentEnrollmentCancelResponse:
    """Cancel a pending manual setup and remove what its onboarding created.

    Only a ``pending_local_config`` enrollment can be cancelled (409
    otherwise). The credential and AI models that onboarding created are
    removed, the agent is deleted when that onboarding created it and it was
    never used, or decommissioned when it is left without a usable key, and
    the enrollment becomes ``cancelled``. All of it commits together.
    """
    ensure_permission_in_oss(db, current_user, "manage_own_agents")
    ensure_can_manage_agent(db, current_user, agent_id)
    account_id = str(account.id)
    # Same lock order as credential issuance: account, then agent rows.
    billing.lock_account(db, account_id)
    enrollment = crud_managed_agent_enrollment.get_for_agent(
        db,
        account_id=account_id,
        agent_id=agent_id,
        enrollment_id=enrollment_id,
        for_update=True,
    )
    if enrollment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Managed agent enrollment not found",
        )
    if enrollment.status != ENROLLMENT_STATUS_PENDING_LOCAL_CONFIG:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a setup that is waiting for local config can be cancelled",
        )
    created_resources = (enrollment.backup_metadata or {}).get("created_resources")
    model_floor = enrollment.created_at - onboarding_cleanup.ONBOARDING_MODEL_WINDOW
    crud_managed_agent_enrollment.close_pending(
        db, enrollment=enrollment, status=ENROLLMENT_STATUS_CANCELLED
    )
    # Read before the cleanup: deleting the agent deletes its enrollments.
    summary = ManagedAgentEnrollmentSummary(
        **crud_managed_agent_enrollment._to_summary(enrollment)
    )
    result = onboarding_cleanup.cleanup_onboarding_resources(
        db,
        account_id=account_id,
        agent_id=agent_id,
        created_resources=created_resources,
        models_created_no_earlier_than=model_floor,
        reason=(payload.reason if payload and payload.reason else None)
        or "pending onboarding cancelled",
        audit_action=onboarding_cleanup.AUDIT_ACTION_CANCELLED,
        actor_user_id=current_user.id,
        audit_details={"enrollment_id": enrollment_id},
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    if result is None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    db.commit()
    removed = _finish_onboarding_cleanup(
        db,
        account_id=account_id,
        result=result,
        action=onboarding_cleanup.AUDIT_ACTION_CANCELLED,
        enrollment_id=enrollment_id,
    )
    return ManagedAgentEnrollmentCancelResponse(enrollment=summary, removed=removed)


@router.post(
    "/agents/{agent_id}/onboarding-rollback",
    response_model=ManagedAgentOnboardingRollbackResponse,
)
@require_permission("manage_own_agents")
def rollback_account_managed_agent_onboarding(
    agent_id: str,
    payload: ManagedAgentOnboardingRollbackRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    request: Request,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ManagedAgentOnboardingRollbackResponse:
    """Undo a failed or aborted onboarding that left no pending enrollment.

    Runs the same cleanup as cancelling a pending setup, for the resources
    the CLI reports it created: listed credentials of this agent are revoked,
    listed AI models nothing else uses are deleted, and the agent is deleted,
    decommissioned or kept by the same rules. Ids that do not belong to the
    account and the agent are ignored.
    """
    ensure_permission_in_oss(db, current_user, "manage_own_agents")
    ensure_can_manage_agent(db, current_user, agent_id)
    account_id = str(account.id)
    result = onboarding_cleanup.cleanup_onboarding_resources(
        db,
        account_id=account_id,
        agent_id=agent_id,
        created_resources=payload.created_resources.model_dump(),
        models_created_no_earlier_than=datetime.now(UTC)
        - onboarding_cleanup.ONBOARDING_MODEL_WINDOW,
        reason=payload.reason or "onboarding rolled back",
        audit_action=onboarding_cleanup.AUDIT_ACTION_ROLLED_BACK,
        actor_user_id=current_user.id,
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
    )
    if result is None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    db.commit()
    removed = _finish_onboarding_cleanup(
        db,
        account_id=account_id,
        result=result,
        action=onboarding_cleanup.AUDIT_ACTION_ROLLED_BACK,
    )
    return ManagedAgentOnboardingRollbackResponse(removed=removed)


@router.get(
    "/agents/{agent_id}/manual-setup",
    response_model=ManagedAgentManualSetupResponse,
)
@require_permission("view_agents")
def get_account_managed_agent_manual_setup(
    response: Response,
    agent_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    request: Request,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ManagedAgentManualSetupResponse:
    """Return the config change a user applies by hand for one agent.

    While the agent has a ``pending_local_config`` enrollment, the
    instructions are the ones its onboarding stored. Otherwise a baseline is
    generated for Claude Code, Codex CLI and Cursor from the server's public
    URL; other kinds have none. Secrets are always the placeholder
    ``<AGENT_KEY>``.
    """
    response.headers["Cache-Control"] = "no-store"
    account_id = str(account.id)
    _require_managed_agent_view(
        db, current_user, account_id=account_id, agent_id=agent_id
    )
    agent = crud_managed_agent.get_for_account(
        db, account_id=account_id, agent_id=agent_id
    )
    if agent is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    agent_kind = agent.agent_kind or agent.session_source_type
    pending = crud_managed_agent_enrollment.get_pending_for_agent(
        db, account_id=account_id, agent_id=agent_id
    )
    instructions: Optional[dict] = None
    pending_summary: Optional[ManagedAgentManualSetupPending] = None
    if pending is not None:
        row = crud_managed_agent_enrollment._to_summary(pending)
        pending_summary = ManagedAgentManualSetupPending(
            enrollment_id=row["id"],
            status=row["status"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
        )
        stored = row["managed_config"].get("manual_apply")
        if isinstance(stored, dict) and stored:
            instructions = onboarding_cleanup.redact_agent_keys(stored)
    if instructions is None:
        base_url = (settings.preloop_url or "").strip().rstrip("/") or str(
            request.base_url
        ).rstrip("/")
        instructions = build_manual_setup_baseline(agent_kind, base_url)
    return ManagedAgentManualSetupResponse(
        agent_id=str(agent.id),
        agent_kind=agent_kind,
        display_name=agent.display_name,
        pending=pending_summary,
        instructions=instructions,
        resume_command=resume_command(agent.display_name),
    )


@router.post(
    "/agents/{agent_id}/rekey",
    response_model=ManagedAgentRekeyResponse,
)
@require_permission("manage_own_agents")
async def rekey_account_managed_agent(
    agent_id: str,
    body: ManagedAgentRekeyRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ManagedAgentRekeyResponse:
    """Rewrite one managed agent's durable principal id and dependent rows."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(lambda: ensure_can_manage_agent(db, current_user, agent_id))
    identity = None
    if body.principal_identity is not None:
        identity = PrincipalIdentity(
            hostname=body.principal_identity.hostname,
            config_path=body.principal_identity.config_path,
            source_type=body.principal_identity.source_type,
            derivation=body.principal_identity.derivation,
        )
    try:
        agent, counts = rekey_managed_agent(
            db,
            account_id=account.id,
            agent_id=agent_id,
            new_session_source_id=body.new_session_source_id,
            identity=identity,
            user_id=current_user.id,
            commit=True,
        )
    except ManagedAgentIdentityError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    summary = crud_managed_agent.get_summary_for_account(
        db, account_id=str(account.id), agent_id=str(agent.id)
    )
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    emit_account_event(
        build_account_event(
            account_id=str(account.id),
            topic=ACCOUNT_TOPIC_MANAGED_AGENTS,
            event_type="managed_agent_rekeyed",
            payload={
                "agent_id": str(agent.id),
                "session_source_id": agent.session_source_id,
            },
        )
    )
    projected = await run_db_off_loop(
        lambda: agent_write_summary(db, current_user, summary)
    )
    return ManagedAgentRekeyResponse(
        agent=ManagedAgentSummary(**projected),
        counts=ManagedAgentIdentityMutationCounts(
            usage_moved=counts.usage_moved,
            usage_deleted=counts.usage_deleted,
            runtime_sessions_moved=counts.runtime_sessions_moved,
            budget_spend_moved=counts.budget_spend_moved,
            budget_spend_merged=counts.budget_spend_merged,
            budget_policies_moved=counts.budget_policies_moved,
            budget_policies_dropped=counts.budget_policies_dropped,
            approvals_moved=counts.approvals_moved,
            keys_deactivated=counts.keys_deactivated,
            dropped_budget_policies=[]
            if projected.get("cost_withheld")
            else counts.dropped_budget_policies,
        ),
    )


@router.post(
    "/agents/{survivor_id}/merge",
    response_model=ManagedAgentMergeResponse,
)
@require_permission("manage_own_agents")
async def merge_account_managed_agents(
    survivor_id: str,
    body: ManagedAgentMergeRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ManagedAgentMergeResponse:
    """Merge a duplicate managed agent into a survivor (dry-run capable)."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_own_agents")
    )
    await run_db_off_loop(
        lambda: ensure_can_manage_agents(
            db, current_user, [survivor_id, body.duplicate_agent_id]
        )
    )
    try:
        survivor, duplicate, counts = merge_managed_agents(
            db,
            account_id=account.id,
            survivor_id=survivor_id,
            duplicate_id=body.duplicate_agent_id,
            dry_run=body.dry_run,
            user_id=current_user.id,
        )
        if not body.dry_run:
            db.commit()
    except ManagedAgentIdentityError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    survivor_summary = crud_managed_agent.get_summary_for_account(
        db, account_id=str(account.id), agent_id=str(survivor.id)
    )
    duplicate_summary = crud_managed_agent.get_summary_for_account(
        db, account_id=str(account.id), agent_id=str(duplicate.id)
    )
    if survivor_summary is None or duplicate_summary is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Managed agent not found"
        )
    if not body.dry_run:
        emit_account_event(
            build_account_event(
                account_id=str(account.id),
                topic=ACCOUNT_TOPIC_MANAGED_AGENTS,
                event_type="managed_agent_merged",
                payload={
                    "survivor_id": str(survivor.id),
                    "duplicate_id": str(duplicate.id),
                },
            )
        )
    first, second = await run_db_off_loop(
        lambda: (
            agent_write_summary(db, current_user, survivor_summary),
            agent_write_summary(db, current_user, duplicate_summary),
        )
    )
    return ManagedAgentMergeResponse(
        survivor=ManagedAgentSummary(**first),
        duplicate=ManagedAgentSummary(**second),
        dry_run=body.dry_run,
        counts=ManagedAgentIdentityMutationCounts(
            usage_moved=counts.usage_moved,
            usage_deleted=counts.usage_deleted,
            runtime_sessions_moved=counts.runtime_sessions_moved,
            budget_spend_moved=counts.budget_spend_moved,
            budget_spend_merged=counts.budget_spend_merged,
            budget_policies_moved=counts.budget_policies_moved,
            budget_policies_dropped=counts.budget_policies_dropped,
            approvals_moved=counts.approvals_moved,
            keys_deactivated=counts.keys_deactivated,
            dropped_budget_policies=[]
            if first.get("cost_withheld") or second.get("cost_withheld")
            else counts.dropped_budget_policies,
        ),
    )


@router.get("/runtime-sessions", response_model=AccountRuntimeSessionListResponse)
@require_permission("view_runtime_sessions")
async def list_account_runtime_sessions(
    response: Response,
    account: Annotated[Account, Depends(get_account_for_user)],
    background_tasks: BackgroundTasks,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    query: Optional[str] = Query(None, min_length=1, max_length=512),
    session_source_type: Optional[str] = Query(None),
    status: str = Query("all", pattern="^(all|active|ended)$"),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    include_related: bool = Query(False),
    session_ids: list[UUID] | None = Query(
        None, min_length=1, max_length=50, description="Limit to these runtime sessions"
    ),
    sort: Literal["last_activity", "started", "cost", "requests"] = Query(
        "last_activity", description="Descending order across all matching sessions"
    ),
    agent: Optional[str] = Query(
        None,
        min_length=1,
        max_length=255,
        description="Managed agent id or display name; only that agent's sessions",
    ),
    agent_id: Optional[UUID] = Query(
        None, description="Managed agent UUID; takes precedence over agent"
    ),
    agent_kind: Optional[str] = Query(
        None,
        min_length=1,
        max_length=64,
        description=(
            "Agent kind (claude_code, codex, cursor, hermes, ...); sessions of "
            "managed agents of that kind or recorded from that source"
        ),
    ),
    alias: Optional[str] = Query(None, min_length=1, max_length=64),
    parent_session_id: Optional[UUID] = Query(
        None, description="Only sessions this session spawned"
    ),
    flow_execution_id: Optional[UUID] = Query(
        None, description="Only sessions linked to this flow execution"
    ),
    active_within_minutes: Optional[int] = Query(
        None,
        ge=1,
        le=1440,
        description="Only open sessions with activity in the last N minutes",
    ),
    has_artifacts: Optional[str] = Query(
        None,
        description=(
            "Only sessions holding an available artifact: 'any', or an "
            "artifact kind such as transcript, screenshot, document or audio"
        ),
    ),
    workspace_id: Optional[str] = Query(None, min_length=1, max_length=256),
    owner_user_id: Optional[UUID] = Query(
        None,
        description=(
            "Only sessions of managed agents this user owns; a user who owns "
            "no agent matches no session"
        ),
    ),
    include_prompt_previews: Annotated[
        bool,
        Query(description="Include opening prompts on lists without a search query"),
    ] = True,
) -> AccountRuntimeSessionListResponse:
    """List sessions. Without cost access, cost sorting uses last activity."""
    if session_ids and query is not None:
        raise HTTPException(422, "Exact session lookups cannot include search words")
    if has_artifacts is not None and has_artifacts != "any":
        if has_artifacts not in ARTIFACT_KINDS:
            raise HTTPException(
                status_code=422,
                detail=(
                    "has_artifacts must be 'any' or one of: "
                    + ", ".join(sorted(ARTIFACT_KINDS))
                ),
            )

    def _query() -> AccountRuntimeSessionListResponse:
        require_active_member(db, current_user)
        # Apply permission-sensitive filters and ordering before pagination.
        own_only = own_work_user_id(db, current_user)
        owner = own_only if own_only is not None else owner_user_id
        allowed = require_session_reader(db, current_user, response)
        listed = RuntimeSessionExplorerService(db).list_account_sessions(
            account=account,
            query=query,
            # Search uses the same permission gate for matching and previews.
            include_opening_prompts=(include_prompt_previews or bool(query))
            and include_opening_prompts(db, current_user, query),
            include_related=include_related,
            session_ids=[str(value) for value in session_ids] if session_ids else None,
            session_source_type=session_source_type,
            status=status,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            offset=offset,
            sort="last_activity" if sort == "cost" and not allowed else sort,
            # Opening filters or row details must not schedule title generation.
            background_tasks=None if session_ids else background_tasks,
            agent=str(agent_id) if agent_id is not None else agent,
            agent_kind=agent_kind,
            alias=alias,
            parent_session_id=str(parent_session_id) if parent_session_id else None,
            flow_execution_id=str(flow_execution_id) if flow_execution_id else None,
            active_within_minutes=active_within_minutes,
            has_artifacts=has_artifacts,
            workspace_id=workspace_id,
            owner_user_id=str(owner) if owner else None,
        )
        if own_only is not None:
            restrict_session_list(db, current_user, listed)
        return project_session_list(listed, can_view_cost=allowed)

    return await run_db_off_loop(_query)


@router.post("/runtime-sessions", response_model=AccountRuntimeSessionListResponse)
@require_permission("view_runtime_sessions")
def search_account_runtime_session_identity(
    response: Response,
    account: Annotated[Account, Depends(get_account_for_user)],
    background_tasks: BackgroundTasks,
    query: Annotated[str, Body(embed=True, min_length=1, max_length=500)],
    current_user: UserModel = Depends(get_current_active_user),
    name_only: bool = False,
    db: Session = Depends(get_db_session),
    session_source_type: Optional[str] = Query(None),
    status: str = Query("all", pattern="^(all|active|ended)$"),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    agent: Optional[str] = Query(
        None,
        min_length=1,
        max_length=255,
        description="Managed agent id or display name; only that agent's sessions",
    ),
    agent_kind: Optional[str] = Query(
        None,
        min_length=1,
        max_length=64,
        description=(
            "Agent kind (claude_code, codex, cursor, hermes, ...); sessions of "
            "managed agents of that kind or recorded from that source"
        ),
    ),
    alias: Optional[str] = Query(None, min_length=1, max_length=64),
    parent_session_id: Optional[UUID] = Query(
        None, description="Only sessions this session spawned"
    ),
    flow_execution_id: Optional[UUID] = Query(
        None, description="Only sessions linked to this flow execution"
    ),
    active_within_minutes: Optional[int] = Query(
        None,
        ge=1,
        le=1440,
        description="Only open sessions with activity in the last N minutes",
    ),
    has_artifacts: Optional[str] = Query(
        None,
        description=(
            "Only sessions holding an available artifact: 'any', or an "
            "artifact kind such as transcript, screenshot, document or audio"
        ),
    ),
    owner_user_id: Optional[UUID] = Query(
        None,
        description=(
            "Only sessions of managed agents this user owns; a user who owns "
            "no agent matches no session"
        ),
    ),
) -> AccountRuntimeSessionListResponse:
    """Search session identity without placing the query in access-log URLs.

    With name_only, match titles alone and return exact titles first.
    """
    if has_artifacts is not None and has_artifacts != "any":
        if has_artifacts not in ARTIFACT_KINDS:
            raise HTTPException(
                status_code=422,
                detail=(
                    "has_artifacts must be 'any' or one of: "
                    + ", ".join(sorted(ARTIFACT_KINDS))
                ),
            )
    require_active_member(db, current_user)
    allowed = require_session_reader(db, current_user, response)
    own_only = own_work_user_id(db, current_user)
    if own_only is not None:
        owner_user_id = own_only
    # FastAPI dispatches this synchronous database handler on its worker pool.
    listed = RuntimeSessionExplorerService(db).list_account_sessions(
        account=account,
        query=query,
        include_opening_prompts=include_opening_prompts(db, current_user, query),
        sort="title_match" if name_only else "last_activity",
        session_source_type=session_source_type,
        status=status,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        offset=offset,
        background_tasks=background_tasks,
        agent=agent,
        agent_kind=agent_kind,
        alias=alias,
        parent_session_id=str(parent_session_id) if parent_session_id else None,
        flow_execution_id=str(flow_execution_id) if flow_execution_id else None,
        active_within_minutes=active_within_minutes,
        has_artifacts=has_artifacts,
        owner_user_id=str(owner_user_id) if owner_user_id else None,
    )
    if own_only is not None:
        restrict_session_list(db, current_user, listed)
    return project_session_list(listed, can_view_cost=allowed)


@router.get(
    "/runtime-sessions/{runtime_session_id}",
    response_model=AccountRuntimeSessionDetailResponse,
)
@require_permission("view_runtime_sessions")
async def get_account_runtime_session_detail(
    response: Response,
    runtime_session_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
) -> AccountRuntimeSessionDetailResponse:
    """Return one runtime session detail summary without heavy arrays."""

    def _query() -> AccountRuntimeSessionDetailResponse:
        detail = RuntimeSessionExplorerService(db).get_account_session_detail(
            account=account,
            runtime_session_id=runtime_session_id,
            start_date=start_date,
            end_date=end_date,
            can_view_cost=require_session_reader(db, current_user, response),
        )
        if detail.related_sessions:
            visible = visible_session_ids(
                db, current_user, (row.id for row in detail.related_sessions)
            )
            if visible is not None:
                detail.related_sessions = [
                    row for row in detail.related_sessions if row.id in visible
                ]
        return detail

    return await run_db_off_loop(_query)


@router.get(
    "/runtime-sessions/{runtime_session_id}/end-effect",
    response_model=RuntimeSessionEndEffect,
)
@require_permission("view_runtime_sessions")
def get_account_runtime_session_end_effect(
    response: Response,
    runtime_session_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RuntimeSessionEndEffect:
    """Say what ending a session would not stop, before anyone ends it."""
    require_session_reader(db, current_user, response)
    session = crud_runtime_session.get_account_session(
        db, account_id=str(account.id), runtime_session_id=runtime_session_id
    )
    visible = (
        visible_session_ids(db, current_user, [str(session.id)])
        if session is not None
        else None
    )
    if session is None or (visible is not None and str(session.id) not in visible):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Runtime session not found",
        )
    agent = crud_managed_agent.get_by_source(
        db,
        account_id=str(account.id),
        session_source_type=session.runtime_principal_type
        or session.session_source_type,
        session_source_id=session.runtime_principal_id or session.session_source_id,
    )
    if agent is None:
        return RuntimeSessionEndEffect()
    return RuntimeSessionEndEffect(
        key_keeps_working=agent.lifecycle_state == "active"
        and crud_api_key.agent_has_unbound_key(
            db,
            account_id=account.id,
            managed_agent_id=agent.id,
            principal_id=agent.session_source_id,
        ),
        agent=RuntimeSessionEndAgent(
            id=str(agent.id),
            name=agent.display_name,
            can_pause=agent.lifecycle_state == "active"
            and _may_pause_agent(db, current_user, agent),
        ),
    )


def _may_pause_agent(
    db: Session, current_user: UserModel, agent: models.ManagedAgent
) -> bool:
    """Whether the update route would let this person pause the agent."""
    try:
        ensure_permission_in_oss(db, current_user, "manage_own_agents")
        ensure_can_manage_agent(db, current_user, str(agent.id))
    except HTTPException:
        return False
    return True


@router.get(
    "/runtime-sessions/{runtime_session_id}/interactions",
    response_model=RuntimeSessionInteractions,
)
@require_permission("view_runtime_sessions")
async def get_account_session_interactions(
    response: Response,
    runtime_session_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    interaction_query: Optional[str] = Query(None, min_length=1),
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    interaction_limit: int = Query(50, ge=1, le=200),
    interaction_offset: int = Query(0, ge=0),
) -> RuntimeSessionInteractions:
    """Paginated search across captured interactions for this session."""
    return await run_db_off_loop(
        lambda: RuntimeSessionExplorerService(db).get_account_session_interactions(
            account=account,
            can_view_cost=require_session_reader(db, current_user, response),
            runtime_session_id=runtime_session_id,
            interaction_query=interaction_query,
            start_date=start_date,
            end_date=end_date,
            interaction_limit=interaction_limit,
            interaction_offset=interaction_offset,
        )
    )


@router.get(
    "/runtime-sessions/{runtime_session_id}/activity",
    response_model=RuntimeSessionActivityListResponse,
)
@require_permission("view_runtime_sessions")
async def get_account_session_activity_timeline(
    response: Response,
    runtime_session_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    limit: int = Query(
        100,
        ge=1,
        le=100,
        description=(
            "Prompt turns when page_by_turn is true; otherwise recent model "
            "interactions. The console requests 20 turns per page."
        ),
    ),
    page_by_turn: bool = Query(False, description="Page complete prompt turns."),
    before: Optional[str] = Query(
        None, max_length=64, description="Previous page's next_before cursor."
    ),
    after: Optional[str] = Query(
        None, max_length=64, description="Previous page's next_after cursor."
    ),
    around: Optional[str] = Query(
        None,
        max_length=64,
        description="Activity, usage or note id to center in the page.",
    ),
    operator_note_id: Optional[str] = Query(
        None,
        min_length=1,
        max_length=64,
        description="Include this delivered note even beyond the recent activity page.",
    ),
    arguments: bool = Query(
        False,
        description=(
            "Show what each tool call was asked to do, from the audit log. "
            "Readers who may not view the audit log are told so instead."
        ),
    ),
) -> RuntimeSessionActivityListResponse:
    """Activity timeline overview for this session.

    Model gateway call items leave out the replayed conversation history in
    `metadata` (`conversation_preview`, `tools`, `tool_activity`, `request`,
    `response`, `messages`); on a long session those keys were most of the
    payload (#1586). Read them from
    `GET /runtime-sessions/{id}/gateway-events` (`history=full` for every
    event's whole conversation) or from the single gateway event detail.
    """
    return await run_db_off_loop(
        lambda: RuntimeSessionExplorerService(db).get_account_session_activity_timeline(
            account=account,
            can_view_cost=require_session_reader(db, current_user, response),
            runtime_session_id=runtime_session_id,
            interaction_limit=limit,
            operator_note_id=operator_note_id,
            page_by_turn=page_by_turn,
            before=before,
            after=after,
            around=around,
            arguments_for=current_user if arguments else None,
        )
    )


@router.get(
    "/runtime-sessions/{runtime_session_id}/artifacts/{artifact_id}",
    response_class=Response,
    responses={
        200: {"description": "Artifact bytes in the stored media type"},
        404: {"description": "Session or artifact not found in this account"},
        410: {"description": "Artifact bytes were evicted or expired"},
    },
)
@require_permission("view_runtime_sessions")
def get_account_session_artifact(
    runtime_session_id: str,
    artifact_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Response:
    """Return one session artifact's bytes, such as a browser-step screenshot.

    The artifact must belong to this account and to the session in the path.
    Unavailable bytes return 410 with the reason, so the console can keep
    the step's metadata and show why the image is gone.
    """
    try:
        session_uuid = UUID(runtime_session_id.strip())
        artifact_uuid = UUID(artifact_id.strip())
    except ValueError:
        raise HTTPException(status_code=404, detail="Artifact not found") from None
    session = crud_runtime_session.get_account_session(
        db, account_id=str(account.id), runtime_session_id=str(session_uuid)
    )
    if session is None:
        raise HTTPException(status_code=404, detail="Artifact not found")
    require_session_history(
        db,
        account=account,
        summary={
            "started_at": session.started_at,
            "last_activity_at": session.last_activity_at,
            "ended_at": session.ended_at,
        },
    )
    artifact = crud_runtime_session_artifact.get(
        db, account_id=account.id, artifact_id=artifact_uuid
    )
    if artifact is None or artifact.runtime_session_id != session_uuid:
        raise HTTPException(status_code=404, detail="Artifact not found")
    if artifact.availability != "available" or artifact.ciphertext is None:
        availability = (
            artifact.availability if artifact.availability != "available" else "expired"
        )
        return JSONResponse(status_code=410, content={"availability": availability})
    try:
        content = crud_runtime_session_artifact.decrypt(artifact)
    except ValueError:
        logger.error("Could not decrypt session artifact %s", artifact.id)
        raise HTTPException(
            status_code=500, detail="Artifact could not be read"
        ) from None
    return Response(
        content=content,
        media_type=artifact.content_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


def _api_equivalent_cost(row: Any, meta: Any) -> Optional[float]:
    """The API-equivalent estimate a subscription request carries, if any.

    Args:
        row: One ``ApiUsage`` row.
        meta: Its ``meta_data``.

    Returns:
        The estimate in USD, or None for metered or unpriced requests.
    """
    if getattr(row, "cost_source", None) != "subscription":
        return None
    value = meta.get("api_equivalent_cost") if isinstance(meta, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _session_subscription_usage(
    totals: dict[str, Any], *, can_view_cost: bool
) -> RuntimeSessionSubscriptionUsage | None:
    """Shape a session's subscription totals like the Cost page's block.

    Args:
        totals: ``crud_api_usage.get_subscription_usage_summary`` output.
        can_view_cost: Whether this reader may see the API price estimate.

    Returns:
        The summary, or None when the session made no subscription requests.
    """
    requests = int(totals.get("request_count") or 0)
    if not requests:
        return None
    covered = int(totals.get("coverage_rows") or 0)
    return RuntimeSessionSubscriptionUsage(
        request_count=requests,
        prompt_tokens=totals["prompt_tokens"],
        completion_tokens=totals["completion_tokens"],
        total_tokens=totals["total_tokens"],
        api_equivalent_cost=totals["api_equivalent_cost"]
        if can_view_cost and covered
        else None,
        covered_requests=covered,
        coverage=covered / requests,
        billed=None,
    )


def _request_row_to_item(row: Any, *, can_view_cost: bool) -> RuntimeSessionRequestItem:
    """Convert an ApiUsage row into a unified-timeline request item.

    Also carries the per-call prompt-cache split (read / write / miss) built by
    :func:`preloop.services.cache_accounting.build_request_cache_accounting`.

    Args:
        row: One ``ApiUsage`` ORM row for a gateway request.
        can_view_cost: Whether this reader may see spend and estimates.

    Returns:
        The serialized per-request timeline item, including its tools (from
        ``meta_data.tools_meta``) and their per-tool schema token estimates.
    """
    meta = row.meta_data or {}
    tools_meta = meta.get("tools_meta") if isinstance(meta, dict) else None
    tools: list[RuntimeSessionRequestTool] = []
    tools_total = 0
    if isinstance(tools_meta, list):
        for entry in tools_meta:
            if not isinstance(entry, dict):
                continue
            schema_tokens = int(entry.get("schema_tokens_estimate") or 0)
            tools_total += schema_tokens
            tools.append(
                RuntimeSessionRequestTool(
                    name=entry.get("name"),
                    source=entry.get("source"),
                    schema_tokens_estimate=schema_tokens,
                    stripped=bool(entry.get("stripped", False)),
                )
            )
    status_code = int(row.status_code or 0)
    cache = build_request_cache_accounting(row)
    return RuntimeSessionRequestItem(
        id=str(row.id),
        timestamp=row.timestamp,
        model_alias=row.model_alias,
        provider_name=row.provider_name,
        status_code=status_code,
        is_error=status_code >= 400,
        error_class=row.error_class,
        finish_reason=(meta.get("finish_reason") if isinstance(meta, dict) else None),
        is_retry=bool(meta.get("is_retry", False)) if isinstance(meta, dict) else False,
        prompt_tokens=int(row.prompt_tokens or 0),
        completion_tokens=int(row.completion_tokens or 0),
        total_tokens=int(row.total_tokens or 0),
        estimated_cost=row.estimated_cost if can_view_cost else None,
        api_equivalent_cost=_api_equivalent_cost(row, meta) if can_view_cost else None,
        endpoint=row.endpoint,
        auth_subject_type=row.auth_subject_type,
        tools=tools,
        tools_total_schema_tokens=tools_total,
        # NULL cache columns stay NULL through the wire: the UI must say
        # "not reported by provider", never zero.
        cache=RuntimeSessionRequestCache(**cache.as_dict()),
    )


@router.get(
    "/runtime-sessions/{runtime_session_id}/requests",
    response_model=RuntimeSessionRequestListResponse,
)
@require_permission("view_runtime_sessions")
async def list_account_runtime_session_requests(
    response: Response,
    runtime_session_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    failed_only: bool = Query(False),
    event_ids: Optional[list[str]] = Query(None),
) -> RuntimeSessionRequestListResponse:
    """Return per-request gateway rows for one runtime session.

    This powers the unified session timeline by reading the real per-request
    ``ApiUsage`` rows (one per gateway request) rather than the sparse captured
    gateway events. Each item carries its tokens, estimated spend, status, and
    the tools it included with their per-tool schema token cost.
    """
    from preloop.models.crud.api_usage import crud_api_usage

    def _query() -> RuntimeSessionRequestListResponse:
        allowed = require_session_reader(db, current_user, response)
        cutoff = history_cutoff(db, account=account)
        session = crud_runtime_session.get_account_session(
            db, account_id=str(account.id), runtime_session_id=runtime_session_id
        )
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Runtime session not found",
            )

        rows = crud_api_usage.list_session_request_rows(
            db,
            start_date=cutoff,
            account_id=account.id,
            runtime_session_id=runtime_session_id,
            limit=limit,
            offset=offset,
            failed_only=failed_only,
            event_ids=event_ids,
        )
        total = crud_api_usage.count_session_request_rows(
            db,
            start_date=cutoff,
            account_id=account.id,
            runtime_session_id=runtime_session_id,
            failed_only=failed_only,
            event_ids=event_ids,
        )
        failed_count = crud_api_usage.count_session_request_rows(
            db,
            start_date=cutoff,
            account_id=account.id,
            runtime_session_id=runtime_session_id,
            failed_only=True,
        )
        items = [_request_row_to_item(row, can_view_cost=allowed) for row in rows]
        # The cache rollup spans the whole session, not the current page, so
        # the summary block is stable while the user pages or filters the list.
        cache_summary = summarize_session_cache(
            crud_api_usage.list_session_cache_rows(
                db,
                start_date=cutoff,
                account_id=account.id,
                runtime_session_id=runtime_session_id,
            )
        )
        if not allowed:
            cache_summary.estimated_cache_savings_usd = None
            cache_summary.savings_basis = None
            cache_summary.savings_omitted_reason = "cost_withheld"
        subscription_usage = _session_subscription_usage(
            crud_api_usage.get_subscription_usage_summary(
                db,
                account_id=account.id,
                start=cutoff,
                end=None,
                runtime_session_id=runtime_session_id,
            ),
            can_view_cost=allowed,
        )
        next_offset = offset + len(items)
        return RuntimeSessionRequestListResponse(
            cost_withheld=not allowed,
            items=items,
            total=total,
            failed_count=failed_count,
            limit=limit,
            offset=offset,
            next_offset=next_offset if next_offset < total else None,
            has_more=next_offset < total,
            cache_summary=RuntimeSessionCacheSummary(**cache_summary.as_dict()),
            subscription_usage=subscription_usage,
        )

    return await run_db_off_loop(_query)


@router.post(
    "/runtime-sessions/{runtime_session_id}/summaries",
    response_model=RuntimeSessionSummaryInsight,
)
@require_permission("view_runtime_sessions")
async def summarize_account_runtime_session(
    response: Response,
    runtime_session_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RuntimeSessionSummaryInsight:
    """Summarize one runtime session without hidden inspection spend."""
    return await run_db_off_loop(
        lambda: RuntimeSessionExplorerService(db).get_account_session_summary_insight(
            account=account,
            runtime_session_id=runtime_session_id,
            can_view_cost=require_session_reader(db, current_user, response),
        )
    )


@router.get(
    "/runtime-sessions/{runtime_session_id}/gateway-events",
)
@require_permission("view_runtime_sessions")
async def get_account_runtime_session_gateway_events(
    response: Response,
    runtime_session_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    tail: int | None = Query(None),
    limit: int = Query(25, ge=1, le=5000),
    offset: int = Query(0, ge=0),
    metadata_only: bool = Query(False),
    history: Literal["full", "delta"] = Query(
        "full",
        description=(
            "`delta` elides conversation messages and tool entries that an "
            "older event on the same page already carried. Positions are "
            "kept: each returned message carries its original `position`. "
            "The event detail endpoint still returns the full payload."
        ),
    ),
    history_window: int | None = Query(
        None,
        ge=1,
        le=500,
        description=(
            "With `history=delta`, each event keeps at most its last N "
            "messages and tool entries, so the oldest event on a page of a "
            "long session does not carry the whole conversation (#1689)."
        ),
    ),
    around: str | None = Query(
        None, max_length=64, description="Center on an activity, usage or note id."
    ),
    before: str | None = Query(
        None,
        description=(
            "Keyset cursor: return only events older than the event with this "
            "id. Pass `pagination.next_cursor` from the previous page. Unlike "
            "`offset`, the page does not shift when new events arrive while "
            "older ones are read. `offset` is ignored when this is set."
        ),
    ),
) -> dict[str, Any]:
    """Return one compact page of stored gateway event metadata for a session."""
    from preloop.models.crud.runtime_session_activity import (
        crud_runtime_session_activity,
    )

    def _query() -> dict[str, Any]:
        allowed = require_session_reader(db, current_user, response)
        cutoff = history_cutoff(db, account=account)
        session = crud_runtime_session.get_account_session(
            db, account_id=str(account.id), runtime_session_id=runtime_session_id
        )
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Runtime session not found",
            )

        cursor = None
        if before is not None:
            try:
                before_id = UUID(before)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="`before` must be a gateway event id",
                ) from exc
            cursor = crud_runtime_session_activity.get_model_gateway_call_cursor(
                db,
                account_id=account.id,
                runtime_session_id=runtime_session_id,
                activity_id=before_id,
            )
            if cursor is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Gateway event not found in this session",
                )
        page_limit = (
            min(tail, 200) if tail else min(limit, 5000 if metadata_only else 100)
        )
        page_offset = offset
        if around and before is None:
            try:
                page_offset = crud_runtime_session_activity.gateway_offset_around(
                    db,
                    account_id=account.id,
                    runtime_session_id=runtime_session_id,
                    target=around,
                    limit=page_limit,
                    start_date=cutoff,
                )
            except ValueError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        rows = crud_runtime_session_activity.list_model_gateway_calls_for_session(
            db,
            start_date=cutoff,
            account_id=account.id,
            runtime_session_id=runtime_session_id,
            tail=tail,
            limit=limit,
            offset=page_offset,
            metadata_only=metadata_only,
            before=cursor,
            extra=1 if cursor is not None else 0,
        )
        cursor_has_more = cursor is not None and len(rows) > page_limit
        rows = rows[:page_limit]
        total = crud_runtime_session_activity.count_model_gateway_calls_for_session(
            db,
            start_date=cutoff,
            account_id=account.id,
            runtime_session_id=runtime_session_id,
        )

        events = [
            {
                "id": str(row.id),
                "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                "type": row.activity_type,
                "payload": gateway_metadata(row.metadata_, can_view_cost=allowed),
            }
            for row in rows
        ]
        if history == "delta" and not metadata_only:
            events = elide_replayed_history(events, window=history_window)
        if cursor is not None:
            has_more = cursor_has_more
            next_offset = None
        else:
            next_offset = page_offset + len(events)
            has_more = next_offset < total
        return {
            "source": "database",
            "cost_withheld": not allowed,
            "logs": events,
            "pagination": {
                "limit": page_limit,
                "offset": page_offset if cursor is None else None,
                "next_offset": next_offset if has_more else None,
                # The oldest event on this page; pass it as `before`.
                "next_cursor": str(rows[-1].id) if has_more and rows else None,
                "total": total,
                "has_more": has_more,
            },
        }

    return await run_db_off_loop(_query)


@router.get(
    "/runtime-sessions/{runtime_session_id}/gateway-events/{activity_id}",
)
@require_permission("view_runtime_sessions")
async def get_account_runtime_session_gateway_event_detail(
    response: Response,
    runtime_session_id: str,
    activity_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Return the raw, massive stored gateway event JSON detail for one runtime session activity."""
    from preloop.models.crud.runtime_session_activity import (
        crud_runtime_session_activity,
    )

    def _query() -> dict[str, Any]:
        allowed = require_session_reader(db, current_user, response)
        cutoff = history_cutoff(db, account=account)
        session = crud_runtime_session.get_account_session(
            db, account_id=str(account.id), runtime_session_id=runtime_session_id
        )
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Runtime session not found",
            )

        activity = crud_runtime_session_activity.get_model_gateway_call_for_session(
            db,
            start_date=cutoff,
            account_id=account.id,
            runtime_session_id=runtime_session_id,
            activity_id=activity_id,
        )

        if activity is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Runtime session activity not found",
            )

        return {
            "cost_withheld": not allowed,
            "id": str(activity.id),
            "timestamp": (
                activity.timestamp.isoformat() if activity.timestamp else None
            ),
            "type": activity.activity_type,
            "payload": gateway_metadata(activity.metadata_, can_view_cost=allowed)
            if activity.metadata_ is not None
            else None,
        }

    return await run_db_off_loop(_query)


@router.post(
    "/runtime-sessions/{runtime_session_id}/gateway-events/{activity_id}/summary",
    response_model=RuntimeSessionInteractionSummary,
)
@require_permission("view_runtime_sessions")
async def summarize_account_runtime_session_gateway_event(
    runtime_session_id: str,
    activity_id: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
):
    """Summarize one gateway interaction on demand using the account default model."""
    return await RuntimeSessionExplorerService(
        db, owns_db_session=True
    ).summarize_account_runtime_session_interaction(
        account=account,
        runtime_session_id=runtime_session_id,
        activity_id=activity_id,
    )


def _stop_runner_session_on_end(
    db: Session, *, account_id: str, session: Any, actor_user_id: Any
) -> None:
    """Ask the runner to stop a runner-hosted session the operator ended (#1483).

    Ending the runtime session only stamps ``ended_at`` and revokes its keys;
    the harness on the runner would keep going. ``request_stop`` is idempotent,
    a no-op for a session that is no longer live, and writes the
    ``runner_session.stop_requested`` audit row once.

    Args:
        db: The request's database session.
        account_id: The caller's account; the runner session must belong to it.
        session: The ``RuntimeSession`` row that was just ended.
        actor_user_id: The user who ended it, for the audit row.
    """
    from preloop.models.crud import crud_runner_remote_session
    from preloop.services import runner_sessions

    if session.session_source_type != runner_sessions.RUNNER_SESSION_SOURCE_TYPE:
        return
    row = crud_runner_remote_session.get_by_runtime_session(
        db, account_id=account_id, runtime_session_id=session.id
    )
    if row is None or not row.is_live:
        return
    runner_sessions.request_stop(
        db,
        row,
        actor_user_id=actor_user_id,
        mode="graceful",
        reason="ended_by_operator",
    )


@router.patch(
    "/runtime-sessions/{runtime_session_id}",
    response_model=RuntimeSessionSummary,
    dependencies=[Depends(private_session_response)],
)
@require_permission("manage_runtime_sessions")
async def update_account_runtime_session(
    runtime_session_id: str,
    update: RuntimeSessionUpdateRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RuntimeSessionSummary:
    """Update runtime-session lifecycle controls for the current account."""
    from preloop.services.session_end_approvals import close_left_approvals

    ended = await run_db_off_loop(
        lambda: _end_runtime_session(
            db, current_user, account, runtime_session_id, update
        )
    )
    await close_left_approvals(
        account_id=account.id, runtime_session_id=runtime_session_id
    )
    return ended


def _end_runtime_session(
    db: Session,
    current_user: UserModel,
    account: Account,
    runtime_session_id: str,
    update: RuntimeSessionUpdateRequest,
) -> RuntimeSessionSummary:
    """Keep the transition, commit and follow-up reads on a database worker."""
    ensure_permission_in_oss(db, current_user, "manage_runtime_sessions")
    session = crud_runtime_session.get_account_session(
        db, account_id=str(account.id), runtime_session_id=runtime_session_id
    )
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Runtime session not found"
        )

    if update.action != "end":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported runtime session action",
        )

    updated, ended_now = crud_runtime_session.mark_ended_by_hook(
        db,
        account_id=str(account.id),
        runtime_session_id=runtime_session_id,
        ended_at=datetime.now(UTC),
        commit=False,
    )
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Runtime session not found"
        )

    if ended_now:
        # A note addressed only to this session can no longer arrive (#1551).
        from preloop.services.operator_notes import undeliver_session_notes

        undeliver_session_notes(
            db,
            account_id=str(account.id),
            runtime_session_id=updated.id,
            reason="session ended (operator)",
            commit=False,
        )
        # Persist the transition, audit row and webhook intent together. A retry
        # observes ended_at only after all three have committed.
        crud_audit_log.log_action(
            db,
            account_id=account.id,
            user_id=current_user.id,
            action="runtime_session_ended",
            resource_type="runtime_session",
            resource_id=str(updated.id),
            status="ended",
            details={
                "runtime_session_id": str(updated.id),
                "event": "ended",
                "reason": "operator",
                "session_source_type": updated.session_source_type,
            },
            commit=False,
        )
        emit_session_ended(db, updated, reason="operator")
    crud_api_key.deactivate_runtime_keys_for_session(
        db,
        account_id=str(account.id),
        runtime_session_id=runtime_session_id,
        commit=False,
    )
    db.commit()

    _stop_runner_session_on_end(
        db,
        account_id=str(account.id),
        session=updated,
        actor_user_id=current_user.id,
    )

    managed_agent_summary = None
    if updated.runtime_principal_type and updated.runtime_principal_id:
        managed_agent = crud_managed_agent.clear_runtime_session_binding(
            db,
            account_id=str(account.id),
            session_source_type=updated.runtime_principal_type,
            session_source_id=updated.runtime_principal_id,
            runtime_session_id=updated.id,
            commit=True,
        )
        if managed_agent is not None:
            managed_agent_summary = crud_managed_agent.get_summary_for_account(
                db, account_id=str(account.id), agent_id=str(managed_agent.id)
            )

    summary = read_control_summary(
        db, account=account, runtime_session_id=runtime_session_id
    )

    if ended_now:
        emit_account_event(
            build_account_event(
                account_id=str(account.id),
                topic=ACCOUNT_TOPIC_RUNTIME_SESSIONS,
                event_type="runtime_session_ended",
                # Subscribers do not inherit the caller's authority.
                payload=summary.with_cost_visibility(can_view_cost=False).model_dump(
                    mode="json"
                ),
                runtime_session_id=summary.id,
                flow_id=summary.flow_id,
                execution_id=summary.flow_execution_id,
            )
        )
        emit_account_event(
            build_account_event(
                account_id=str(account.id),
                topic=ACCOUNT_TOPIC_AUDIT,
                event_type="audit_event",
                payload={
                    "action": "runtime_session_ended",
                    "runtime_session_id": summary.id,
                    "session_source_type": summary.session_source_type,
                    "session_source_id": summary.session_source_id,
                    "session_reference": summary.session_reference,
                    "runtime_principal_type": summary.runtime_principal_type,
                    "runtime_principal_id": summary.runtime_principal_id,
                    "runtime_principal_name": summary.runtime_principal_name,
                    "reason": update.reason,
                },
                runtime_session_id=summary.id,
                flow_id=summary.flow_id,
                execution_id=summary.flow_execution_id,
            )
        )
        if managed_agent_summary is not None:
            emit_account_event(
                build_account_event(
                    account_id=str(account.id),
                    topic=ACCOUNT_TOPIC_MANAGED_AGENTS,
                    event_type="managed_agent_updated",
                    payload=_agent_event_payload(managed_agent_summary),
                    runtime_session_id=summary.id,
                    flow_id=summary.flow_id,
                    execution_id=summary.flow_execution_id,
                )
            )

    return summary.with_cost_visibility(
        can_view_cost=can_view_session_cost(db, current_user)
    )


DELETION_RECEIVED_MESSAGE = (
    "Your account deletion request has been received. We will process it "
    "within 30 days and confirm by email."
)
DELETION_CONFIRMATION_SENT_MESSAGE = (
    "If that address belongs to a verified account, we have sent it a link "
    "to confirm the request. Nothing happens until the link is followed."
)
DELETION_SIGN_IN_REQUIRED_MESSAGE = "Sign in to request deletion of your account."
DELETION_NOT_OWNER_MESSAGE = (
    "Only an account owner can request deletion of an account. Ask an owner "
    "of your account, or sign in and leave it from your profile."
)
DELETION_RATE_LIMITED_MESSAGE = "Too many deletion requests; try again later."
DELETION_LINK_INVALID_MESSAGE = "This link is invalid or has expired."


def _notify_deletion(notice: Any) -> None:
    """Send one deletion notice to the operators (raises on failure)."""
    from preloop.sync.tasks import notify_admins

    notify_admins(notice.subject, notice.text, notice.html)


def _send_deletion_link_task(user_email: str, token: str, username: str) -> None:
    """Mail one confirmation link without failing the other messages."""
    from preloop.utils.email import (
        EmailError,
        send_account_deletion_confirmation_email,
    )

    try:
        send_account_deletion_confirmation_email(
            user_email=user_email, token=token, username=username
        )
    except EmailError as error:
        logger.error(
            "Failed to send deletion confirmation email: %s", type(error).__name__
        )


@public_router.post("/account/deletion-request", response_model=AccountDeletionResponse)
def request_account_deletion(
    deletion_request: AccountDeletionRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db_session),
    current_user: Optional[UserModel] = Depends(get_current_active_user_optional),
) -> AccountDeletionResponse:
    """Ask the operators to delete an account, once the request is proven.

    Called from the public delete-account page. Signed in, the request is
    proven by the session: only an account owner (or the single member of a
    personal account) may ask, and the operators are notified at once.
    Signed out, a one-time link goes to every identity holding the named
    address verified, and the operators hear only when it is followed; the
    answer is the same whether or not the address exists.

    Plain ``def`` so the limiter and lookups run on the threadpool.

    Args:
        deletion_request: Optional address and reason.
        request: The incoming request (client address, user agent).
        background_tasks: Sends confirmation links after the response.
        db: Database session.
        current_user: The signed-in user, if a valid session was sent.

    Returns:
        The outcome; see :class:`AccountDeletionResponse`.

    Raises:
        HTTPException: 403 for a signed-in non-owner or an API key, 422 for a
            signed-out request without an address, 429 when over budget, 500
            when the operators could not be notified.
    """
    from preloop.models.models.person import normalize_email
    from preloop.services import account_deletion_requests as deletion
    from preloop.services.rate_limit import (
        ACCOUNT_DELETION_REQUEST,
        RateLimitExceeded,
        client_ip_for_rate_limit,
        enforce,
        enforce_all_or_none,
    )
    from preloop.utils.email import email_is_configured
    from preloop.utils.tokens import create_account_deletion_token

    client_ip = client_ip_for_rate_limit(request)
    reason = (deletion_request.reason or "").strip() or None

    authorization = request.headers.get("authorization", "")
    if current_user is None and authorization.lower().startswith("bearer "):
        # A credential that did not yield a user (an API key outside its
        # scope, a revoked or expired token) is refused with the strict
        # check's own error, never treated as a signed-out request.
        from preloop.api.auth.jwt import get_current_user

        get_current_user(token=authorization[7:].strip(), db=db, request=request)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=DELETION_SIGN_IN_REQUIRED_MESSAGE,
        )
    if current_user is not None:
        if getattr(current_user, "_auth_api_key", None) is not None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=DELETION_SIGN_IN_REQUIRED_MESSAGE,
            )
        # Authorize before charging, so a member who may not ask cannot spend
        # the account's budget and lock its owner out.
        if not deletion.may_request_deletion(db, current_user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=DELETION_NOT_OWNER_MESSAGE,
            )
        enforce_all_or_none(
            ACCOUNT_DELETION_REQUEST,
            [f"ip:{client_ip}", f"account:{current_user.account_id}"],
            detail=DELETION_RATE_LIMITED_MESSAGE,
        )
        notice = deletion.build_notice(
            db,
            user=current_user,
            confirmed_by=deletion.CONFIRMED_BY_SESSION,
            reason=reason,
        )
        try:
            # Record, notify, commit: like the emailed-link path, no request
            # reaches the operators without its audit row, and none is
            # recorded that they never saw.
            deletion.record_request(
                db,
                user=current_user,
                confirmed_by=deletion.CONFIRMED_BY_SESSION,
                reason=reason,
                ip_address=client_ip,
                user_agent=request.headers.get("user-agent"),
            )
            _notify_deletion(notice)
        except Exception as error:
            db.rollback()
            logger.error(
                "Failed to send account deletion notification: %s",
                type(error).__name__,
            )
            raise HTTPException(
                status_code=500, detail="Failed to process deletion request"
            )
        db.commit()
        logger.info(
            "Account deletion request (signed-in session) for account %s",
            current_user.account_id,
        )
        return AccountDeletionResponse(
            status="received", message=DELETION_RECEIVED_MESSAGE
        )

    if not email_is_configured():
        return AccountDeletionResponse(
            status="sign_in_required", message=DELETION_SIGN_IN_REQUIRED_MESSAGE
        )
    if not deletion_request.email:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Enter the email address of your account.",
        )
    email = str(deletion_request.email)
    enforce_all_or_none(
        ACCOUNT_DELETION_REQUEST,
        [f"ip:{client_ip}", f"email:{normalize_email(email)}"],
        detail=DELETION_RATE_LIMITED_MESSAGE,
    )
    for person in deletion.verified_people_for_address(db, email):
        try:
            # Per identity as well, charged silently: a refusal here must not
            # tell the caller that the address belongs to someone.
            enforce(ACCOUNT_DELETION_REQUEST, f"person:{person.id}")
        except RateLimitExceeded:
            continue
        token = create_account_deletion_token(
            person.email,
            person_id=person.id,
            auth_generation=person.auth_generation,
        )
        background_tasks.add_task(
            _send_deletion_link_task,
            user_email=person.email,
            token=token,
            username=person.username or "",
        )
    return AccountDeletionResponse(
        status="confirmation_sent", message=DELETION_CONFIRMATION_SENT_MESSAGE
    )


@public_router.post(
    "/account/deletion-request/confirm",
    response_model=AccountDeletionConfirmResponse,
)
def confirm_account_deletion(
    body: AccountDeletionConfirmRequest,
    request: Request,
    db: Session = Depends(get_db_session),
) -> AccountDeletionConfirmResponse:
    """Follow an emailed deletion link: notify the operators once.

    Args:
        body: The token from the link.
        request: The incoming request (client address, user agent).
        db: Database session.

    Returns:
        ``received`` when the operators were notified, ``not_owner`` when the
        address holds no account it may ask to delete.

    Raises:
        HTTPException: 400 for an invalid, expired, superseded or used link,
            429 when over budget, 500 when the operators could not be
            notified (the link stays usable).
    """
    from preloop.services import account_deletion_requests as deletion
    from preloop.services.rate_limit import (
        ACCOUNT_DELETION_CONFIRM,
        client_ip_for_rate_limit,
        enforce,
    )
    from preloop.utils.tokens import TokenError, verify_account_deletion_token

    client_ip = client_ip_for_rate_limit(request)
    enforce(
        ACCOUNT_DELETION_CONFIRM,
        client_ip,
        detail=DELETION_RATE_LIMITED_MESSAGE,
    )
    try:
        claims = verify_account_deletion_token(body.token)
    except TokenError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=DELETION_LINK_INVALID_MESSAGE,
        )
    person = deletion.link_still_valid(db, claims)
    if person is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=DELETION_LINK_INVALID_MESSAGE,
        )
    memberships = deletion.deletable_memberships(db, person.id)
    if not deletion.consume_link(db, claims):
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=DELETION_LINK_INVALID_MESSAGE,
        )
    if not memberships:
        db.commit()
        return AccountDeletionConfirmResponse(
            status="not_owner", message=DELETION_NOT_OWNER_MESSAGE
        )
    user_agent = request.headers.get("user-agent")
    reason = (body.reason or "").strip() or None
    try:
        for user in memberships:
            deletion.record_request(
                db,
                user=user,
                confirmed_by=deletion.CONFIRMED_BY_EMAIL_LINK,
                reason=reason,
                ip_address=client_ip,
                user_agent=user_agent,
            )
            _notify_deletion(
                deletion.build_notice(
                    db,
                    user=user,
                    confirmed_by=deletion.CONFIRMED_BY_EMAIL_LINK,
                    reason=reason,
                )
            )
    except Exception as error:
        # Give the link back: nothing is recorded unless the operators heard.
        db.rollback()
        logger.error(
            "Failed to send account deletion notification: %s",
            type(error).__name__,
        )
        raise HTTPException(
            status_code=500, detail="Failed to process deletion request"
        )
    db.commit()
    logger.info(
        "Account deletion request (emailed link) confirmed for %d account(s)",
        len(memberships),
    )
    return AccountDeletionConfirmResponse(
        status="received", message=DELETION_RECEIVED_MESSAGE
    )


_DASHBOARD_USAGE_TTL = 30.0
_dashboard_usage_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_dashboard_usage_lock = threading.Lock()


def _dashboard_usage(db: Session, account_id: str) -> dict[str, Any]:
    """Reuse the trailing-day reporting totals within a short freshness window."""
    started = time.monotonic()
    with _dashboard_usage_lock:
        cached = _dashboard_usage_cache.get(account_id)
        if cached is not None and cached[0] > started:
            return cached[1]

    stats = crud_api_usage.get_dashboard_usage_stats(
        db, account_id=account_id, since=datetime.now(UTC) - timedelta(days=1)
    )
    with _dashboard_usage_lock:
        if len(_dashboard_usage_cache) >= 512:
            _dashboard_usage_cache.pop(next(iter(_dashboard_usage_cache)))
        _dashboard_usage_cache[account_id] = (started + _DASHBOARD_USAGE_TTL, stats)
    return stats


@router.get(
    "/account/telemetry/dashboard",
    response_model=DashboardTelemetryResponse,
)
async def get_dashboard_telemetry(
    account: Annotated[Account, Depends(get_account_for_user)],
    db: Session = Depends(get_db_session),
) -> DashboardTelemetryResponse:
    """Aggregate high-level metrics for the new global dashboard."""

    def _query() -> DashboardTelemetryResponse:
        active_sessions = crud_runtime_session.count_active_sessions(
            db, account_id=str(account.id)
        )

        usage_stats = _dashboard_usage(db, str(account.id))

        cost = usage_stats.get("estimated_cost", 0.0)
        total_calls = usage_stats.get("total_calls", 0)
        success_calls = usage_stats.get("success_calls", 0)

        success_rate = (success_calls / total_calls * 100.0) if total_calls > 0 else 0.0

        return DashboardTelemetryResponse(
            active_agents=active_sessions,
            total_tool_calls=total_calls,
            daily_cost=cost,
            success_rate=success_rate,
        )

    return await run_db_off_loop(_query)


# ---------------------------------------------------------------------------
# User avatar endpoints
# ---------------------------------------------------------------------------


class AvatarResponse(BaseModel):
    """Response after avatar upload or deletion."""

    avatar_url: Optional[str] = None
    avatar_source: Optional[str] = None


async def _read_upload_with_limit(upload: UploadFile, max_bytes: int) -> bytes:
    """Read an upload in chunks and reject payloads larger than max_bytes.

    ``UploadFile.read()`` of the whole body would buffer a multi-GB multipart
    in memory before ``process_avatar`` could enforce ``MAX_UPLOAD_BYTES``.
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Image too large. Maximum: {max_bytes} bytes",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.put("/users/me/avatar", response_model=AvatarResponse)
async def upload_avatar(
    file: UploadFile,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AvatarResponse:
    """Upload or replace the current user's profile avatar.

    Accepts PNG, JPEG, WebP, or GIF images up to 5 MB. The image is
    validated, EXIF-stripped, cropped to a center square, and re-encoded as a
    bounded PNG stored as a base64 data URI. Manual uploads always take
    precedence over SSO-provided avatars.
    """
    from preloop.services.avatar import (
        MAX_UPLOAD_BYTES,
        AvatarValidationError,
        process_avatar,
    )

    raw = await _read_upload_with_limit(file, MAX_UPLOAD_BYTES)
    content_type = file.content_type or "application/octet-stream"
    try:
        data_uri = process_avatar(raw, content_type)
    except AvatarValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    from preloop.models.crud import crud_person

    person = crud_person.update_profile(
        db,
        membership_id=current_user.id,
        changes={"avatar_url": data_uri, "avatar_source": "manual"},
    )
    return AvatarResponse(
        avatar_url=person.avatar_url, avatar_source=person.avatar_source
    )


@router.delete("/users/me/avatar", response_model=AvatarResponse)
async def delete_avatar(
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AvatarResponse:
    """Remove the current user's avatar, falling back to the default."""
    from preloop.models.crud import crud_person

    crud_person.update_profile(
        db,
        membership_id=current_user.id,
        changes={"avatar_url": None, "avatar_source": None},
    )
    return AvatarResponse(avatar_url=None, avatar_source=None)


def _dismissal_response(
    dismissal: AttentionDismissal,
    usernames: dict[str, str],
) -> AttentionDismissalResponse:
    """Serialize one dismissal, resolving who silenced it."""
    response = AttentionDismissalResponse.model_validate(dismissal)
    if dismissal.dismissed_by_user_id:
        response.dismissed_by_username = usernames.get(
            str(dismissal.dismissed_by_user_id)
        )
    response.zero_price_models = [
        ZeroPriceModel(model=name, item_id=zero_price_item_id(name))
        for name in answered_models(dismissal.item_id, dismissal.fingerprint)
    ]
    return response


def _resolve_dismissal_usernames(
    db: Session, dismissals: list[AttentionDismissal]
) -> dict[str, str]:
    """Map user id -> display name for a batch of dismissals, in one query."""
    user_ids = {
        dismissal.dismissed_by_user_id
        for dismissal in dismissals
        if dismissal.dismissed_by_user_id
    }
    if not user_ids:
        return {}
    names = names_for_ids(db, [dismissals[0].account_id], user_ids)
    return {str(uid): name for uid, name in names.items()}


@router.get("/attention/extension-items", response_model=list[ExtensionAttentionItem])
@heavy_route
def list_extension_attention_items(
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    include_delivery_reports: bool = False,
) -> list[ExtensionAttentionItem]:
    """Bound contribution fan-out while async providers run on the API loop."""
    return anyio.from_thread.run(
        _list_extension_attention_items, current_user, db, include_delivery_reports
    )


async def _list_extension_attention_items(
    current_user: UserModel, db: Session, include_delivery_reports: bool = False
) -> list[ExtensionAttentionItem]:
    """Merge enabled plugin sources authorized for the selected membership."""
    from preloop.api.auth.key_scopes import (
        is_mcp_only_api_key,
        is_single_purpose_api_key,
    )
    from preloop.api.auth.permissions import has_permission
    from preloop.plugins.base import get_plugin_manager
    from preloop.plugins.attention import ATTENTION_SOURCE_TIMEOUT_SECONDS

    def restricted() -> bool:
        key = getattr(current_user, "_auth_api_key", None)
        context = getattr(key, "context_data", None)
        return (
            is_mcp_only_api_key(key)
            or is_single_purpose_api_key(key)
            or (isinstance(context, dict) and "device_report" in context)
        )

    if await run_db_off_loop(restricted):
        raise HTTPException(403, "Restricted credentials cannot read attention items")
    sources = get_plugin_manager().attention_sources()
    if not sources and not include_delivery_reports:
        return []

    def permitted(permission: str) -> bool:
        account = crud_account.get(db, id=current_user.account_id)
        return bool(permission) and (
            current_user.is_superuser
            or (account is not None and account.primary_user_id == current_user.id)
            or has_permission(current_user, permission, db)
        )

    items: dict[tuple[str, str], ExtensionAttentionItem] = {}
    if include_delivery_reports and await run_db_off_loop(
        lambda: permitted("view_flows")
    ):
        try:

            def report_items() -> list[ExtensionAttentionItem]:
                contributions = []
                for report in delivery_report_views.list_report_attention(
                    db, account_id=current_user.account_id
                ):
                    contributions.append(
                        ExtensionAttentionItem(
                            id=str(report.id),
                            source="core:delivery_report",
                            title="Delivery report needs you",
                            detail=f"{len(report.proposals)} pending proposals",
                            href=f"/console/delivery-reports/{report.id}#needs-you",
                            severity="action",
                            opened_at=report.started_at or datetime.now(UTC),
                            delivery_report=report,
                        )
                    )
                return contributions

            for item in await run_db_off_loop(report_items):
                items[(item.source, item.id)] = item
        except Exception:
            await run_db_off_loop(db.rollback)
            logger.error("Delivery report attention source failed")
    for plugin_name, source in sources:
        if not await run_db_off_loop(
            lambda permission=source.permission: permitted(permission)
        ):
            continue
        try:
            async with asyncio.timeout(ATTENTION_SOURCE_TIMEOUT_SECONDS):
                contributions = await source.provider(db, current_user)
            namespace = f"{plugin_name}:{source.id}"
            for value in contributions[:500]:
                item = ExtensionAttentionItem.model_validate(value)
                item = ExtensionAttentionItem.model_validate(
                    {**item.model_dump(), "source": namespace}
                )
                items.setdefault((namespace, item.id), item)
        except Exception:
            await run_db_off_loop(db.rollback)
            logger.error("Attention source failed: %s:%s", plugin_name, source.id)
    return sorted(
        items.values(),
        key=lambda item: (item.opened_at, item.source, item.id),
        reverse=True,
    )


@router.get(
    "/attention/dismissals",
    response_model=AttentionDismissalListResponse,
)
async def list_attention_dismissals(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AttentionDismissalListResponse:
    """List the console attention items this account has silenced.

    Reading is open to any member of the account: the console needs this list
    to render the inbox at all, and a member who cannot see it would be shown
    items their colleagues have already dealt with.

    Expired snoozes are excluded and garbage-collected here, so "hidden until"
    never quietly becomes "hidden forever".
    """

    def _query() -> AttentionDismissalListResponse:
        crud_attention_dismissal.purge_expired_for_account(db, account_id=account.id)
        dismissals = crud_attention_dismissal.get_active_for_account(
            db, account_id=account.id
        )
        usernames = _resolve_dismissal_usernames(db, dismissals)
        return AttentionDismissalListResponse(
            items=[
                _dismissal_response(dismissal, usernames) for dismissal in dismissals
            ],
            total=len(dismissals),
        )

    return await run_db_off_loop(_query)


def _require_worker_view(db: Session, current_user: UserModel, key: str) -> None:
    """Hide a worker from dismissal that Worker results would not show."""
    from preloop.models.crud import session_supervision
    from preloop.services.member_scope import own_work_user_id

    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    try:
        spawn_id = UUID(key)
    except ValueError:
        raise HTTPException(404, "Worker not found") from None
    row = session_supervision.worker_by_spawn(
        db,
        str(current_user.account_id),
        spawn_id,
        owner_id=own_work_user_id(db, current_user),
    )
    if row is None:
        raise HTTPException(404, "Worker not found")


def _may_answer(db: Session, current_user: UserModel, item_id: str) -> bool:
    """Whether this item is a worker's question that this person may answer."""
    from preloop.api.endpoints.console_inbox import inbox_access
    from preloop.models.crud import session_supervision
    from preloop.services import worker_inbox

    if not item_id.startswith(worker_inbox.ITEM_PREFIX):
        return False
    try:
        spawn_id = UUID(item_id.removeprefix(worker_inbox.ITEM_PREFIX))
    except ValueError:
        return False
    if not inbox_access(db, current_user).answer_workers:
        return False
    outcome = session_supervision.latest_outcome(db, spawn_id)
    return outcome is not None and outcome.state == "needs_owner"


def _require_dismissal_access(
    db: Session, current_user: UserModel, item_id: str
) -> None:
    """Check who may hide or restore this item, and that they may see it.

    Whoever may answer a worker's question may also dismiss and restore it.
    Every other item takes ``manage_agents``.
    """
    from preloop.api.endpoints.approval_requests import (
        check_global_approval_permission,
    )

    kind, _, key = item_id.partition(":")
    try:
        check_global_approval_permission(
            "manage_agents", current_user=current_user, db=db
        )
    except HTTPException as denied:
        if denied.status_code != 403 or not _may_answer(db, current_user, item_id):
            raise
    if kind == "worker":
        _require_worker_view(db, current_user, key)
        return
    if kind != "agent":
        return
    try:
        agent_id = UUID(key)
    except ValueError:
        # Discovery items also use this namespace, with an agent kind as key.
        return
    from preloop.plugins.account_hooks import AuthorizationContext, authorize
    from preloop.utils.permissions import user_holds_permission

    context = AuthorizationContext(
        db=db, user=current_user, account_id=current_user.account_id
    )
    if (
        not user_holds_permission(db, current_user, "view_agents")
        or not authorize(context, "view_agents").allowed
    ):
        raise HTTPException(404, "Managed agent not found")
    _require_managed_agent_view(
        db,
        current_user,
        account_id=str(current_user.account_id),
        agent_id=str(agent_id),
    )


@router.put(
    "/attention/dismissals/{item_id:path}",
    response_model=AttentionDismissalResponse,
)
@permission_checked
async def upsert_attention_dismissal(
    # Bounded by the column (``String(255)``): an oversized id is a 422 rather
    # than a Postgres DataError behind a 500.
    item_id: Annotated[str, Path(min_length=1, max_length=255)],
    payload: AttentionDismissalUpsertRequest,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AttentionDismissalResponse:
    """Silence one attention item until its fingerprint changes.

    ``item_id`` is the console's stable id for the item (``<kind>:<entity
    id>``), and the body's ``fingerprint`` is why it was showing. Dismissing
    an item that has already been dismissed replaces the row, which is how an
    item that came back with a new fingerprint gets silenced again.

    Writing takes ``manage_agents``: an operator who may reconfigure the fleet
    may also declare that one of its states is expected. Whoever may answer a
    worker's question may dismiss that question too.
    """
    if item_id.startswith("approval:"):
        # A row here would hide nothing: a request waits until it is closed.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Dismiss a request with POST /api/v1/console/inbox/dismiss",
        )
    await run_db_off_loop(lambda: _require_dismissal_access(db, current_user, item_id))
    if payload.reason == "snoozed" and not payload.snooze_days:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="snooze_days is required when reason is 'snoozed'",
        )
    snooze_until = (
        datetime.now(UTC) + timedelta(days=payload.snooze_days)
        if payload.reason == "snoozed" and payload.snooze_days
        else None
    )
    dismissal = crud_attention_dismissal.upsert(
        db,
        account_id=account.id,
        item_id=item_id,
        fingerprint=payload.fingerprint,
        reason=payload.reason,
        snooze_until=snooze_until,
        dismissed_by_user_id=current_user.id,
    )
    # Spend outlier cards (#960): remember which day's finding was dismissed,
    # for the weekly digest. A no-op for every other kind.
    record_spend_outlier_dismissal(
        db,
        account_id=account.id,
        item_id=item_id,
        fingerprint=payload.fingerprint,
        dismissed_at=dismissal.created_at.replace(tzinfo=UTC),
    )
    usernames = _resolve_dismissal_usernames(db, [dismissal])
    return _dismissal_response(dismissal, usernames)


@router.delete(
    "/attention/dismissals/{item_id:path}",
    status_code=status.HTTP_204_NO_CONTENT,
)
@permission_checked
async def delete_attention_dismissal(
    item_id: Annotated[str, Path(min_length=1, max_length=255)],
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Restore a silenced item so it shows in the inbox again."""
    await run_db_off_loop(lambda: _require_dismissal_access(db, current_user, item_id))
    # Read before the delete commits: the row's attributes expire with it.
    existing = crud_attention_dismissal.get_by_item(
        db, account_id=account.id, item_id=item_id
    )
    restored_fingerprint = existing.fingerprint if existing is not None else None
    removed = crud_attention_dismissal.delete_by_item(
        db, account_id=account.id, item_id=item_id
    )
    if restored_fingerprint is not None:
        # Spend outlier cards (#960): the digest no longer lists it dismissed.
        record_spend_outlier_dismissal(
            db,
            account_id=account.id,
            item_id=item_id,
            fingerprint=restored_fingerprint,
            dismissed_at=None,
        )
    if not removed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Dismissal not found",
        )


@router.get("/weekly-report/preferences")
def get_weekly_report_preferences(
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> WeeklyReportPreferences:
    """Read effective weekly email delivery preferences."""
    from preloop.models.crud.weekly_report import preferences

    return WeeklyReportPreferences(
        **preferences(db, account=account, user=current_user)
    )


@router.put("/weekly-report/preferences")
def put_weekly_report_preferences(
    payload: WeeklyReportPreferencesUpdate,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> WeeklyReportPreferences:
    """Opt out personally or change account delivery with admin permission."""
    from preloop.models.crud.weekly_report import update_preferences
    from preloop.utils.permissions import user_permission_names

    if (
        any(
            value is not None
            for value in (
                payload.account_enabled,
                payload.members_enabled,
                payload.member_policy_findings_enabled,
                payload.tracking_enabled,
                payload.synthesis_enabled,
            )
        )
        or "synthesis_model_id" in payload.model_fields_set
    ) and not (
        current_user.is_superuser
        or account.primary_user_id == current_user.id
        or "manage_account" in user_permission_names(db, current_user)
    ):
        raise HTTPException(
            status_code=403, detail="Account administrator access required"
        )
    try:
        result = update_preferences(
            db,
            account_id=account.id,
            user=current_user,
            account_enabled=payload.account_enabled,
            user_enabled=payload.user_enabled,
            members_enabled=payload.members_enabled,
            member_policy_findings_enabled=payload.member_policy_findings_enabled,
            tracking_enabled=payload.tracking_enabled,
            synthesis_enabled=payload.synthesis_enabled,
            synthesis_model_id=payload.synthesis_model_id,
            synthesis_model_sent="synthesis_model_id" in payload.model_fields_set,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=404, detail="Synthesis model not found"
        ) from error
    return WeeklyReportPreferences(**result)


@router.post("/weekly-report/deliveries/{delivery_id}/acknowledge/{exception_key}")
def acknowledge_weekly_exception(
    delivery_id: UUID,
    exception_key: str,
    account: Annotated[Account, Depends(get_account_for_user)],
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, bool]:
    """Suppress a delivered fact's unchanged material state for this recipient."""
    from preloop.models.crud.exception_digest import acknowledge

    if len(exception_key) != 64 or not acknowledge(
        db,
        account_id=account.id,
        user_id=current_user.id,
        delivery_id=delivery_id,
        exception_key=exception_key,
    ):
        raise HTTPException(status_code=404, detail="Delivered exception not found")
    return {"acknowledged": True}


@router.get("/account/approval-readiness", response_model=ApprovalReadiness)
@require_permission("view_policies")
def get_native_approval_readiness(
    account: Annotated[Account, Depends(get_account_for_user)],
    agent_id: UUID | None = None,
    workflow_id: UUID | None = None,
    route_id: UUID | None = None,
    current_user: UserModel = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalReadiness:
    """Preview native approval routing without creating or changing a route."""
    if route_id is not None:
        if workflow_id is not None and route_id != workflow_id:
            raise HTTPException(422, "Conflicting approval route IDs")
        workflow_id = route_id
    agent = None
    if agent_id:
        agent = crud_managed_agent.get_for_account(
            db, account_id=str(account.id), agent_id=str(agent_id)
        )
        from preloop.plugins.account_hooks import filter_viewable, VISIBLE_MANAGED_AGENT

        if agent is None or not filter_viewable(
            db, current_user, VISIBLE_MANAGED_AGENT, [agent]
        ):
            raise HTTPException(404, "Agent not found")
    result = describe_readiness(
        db,
        account=account,
        workflow=native_workflow(
            db, account=account, agent_id=agent_id, workflow_id=workflow_id
        ),
        agent_id=agent_id,
        owner_id=agent.owner_user_id if agent else None,
        fallback_user_id=(agent.owner_user_id if agent else None) or current_user.id,
    )
    defaults = get_account_governance_defaults(account.meta_data or {})
    config = (
        get_subject_governance(
            account.meta_data or {},
            subject_type=SUBJECT_TYPE_MANAGED_AGENTS,
            subject_id=str(agent_id),
        )
        if agent_id
        else {}
    )
    result.enforced = (
        config.get("native_tool_approvals")
        or defaults.get("native_tool_approvals")
        or "enforce"
    ) != "off"
    result.claude_code_prompts = CLAUDE_CODE_PROMPTS_ASK
    result.claude_code_prompts_source = "default"
    for source, values in (("agent", config), ("account", defaults)):
        if choice := claude_code_prompts_value(values.get("claude_code_prompts")):
            result.claude_code_prompts = choice
            result.claude_code_prompts_source = source
            break
    from preloop.services.human_items import human_items_settings

    result.human_items = human_items_settings(account.meta_data)
    return result
