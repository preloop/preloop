"""Policies router for managing YAML-based policy definitions.

This module provides API endpoints for declarative policy-as-code management:
- Upload and apply YAML/JSON policy files
- Export current configuration as YAML policy
- Preview changes (diff) before applying
- Validate policy files without applying
- Version management (snapshots, rollback, tagging)
"""

from preloop.services.policy.schema import policy_schema
import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Any, Callable, Dict, List, Literal, Optional
from uuid import UUID

import yaml
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.api.loop_safety import run_db_off_loop
from preloop.models.db.session import get_db_session
from preloop.models.models.account import Account
from preloop.models.models.user import User
from preloop.models.schemas.mcp_server import redact_snapshot_credentials
from preloop.route_fields import (
    LEGACY_DEFAULT,
    ROUTE_FIELDS,
    RouteFields,
    policy_output,
)
from preloop.services.policy import (
    ModelIORule,
    ModelIOTarget,
    PolicyApplier,
    PolicyDiffResult,
    PolicyDocument,
    PolicyImportResult,
    PolicyValidationResult,
    compute_policy_diff,
    export_current_policy,
    export_policy_to_json,
    export_policy_to_yaml,
    is_known_tool_source,
    load_policy_from_string,
)
from preloop.services.model_content_policy import (
    delete_model_io_rule,
    load_model_io_rules,
    replace_model_io_rules,
    serialize_model_io_rules,
    upsert_model_io_rule,
)
from preloop.services.policy.loader import PolicyExportOrigins, policy_write_conflict
from preloop.services.policy.schema import (
    PIIDetectorConfig,
    SensitiveDataDetectorsConfig,
    SensitiveDataScope,
)
from preloop.services.policy.yaml_loader import load_policy_yaml
from preloop.services.policy_evaluator import is_simple_expression
from preloop.services.policy_simulation import (
    PolicyEvaluationRequest,
    PolicyEvaluationResponse,
    simulate_policy,
)
from preloop.models import models
from preloop.models.crud import rule_panels
from preloop.schemas.access_rule import AccessRuleDefinition
from preloop.services.policy_version_service import PolicyVersionService
from preloop.services.sensitive_data.detectors import (
    DetectorConfig,
    DetectorTimeoutError,
    UnsafePatternError,
    detect,
    list_types,
    types_found,
)
from preloop.services.sensitive_data.policy_store import (
    detector_config_from,
    load_sensitive_data_config,
)
from preloop.services.sensitive_data.redact import redact_text
from preloop.services.sensitive_data.restore_warnings import restore_warnings
from preloop.tools.utils import run_async
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)


POLICY_AUDIT_CONFIG_TYPE = "policy"
#: What a route does when nobody answers: a person's choice, never a rule's.
_UNANSWERED_FIELDS = {
    "timeout_seconds",
    "timeout_decision",
    "question_defaults_on_timeout",
}
MODEL_RULE_AUDIT_CONFIG_TYPE = "model_io_rule"


def _policy_object_summary(policy: PolicyDocument) -> dict:
    """Names of the objects a policy document configures, for the audit trail."""
    return {
        "mcp_servers": [s.name for s in policy.mcp_servers or []],
        "approval_workflows": [w.name for w in policy.approval_workflows or []],
        "timeouts": {
            w.name: w.timeout_seconds
            for w in policy.approval_workflows or []
            if "timeout_seconds" in w.model_fields_set
        },
        "timeout_decisions": {
            w.name: w.timeout_decision
            for w in policy.approval_workflows or []
            if "timeout_decision" in w.model_fields_set
        },
        "question_defaults": {
            w.name: w.question_defaults_on_timeout
            for w in policy.approval_workflows or []
            if "question_defaults_on_timeout" in w.model_fields_set
        },
        "tools": [f"{t.source}:{t.name}" for t in policy.tools or []],
        "model_io_rules": (
            None if policy.model_io is None else [r.id for r in policy.model_io]
        ),
        "defaults": (
            policy.defaults.model_dump(mode="json", exclude_none=True)
            if policy.defaults
            else None
        ),
    }


def _snapshot_audit_ref(snapshot) -> Optional[dict]:
    if snapshot is None:
        return None
    return {
        "name": f"v{snapshot.version_number}",
        "version_id": str(snapshot.id),
        "version_number": snapshot.version_number,
        "tag": snapshot.tag,
    }


def _audit_policy_change(
    db: Session,
    user: User,
    action: str,
    build: Callable[[], Dict[str, Any]],
    config_type: str = POLICY_AUDIT_CONFIG_TYPE,
) -> None:
    """Write a policy configuration_change without risking the committed change.

    ``build`` returns the ``log_config_change`` value kwargs. It runs inside
    the guard because it may read snapshots after the change was committed;
    an audit failure is logged and never turns a successful change into a 500.
    """
    try:
        log_config_change(
            db,
            user=user,
            config_type=config_type,
            action=action,
            **build(),
        )
    except Exception:
        logger.warning("Failed to audit policy %s", action)


def _audit_model_rule(db: Session, user: User, action: str, rule: ModelIORule) -> None:
    """Record who changed a model rule. Names and state only, no condition."""
    _audit_policy_change(
        db,
        user,
        action,
        lambda: {
            "new_value": {
                "id": rule.id,
                "name": rule.id,
                "target": ModelIOTarget(rule.target).value,
                "enabled": rule.enabled,
            }
        },
        config_type=MODEL_RULE_AUDIT_CONFIG_TYPE,
    )


# Pydantic models for version management endpoints
class PolicyVersionMetadata(BaseModel):
    """Metadata for a policy version (without full snapshot data)."""

    id: UUID
    version_number: int
    tag: Optional[str] = None
    description: Optional[str] = None
    is_active: bool
    mcp_servers_count: int
    policies_count: int
    tools_count: int
    created_at: str
    created_by_user_id: Optional[UUID] = None


class PolicyVersionFull(PolicyVersionMetadata):
    """Full policy version including snapshot data."""

    snapshot_data: Dict[str, Any]


class PolicyVersionListResponse(BaseModel):
    """Response for listing policy versions."""

    versions: List[PolicyVersionMetadata]
    total: int


class CreateVersionRequest(BaseModel):
    """Request to create a new policy version."""

    description: Optional[str] = Field(None, description="Description of the version")
    tag: Optional[str] = Field(
        None, description="Tag for the version (e.g., 'production')"
    )


class UpdateTagRequest(BaseModel):
    """Request to update a version's tag."""

    tag: str = Field(..., description="New tag value")


class RollbackRequest(BaseModel):
    """Request to rollback to a previous version."""

    preview_only: bool = Field(
        False, description="If true, return diff without applying changes"
    )


class RollbackResponse(BaseModel):
    """Response from a rollback operation."""

    success: bool
    diff: Optional[PolicyDiffResult] = None
    error: Optional[str] = None


class PruneRequest(BaseModel):
    """Request to prune old versions."""

    older_than_days: int = Field(
        90, description="Delete versions older than this many days"
    )
    keep_tagged: bool = Field(
        True, description="Keep tagged versions regardless of age"
    )
    keep_count: int = Field(10, description="Always keep at least this many versions")


class PruneResponse(BaseModel):
    """Response from a prune operation."""

    deleted_count: int


class ModelIORuleListResponse(BaseModel):
    """List of model I/O content policy rules."""

    rules: List[Dict[str, Any]]


class ModelIORulePatchRequest(BaseModel):
    """Partial update for enable/disable."""

    enabled: Optional[bool] = None


class SensitiveDataTypeInfo(BaseModel):
    """One selectable sensitive-data type (feeds the console page)."""

    id: str
    label: str
    description: str
    example: str
    locales: List[str] = Field(default_factory=list)
    checksum: bool = False
    builtin: bool = True


class SensitiveDataTypesResponse(BaseModel):
    """Built-in, registered and account-defined types."""

    types: List[SensitiveDataTypeInfo]
    default_types: List[str] = Field(
        description="Types the pii detector scans when a rule lists none"
    )


class SensitiveDataTestRequest(BaseModel):
    """Run the detectors on sample text. The text is never logged or stored."""

    text: str = Field(..., max_length=20_000, description="Sample text to scan")
    types: Optional[List[str]] = Field(
        None, description="Types to scan; default every type in the config"
    )
    config: Optional[SensitiveDataDetectorsConfig] = Field(
        None,
        description=(
            "Detector configuration to test; default the account's stored block"
        ),
    )


class SensitiveDataHashCheckRequest(BaseModel):
    """Equality check of a candidate payload against a stored fingerprint."""

    payload: Any = Field(..., description="Candidate arguments or result")
    args_hmac: str = Field(
        ...,
        min_length=16,
        max_length=128,
        description="Stored fingerprint (scrypt, or HMAC-SHA256 for older rows)",
    )
    salt_id: Optional[str] = Field(
        None, description="Salt id from the record; omit to try every account salt"
    )


class SensitiveDataHashCheckResponse(BaseModel):
    """Whether the candidate matches. The payload is never stored."""

    match: bool
    salt_id: Optional[str] = None


class StoredRowRedactionRequest(BaseModel):
    """Apply the current sensitive-data rules to rows already stored (#2133)."""

    expected_baseline: str | None = None
    dry_run: bool = Field(
        True, description="Count only. Set false to rewrite rows; it cannot be undone."
    )
    since: Optional[datetime] = Field(None, description="Rows at or after this time")
    until: Optional[datetime] = Field(None, description="Rows before this time")
    stores: Optional[List[str]] = Field(
        None,
        description=(
            "audit_log, approval_requests, runtime_session_activity, "
            "session_search_documents. All when omitted."
        ),
    )
    batch_size: int = Field(200, ge=1, le=1000, description="Rows per transaction")
    max_batches: int = Field(
        50, ge=1, le=500, description="Batches in this request; continue with cursors"
    )
    cursors: Optional[Dict[str, List[str]]] = Field(
        None, description="Per-store cursors from an earlier response, to resume"
    )


class StoredRowRedactionStore(BaseModel):
    """Counts for one store. Never content."""

    scanned: int
    changed: int
    skipped_legal_hold: int
    skipped_pending: int
    references: int
    counts_by_type: Dict[str, int]
    cursor: Optional[List[str]] = None
    done: bool


