"""Scoped commitments and retention aggregates. No persisted download bytes."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_audit_log


def stage(db: Session, job: models.EvidenceJob) -> None:
    """Commit a signed review and its creation event together."""
    db.execute(
        delete(models.EvidenceJob).where(
            models.EvidenceJob.expires_at <= datetime.now(UTC)
        )
    )
    db.add(job)
    _audit(db, job, "evidence_export_created")
    db.commit()


def lock(
    db: Session, user: models.User, operator: UUID | None, job_id: UUID
) -> models.EvidenceJob | None:
    """Serialize claims and cancellation under the effective and actual identity."""
    job = models.EvidenceJob
    return db.scalar(
        select(job)
        .where(
            job.id == job_id,
            job.account_id == user.account_id,
            job.user_id == user.id,
            job.operator_id == operator,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _audit(db: Session, job: models.EvidenceJob, action: str) -> None:
    crud_audit_log.log_action(
        db,
        account_id=job.account_id,
        user_id=job.user_id,
        action=action,
        resource_type="evidence_job",
        resource_id=str(job.id),
        status="success",
        details={"manifest_sha256": job.digest, "scope": job.selection["scope"]},
        commit=False,
    )


def discard(db: Session, job: models.EvidenceJob, *, retrieved: bool = False) -> None:
    """Only a successful claim records retrieval."""
    if retrieved:
        _audit(db, job, "evidence_export_retrieved")
    db.delete(job)
    db.commit()


def receipts(
    db: Session,
    account_id: UUID,
    start: datetime,
    end: datetime,
    limit: int,
    *,
    executions: set[UUID] | None = None,
) -> list[Any]:
    """Fetch receipts without loading or exporting any evidence pack payloads."""
    pack = models.FlowArtifact
    scope = () if executions is None else (pack.execution_id.in_(executions),)
    return list(
        db.execute(
            select(
                pack.id,
                pack.execution_id,
                pack.manifest_sha256,
                pack.flow_id,
                pack.manifest["sha256"].astext.label("sha256"),
                pack.manifest["size_bytes"].astext.label("size_bytes"),
                pack.created_at,
                pack.expires_at,
                pack.availability,
                pack.legal_hold,
                pack.ciphertext.is_not(None).label("present"),
            )
            .where(
                pack.account_id == account_id,
                pack.kind == "evidence",
                pack.created_at >= start,
                pack.created_at < end,
                *scope,
            )
            .order_by(pack.created_at, pack.id)
            .limit(limit)
        )
    )


def holds(
    db: Session, account_id: UUID, start: datetime, end: datetime, limit: int
) -> list[models.LegalHold]:
    """Hold records in the stated period, ordered for repeatable signatures."""
    hold = models.LegalHold
    return list(
        db.scalars(
            select(hold)
            .where(
                hold.account_id == account_id,
                hold.placed_at >= start,
                hold.placed_at < end,
            )
            .order_by(hold.placed_at, hold.id)
            .limit(limit)
        )
    )


def candidates(
    db: Session, kind: str, filters: tuple[Any, ...]
) -> tuple[int, datetime | None]:
    """Use exactly the purge predicate for the count and oldest affected record."""
    session = models.RuntimeSession
    column = {
        "audit": models.AuditLog.timestamp,
        "approvals": models.ApprovalRequest.requested_at,
        "evidence": models.FlowArtifact.created_at,
        "usage": models.ApiUsage.timestamp,
        "runtime_sessions": func.greatest(
            session.ended_at, session.last_activity_at, session.started_at
        ),
    }[kind]
    count, oldest = db.execute(
        select(func.count(), func.min(column)).where(*filters)
    ).one()
    return count, oldest
