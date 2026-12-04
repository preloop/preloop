"""CRUD for the classifier verdict cache and per-session segment state."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Set
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models.classifier_verdict import ClassifierSegmentState, ClassifierVerdict
from .base import CRUDBase

#: Default lifetime of a cached verdict and of segment state, refreshed on use.
DEFAULT_TTL = timedelta(days=7)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _naive(moment: datetime) -> datetime:
    """Base's ``created_at``/``updated_at`` are naive UTC."""
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


@dataclass(frozen=True)
class CachedVerdict:
    """A cache row as plain values (safe to use after the session closes)."""

    segment_key: str
    verdict: str
    category: Optional[str]
    confidence: float


class CRUDClassifierVerdict(CRUDBase[ClassifierVerdict]):
    """Verdict cache rows. No row holds scanned text."""

    def get_many(
        self,
        db: Session,
        *,
        account_id: UUID,
        classifier_name: str,
        config_hash: str,
        segment_keys: Sequence[str],
        ttl: timedelta = DEFAULT_TTL,
        now: Optional[datetime] = None,
        commit: bool = True,
    ) -> Dict[str, CachedVerdict]:
        """Unexpired verdicts for ``segment_keys``; refreshes their TTL.

        Args:
            db: Database session.
            account_id: Owning account.
            classifier_name: Classifier name.
            config_hash: Current configuration hash of the classifier.
            segment_keys: Keys to look up.
            ttl: New lifetime of every row found.
            now: Clock override for tests.
            commit: Commit the TTL refresh.

        Returns:
            Verdicts by segment key; misses are absent.
        """
        keys = sorted(set(segment_keys))
        if not keys:
            return {}
        moment = now or _utcnow()
        rows: List[ClassifierVerdict] = (
            db.query(ClassifierVerdict)
            .filter(ClassifierVerdict.account_id == account_id)
            .filter(ClassifierVerdict.classifier_name == classifier_name)
            .filter(ClassifierVerdict.config_hash == config_hash)
            .filter(ClassifierVerdict.segment_key.in_(keys))
            .filter(ClassifierVerdict.expires_at > moment)
            .all()
        )
        found = {
            row.segment_key: CachedVerdict(
                segment_key=row.segment_key,
                verdict=row.verdict,
                category=row.category,
                confidence=float(row.confidence),
            )
            for row in rows
        }
        if found:
            (
                db.query(ClassifierVerdict)
                .filter(ClassifierVerdict.id.in_([row.id for row in rows]))
                .update(
                    {
                        ClassifierVerdict.last_used_at: moment,
                        ClassifierVerdict.expires_at: moment + ttl,
                    },
                    synchronize_session=False,
                )
            )
            if commit:
                db.commit()
        return found

    def upsert(
        self,
        db: Session,
        *,
        account_id: UUID,
        classifier_name: str,
        config_hash: str,
        segment_key: str,
        verdict: str,
        category: Optional[str],
        confidence: float,
        model_alias: Optional[str] = None,
        latency_ms: Optional[int] = None,
        ttl: timedelta = DEFAULT_TTL,
        now: Optional[datetime] = None,
        commit: bool = True,
    ) -> None:
        """Insert or replace one verdict with a single ``ON CONFLICT`` write.

        Two workers that classified the same segment at once both succeed;
        the later write wins, and both wrote a verdict for the same input.

        Args:
            db: Database session.
            account_id: Owning account.
            classifier_name: Classifier name.
            config_hash: Configuration hash the verdict was produced under.
            segment_key: Segment key.
            verdict: ``sensitive`` or ``clean``.
            category: Category of a sensitive verdict.
            confidence: Reported confidence, 0 to 1.
            model_alias: Classifier model alias.
            latency_ms: Duration of the call that produced the verdict.
            ttl: Lifetime of the row.
            now: Clock override for tests.
            commit: Commit the write.
        """
        moment = now or _utcnow()
        values = {
            "verdict": verdict,
            "category": category,
            "confidence": float(confidence),
            "model_alias": model_alias,
            "latency_ms": latency_ms,
            "last_used_at": moment,
            "expires_at": moment + ttl,
            "updated_at": _naive(moment),
        }
        statement = (
            pg_insert(ClassifierVerdict)
            .values(
                account_id=account_id,
                classifier_name=classifier_name,
                config_hash=config_hash,
                segment_key=segment_key,
                created_at=_naive(moment),
                **values,
            )
            .on_conflict_do_update(
                constraint="uq_classifier_verdict_segment", set_=values
            )
        )
        db.execute(statement)
        if commit:
            db.commit()

    def delete_expired(
        self, db: Session, *, now: Optional[datetime] = None, commit: bool = True
    ) -> int:
        """Delete expired verdicts. Returns how many were removed."""
        moment = now or _utcnow()
        removed = (
            db.query(ClassifierVerdict)
            .filter(ClassifierVerdict.expires_at <= moment)
            .delete(synchronize_session=False)
        )
        if commit:
            db.commit()
        return int(removed)