class StoredRowRedactionResponse(BaseModel):
    """Outcome of one request. Call again with ``cursors`` until complete."""

    account_id: str
    dry_run: bool
    since: Optional[str] = None
    until: Optional[str] = None
    complete: bool
    batches: int
    rule_ids: List[str]
    redaction_events: List[str] = Field(
        ..., description="ids of the redaction_applied audit rows written"
    )
    chained_rows_rewritten: int
    error: Optional[str] = None
    stores: Dict[str, StoredRowRedactionStore]


class SensitiveDataMatch(BaseModel):
    """One detected span (offsets into the submitted text)."""

    type: str
    start: int
    end: int
    confidence: float


class SensitiveDataTestResponse(BaseModel):
    """Detector output for the submitted text."""

    matches: List[SensitiveDataMatch]
    types_found: List[str]
    count: int
    redacted_preview: Optional[str] = Field(
        None, description="Text with each match replaced by [REDACTED:<type>]"
    )


logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/policies/evaluate", response_model=PolicyEvaluationResponse)
@require_permission("view_policies")
def evaluate_policy_sample(
    request: PolicyEvaluationRequest,
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PolicyEvaluationResponse:
    """Evaluate a stored policy or unsaved draft without recording or dispatch."""
    try:
        return run_async(
            simulate_policy(
                request, db=db, account_id=account.id, user_id=current_user.id
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/policies/validate",
    response_model=PolicyValidationResult,
    summary="Validate a policy file",
    description="Validate a YAML/JSON policy file without applying any changes.",
)
@require_permission("view_policies")
async def validate_policy(
    file: UploadFile = File(..., description="YAML or JSON policy file to validate"),
    check_server_references: bool = Form(
        True,
        description=(
            "If true, validate that MCP server references resolve to a server "
            "defined in the file or configured in your account. If false, MCP "
            "server references are not checked. Approval route references "
            "are always resolved against the file and your account."
        ),
    ),
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PolicyValidationResult:
    """Validate a policy file without applying changes.

    This endpoint parses and validates the policy file against the schema,
    checking for:
    - Valid YAML/JSON syntax
    - Required fields
    - Approval route references (tools, model_io rules, defaults and
      escalation), resolved against the file and the account
    - Expression syntax
    - MCP server references, resolved against the file and the account
      (only if check_server_references=true)

    Args:
        file: The policy file to validate (YAML or JSON).
        check_server_references: If True, also validate that referenced MCP
            servers are defined in the file or configured in your account.
        account: Current user's account.
        db: Database session.

    Returns:
        PolicyValidationResult with validation status and any errors.
    """
    from preloop.models.crud import crud_approval_workflow, crud_mcp_server
    from preloop.services.policy.schema import PolicyValidationError

    # Read file content
    try:
        content = await file.read()
        content_str = content.decode("utf-8")
    except UnicodeDecodeError as e:
        logger.warning(f"Failed to decode policy file: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File must be UTF-8 encoded text",
        )

    # Determine format from filename
    filename = file.filename or ""
    if filename.lower().endswith(".json"):
        format = "json"
    else:
        format = "yaml"

    # Validate the policy schema
    policy, result = load_policy_from_string(content_str, format=format)

    # Cross-references are resolved against the policy file plus the account.
    # Approval workflow references are always checked; MCP server references
    # only when check_server_references is set.
    if policy and result.is_valid:
        policy_servers = {s.name.lower() for s in policy.mcp_servers or []}
        policy_approval_workflows = {w.name for w in policy.approval_workflows or []}

        all_available_workflows = (
            policy_approval_workflows
            | crud_approval_workflow.get_names_by_account(
                db, account_id=str(account.id)
            )
        )
        all_available_servers: set[str] = set()
        if check_server_references:
            existing_servers = crud_mcp_server.get_active_by_account(
                db, account_id=str(account.id)
            )
            from preloop.services.runner_mcp import can_use

            all_available_servers = policy_servers | {
                s.name.lower() for s in existing_servers if can_use(s, current_user)
            }

        missing_server_seen = False
        missing_workflow_seen = False

        def _workflow_error(path: str, owner: str, name: str) -> None:
            nonlocal missing_workflow_seen
            missing_workflow_seen = True
            result.errors.append(
                PolicyValidationError(
                    path=path,
                    error_code="approval_route_not_found",
                    message=(
                        f"{owner} references approval route '{name}' which "
                        f"is not defined. Either add the route to your "
                        f"policy file under 'approval_routes', or configure "
                        f"it in the console first."
                    ),
                    value=name,
                )
            )

        if check_server_references and policy.tool_sets:
            servers = crud_mcp_server.get_all_by_account(db, account_id=str(account.id))
            names = {s.name for s in servers if can_use(s, current_user)} | {
                s.name for s in policy.mcp_servers or []
            }
            for idx, tool_set in enumerate(policy.tool_sets or []):
                for section in ("members", "rules"):
                    for i, ref in enumerate(getattr(tool_set, section)):
                        if ref.server is not None and ref.server not in names:
                            missing_server_seen = True
                            result.errors.append(
                                PolicyValidationError(
                                    path=f"$.tool_sets[{idx}].{section}[{i}].server",
                                    message=f"Unknown server '{ref.server}' in tool set '{tool_set.slug}'",
                                    value=ref.server,
                                )
                            )

        for idx, tool in enumerate(policy.tools or []):
            source_lower = tool.source.lower()
            if (
                check_server_references
                and not is_known_tool_source(source_lower)
                and source_lower not in all_available_servers
            ):
                missing_server_seen = True
                result.errors.append(
                    PolicyValidationError(
                        path=f"$.tools[{idx}].source",
                        message=(
                            f"Tool '{tool.name}' references MCP server "
                            f"'{tool.source}' which is not configured. "
                            f"Either add the server to your policy file "
                            f"under 'mcp_servers', or configure it in the "
                            f"console first."
                        ),
                        value=tool.source,
                    )
                )
            if (
                tool.approval_workflow
                and tool.approval_workflow not in all_available_workflows
            ):
                _workflow_error(
                    f"$.tools[{idx}].approval_workflow",
                    f"Tool '{tool.name}'",
                    tool.approval_workflow,
                )

        for idx, rule in enumerate(policy.model_io or []):
            if (
                rule.approval_workflow
                and rule.approval_workflow not in all_available_workflows
            ):
                _workflow_error(
                    f"$.model_io[{idx}].approval_workflow",
                    f"model_io rule '{rule.id}'",
                    rule.approval_workflow,
                )

        if policy.defaults:
            from preloop.services.policy.loader import invalid_default_settings

            for error in invalid_default_settings(
                policy.defaults, all_available_workflows
            ):
                field = (
                    "default_approval_workflow"
                    if "default_approval_route" in error
                    else "require_approval_for_new_tools"
                )
                result.errors.append(
                    PolicyValidationError(
                        path=f"$.defaults.{field}",
                        error_code="approval_route_invalid",
                        message=error,
                        value=getattr(policy.defaults, field),
                    )
                )

        for idx, wf in enumerate(policy.approval_workflows or []):
            if (
                wf.escalation_workflow
                and wf.escalation_workflow not in all_available_workflows
            ):
                _workflow_error(
                    f"$.approval_workflows[{idx}].escalation_workflow",
                    f"Approval route '{wf.name}'",
                    wf.escalation_workflow,
                )

        from preloop.services.classifier_detector.validation import (
            check_policy_classifiers,
        )

        classifier_check = check_policy_classifiers(db, account.id, policy)
        result.errors.extend(classifier_check.errors)
        result.warnings.extend(classifier_check.warnings)
        result.warnings.extend(
            restore_warnings(db, str(account.id), policy.sensitive_data)
        )

        if missing_server_seen and all_available_servers:
            result.warnings.append(
                f"Available MCP servers: [{', '.join(sorted(all_available_servers))}]"
            )
        if missing_workflow_seen and all_available_workflows:
            result.warnings.append(
                "Available approval routes: "
                f"[{', '.join(sorted(all_available_workflows - {LEGACY_DEFAULT}))}]"
            )

        if result.errors:
            result.is_valid = False

    if policy and result.is_valid:
        logger.info(
            f"Policy '{policy.metadata.name}' validated successfully "
            f"for account {account.id}"
        )

    return result


def _record_applied_version(
    db: Session,
    account_id: str,
    user_id: UUID,
    policy_name: str,
    result: PolicyImportResult,
) -> Optional[int]:
    """Snapshot the configuration an apply just committed as a new version.

    The apply is already committed, so a snapshot failure is logged and
    reported as a warning instead of failing the request.

    Args:
        db: Database session.
        account_id: Account the policy was applied to.
        user_id: User who applied it.
        policy_name: Name from the applied policy's metadata.
        result: The apply result; a warning is added on failure.

    Returns:
        The new version number, or None when no version was recorded.
    """
    try:
        snapshot = PolicyVersionService(db, account_id).create_snapshot(
            description=f"Applied policy '{policy_name}'",
            user_id=user_id,
            set_active=True,
        )
        db.commit()
        return snapshot.version_number
    except Exception as exc:
        db.rollback()
        logger.warning("Failed to record policy version: %s", type(exc).__name__)
        result.warnings.append(
            "The policy was applied, but no policy version was recorded."
        )
        return None


@contextmanager
def handle_policy_contention() -> Iterator[None]:
    """Let request teardown roll back contention without consuming a proposal."""
    try:
        yield
    except DBAPIError as exc:
        if not policy_write_conflict(exc):
            raise
        raise HTTPException(
            409,
            "Another policy update is in progress. Try again.",
            headers={"Retry-After": "1"},
        ) from exc


@router.post(
    "/policies/upload",
    response_model=PolicyImportResult,
    summary="Upload and apply a policy file",
    description="Upload a YAML/JSON policy file and apply it to your account.",
)
@require_permission("manage_policies")
async def upload_policy(
    file: UploadFile = File(..., description="YAML or JSON policy file to apply"),
    dry_run: bool = Form(
        False, description="If true, validate only without making changes"
    ),
    resolve_env: bool = Form(
        True,
        description=(
            "Accepted for compatibility and ignored. Variable references remain "
            "literal; 'preloop policy apply' resolves them locally before upload."
        ),
    ),
    prune: Annotated[
        bool, Form(description="Remove omitted tool configurations and their rules")
    ] = False,
    skip_missing_servers: bool = Form(
        False,
        description=(
            "If true, skip tools that reference MCP servers not configured in your "
            "account instead of failing, and keep sensitive_data scopes that name "
            "such servers. Both are reported as warnings."
        ),
    ),
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PolicyImportResult:
    """Upload and apply a policy file.

    This endpoint:
    1. Parses and validates the policy file
    2. Creates/updates MCP servers defined in the policy
    3. Creates/updates approval routes
    4. Creates/updates tool configurations
    5. Applies default behavior settings

    When `mcp_servers` is omitted from the policy file, tools that reference
    server names (sources that are not a known ToolSource value) will be
    validated against servers already configured in your account. If a
    referenced server doesn't exist:
    - With `skip_missing_servers=false` (default): Returns an error
    - With `skip_missing_servers=true`: Skips the tool and adds a warning

    A `sensitive_data` rule or reference_only entry whose tool scope names
    such a server is an error too. With `skip_missing_servers=true` it is
    kept and reported as a warning.

    Args:
        file: The policy file to apply (YAML or JSON).
        dry_run: If True, validate without applying changes.
        resolve_env: Accepted for compatibility and ignored.
        skip_missing_servers: If True, skip tools with missing servers
            instead of failing.
        account: Current user's account.
        db: Database session.

    Returns:
        PolicyImportResult with details of what was created/updated.

    Raises:
        HTTPException: If validation fails or application fails.
    """
    from starlette.concurrency import run_in_threadpool
    from preloop.utils.permissions import ensure_permission_in_oss

    await run_in_threadpool(
        ensure_permission_in_oss, db, current_user, "manage_policies"
    )

    # Read file content
    try:
        content = await file.read()
        content_str = content.decode("utf-8")
    except UnicodeDecodeError as e:
        logger.warning(f"Failed to decode policy file: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File must be UTF-8 encoded text",
        )

    # Determine format from filename
    filename = file.filename or ""
    if filename.lower().endswith(".json"):
        format = "json"
    else:
        format = "yaml"

    # Load and validate the policy
    policy, validation_result = load_policy_from_string(content_str, format=format)

    if not validation_result.is_valid or policy is None:
        logger.warning(
            "Policy validation failed: account_id=%s error_count=%s",
            account.id,
            len(validation_result.errors),
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": "Policy validation failed",
                "errors": [e.model_dump() for e in validation_result.errors],
                "warnings": validation_result.warnings,
            },
        )

    from preloop.services.classifier_detector.validation import (
        check_policy_classifiers,
    )

    # Same verdict as /policies/validate: a classifier whose model is not
    # local, or that a rule names but nobody defines, is a 400 naming the
    # field, before anything is applied.
    classifier_check = await run_in_threadpool(
        check_policy_classifiers, db, account.id, policy
    )
    if classifier_check.errors:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": "Policy validation failed",
                "errors": [e.model_dump() for e in classifier_check.errors],
                "warnings": validation_result.warnings + classifier_check.warnings,
            },
        )
    # PolicyApplier repeats the check and reports its warnings.

    if any(
        _UNANSWERED_FIELDS & workflow.model_fields_set
        for workflow in policy.approval_workflows or []
    ):
        await _require_timeout_workflow_permission(current_user=current_user, db=db)

    # Apply the policy
    applier = PolicyApplier(
        db, account_id=account.id, actor_id=current_user.id, viewer=current_user
    )
    with handle_policy_contention():
        result = await run_in_threadpool(
            applier.apply,
            policy,
            **({"prune": True} if prune else {}),
            dry_run=dry_run,
            resolve_env=False,
            skip_missing_servers=skip_missing_servers,
        )
    result.warnings = validation_result.warnings + result.warnings

    if not result.success:
        logger.warning(
            "Policy apply rejected: account_id=%s error_count=%s",
            account.id,
            len(result.errors),
        )
        raise HTTPException(
            status_code=(
                status.HTTP_400_BAD_REQUEST
                if any("defaults." in error for error in result.errors)
                else status.HTTP_422_UNPROCESSABLE_ENTITY
            ),
            detail={
                "message": "Failed to apply policy",
                "errors": result.errors,
                "warnings": result.warnings,
            },
        )

    if not dry_run:
        result.policy_version = await run_in_threadpool(
            _record_applied_version,
            db,
            str(account.id),
            current_user.id,
            policy.metadata.name,
            result,
        )

        def _applied_payload() -> Dict[str, Any]:
            active_snapshot = PolicyVersionService(
                db, str(account.id)
            ).get_active_snapshot()
            return {
                "new_value": {
                    "name": policy.metadata.name,
                    "policy_name": policy.metadata.name,
                    "source": "upload",
                    "filename": file.filename,
                    "active_version": _snapshot_audit_ref(active_snapshot),
                    "counts": result.model_dump(
                        exclude={"success", "policy_name", "warnings", "errors"}
                    ),
                    "objects": _policy_object_summary(policy),
                    "skip_missing_servers": skip_missing_servers,
                    "warnings": result.warnings,
                }
            }

        _audit_policy_change(db, current_user, "applied", _applied_payload)

    action = "validated (dry run)" if dry_run else "applied"
    logger.info(
        f"Policy '{policy.metadata.name}' {action} for account {account.id}: "
        f"{result.mcp_servers_created + result.mcp_servers_updated} servers, "
        f"{result.policies_created + result.policies_updated} policies, "
        f"{result.tools_created + result.tools_updated} tools"
    )

    return result


@router.get(
    "/policies/sensitive-data/types",
    response_model=SensitiveDataTypesResponse,
    summary="List sensitive-data detector types",
)
@require_permission("view_policies")
def list_sensitive_data_types(
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SensitiveDataTypesResponse:
    """Type id, label, description, example and locales for every detector.

    Includes the account's custom patterns and keyword lists so the console
    can offer them next to the built-ins.
    """
    from preloop.services.policy.schema import SUPPORTED_PII_TYPES

    config = detector_config_from(load_sensitive_data_config(db, account.id))
    return SensitiveDataTypesResponse(
        types=[SensitiveDataTypeInfo(**info.as_dict()) for info in list_types(config)],
        # What a rule without its own list scans: the account default when
        # set, else the legacy three.
        default_types=list(config.types) if config.types else list(SUPPORTED_PII_TYPES),
    )


@router.post(
    "/policies/sensitive-data/test",
    response_model=SensitiveDataTestResponse,
    summary="Test sensitive-data detectors on sample text",
)
@require_permission("view_policies")
def test_sensitive_data_detectors(
    request: SensitiveDataTestRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SensitiveDataTestResponse:
    """Return match spans for ``text``. The input is never logged or stored.

    Account patterns run through the timeout-capable engine, so a
    pathological regex ends with a 422 instead of a blocked worker.
    """
    if request.config is not None:
        config = DetectorConfig.from_mapping(
            request.config.model_dump(exclude_none=True, mode="json")
        )
    else:
        config = detector_config_from(load_sensitive_data_config(db, account.id))
    if request.types is not None:
        try:
            PIIDetectorConfig(types=request.types)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        config = config.with_types(request.types)
    try:
        matches = detect(request.text, config)
        preview, _counts = redact_text(request.text, config)
    except DetectorTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"A custom pattern exceeded its match budget: {exc}",
        ) from exc
    except UnsafePatternError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return SensitiveDataTestResponse(
        matches=[
            SensitiveDataMatch(
                type=m.type, start=m.start, end=m.end, confidence=m.confidence
            )
            for m in matches
        ],
        types_found=types_found(matches),
        count=len(matches),
        redacted_preview=preview if matches else request.text,
    )


@router.post(
    "/policies/sensitive-data/hash-check",
    response_model=SensitiveDataHashCheckResponse,
    summary="Check a candidate payload against a reference-only fingerprint",
)
@require_permission("manage_policies")
def sensitive_data_hash_check(
    request: SensitiveDataHashCheckRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SensitiveDataHashCheckResponse:
    """Return whether ``payload`` produces ``args_hmac`` under this account's salts.

    Account scoped: only the caller's salts are tried, so a fingerprint from
    another account never matches. Nothing is stored or logged.
    """
    from preloop.services.sensitive_data.reference import verify_hmac

    matched, salt_id = verify_hmac(
        account.id, request.payload, request.args_hmac, salt_id=request.salt_id, db=db
    )
    return SensitiveDataHashCheckResponse(match=matched, salt_id=salt_id)


@router.post(
    "/policies/sensitive-data/apply-to-stored",
    response_model=StoredRowRedactionResponse,
    summary="Apply the current redaction and reference-only rules to stored rows",
)
@require_permission("manage_policies")
def sensitive_data_apply_to_stored(
    request: StoredRowRedactionRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> StoredRowRedactionResponse:
    """Rewrite stored rows under the account's current rules, or count them.

    Account admins only: the rewrite is irreversible. Dry run by default.
    Every batch that changes rows appends a ``redaction_applied`` audit row
    (rule ids, counts, actor; never content), and the audit chain keeps
    verifying. Bounded per request; pass the returned ``cursors`` back until
    ``complete`` is true. Rows under legal hold and pending approvals are
    skipped and counted.
    """
    from preloop.api.auth.router import _is_account_admin
    from preloop.services.sensitive_data.policy_store import SensitiveDataPolicyError
    from preloop.services.sensitive_data.stored_rows import apply_to_stored_rows

    if not _is_account_admin(db, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only account admins can apply rules to stored rows",
        )
    if request.expected_baseline:
        if not request.dry_run:
            with handle_policy_contention():
                rule_panels.lock_review(db, account.id)
        active = PolicyVersionService(db, str(account.id)).get_active_snapshot()
        if (
            _baseline(export_current_policy(db, account.id), active)
            != request.expected_baseline
        ):
            raise HTTPException(409, "The rules changed. Count matches again.")
    try:
        report = apply_to_stored_rows(
            db,
            account_id=account.id,
            actor_user_id=current_user.id,
            dry_run=request.dry_run,
            since=request.since,
            until=request.until,
            stores=request.stores,
            batch_size=request.batch_size,
            max_batches=request.max_batches,
            cursors=request.cursors,
        )
    except SensitiveDataPolicyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The stored sensitive_data policy is invalid; fix it first",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return StoredRowRedactionResponse(**report.as_dict())


def _reject_unknown_pii_types(db: Session, account: Account, rule: ModelIORule) -> None:
    """Standalone rule writes cannot see a YAML document; check the account."""
    classifier_name = rule.classifier_name()
    if classifier_name is not None and classifier_name not in (
        load_sensitive_data_config(db, account.id).classifier_names()
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"detectors.classifier.name: classifier '{classifier_name}' is "
                "not defined under sensitive_data.detectors.classifiers"
            ),
        )
    detectors = rule.detectors
    if detectors is None or not isinstance(detectors.pii, PIIDetectorConfig):
        return
    known = load_sensitive_data_config(db, account.id).known_types()
    unknown = [item for item in detectors.pii.types if item not in known]
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Unknown PII types {unknown}. Define custom patterns or keyword "
                "lists under sensitive_data.detectors first."
            ),
        )


@router.get(
    "/policies/model-io-rules",
    response_model=ModelIORuleListResponse,
    summary="List model I/O content policy rules",
)
@require_permission("view_policies")
def list_model_io_rules(
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ModelIORuleListResponse:
    """Return model.request and model.response rules for the console."""
    rules = load_model_io_rules(db, account.id)
    return ModelIORuleListResponse(rules=serialize_model_io_rules(rules))


def _reject_cel_syntax_declared_simple(rule: ModelIORule) -> None:
    """Refuse a model I/O condition marked ``simple`` but written in CEL.

    The simple evaluator raises on CEL syntax, so a mis-typed deny rule fails
    closed and a ``notify`` rule silently never fires. Rejecting the write
    with 422 lets the author pick ``cel``; already-stored rules are left
    untouched because this runs only on create and update.

    Args:
        rule: Rule about to be written.

    Raises:
        HTTPException: 422 when a condition declares ``simple`` but the
            simple parser cannot read its expression.
    """
    for condition in rule.conditions:
        condition_type = getattr(condition, "condition_type", "simple")
        if hasattr(condition_type, "value"):
            condition_type = condition_type.value
        if str(condition_type or "simple") == "simple" and not is_simple_expression(
            condition.expression
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "condition_type 'simple' cannot parse expression "
                    f"{condition.expression!r}. Set condition_type to 'cel' "
                    "for CEL functions, `in`, `&&`, `||`, or indexing."
                ),
            )


@router.post(
    "/policies/model-io-rules",
    summary="Create or replace a model I/O content policy rule",
)
@require_permission("manage_policies")
def create_model_io_rule(
    rule: ModelIORule,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Dict[str, Any]:
    """Save one model I/O rule from the Policies console form."""
    ensure_permission_in_oss(db, current_user, "manage_policies")
    _reject_cel_syntax_declared_simple(rule)
    _reject_unknown_pii_types(db, account, rule)
    existed = any(r.id == rule.id for r in load_model_io_rules(db, account.id))
    saved = upsert_model_io_rule(db, account.id, rule)
    db.commit()
    _audit_model_rule(db, current_user, "updated" if existed else "created", saved)
    return saved.model_dump(exclude_none=True, mode="json")


@router.put(
    "/policies/model-io-rules/{rule_id}",
    summary="Replace a model I/O content policy rule",
)
@require_permission("manage_policies")
def update_model_io_rule(
    rule_id: str,
    rule: ModelIORule,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Dict[str, Any]:
    """Replace an existing model I/O rule. The path id wins."""
    ensure_permission_in_oss(db, current_user, "manage_policies")
    if rule.id != rule_id:
        rule = rule.model_copy(update={"id": rule_id})
    _reject_cel_syntax_declared_simple(rule)
    existing = {item.id: item for item in load_model_io_rules(db, account.id)}
    if rule_id not in existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"model_io rule '{rule_id}' not found",
        )
    _reject_unknown_pii_types(db, account, rule)
    saved = upsert_model_io_rule(db, account.id, rule)
    db.commit()
    _audit_model_rule(db, current_user, "updated", saved)
    return saved.model_dump(exclude_none=True, mode="json")


@router.patch(
    "/policies/model-io-rules/{rule_id}",
    summary="Enable or disable a model I/O content policy rule",
)
@require_permission("manage_policies")
def patch_model_io_rule(
    rule_id: str,
    patch: ModelIORulePatchRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Dict[str, Any]:
    """Toggle enabled without rewriting the rest of the rule."""
    ensure_permission_in_oss(db, current_user, "manage_policies")
    rules = load_model_io_rules(db, account.id)
    updated: List[ModelIORule] = []
    found = False
    for item in rules:
        if item.id == rule_id:
            found = True
            if patch.enabled is not None:
                item = item.model_copy(update={"enabled": patch.enabled})
            updated.append(item)
        else:
            updated.append(item)
    if not found:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"model_io rule '{rule_id}' not found",
        )
    replace_model_io_rules(db, account.id, updated)
    db.commit()
    saved = next(item for item in updated if item.id == rule_id)
    _audit_model_rule(db, current_user, "updated", saved)
    return saved.model_dump(exclude_none=True, mode="json")


@router.delete(
    "/policies/model-io-rules/{rule_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a model I/O content policy rule",
)
@require_permission("manage_policies")
def remove_model_io_rule(
    rule_id: str,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Response:
    """Delete one model I/O rule."""
    ensure_permission_in_oss(db, current_user, "manage_policies")
    if not delete_model_io_rule(db, account.id, rule_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"model_io rule '{rule_id}' not found",
        )
    db.commit()
    _audit_policy_change(
        db,
        current_user,
        "deleted",
        lambda: {"old_value": {"id": rule_id, "name": rule_id}},
        config_type=MODEL_RULE_AUDIT_CONFIG_TYPE,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/policies/export",
    summary="Export current configuration as policy",
    response_class=Response,
    responses={
        200: {
            "description": "Policy file in the requested format (YAML by default)",
            "content": {
                "application/x-yaml": {"schema": {"type": "string"}},
                "application/json": {"schema": {"type": "object"}},
            },
        }
    },
    description=(
        "Export your current MCP servers, approval routes, and tool "
        "configurations as a YAML or JSON policy file."
    ),
)
@require_permission("view_policies")
def export_policy(
    format: Literal["yaml", "json"] = "yaml",
    policy_name: str = "Exported Policy",
    include_mcp_servers: bool = True,
    include_credentials: bool = False,  # Ignored for security, always False
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Response:
    """Export current configuration as a policy file.

    This endpoint exports:
    - MCP server configurations (without auth credentials) - optional
    - Approval routes
    - Tool configurations with approval conditions

    Args:
        format: Output format ('yaml' or 'json').
        policy_name: Name to give the exported policy.
        include_mcp_servers: Whether to include MCP server definitions.
        include_credentials: Ignored for security - credentials are never exported.
        account: Current user's account.
        db: Database session.

    Returns:
        YAML or JSON file response.
    """
    # Note: include_credentials is always treated as False for security
    _ = include_credentials  # Explicitly ignored

    # Export current configuration
    policy = export_current_policy(
        db,
        account_id=account.id,
        policy_name=policy_name,
        include_mcp_servers=include_mcp_servers,
        viewer=current_user,
    )

    # Get account name for header comment
    account_name = account.organization_name or str(account.id)

    # Convert to requested format
    if format == "json":
        content = export_policy_to_json(policy)
        media_type = "application/json"
        filename = "policy.json"
    else:
        content = export_policy_to_yaml(
            policy,
            account_name=account_name,
            include_mcp_servers=include_mcp_servers,
        )
        media_type = "application/x-yaml"
        filename = "policy.yaml"

    logger.info(f"Exported policy for account {account.id} as {format}")

    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/policies/diff",
    response_model=PolicyDiffResult,
    summary="Preview changes from a policy file",
    description=(
        "Compare an uploaded policy file with your current configuration "
        "to see what would change."
    ),
)
@require_permission("view_policies")
async def diff_policy(
    file: UploadFile = File(..., description="YAML or JSON policy file to compare"),
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PolicyDiffResult:
    """Compare uploaded policy with current configuration.

    This endpoint shows what would change if the policy were applied:
    - Added items (new servers, policies, tools)
    - Removed items (items in current config but not in policy)
    - Modified items (items with different settings)

    Note: This does NOT apply any changes - use POST /policies/upload for that.

    Args:
        file: The policy file to compare (YAML or JSON).
        account: Current user's account.
        db: Database session.

    Returns:
        PolicyDiffResult showing all differences.

    Raises:
        HTTPException: If validation fails.
    """
    # Read file content
    try:
        content = await file.read()
        content_str = content.decode("utf-8")
    except UnicodeDecodeError as e:
        logger.warning(f"Failed to decode policy file: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File must be UTF-8 encoded text",
        )

    # Determine format from filename
    filename = file.filename or ""
    if filename.lower().endswith(".json"):
        format = "json"
    else:
        format = "yaml"

    # Load and validate the incoming policy
    incoming_policy, validation_result = load_policy_from_string(
        content_str, format=format
    )

    if not validation_result.is_valid or incoming_policy is None:
        logger.warning(
            "Policy validation failed: account_id=%s error_count=%s",
            account.id,
            len(validation_result.errors),
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": "Policy validation failed",
                "errors": [e.model_dump() for e in validation_result.errors],
            },
        )

    # Export current configuration as a policy document
    current_policy = export_current_policy(
        db,
        account_id=account.id,
        policy_name="Current Configuration",
        viewer=current_user,
    )

    # Compute diff
    diff_result = compute_policy_diff(current_policy, incoming_policy)
    diff_result.warnings = restore_warnings(
        db, str(account.id), incoming_policy.sensitive_data
    )

    logger.info("Computed policy diff for account %s", account.id)

    return diff_result


@router.get(
    "/policies/schema",
    summary="Get policy schema documentation",
    description="Get the JSON schema for policy files with documentation.",
)
async def get_policy_schema() -> dict:
    """Get the JSON schema for policy files.

    This endpoint returns the JSON schema that describes the structure
    of policy files, including:
    - All available fields and their types
    - Required vs optional fields
    - Enum values for constrained fields
    - Field descriptions

    This schema can be used for:
    - IDE autocompletion (with YAML/JSON language servers)
    - Documentation
    - Custom validation

    Returns:
        JSON schema for PolicyDocument.
    """
    schema = policy_schema(include_deprecated=True)

    # Add helpful metadata
    schema["$schema"] = "http://json-schema.org/draft-07/schema#"
    schema["title"] = "Preloop Policy Schema"
    schema["description"] = (
        "Schema for Preloop policy-as-code YAML/JSON files. "
        "Define MCP servers, approval routes, tool configurations, "
        "model I/O content rules, and defaults."
    )

    return schema


# ============================================================================
# Policy Version Management Endpoints
# ============================================================================


def _snapshot_to_metadata(snapshot) -> PolicyVersionMetadata:
    """Convert a PolicySnapshot to PolicyVersionMetadata."""
    return PolicyVersionMetadata(
        id=snapshot.id,
        version_number=snapshot.version_number,
        tag=snapshot.tag,
        description=snapshot.description,
        is_active=snapshot.is_active,
        mcp_servers_count=snapshot.mcp_servers_count,
        policies_count=snapshot.policies_count,
        tools_count=snapshot.tools_count,
        created_at=snapshot.created_at.isoformat(),
        created_by_user_id=snapshot.created_by_user_id,
    )


def _snapshot_to_full(snapshot) -> PolicyVersionFull:
    """Convert a PolicySnapshot to PolicyVersionFull with credentials masked."""
    return PolicyVersionFull(
        id=snapshot.id,
        version_number=snapshot.version_number,
        tag=snapshot.tag,
        description=snapshot.description,
        is_active=snapshot.is_active,
        mcp_servers_count=snapshot.mcp_servers_count,
        policies_count=snapshot.policies_count,
        tools_count=snapshot.tools_count,
        created_at=snapshot.created_at.isoformat(),
        created_by_user_id=snapshot.created_by_user_id,
        snapshot_data=policy_output(
            redact_snapshot_credentials(snapshot.snapshot_data)
        ),
    )


def _digest(value: Any) -> str:
    """Fingerprint a canonical value without returning its contents."""
    return hashlib.sha256(
        json.dumps(value, default=str, sort_keys=True).encode()
    ).hexdigest()


def _baseline(policy: PolicyDocument, active: Any) -> str:
    """Export timestamps are generated on every read and are not revisions."""
    return _digest(
        [
            policy.model_dump(mode="json", exclude={"metadata"}),
            active.id if active else None,
        ]
    )


@router.get("/policies/current")
@require_permission("view_policies")
def current_file(
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    defaults_only: bool = False,
    data_only: bool = False,
) -> dict[str, Any]:
    """Read a redacted policy or one editable section and its baseline."""
    if data_only:
        if defaults_only:
            raise HTTPException(422, "Choose one policy section.")
        config = load_sensitive_data_config(db, account.id, strict=True)
        block = config.model_dump(
            mode="json", exclude_none=True, context="policy_export"
        )
        return {
            "text": yaml.safe_dump(
                {
                    "version": "1.0",
                    "metadata": {"name": "Data controls"},
                    "sensitive_data": block,
                },
                sort_keys=False,
                allow_unicode=True,
            ),
            "baseline": "data:" + _digest(block),
            "data_revisions": {
                row["id"]: row["revision"]
                for row in _data_rows(config.model_dump(mode="json"))
            },
        }
    origins = PolicyExportOrigins()
    policy = export_current_policy(db, account.id, origins=origins)
    active = PolicyVersionService(db, str(account.id)).get_active_snapshot()
    if defaults_only:
        from preloop.api.endpoints.console_rules import may

        # Review checks the whole baseline, but editing defaults must not
        # resubmit every tool, workflow and server in the account.
        visible = may(db, current_user, "view_approvals")
        document = policy.model_dump(
            context="policy_export",
            mode="json",
            include={"version", "metadata", "defaults"},
            exclude=None if visible else {"defaults": {"default_approval_workflow"}},
            exclude_none=True,
        )
        return {
            "text": yaml.safe_dump(document, sort_keys=False, allow_unicode=True),
            "baseline": _baseline(policy, active),
            "can_view_routes": visible,
            "can_view_workflows": visible,
            "version": {"id": active.id, "version_number": active.version_number}
            if active
            else None,
        }
    # Keep ids out of the portable file. Duplicate routes in a legacy
    # export cannot be mapped unambiguously, so omit their links.
    routes = [(tool.source, tool.name) for tool in policy.tools or []]
    counts = Counter(routes)
    return {
        "text": export_policy_to_yaml(policy),
        "rule_ids": [
            [str(rule.id) for rule in origins.tools[key][1]]
            if counts[key] == 1 and key in origins.tools
            else []
            for key in routes
        ],
        "baseline": _baseline(policy, active),
        "data_revisions": {
            row["id"]: row["revision"]
            for row in _data_rows(
                policy.sensitive_data.model_dump(mode="json")
                if policy.sensitive_data
                else {}
            )
        },
        "version": _snapshot_to_metadata(active) if active else None,
    }


@router.get("/policies/history")
@require_permission("view_policies")
def history_directory(
    q: str = "",
    state: str = "",
    sort: str = "-name",
    item: str = "",
    count: bool = False,
    cursor: UUID | None = None,
    limit: int = Query(50, ge=1, le=50),
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Page metadata independently of version bodies and aggregates."""
    result = rule_panels.directory(
        db,
        account,
        "history",
        q=q,
        state=state,
        sort=sort,
        item=item,
        count=count,
        cursor=cursor,
        limit=limit,
    )
    if not count:
        result["items"] = [_snapshot_to_metadata(row) for row in result["items"]]
    return result


@router.get("/policies/access-directory")
@require_permission("view_policies")
def access_directory(
    q: str = "",
    state: str = "",
    sort: str = "name",
    item: str = "",
    count: bool = False,
    resource_type: str = "",
    resource_id: str = "",
    cursor: UUID | None = None,
    limit: int = Query(50, ge=1, le=50),
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Read local and applicable ancestor constraints only where enabled."""
    from preloop.plugins.base import get_plugin_manager

    if (
        get_plugin_manager().get_enabled_features()["features"].get("abac_rules")
        is not True
    ):
        raise HTTPException(404, "Access rules are unavailable.")
    return rule_panels.directory(
        db,
        account,
        "access",
        q=q,
        state=state,
        sort=sort,
        resource_type=resource_type,
        resource_id=resource_id,
        item=item,
        count=count,
        cursor=cursor,
        limit=limit,
    )


@router.post("/policies/access-preview")
@require_permission("manage_policies")
def preview_access_rule(
    draft: AccessRuleDefinition,
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Describe possible limits without promising an effective permission."""
    from preloop.plugins.base import get_plugin_manager

    if (
        get_plugin_manager().get_enabled_features()["features"].get("abac_rules")
        is not True
    ):
        raise HTTPException(404, "Access rules are unavailable.")
    try:
        context = rule_panels.access_context(db, account, draft)
    except ValueError as exc:
        raise HTTPException(422, "Choose a visible resource and subject.") from exc
    revision = _digest(
        [
            context,
            draft.model_dump(mode="json"),
            rule_panels.principal_scope(db, account.id),
        ]
    )
    return {
        "forbids": context["forbids"],
        "inherited": context["inherited"],
        "revision": revision,
    }


def _data_rows(block: dict[str, Any]) -> list[dict[str, Any]]:
    """Project rule scope without returning patterns, samples or conditions."""
    rows = []
    for group in ("rules", "reference_only"):
        for rule in block.get(group, []):
            scope = rule.get("scope", {})
            rows.append(
                {
                    "id": group + ":" + rule["id"],
                    "name": rule["id"],
                    "group": group,
                    "revision": _digest(rule),
                    "enabled": rule.get("enabled", True),
                    "state": rule.get("action", "reference"),
                    "types": rule.get("types") or [],
                    "classifiers": rule.get("classifiers") or [],
                    "targets": rule.get("on", ["tool.args", "tool.result"]),
                    "source": scope.get("agents", [])
                    + scope.get("tools", [])
                    + scope.get("servers", [])
                    + scope.get("exclude_servers", [])
                    + [
                        f"{item['server']} / {item['tool']}"
                        for item in scope.get("exclude_tools", [])
                    ],
                    "scope": scope,
                    "upstream": rule.get("redact_upstream", False),
                    **(
                        {"restore_to": rule["restore_to"]}
                        if rule.get("restore_to")
                        else {}
                    ),
                    "conditional": bool(rule.get("condition")),
                    "route": rule.get("approval_workflow"),
                    "workflow": rule.get("approval_workflow"),
                }
            )
    return rows


@router.get("/policies/sensitive-data/directory")
@require_permission("view_policies")
def data_directory(
    q: str = "",
    state: str = "",
    sort: str = "name",
    item: str = "",
    count: bool = False,
    cursor: str | None = None,
    limit: int = Query(50, ge=1, le=50),
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Page the single account policy block, keeping detector definitions private."""
    block = load_sensitive_data_config(db, account.id, strict=True).model_dump(
        mode="json"
    )
    rows = _data_rows(block)
    filtered = [
        row
        for row in rows
        if (not item or row["id"] == item)
        and (
            not state
            or state in row["targets"]
            or (
                state == "model" and any(t.startswith("model.") for t in row["targets"])
            )
        )
        and q.casefold()
        in " ".join(
            [
                row["name"],
                row["state"],
                *row["source"],
                *row["types"],
                *row["classifiers"],
            ]
        ).casefold()
    ]
    if count:
        return {"matched": len(filtered), "total": len(rows)}
    key = sort.removeprefix("-")
    if key not in {"name", "state", "types", "source"}:
        key = "name"
    filtered.sort(
        key=lambda r: (str(r[key]).casefold(), r["id"]), reverse=sort.startswith("-")
    )
    if cursor:
        start = next((i + 1 for i, r in enumerate(filtered) if r["id"] == cursor), None)
        if start is None:
            raise HTTPException(409, "The rules changed. Refresh this list.")
        filtered = filtered[start:]
    return {
        "items": filtered[:limit],
        "nextCursor": filtered[limit - 1]["id"] if len(filtered) > limit else None,
    }


class PrunePlan(BaseModel):
    """Retention choices, with explicit version numbers required to delete."""

    older_than_days: int = Field(90, ge=1, le=36500)
    keep_count: int = Field(10, ge=1)
    keep_tagged: bool = True
    expected: list[int] | None = None


@router.post("/policies/prune-plan")
@require_permission("manage_policies")
def preview_pruning(
    plan: PrunePlan,
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[int]:
    """Preview or prune exactly the versions the operator reviewed."""
    ensure_permission_in_oss(db, current_user, "manage_policies")
    try:
        versions = rule_panels.prune_plan(
            db,
            account.id,
            plan.older_than_days,
            plan.keep_count,
            plan.keep_tagged,
            plan.expected,
        )
    except ValueError as exc:
        raise HTTPException(409, "Versions changed. Preview again.") from exc
    if plan.expected is not None:
        db.commit()
        _audit_policy_change(
            db,
            current_user,
            "versions_pruned",
            lambda: {
                "new_value": {"deleted_count": len(versions), "versions": versions}
            },
        )
    return versions


def _changes(current: PolicyDocument, draft: PolicyDocument) -> list[dict[str, Any]]:
    """Return labels and selectors only. Raw diff values can contain secrets."""
    result = []
    diff = compute_policy_diff(current, draft, include_tool_removals=False)
    for change in sorted(diff.changes, key=lambda c: c.path):
        section = change.path.split("[")[0].removeprefix("$.")
        if section == "metadata":
            continue
        if section == "sensitive_data":
            old, new = change.old_value or {}, change.new_value or {}
            before = {r["id"]: r for r in _data_rows(old)}
            after = {r["id"]: r for r in _data_rows(new)}
            for key in sorted(before.keys() | after.keys()):
                if before.get(key) == after.get(key):
                    continue
                row = after.get(key) or before[key]
                result.append(
                    {
                        "section": section,
                        "name": row["name"],
                        "operation": "remove"
                        if key not in after
                        else "add"
                        if key not in before
                        else "modify",
                        "enabled": row["enabled"],
                        "types": row["types"] + row["classifiers"],
                        "route": row["workflow"],
                        "workflow": row["workflow"],
                        "targets": row["targets"],
                        "scope": row["scope"],
                        "effect": row["state"],
                        "upstream": row["upstream"],
                        **(
                            {"restore_to": row["restore_to"]}
                            if row.get("restore_to")
                            else {}
                        ),
                        "conditional": row["conditional"],
                    }
                )
            if old.get("detectors") != new.get("detectors"):
                result.append(
                    {"section": section, "operation": "modify", "name": "Detectors"}
                )
            continue
        if section == "resource_access":

            def requirements(entries: list[dict[str, Any]] | None) -> dict[str, Any]:
                return {
                    f"{entry['resource_type']} · {entry['resource_id']}": entry
                    for entry in entries or []
                }

            previous = requirements(change.old_value)
            proposed = requirements(change.new_value)
            for name in sorted(previous.keys() | proposed.keys()):
                if proposed.get(name) != previous.get(name):
                    result.append(
                        {
                            "name": name,
                            "section": section,
                            "operation": "remove"
                            if name not in proposed
                            else "modify"
                            if name in previous
                            else "add",
                            "subjects": proposed.get(name, {}).get("requirements"),
                        }
                    )
            continue
        value = change.new_value or change.old_value
        data = value if isinstance(value, dict) else {}
        result.append(
            {
                "section": section,
                "operation": change.operation,
                "name": data.get("name") or data.get("id") or section.replace("_", " "),
                "source": data.get("source"),
                "fields": sorted(
                    key
                    for key in data
                    if (change.old_value or {}).get(key)
                    != (change.new_value or {}).get(key)
                )
                if change.operation == "modify" and section != "access_rule_mode"
                else [],
                "effect": data.get("effect"),
                "subjects": data.get("subject_selector")
                or data.get("selected_account_ids"),
                "route": data.get("approval_workflow"),
                "workflow": data.get("approval_workflow"),
            }
        )
    return result


def _review_scope(
    db: Session,
    account: models.Account,
    user: models.User,
    draft: PolicyDocument,
    baseline: str | None,
    version_id: UUID | None,
    locked: bool,
) -> dict[str, Any]:
    """Recompute the live baseline and principal bindings before every write."""
    if locked:
        rule_panels.lock_review(db, account.id)
    current = export_current_policy(db, account.id)
    active = PolicyVersionService(db, str(account.id)).get_active_snapshot()
    actual = _baseline(current, active)
    # A section read guards the edit. The reviewed revision still binds
    # every policy section and principal before any write.
    if (
        baseline
        and baseline.startswith("data:")
        and draft.model_fields_set <= {"version", "metadata", "sensitive_data"}
    ):
        config = load_sensitive_data_config(db, account.id, strict=True)
        block = config.model_dump(
            mode="json", exclude_none=True, context="policy_export"
        )
        if baseline == "data:" + _digest(block):
            baseline = actual
    if baseline and actual != baseline:
        raise HTTPException(
            409, "The current policy changed. Refresh and compare again."
        )
    scope = rule_panels.principal_scope(db, account.id)
    changes = _changes(current, draft)
    routes = []
    if (
        any(change.get("targets") for change in changes)
        and user_holds_permission(db, user, "view_tools")
        and user_holds_permission(db, user, "view_mcp_servers")
    ):
        routes = rule_panels.visible_routes(db, user)
        for change in changes:
            if not any(
                t in ("tool.args", "tool.result") for t in change.get("targets", [])
            ):
                continue
            selector = SensitiveDataScope.model_validate(change["scope"])
            matched: list[str] = []
            excluded: list[str] = []
            for _, server, name in routes:
                group = (
                    matched
                    if selector.matches(
                        server_name=server,
                        tool_name=name,
                        managed_agent_id=selector.agents[0]
                        if selector.agents
                        else None,
                    )
                    else excluded
                )
                group.append(f"{server} / {name}")
            change["routes"] = {
                "matched": len(matched),
                "excluded": len(excluded),
                "examples": matched[:3],
                "exceptions": excluded[:2],
            }
    permissions = ["manage_policies"]
    if draft.approval_workflows:
        permissions.append("manage_approval_routes")
    if draft.tools or draft.tool_sets:
        permissions.append("manage_tools")
    if draft.mcp_servers:
        permissions.append("manage_mcp_servers")
    slugs = {s.slug for s in draft.tool_sets or []}
    bindings = {
        k: sum(slug in slugs for _, slug, _ in items)
        for k, items in scope.items()
        if k != "memberships"
    }
    return {
        "baseline": actual,
        "changes": changes,
        "requires": permissions,
        "principals": {
            key: len(rows) for key, rows in scope.items() if key != "memberships"
        },
        "bindings": bindings,
        "revision": _digest(
            [
                account.id,
                user.id,
                actual,
                version_id,
                scope,
                routes,
                draft.model_dump(mode="json"),
            ]
        ),
    }


async def _review_draft(
    db: Session,
    account: models.Account,
    user: models.User,
    file: UploadFile | None,
    version_id: UUID | None,
    baseline: str | None,
    locked: bool = False,
) -> dict[str, Any]:
    """Use existing validation and snapshot readers, returning safe diagnostics."""
    if version_id and not file:
        snapshot = await run_db_off_loop(
            lambda: PolicyVersionService(db, str(account.id)).get_snapshot(version_id)
        )
        if not snapshot:
            raise HTTPException(404, "That version is no longer available.")
        try:
            draft = PolicyDocument.model_validate(snapshot.snapshot_data)
        except ValueError as exc:
            raise HTTPException(422, "This version has unsupported settings.") from exc
    elif file and not version_id:
        raw = await file.read()
        await file.seek(0)
        validation = await validate_policy(
            file=file,
            check_server_references=True,
            account=account,
            current_user=user,
            db=db,
        )
        if not validation.is_valid:
            error = validation.errors[0]
            line = re.search(r"line [0-9]+", error.message)
            field = error.path.split(".")[1:2]
            where = (
                line.group()
                if line
                else field[0]
                if field and field[0] in PolicyDocument.model_fields
                else "the file"
            )
            raise HTTPException(
                422, f"Check {where}. Correct the syntax, field types and references."
            )
        try:
            data = await run_db_off_loop(lambda: load_policy_yaml(raw))
            draft = PolicyDocument.model_validate(data)
        except (ValueError, yaml.YAMLError) as exc:
            raise HTTPException(422, "Check the file syntax and fields.") from exc
        sections = set(PolicyDocument.model_fields)
        # A section may use its published name, for example approval_routes.
        sections |= {ROUTE_FIELDS[name] for name in sections & ROUTE_FIELDS.keys()}
        if not isinstance(data, dict) or set(data) - sections:
            # Point to unsupported keys without echoing any user-provided text.
            root = await run_db_off_loop(
                lambda: yaml.compose(raw, Loader=yaml.SafeLoader)
            )
            lines = (
                [
                    str(key.start_mark.line + 1)
                    for key, _ in root.value
                    if key.value not in sections
                ]
                if isinstance(root, yaml.MappingNode)
                else []
            )
            location = (
                (" on line " if len(lines) == 1 else " on lines ") + ", ".join(lines)
                if lines
                else ""
            )
            raise HTTPException(
                422,
                f"Remove unsupported top-level sections{location}. Extension overlays use another format.",
            )
        await file.seek(0)
    else:
        raise HTTPException(422, "Choose one file or stored version.")
    review = await run_db_off_loop(
        lambda: _review_scope(db, account, user, draft, baseline, version_id, locked)
    )
    review["warnings"] = (
        await run_db_off_loop(
            lambda: restore_warnings(db, str(account.id), draft.sensitive_data)
        )
        if version_id
        else validation.warnings
    )
    return review


@router.post("/policies/review")
@require_permission("view_policies")
def review_policy(
    file: Annotated[UploadFile | None, File()] = None,
    version_id: Annotated[UUID | None, Form()] = None,
    baseline: Annotated[str | None, Form()] = None,
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Validate a local draft or review a stored version without writing."""
    result: dict[str, Any] = run_async(
        _review_draft(db, account, current_user, file, version_id, baseline)
    )
    return result


@require_permission("manage_tools")
async def _require_tools(*, current_user: models.User, db: Session) -> None:
    """Enforce tool rights in both editions."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_tools")
    )


@require_permission("manage_mcp_servers")
async def _require_servers(*, current_user: models.User, db: Session) -> None:
    """Enforce server rights in both editions."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_mcp_servers")
    )


@router.post("/policies/apply-reviewed")
@require_permission("manage_policies")
def apply_reviewed(
    expected_revision: Annotated[str, Form()],
    file: Annotated[UploadFile | None, File()] = None,
    version_id: Annotated[UUID | None, Form()] = None,
    account: models.Account = Depends(get_account_for_user),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Verify the exact reviewed impact before delegating to upload or restore."""
    with handle_policy_contention():
        result: dict[str, Any] = run_async(
            _apply_reviewed(
                db, account, current_user, file, version_id, expected_revision
            )
        )
        return result


async def _apply_reviewed(
    db: Session,
    account: models.Account,
    current_user: models.User,
    file: UploadFile | None,
    version_id: UUID | None,
    expected_revision: str,
) -> dict[str, Any]:
    """Reuse the upload and restore checks inside the account write lock."""
    review = await _review_draft(
        db, account, current_user, file, version_id, None, True
    )
    if review["revision"] != expected_revision:
        raise HTTPException(
            409, "The file, rules or affected people changed. Compare again."
        )
    for permission, check in (
        ("manage_approval_routes", _require_timeout_workflow_permission),
        ("manage_tools", _require_tools),
        ("manage_mcp_servers", _require_servers),
    ):
        if permission in review["requires"]:
            await check(current_user=current_user, db=db)
    try:
        if version_id:
            restored = await rollback_to_version(
                version_id=version_id,
                request=RollbackRequest(preview_only=False),
                account=account,
                current_user=current_user,
                db=db,
            )
            if not restored.success:
                raise HTTPException(422, "Could not restore this version.")
            return {"version_id": version_id, "warning_messages": review["warnings"]}
        assert file
        result = await upload_policy(
            file=file,
            dry_run=False,
            resolve_env=False,
            prune=False,
            skip_missing_servers=False,
            account=account,
            current_user=current_user,
            db=db,
        )
        return {
            "version": result.policy_version,
            "warnings": len(result.warnings),
            "warning_messages": result.warnings,
        }
    except HTTPException as exc:
        if exc.status_code in (400, 422):
            raise HTTPException(
                422, "Could not apply this policy. Check the rules and references."
            ) from exc
        raise


@router.get(
    "/policies/versions",
    response_model=PolicyVersionListResponse,
    summary="List policy versions",
    description="List all policy versions for the account with optional pagination.",
)
@require_permission("view_policies")
def list_policy_versions(
    limit: int = Query(
        100, ge=1, le=1000, description="Maximum number of versions to return"
    ),
    offset: int = Query(0, ge=0, description="Number of versions to skip"),
    include_snapshots: bool = Query(False, description="Include full snapshot data"),
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PolicyVersionListResponse:
    """List all policy versions for the account.

    Args:
        limit: Maximum number of versions to return.
        offset: Number of versions to skip.
        include_snapshots: Whether to include full snapshot data.
        account: Current user's account.
        db: Database session.

    Returns:
        List of policy versions with metadata.
    """
    service = PolicyVersionService(db, str(account.id))
    snapshots = service.list_snapshots(
        limit=limit,
        offset=offset,
        include_snapshots=include_snapshots,
    )

    # Get total count
    from preloop.models.crud.policy_snapshot import crud_policy_snapshot

    total = crud_policy_snapshot.count_by_account(db, str(account.id))

    versions = [_snapshot_to_metadata(s) for s in snapshots]

    return PolicyVersionListResponse(versions=versions, total=total)


@router.get(
    "/policies/versions/{version_id}",
    response_model=PolicyVersionFull,
    summary="Get a specific policy version",
    description="Get a specific policy version with full snapshot data.",
)
@require_permission("view_policies")
def get_policy_version(
    version_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PolicyVersionFull:
    """Get a specific policy version with full snapshot data.

    Args:
        version_id: The ID of the version to retrieve.
        account: Current user's account.
        db: Database session.

    Returns:
        Complete policy version with snapshot data.

    Raises:
        HTTPException: If version not found.
    """
    service = PolicyVersionService(db, str(account.id))
    snapshot = service.get_snapshot(version_id)

    if not snapshot:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Policy version not found",
        )

    return _snapshot_to_full(snapshot)


@router.post(
    "/policies/versions",
    response_model=PolicyVersionFull,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new policy version",
    description="Create a snapshot of the current policy state.",
)
@require_permission("manage_policies")
async def create_policy_version(
    request: CreateVersionRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PolicyVersionFull:
    """Create a new policy version snapshot.

    Takes a snapshot of the current MCP servers, approval routes,
    tool configurations, and defaults.

    Args:
        request: The version creation request with description and optional tag.
        account: Current user's account.
        user: Current user.
        db: Database session.

    Returns:
        The created policy version.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_policies")
    )
    service = PolicyVersionService(db, str(account.id))
    snapshot = service.create_snapshot(
        description=request.description,
        tag=request.tag,
        user_id=current_user.id,
        set_active=True,
    )

    db.commit()

    logger.info(
        f"Created policy version v{snapshot.version_number} for account {account.id}"
    )

    return _snapshot_to_full(snapshot)


@router.put(
    "/policies/versions/{version_id}/tag",
    response_model=PolicyVersionMetadata,
    summary="Add or update tag on a version",
    description="Add or update the tag on a policy version.",
)
@require_permission("manage_policies")
async def update_version_tag(
    version_id: UUID,
    request: UpdateTagRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PolicyVersionMetadata:
    """Add or update the tag on a policy version.

    Tags are unique per account - if the tag is already used on another
    version, it will be moved to this version.

    Args:
        version_id: The ID of the version to update.
        request: The tag update request.
        account: Current user's account.
        db: Database session.

    Returns:
        Updated policy version metadata.

    Raises:
        HTTPException: If version not found.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_policies")
    )
    service = PolicyVersionService(db, str(account.id))
    snapshot, error = service.update_tag(version_id, request.tag)

    if error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=error,
        )

    db.commit()

    logger.info(
        f"Updated tag to '{request.tag}' on version {version_id} for account {account.id}"
    )

    return _snapshot_to_metadata(snapshot)


@router.delete(
    "/policies/versions/{version_id}/tag",
    response_model=PolicyVersionMetadata,
    summary="Remove tag from a version",
    description="Remove the tag from a policy version.",
)
@require_permission("manage_policies")
async def remove_version_tag(
    version_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PolicyVersionMetadata:
    """Remove the tag from a policy version.

    Args:
        version_id: The ID of the version to update.
        account: Current user's account.
        db: Database session.

    Returns:
        Updated policy version metadata.

    Raises:
        HTTPException: If version not found.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_policies")
    )
    service = PolicyVersionService(db, str(account.id))
    snapshot, error = service.remove_tag(version_id)

    if error:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=error,
        )

    db.commit()

    logger.info(f"Removed tag from version {version_id} for account {account.id}")

    return _snapshot_to_metadata(snapshot)


@require_permission("manage_approval_routes")
async def _require_timeout_workflow_permission(
    *, current_user: User, db: Session
) -> None:
    """Apply the workflow write permission to policy-as-code changes."""
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_approval_routes")
    )


@router.post(
    "/policies/versions/{version_id}/rollback",
    response_model=RollbackResponse,
    summary="Rollback to a previous version",
    description="Apply a previous policy version to restore that configuration.",
)
@require_permission("manage_policies")
async def rollback_to_version(
    version_id: UUID,
    request: RollbackRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RollbackResponse:
    """Rollback to a previous policy version.

    This endpoint applies the snapshot from a previous version, restoring
    MCP servers, approval routes, and tool configurations to that state.

    If preview_only is True, returns the diff without making changes.

    Args:
        version_id: The ID of the version to rollback to.
        request: The rollback request with preview_only flag.
        account: Current user's account.
        db: Database session.

    Returns:
        RollbackResponse with diff and success status.

    Raises:
        HTTPException: If version not found.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_policies")
    )
    service = PolicyVersionService(db, str(account.id))
    snapshot_for_rollback = service.get_snapshot(version_id)
    if not request.preview_only and snapshot_for_rollback is not None:
        workflows = snapshot_for_rollback.snapshot_data.get("approval_workflows") or []
        if any(_UNANSWERED_FIELDS & set(workflow) for workflow in workflows):
            await _require_timeout_workflow_permission(current_user=current_user, db=db)
    diff, success, error = service.rollback_to_snapshot(
        version_id,
        preview_only=request.preview_only,
        actor_id=current_user.id,
    )

    if error and not diff:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=error,
        )

    if not request.preview_only and success:
        db.commit()

        def _rollback_payload() -> Dict[str, Any]:
            snapshot = service.get_snapshot(version_id)
            return {
                "new_value": {
                    **(
                        _snapshot_audit_ref(snapshot) or {"version_id": str(version_id)}
                    ),
                    "diff": diff.model_dump(mode="json") if diff else None,
                }
            }

        _audit_policy_change(db, current_user, "rolled_back", _rollback_payload)
        logger.info(f"Rolled back to version {version_id} for account {account.id}")

    return RollbackResponse(success=success, diff=diff, error=error)


@router.delete(
    "/policies/versions/{version_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a policy version",
    description="Delete a policy version. Cannot delete the active version.",
)
@require_permission("manage_policies")
async def delete_policy_version(
    version_id: UUID,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Delete a policy version.

    Cannot delete the currently active version.

    Args:
        version_id: The ID of the version to delete.
        account: Current user's account.
        db: Database session.

    Raises:
        HTTPException: If version not found or is active.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_policies")
    )
    service = PolicyVersionService(db, str(account.id))
    try:
        deleted_ref = _snapshot_audit_ref(service.get_snapshot(version_id))
    except Exception:
        logger.warning("Failed to read policy version for audit")
        deleted_ref = {"version_id": str(version_id)}
    success, error = service.delete_snapshot(version_id)

    if not success:
        if "not found" in error.lower():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=error,
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=error,
            )

    db.commit()
    _audit_policy_change(
        db, current_user, "version_deleted", lambda: {"old_value": deleted_ref}
    )

    logger.info(f"Deleted version {version_id} for account {account.id}")


@router.post(
    "/policies/versions/prune",
    response_model=PruneResponse,
    summary="Prune old policy versions",
    description="Delete old unused policy versions based on age and count criteria.",
)
@require_permission("manage_policies")
async def prune_policy_versions(
    request: PruneRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> PruneResponse:
    """Delete old unused policy versions.

    Deletes versions that are:
    - Older than older_than_days
    - Not the active version
    - Not tagged (if keep_tagged is True)
    - Beyond the keep_count most recent versions

    Args:
        request: The prune request with criteria.
        account: Current user's account.
        db: Database session.

    Returns:
        PruneResponse with count of deleted versions.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "manage_policies")
    )
    service = PolicyVersionService(db, str(account.id))
    deleted_count = service.prune_snapshots(
        older_than_days=request.older_than_days,
        keep_tagged=request.keep_tagged,
        keep_count=request.keep_count,
    )

    db.commit()
    if deleted_count:
        _audit_policy_change(
            db,
            current_user,
            "versions_pruned",
            lambda: {
                "new_value": {
                    "deleted_count": deleted_count,
                    "older_than_days": request.older_than_days,
                    "keep_tagged": request.keep_tagged,
                    "keep_count": request.keep_count,
                }
            },
        )

    logger.info(f"Pruned {deleted_count} versions for account {account.id}")

    return PruneResponse(deleted_count=deleted_count)


# ============================================================================
# Policy Generation Endpoints
# ============================================================================


class GeneratePolicyRequest(BaseModel):
    """Request to generate a policy from a natural-language prompt."""

    prompt: str = Field(
        ..., description="Natural-language description of the desired policy"
    )
    include_current_config: bool = Field(
        True,
        description=(
            "Include the account's current MCP servers and tools as context "
            "for the LLM (recommended for more accurate generation)"
        ),
    )
    scope_mcp_server_name: Optional[str] = Field(
        None,
        description=(
            "When set, starter-policy generation scopes LLM context and "
            "raw model output to this MCP server. The merge still restores "
            "all current tools so the diff preview only shows this "
            "server's changes. Older clients that omit the field fall "
            "back to matching the prompt text."
        ),
    )
    scope_tool_name: Optional[str] = Field(
        None,
        description=(
            "With scope_mcp_server_name: the request is about this tool "
            "(the name agents see). Only this tool is sent as context."
        ),
    )


class GeneratePolicyFromAuditRequest(BaseModel):
    """Request to generate a policy from audit-log patterns."""

    start_date: Optional[str] = Field(
        None, description="Only consider logs after this ISO date (e.g. 2026-01-01)"
    )
    end_date: Optional[str] = Field(
        None, description="Only consider logs before this ISO date"
    )
    audit_logs_json: Optional[str] = Field(
        None,
        description=(
            "Raw JSON dump of audit logs to analyse instead of querying "
            "the database. Must be a JSON array of log entries."
        ),
    )


class PolicyRuleChange(RouteFields):
    """One rule of a tool a proposal adds or edits."""

    expression: str
    action: str
    approval_workflow: Optional[str] = None
    new: bool = Field(..., description="True when the current policy lacks it")
    summary: str = Field(..., description="The rule in plain words")


class PolicyToolChange(BaseModel):
    """A tool a proposal adds or edits, in plain words."""

    server: Optional[str] = Field(None, description="MCP server name")
    server_label: str = Field(..., description="Server name a person reads")
    tool: str = Field(..., description="Tool name agents see")
    sentences: List[str] = Field(
        default_factory=list, description="What changes, in plain words"
    )
    rules: List[PolicyRuleChange] = Field(default_factory=list)


class PolicyExampleCheck(BaseModel):
    """One example call evaluated against the current and proposed rules."""

    label: str = Field(..., description="The call in plain words")
    before: str = Field(..., description="Action under the current rules")
    outcome: str = Field(..., description="Action under the proposed rules")
    outcome_text: str = Field(..., description="The outcome in plain words")
    expected: str = Field(..., description="Action the request asks for")
    ok: bool = Field(..., description="True when outcome equals expected")


class PolicyToolMatch(BaseModel):
    """One preview outcome, or unmatched when no explicit rule covers the tool."""

    server: str
    tool: str
    action: str
    enabled: bool = True
    shadowed: bool = False
    conditional: bool = False
    write_warning: str | None = None
    allow_warning: str | None = None


class PolicyDraft(BaseModel):
    """A policy and its review before saving."""

    yaml: str = Field(..., description="Generated policy YAML")
    warnings: List[str] = Field(
        default_factory=list, description="Non-fatal warnings from validation"
    )
    tool_matches: list[PolicyToolMatch] = Field(default_factory=list)
    deviations: list[str] = Field(default_factory=list)
    changes: List[PolicyToolChange] = Field(
        default_factory=list,
        description="MCP tools the proposal adds or edits, in plain words",
    )
    checks: List[PolicyExampleCheck] = Field(
        default_factory=list,
        description=(
            "Example calls evaluated against the proposed rules with the "
            "policy evaluator, before the proposal was returned"
        ),
    )
    already: Optional[List[str]] = Field(
        None,
        description=(
            "Set when the proposal changes nothing: the existing rules that "
            "already do what was asked, in plain words"
        ),
    )
    unchanged_elsewhere: bool = Field(
        False,
        description=(
            "True when a comparison with the current policy confirmed that "
            "nothing outside ``changes`` differs"
        ),
    )
    repairs: List[str] = Field(
        default_factory=list,
        description="Unrelated rules the model rewrote that were put back",
    )


class GeneratePolicyResponse(PolicyDraft):
    """Generated draft and optional alternative for explicit tool decisions."""

    requested_draft: PolicyDraft | None = None


@router.post(
    "/policies/generate",
    response_model=GeneratePolicyResponse,
    summary="Generate a policy from a description",
    description=(
        "Use an AI model to generate a valid Preloop policy YAML from a "
        "natural-language description. Requires at least one AI model "
        "configured on the account."
    ),
)
@require_permission("view_policies")
async def generate_policy(
    request: GeneratePolicyRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> GeneratePolicyResponse:
    """Generate a policy YAML from a natural-language description.

    The endpoint picks the account's default AI model (or the most recently
    added one) and asks it to produce a valid policy YAML matching the
    Preloop schema.  The generated YAML is validated before being returned.

    Args:
        request: The generation request containing the prompt.
        account: Current user's account.
        db: Database session.

    Returns:
        GeneratePolicyResponse with the YAML and any warnings.

    Raises:
        HTTPException: If no AI model is configured or generation fails.
    """
    from preloop.services.policy_generation import (
        PolicyGenerationError,
        PolicyGenerationService,
        PolicyNotExpressibleError,
        PolicyReferenceError,
    )

    import asyncio

    try:
        service = PolicyGenerationService(db, str(account.id))
        # Database reads stay on the request's thread (sessions are not
        # thread-safe); only the model call runs in a worker thread.
        plan = service.plan_prompt(
            request.prompt,
            include_current_config=request.include_current_config,
            scope_mcp_server_name=request.scope_mcp_server_name,
            scope_tool_name=request.scope_tool_name,
        )
        answer = await asyncio.to_thread(service.run_prompt, plan)
        result = service.finish_prompt(plan, answer)
    except PolicyReferenceError as exc:
        logger.warning(
            "Policy generation named unknown references for account %s: %d",
            account.id,
            len(exc.problems),
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "unknown_references",
                "message": (
                    "Part of the request cannot be checked by a rule, so "
                    "nothing was suggested."
                    if isinstance(exc, PolicyNotExpressibleError)
                    else "The suggestion named tools or arguments your "
                    "account does not have, so it was not shown."
                ),
                "problems": [p.as_dict() for p in exc.problems],
            },
        )
    except PolicyGenerationError as exc:
        logger.warning(
            "Policy generation failed for account %s: %s",
            account.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    logger.info("Generated policy from prompt for account %s", account.id)
    return GeneratePolicyResponse(**result)


@router.post(
    "/policies/generate-from-audit",
    response_model=GeneratePolicyResponse,
    summary="Generate a policy from audit-log patterns",
    description=(
        "Analyse historical MCP tool-call audit logs and generate a policy "
        "that allows observed-normal calls and requires approval for "
        "outliers. Requires at least one AI model configured on the account."
    ),
)
@require_permission("view_policies")
async def generate_policy_from_audit(
    request: GeneratePolicyFromAuditRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> GeneratePolicyResponse:
    """Generate a policy from audit-log tool-call patterns.

    Args:
        request: The generation request with optional date range or raw logs.
        account: Current user's account.
        db: Database session.

    Returns:
        GeneratePolicyResponse with the YAML and any warnings.

    Raises:
        HTTPException: If no AI model is configured, no logs found, or
            generation fails.
    """
    from datetime import datetime as dt

    from preloop.services.policy_generation import (
        PolicyGenerationError,
        PolicyGenerationService,
        PolicyNotExpressibleError,
        PolicyReferenceError,
    )

    start = None
    end = None
    if request.start_date:
        try:
            start = dt.fromisoformat(request.start_date)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid start_date format: {request.start_date}",
            )
    if request.end_date:
        try:
            end = dt.fromisoformat(request.end_date)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid end_date format: {request.end_date}",
            )

    import asyncio

    try:
        service = PolicyGenerationService(db, str(account.id))

        # Do all DB reads on the main thread (Session is not thread-safe).
        model = service._resolve_model()

        if request.audit_logs_json:
            summary = service._summarise_external_logs(request.audit_logs_json)
        else:
            summary = service._summarise_account_logs(start, end)

        if not summary:
            raise PolicyGenerationError(
                "No tool-call audit logs found for the specified criteria. "
                "Run some MCP tool calls first, then retry."
            )

        import json

        schema_json = json.dumps(policy_schema(), indent=2)
        from preloop.services.policy_references import render_inventory_block

        inventory = service.inventory()
        current = service._current_policy()
        context_block = service._build_context_block() + render_inventory_block(
            inventory
        )
        system_prompt = service._build_audit_system_prompt(schema_json, context_block)
        check = service.reference_checker(inventory, current)

        # Only the LLM call runs in a worker thread.
        yaml_output = await asyncio.to_thread(
            service._call_llm, model, system_prompt, summary, check
        )
        # The audit summary asks to remove nothing, so put back everything
        # configured that the model left out.
        yaml_output = service._merge_preserving_unrelated(yaml_output, "")
        warnings = service._validate_output(yaml_output)
        check(yaml_output)
        result = {
            "yaml": yaml_output,
            "warnings": warnings,
            "changes": service.describe(yaml_output, inventory, current),
            "tool_matches": service.tool_matches(yaml_output, inventory, current, ""),
        }
    except PolicyReferenceError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "unknown_references",
                "message": (
                    "Part of the request cannot be checked by a rule, so "
                    "nothing was suggested."
                    if isinstance(exc, PolicyNotExpressibleError)
                    else "The suggestion named tools or arguments your "
                    "account does not have, so it was not shown."
                ),
                "problems": [p.as_dict() for p in exc.problems],
            },
        )
    except PolicyGenerationError as exc:
        logger.warning(
            "Audit-based policy generation failed for account %s: %s",
            account.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    logger.info("Generated policy from audit logs for account %s", account.id)
    return GeneratePolicyResponse.model_validate(result)
