"""One owner-confirmed, account-locked cleanup of a flow execution."""

import hashlib
import hmac
import time
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, literal_column, or_, select, update
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud.flow_visibility import ordinary_flow
from preloop.models.crud import (
    crud_audit_log,
    crud_flow_execution,
    crud_gateway_call_body,
)
from preloop.models.crud.history_policy import lock_account_for_retention


class BlockedError(Exception):
    """The selected execution cannot safely be cleaned."""


class StaleError(Exception):
    """The owner needs to inspect a new preview."""


def cleanup(
    db: Session, actor: models.User, execution_id: UUID, confirmation: str | None
) -> dict[str, Any]:
    """Inventory an execution or apply an unchanged inventory inside the same transaction."""
    if (
        not isinstance(actor, models.User)
        or not actor.is_active
        or not getattr(actor, "_auth_session_digest", None)
        or getattr(actor, "_auth_api_key", None) is not None
        or getattr(actor, "_auth_bound_channel_action", None)
    ):
        raise PermissionError
    aid = actor.account_id
    account = lock_account_for_retention(db, account_id=aid, skip_locked=False)
    if not account or not account.is_active or account.primary_user_id != actor.id:
        raise PermissionError

    e = models.FlowExecution
    p = models.PlatformReviewPublication
    run = db.execute(
        select(
            e.status, e.end_time, e.legal_hold, e.evidence_receipt, e.ci_review_binding
        )
        .join(models.Flow, models.Flow.id == e.flow_id)
        .where(e.id == execution_id, ordinary_flow(), models.Flow.account_id == aid)
        .with_for_update(of=e)
    ).one_or_none()
    if run is None:
        raise LookupError
    publication = db.execute(
        select(p)
        .where(p.execution_id == execution_id, p.account_id == aid)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    # The binding predates the publisher's first claim. A missing row on
    # a bound review must never look like an ordinary execution.
    if publication is None and run.ci_review_binding is not None:
        raise BlockedError("Review publication has not been finalized")
    if publication is not None and (
        publication.retryable
        or publication.state not in {"posted", "status_only", "skipped", "failed"}
    ):
        raise BlockedError(
            "Requires a final native review publication record without pending retries"
        )
    if (
        run.status not in crud_flow_execution.TERMINAL_EXECUTION_STATUSES
        or not run.end_time
    ):
        raise BlockedError("Execution is not finished")
    if (run.evidence_receipt or {}).get("owner_cleanup"):
        raise BlockedError("Already cleaned")
    if run.legal_hold or (run.evidence_receipt or {}).get("legal_hold"):
        raise BlockedError("Execution under legal hold")

    return _clean_inventory(db, actor, execution_id, confirmation, publication)


def _clean_inventory(
    db: Session,
    actor: models.User,
    execution_id: UUID,
    confirmation: str | None,
    publication: models.PlatformReviewPublication | None,
) -> dict[str, Any]:
    """Lock scoped rows and bind the preview to PostgreSQL row versions."""
    aid = actor.account_id
    e = models.FlowExecution
    session = models.RuntimeSession
    activity = models.RuntimeSessionActivity
    outcome = models.OutcomeEvent
    usage = models.ApiUsage
    artifact = models.RuntimeSessionArtifact
    pack = models.FlowArtifact
    gateway = models.GatewayUsageSearchDocument
    search = models.SessionSearchDocument
    digest = models.GovernanceSessionDigest
    log = models.FlowExecutionLog
    body = models.GatewayCallBody
    owned = (
        session.account_id == aid,
        session.session_source_type == "flow_execution",
        session.session_source_id == str(execution_id),
    )
    sessions = select(session.id).where(*owned)
    calls = (
        usage.account_id == aid,
        or_(
            usage.flow_execution_id == execution_id,
            usage.runtime_session_id.in_(sessions),
        ),
    )
    # Account and execution locks serialize hold placement and new FK references.
    # Lock parent rows before dependents. Never return payloads to the caller.
    targets: dict[str, tuple[Any, tuple[Any, ...]]] = {
        "execution": (e, (e.id == execution_id,)),
        "sessions": (session, owned),
        "usage": (usage, calls),
        "outcomes": (
            outcome,
            (
                outcome.account_id == aid,
                or_(
                    outcome.flow_execution_id == execution_id,
                    outcome.runtime_session_id.in_(sessions),
                ),
            ),
        ),
        "logs": (log, (log.execution_id == execution_id,)),
        "gateway_bodies": (
            body,
            (
                body.account_id == aid,
                or_(
                    body.flow_execution_id == execution_id,
                    body.runtime_session_id.in_(sessions),
                ),
            ),
        ),
        "artifacts": (
            pack,
            (pack.account_id == aid, pack.execution_id == execution_id),
        ),
        "gateway_index": (
            gateway,
            (gateway.api_usage_id.in_(select(usage.id).where(*calls)),),
        ),
    }
    for name, model in (
        ("activities", activity),
        ("session_artifacts", artifact),
        ("session_index", search),
        ("digests", digest),
    ):
        targets[name] = (
            model,
            (model.account_id == aid, model.runtime_session_id.in_(sessions)),
        )
    fingerprint = hashlib.sha256(
        f"execution-cleanup-v1:{aid}:{actor.id}:{execution_id}".encode()
    )
    if publication is not None:
        fingerprint.update(f":{publication.id}:{publication.state}".encode())
    counts: dict[str, int] = {}
    sizes: dict[str, int] = {}
    for name, (model, filters) in targets.items():
        size = sum(
            func.coalesce(func.pg_column_size(c), 0) for c in model.__table__.columns
        )
        columns = [model.id, literal_column("xmin::text"), size]
        if hasattr(model, "legal_hold"):
            columns.append(model.legal_hold)
        if model is pack:
            columns.append(pack.lease_until > func.now())
        counts[name] = sizes[name] = 0
        fingerprint.update(name.encode())
        stmt = select(*columns).where(*filters).order_by(model.id).with_for_update()
        for row in db.execute(stmt):
            if len(row) > 3 and row[3]:
                raise BlockedError("Related record under legal hold")
            if model is pack and row[4]:
                raise BlockedError("Artifact has an active recovery lease")
            counts[name] += 1
            sizes[name] += row[2]
            fingerprint.update(f"{row[0]}:{row[1]}:{row[2]};".encode())

    for m in (activity, usage, outcome):
        if db.scalar(
            select(m.id)
            .where(
                m.account_id == aid,
                or_(
                    (m.flow_execution_id == execution_id)
                    & m.runtime_session_id.is_not(None)
                    & m.runtime_session_id.not_in(sessions),
                    m.runtime_session_id.in_(sessions)
                    & (m.flow_execution_id != execution_id),
                ),
            )
            .limit(1)
        ):
            raise BlockedError("Shared runtime session requires separate review")
    now = int(time.time())

    def sign(stamp: int) -> str:
        body = f"{stamp}:{fingerprint.hexdigest()}".encode()
        return (
            f"{stamp}."
            + hmac.digest(settings.security.secret_key.encode(), body, "sha256").hex()
        )

    receipt = {
        "execution_id": str(execution_id),
        "publication": publication.state if publication is not None else None,
        "counts": counts,
        "stored_column_bytes": sizes,
        "remove": [
            "resolved prompt, result, execution logs, tool logs and summaries",
            "workspace and CLI snapshots, evidence and artifact payloads",
            "session summaries, activity details, digests and search documents",
            "gateway payloads and search documents",
            "outcome event summaries copied from activity or execution",
        ],
        "retained": [
            "external effects, including published reviews and statuses",
            "publication records where applicable",
            "execution, trigger event and routing metadata",
            "separate approvals, governance findings, other executions and exports",
            "usage and audit history",
            "artifact manifests",
            "tool definitions and system prompts that other calls sent too",
            "supervisor session outcomes (summary and question)",
            "agent control commands (body and envelope)",
            "session replay and optimization payloads",
            "outcome identifiers, subjects and deduplication keys",
            "backups until expiry",
        ],
    }
    if confirmation is None:
        return {
            **receipt,
            "applied": False,
            "confirmation": sign(now),
            "expires_at": now + 600,
        }
    stamp = int(confirmation.split(".")[0])
    if not 0 <= now - stamp <= 600 or not hmac.compare_digest(
        sign(stamp), confirmation
    ):
        raise StaleError

    shared = crud_gateway_call_body.context_ids(db, *targets["gateway_bodies"][1])
    _remove_content(db, targets, counts)
    if shared:
        crud_gateway_call_body.prune_contexts(db, ids=shared)
    audit = crud_audit_log.log_action(
        db,
        account_id=aid,
        user_id=actor.id,
        action="execution_content_cleaned",
        resource_type="flow_execution",
        resource_id=str(execution_id),
        status="success",
        details=receipt,
        commit=False,
    )
    return {**receipt, "applied": True, "receipt_id": str(audit.id)}


def _remove_content(
    db: Session, targets: dict[str, tuple[Any, tuple[Any, ...]]], counts: dict[str, int]
) -> None:
    """Remove selected content without deleting the publication or financial rows."""
    usage = models.ApiUsage
    # Keep financial attribution, request identifiers and deduplication keys.
    safe_keys = (
        "funding",
        "purpose",
        "usage_details",
        "rate_limit",
        "import_fingerprint",
        "client_request_id",
        "otlp_request_id",
        "otlp_client_request_id",
        "reconciled",
        "endpoint_kind",
        "gateway_provider",
    )
    safe_usage = func.jsonb_strip_nulls(
        func.jsonb_build_object(
            *[item for k in safe_keys for item in (k, usage.meta_data[k])]
        )
    )
    fields = {
        "execution": dict(
            resolved_input_prompt=None,
            model_output_summary=None,
            actions_taken_summary=None,
            mcp_usage_logs=None,
            result=None,
            result_schema_validation=None,
            execution_logs=None,
            error_message=None,
            workspace_snapshot=None,
            evidence_archive=None,
            cli_session=None,
            evidence_receipt={
                "status": "expired",
                "error": "owner_cleanup",
                "owner_cleanup": True,
                "legal_hold": False,
            },
        ),
        "sessions": dict(title=None, summary=None, summary_failure_reason=None),
        "activities": dict(summary=None, metadata_=None, metadata_bytes=0),
        "usage": dict(meta_data=safe_usage),
        "outcomes": dict(summary=None),
        "artifacts": dict(ciphertext=None, availability="expired"),
        "session_artifacts": dict(ciphertext=None, availability="expired"),
    }
    for name, (model, filters) in reversed(targets.items()):
        statement = (
            update(model).values(**fields[name]) if name in fields else delete(model)
        )
        result = db.execute(
            statement.where(*filters).execution_options(synchronize_session=False)
        )
        if result.rowcount != counts[name]:
            raise StaleError