class CRUDClassifierSegmentState(CRUDBase[ClassifierSegmentState]):
    """Per runtime session approvals and first-hit marks of flagged segments."""

    def approved_keys(
        self,
        db: Session,
        *,
        account_id: UUID,
        runtime_session_id: UUID,
        rule_id: str,
        segment_keys: Iterable[str],
        now: Optional[datetime] = None,
    ) -> Set[str]:
        """Keys of ``segment_keys`` approved in this session under ``rule_id``."""
        keys = sorted(set(segment_keys))
        if not keys:
            return set()
        moment = now or _utcnow()
        rows = (
            db.query(ClassifierSegmentState.segment_key)
            .filter(ClassifierSegmentState.account_id == account_id)
            .filter(ClassifierSegmentState.runtime_session_id == runtime_session_id)
            .filter(ClassifierSegmentState.rule_id == rule_id)
            .filter(ClassifierSegmentState.segment_key.in_(keys))
            .filter(ClassifierSegmentState.approved_at.is_not(None))
            .filter(ClassifierSegmentState.expires_at > moment)
            .all()
        )
        return {row[0] for row in rows}

    def _mark(
        self,
        db: Session,
        *,
        column: str,
        account_id: UUID,
        runtime_session_id: UUID,
        rule_id: str,
        segment_keys: Iterable[str],
        ttl: timedelta,
        now: Optional[datetime],
        commit: bool,
    ) -> Set[str]:
        keys = sorted(set(segment_keys))
        if not keys:
            return set()
        moment = now or _utcnow()
        table = ClassifierSegmentState.__table__
        newly: Set[str] = set()
        for key in keys:
            statement = (
                pg_insert(ClassifierSegmentState)
                .values(
                    account_id=account_id,
                    runtime_session_id=runtime_session_id,
                    rule_id=rule_id,
                    segment_key=key,
                    expires_at=moment + ttl,
                    created_at=_naive(moment),
                    updated_at=_naive(moment),
                    **{column: moment},
                )
                .on_conflict_do_update(
                    constraint="uq_classifier_segment_state",
                    set_={
                        column: func.coalesce(table.c[column], moment),
                        "expires_at": moment + ttl,
                        "updated_at": _naive(moment),
                    },
                )
                .returning(table.c[column])
            )
            marked_at = db.execute(statement).scalar_one()
            if marked_at is not None and marked_at == moment:
                newly.add(key)
        if commit:
            db.commit()
        return newly

    def mark_approved(
        self,
        db: Session,
        *,
        account_id: UUID,
        runtime_session_id: UUID,
        rule_id: str,
        segment_keys: Iterable[str],
        ttl: timedelta = DEFAULT_TTL,
        now: Optional[datetime] = None,
        commit: bool = True,
    ) -> Set[str]:
        """Record an approval for each key. Returns keys newly approved."""
        return self._mark(
            db,
            column="approved_at",
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            rule_id=rule_id,
            segment_keys=segment_keys,
            ttl=ttl,
            now=now,
            commit=commit,
        )

    def mark_hit(
        self,
        db: Session,
        *,
        account_id: UUID,
        runtime_session_id: UUID,
        rule_id: str,
        segment_keys: Iterable[str],
        ttl: timedelta = DEFAULT_TTL,
        now: Optional[datetime] = None,
        commit: bool = True,
    ) -> Set[str]:
        """Record that a hit was written. Returns keys seen for the first time.

        The write is one ``INSERT ... ON CONFLICT`` per key that keeps an
        existing ``hit_at``, so two concurrent requests cannot both claim the
        first hit for the same segment.
        """
        return self._mark(
            db,
            column="hit_at",
            account_id=account_id,
            runtime_session_id=runtime_session_id,
            rule_id=rule_id,
            segment_keys=segment_keys,
            ttl=ttl,
            now=now,
            commit=commit,
        )

    def delete_expired(
        self, db: Session, *, now: Optional[datetime] = None, commit: bool = True
    ) -> int:
        """Delete expired rows. Returns how many were removed."""
        moment = now or _utcnow()
        removed = (
            db.query(ClassifierSegmentState)
            .filter(ClassifierSegmentState.expires_at <= moment)
            .delete(synchronize_session=False)
        )
        if commit:
            db.commit()
        return int(removed)


crud_classifier_verdict = CRUDClassifierVerdict(ClassifierVerdict)
crud_classifier_segment_state = CRUDClassifierSegmentState(ClassifierSegmentState)
