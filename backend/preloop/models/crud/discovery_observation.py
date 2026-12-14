"""Tenant-scoped immutable observation storage and 90-day retention."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from preloop.models import models
from preloop.schemas.discovery_evidence import DiscoveryEvidence
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .discovered_agent_candidate import CANDIDATE_RETENTION_DAYS


class ObservationConflictError(ValueError):
    """An observation identifier was reused with different content."""


class CRUDDiscoveryObservation:
    """Persist source evidence without mutating candidate rows or emitting events."""

    def record(
        self,
        db: Session,
        *,
        account_id: UUID,
        workstation_fingerprint: str,
        source_ref: UUID,
        evidence: dict[str, Any],
        now: datetime | None = None,
        owner_user_id: UUID | None = None,
        seat_email: str | None = None,
    ) -> models.DiscoveryObservation:
        """Accept Python/JSON mappings, canonicalizing validated safe evidence.

        Exact replay is idempotent regardless of schema dump mode. A changed
        observation raises ObservationConflictError; the caller owns commit.
        """
        evidence = DiscoveryEvidence.model_validate(evidence).model_dump(mode="json")
        received = now or datetime.now(UTC)
        observation_id = UUID(evidence["observation_id"])
        digest = hashlib.sha256(
            json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        model = models.DiscoveryObservation
        key = (
            model.account_id == account_id,
            model.workstation_fingerprint == workstation_fingerprint,
            model.source_ref == source_ref,
            model.observation_id == observation_id,
        )
        from .expected_device import crud_expected_device

        crud_expected_device.lock_account(db, account_id=account_id)
        db.execute(
            insert(model)
            .values(
                id=uuid.uuid4(),
                account_id=account_id,
                workstation_fingerprint=workstation_fingerprint,
                source_ref=source_ref,
                owner_user_id=owner_user_id,
                seat_email=seat_email,
                observation_id=observation_id,
                ended_at=datetime.fromisoformat(
                    evidence["ended_at"].replace("Z", "+00:00")
                ),
                received_at=received,
                content_hash=digest,
                evidence=evidence,
            )
            .on_conflict_do_nothing(constraint="uq_discovery_observation_source")
        )
        row = db.scalar(select(model).where(*key))
        if row is None:
            raise RuntimeError("Observation was not persisted")
        if row.content_hash != digest:
            raise ObservationConflictError(
                "Observation identifier already contains different evidence"
            )
        crud_expected_device.touch_last_reported_at(
            db,
            account_id=account_id,
            device_ref_hash=workstation_fingerprint,
            at=received,
        )
        return row

    def list_for_account(
        self,
        db: Session,
        *,
        account_id: UUID,
        workstation_fingerprint: str | None = None,
        source_ref: UUID | None = None,
        agent_kind: str | None = None,
        limit: int = 500,
        now: datetime | None = None,
    ) -> tuple[list[models.DiscoveryObservation], int]:
        """Read retained observations with filters before applying a visible cap."""
        model = models.DiscoveryObservation
        cutoff = (now or datetime.now(UTC)) - timedelta(days=CANDIDATE_RETENTION_DAYS)
        filters = [model.account_id == account_id, model.received_at >= cutoff]
        if workstation_fingerprint:
            filters.append(model.workstation_fingerprint == workstation_fingerprint)
        if source_ref:
            filters.append(model.source_ref == source_ref)
        if agent_kind:
            filters.append(
                model.evidence["applications"].contains([{"agent_kind": agent_kind}])
            )
        total = db.scalar(select(func.count()).select_from(model).where(*filters)) or 0
        rows = list(
            db.scalars(
                select(model)
                .where(*filters)
                .order_by(model.ended_at.desc(), model.id)
                .limit(limit)
            )
        )
        return rows, total

    def latest_codex_policies(
        self, db: Session, *, account_id: UUID, fingerprint: str
    ) -> list[dict[str, Any]]:
        """Read the policy summaries from the device's latest retained Codex report.

        Args:
            db: Active session.
            account_id: Account that owns the observations.
            fingerprint: Device fingerprint within that account.

        Returns:
            Safe policy records from the reported profiles, when available.
        """
        model = models.DiscoveryObservation
        cutoff = datetime.now(UTC) - timedelta(days=CANDIDATE_RETENTION_DAYS)
        evidence = db.scalar(
            select(model.evidence)
            .where(
                model.account_id == account_id,
                model.workstation_fingerprint == fingerprint,
                model.received_at >= cutoff,
                model.evidence["applications"].contains([{"agent_kind": "codex"}]),
            )
            .order_by(model.ended_at.desc(), model.received_at.desc(), model.id)
            .limit(1)
        )
        return [
            app["codex_managed_policy"]
            for app in (evidence or {}).get("applications", [])
            if app.get("agent_kind") == "codex" and app.get("codex_managed_policy")
        ]

    def purge_all_expired(self, db: Session, *, now: datetime | None = None) -> int:
        """Privileged background retention across all tenants, including inactive.

        Request paths use purge_expired with an explicit owning account instead.
        The always-on discovery sweeper owns this system pass and its commit.
        """
        cutoff = (now or datetime.now(UTC)) - timedelta(days=CANDIDATE_RETENTION_DAYS)
        expired = select(models.DiscoveryObservation.id).where(
            models.DiscoveryObservation.received_at < cutoff
        )
        db.execute(
            delete(models.DiscoveredExtension).where(
                models.DiscoveredExtension.last_observation_id.in_(expired)
            )
        )
        result = db.execute(
            delete(models.DiscoveryObservation).where(
                models.DiscoveryObservation.id.in_(expired)
            )
        )
        return int(result.rowcount)

    def purge_expired(
        self, db: Session, *, account_id: UUID, now: datetime | None = None
    ) -> int:
        """Delete only the caller's retained evidence; caller owns transaction."""
        cutoff = (now or datetime.now(UTC)) - timedelta(days=CANDIDATE_RETENTION_DAYS)
        expired = select(models.DiscoveryObservation.id).where(
            models.DiscoveryObservation.account_id == account_id,
            models.DiscoveryObservation.received_at < cutoff,
        )
        db.execute(
            delete(models.DiscoveredExtension).where(
                models.DiscoveredExtension.account_id == account_id,
                models.DiscoveredExtension.last_observation_id.in_(expired),
            )
        )
        result = db.execute(
            delete(models.DiscoveryObservation).where(
                models.DiscoveryObservation.id.in_(expired)
            )
        )
        return int(result.rowcount)


crud_discovery_observation = CRUDDiscoveryObservation()
