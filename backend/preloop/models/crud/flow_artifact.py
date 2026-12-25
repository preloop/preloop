"""Scoped recovery artifact persistence and retention transactions."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, defer

from preloop.models import models

QUOTA_EXCEEDED = "artifact_quota_exceeded"


# Name fixed by the #1339 spec; the stable code, not the class, is the contract.
class ArtifactQuotaExceeded(ValueError):  # noqa: N818
    """Admission refused: retained plus incoming ciphertext exceeds the quota.

    ``str(exc)`` stays the stable code ``artifact_quota_exceeded`` so every
    ``except ValueError`` caller keeps working; the byte totals ride alongside
    for the 422 body, the audit row and the runner marker (#1339).
    """

    def __init__(
        self, *, retained_bytes: int, quota_bytes: int, incoming_bytes: int
    ) -> None:
        super().__init__(QUOTA_EXCEEDED)
        self.retained_bytes = int(retained_bytes)
        self.quota_bytes = int(quota_bytes)
        self.incoming_bytes = int(incoming_bytes)

    def numbers(self) -> dict[str, int]:
        """The three byte totals, without any artifact identity."""
        return {
            "retained_bytes": self.retained_bytes,
            "quota_bytes": self.quota_bytes,
            "incoming_bytes": self.incoming_bytes,
        }


def _retained_bytes_expr() -> Any:
    """The retained-ciphertext aggregate shared by admission and usage."""
    return func.coalesce(func.sum(func.octet_length(models.FlowArtifact.ciphertext)), 0)


def usage(
    db: Session, *, account_id: UUID, now: datetime | None = None
) -> dict[str, Any]:
    """Account retained flow-artifact bytes, as admission counts them.

    ``retained_bytes`` is the same aggregate ``store`` compares against the
    quota. ``by_kind`` gives bytes and row counts per kind (rows whose payload
    was already cleared count as rows with zero bytes).
    ``expired_pending_cleanup`` counts rows past ``expires_at`` whose
    ciphertext the janitor has not cleared yet: those bytes still count.
    ``next_expiry_at`` is the earliest time cleanup may clear a payload:
    ``expires_at``, or a later ``lease_until``, among available rows not
    under a legal hold. A past value means a payload is due and awaits the
    janitor.
    """
    now = now or datetime.now(UTC)
    rows = (
        db.query(
            models.FlowArtifact.kind,
            _retained_bytes_expr(),
            func.count(models.FlowArtifact.id),
        )
        .filter(models.FlowArtifact.account_id == account_id)
        .group_by(models.FlowArtifact.kind)
        .all()
    )
    by_kind = {
        str(kind): {"bytes": int(size), "count": int(count)}
        for kind, size, count in rows
    }
    pending = (
        db.query(func.count(models.FlowArtifact.id))
        .filter(
            models.FlowArtifact.account_id == account_id,
            models.FlowArtifact.expires_at <= now,
            models.FlowArtifact.ciphertext.isnot(None),
        )
        .scalar()
    )
    # When cleanup can next clear bytes: a held row is never cleared while
    # held, and a leased row not before its lease lapses (see ``cleanup``).
    next_expiry = (
        db.query(
            func.min(
                func.greatest(
                    models.FlowArtifact.expires_at,
                    func.coalesce(
                        models.FlowArtifact.lease_until, models.FlowArtifact.expires_at
                    ),
                )
            )
        )
        .filter(
            models.FlowArtifact.account_id == account_id,
            models.FlowArtifact.availability == "available",
            models.FlowArtifact.ciphertext.isnot(None),
            models.FlowArtifact.legal_hold.is_(False),
        )
        .scalar()
    )
    return {
        "retained_bytes": sum(entry["bytes"] for entry in by_kind.values()),
        "by_kind": by_kind,
        "expired_pending_cleanup": int(pending or 0),
        "next_expiry_at": next_expiry,
    }


def _lock_for_put(
    db: Session,
    *,
    account_id: UUID,
    execution_id: UUID,
    require_execution_open: bool,
) -> None:
    """Take the account then execution locks every artifact write uses.

    Account first, like billing, hosted spend, halt admission and retention:
    those lock the account and then update the execution or insert a child
    row whose foreign key takes KEY SHARE on it. Taking the execution first
    here closed that cycle and PostgreSQL aborted the PUT with
    DeadlockDetected (prod, 2026-10-19).
    """
    from preloop.models.crud import crud_flow_execution

    # Serialize quota checks without blocking child audit/usage foreign keys.
    # Account identity does not change, so NO KEY UPDATE is sufficient.
    db.query(models.Account).filter(models.Account.id == account_id).with_for_update(
        key_share=True
    ).one()
    # Then the execution, so a terminal close cannot commit during this PUT.
    crud_flow_execution.lock_for_artifact_put(
        db,
        execution_id=execution_id,
        require_open=require_execution_open,
    )


def workspace_state(metadata: Any) -> tuple[str, tuple[str, ...]] | None:
    """The identity of a workspace capture: file digest plus repository heads.

    None when the checkpoint metadata does not carry a file digest, so a
    capture without one is never treated as a duplicate.
    """
    if not isinstance(metadata, dict):
        return None
    digest = metadata.get("file_state_sha256")
    if not isinstance(digest, str) or not digest:
        return None
    repositories = metadata.get("repositories")
    heads = tuple(
        str(repo.get("head_sha") or "")
        for repo in (repositories if isinstance(repositories, list) else [])
        if isinstance(repo, dict)
    )
    return digest, heads


def reuse_identical_workspace(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    thread_id: str,
    execution_id: UUID,
    metadata: dict[str, Any],
    expires_at: datetime,
    require_execution_open: bool = True,
) -> models.FlowArtifact | None:
    """Return the newest identical workspace snapshot, its expiry extended.

    A run captures its workspace periodically and again before publication;
    on a clean review checkout both captures hold the same files at the same
    commit. When the newest available workspace artifact of this execution
    and thread has the same ``file_state_sha256`` and the same repository
    ``head_sha`` list, nothing new is stored and the existing row's expiry
    moves to ``expires_at`` (never earlier). The manifest and payload stay
    unchanged; ``updated_at`` advances through its ``onupdate`` default. The scope stays inside one
    execution because ``latest`` looks recovery snapshots up by execution.
    Returns None, with the locks still held, when a new row must be stored.
    """
    state = workspace_state(metadata)
    if state is None:
        return None
    _lock_for_put(
        db,
        account_id=account_id,
        execution_id=execution_id,
        require_execution_open=require_execution_open,
    )
    found = (
        db.query(
            models.FlowArtifact,
            models.FlowArtifact.ciphertext.isnot(None).label("has_payload"),
        )
        # The payload is tens of MB; only whether it is still present matters.
        .options(defer(models.FlowArtifact.ciphertext))
        .filter(
            models.FlowArtifact.account_id == account_id,
            models.FlowArtifact.flow_id == flow_id,
            models.FlowArtifact.thread_id == thread_id,
            models.FlowArtifact.execution_id == execution_id,
            models.FlowArtifact.kind == "workspace",
        )
        .order_by(
            models.FlowArtifact.created_at.desc(),
            models.FlowArtifact.updated_at.desc(),
        )
        .populate_existing()
        .with_for_update()
        .first()
    )
    newest, has_payload = found if found is not None else (None, False)
    stored_metadata = (
        (newest.manifest or {}).get("metadata") if newest is not None else None
    )
    stored_metadata_only = (
        isinstance(stored_metadata, dict)
        and stored_metadata.get("metadata_only") is True
    )
    if (
        newest is None
        or newest.availability != "available"
        or workspace_state((newest.manifest or {}).get("metadata")) != state
        or (not has_payload and not stored_metadata_only)
    ):
        # Keep the locks: the caller's store() runs in this same transaction,
        # so no concurrent capture can slip in between the check and insert.
        return None
    if newest.expires_at is None or newest.expires_at < expires_at:
        newest.expires_at = expires_at
    db.commit()
    # Reload only what artifact_reference reads; the payload must stay unloaded.
    db.refresh(newest, attribute_names=["id", "execution_id", "manifest_sha256"])
    return newest


def reuse_identical_evidence(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    thread_id: str,
    execution_id: UUID,
    sha256: str,
    members_digest: str | None = None,
    expires_at: datetime,
    require_execution_open: bool = True,
) -> models.FlowArtifact | None:
    """Return the newest identical evidence pack, its expiry extended.

    A hosted run can upload the same evidence twice for one exit. When the
    newest available evidence artifact of this execution and thread has the
    same archive ``sha256``, or the same pack ``members_digest`` (the files
    match even though a repack changed the gzip timestamp), nothing new is
    stored and the existing row's expiry moves to ``expires_at`` (never
    earlier). The manifest and payload stay unchanged; ``updated_at``
    advances through its ``onupdate`` default. The scope stays inside one
    execution because evidence is looked up by execution. Returns None, with
    the locks still held, when a new row must be stored.
    """
    if not sha256:
        return None
    _lock_for_put(
        db,
        account_id=account_id,
        execution_id=execution_id,
        require_execution_open=require_execution_open,
    )
    found: Any = (
        db.query(
            models.FlowArtifact,
            models.FlowArtifact.ciphertext.isnot(None).label("has_payload"),
        )
        .options(defer(models.FlowArtifact.ciphertext))
        .filter(
            models.FlowArtifact.account_id == account_id,
            models.FlowArtifact.flow_id == flow_id,
            models.FlowArtifact.thread_id == thread_id,
            models.FlowArtifact.execution_id == execution_id,
            models.FlowArtifact.kind == "evidence",
        )
        .order_by(
            models.FlowArtifact.created_at.desc(),
            models.FlowArtifact.updated_at.desc(),
        )
        .populate_existing()
        .with_for_update()
        .first()
    )
    newest, has_payload = found if found is not None else (None, False)
    manifest = newest.manifest if newest is not None else None
    stored_sha = manifest.get("sha256") if isinstance(manifest, dict) else None
    stored_meta = manifest.get("metadata") if isinstance(manifest, dict) else None
    stored_members = (
        stored_meta.get("members_digest") if isinstance(stored_meta, dict) else None
    )
    same_bytes = stored_sha == sha256
    same_content = bool(members_digest) and stored_members == members_digest
    if (
        newest is None
        or newest.availability != "available"
        or not has_payload
        or not (same_bytes or same_content)
    ):
        # Keep the locks: the caller's store() runs in this same transaction,
        # so no concurrent upload can slip in between the check and insert.
        return None
    if newest.expires_at is None or newest.expires_at < expires_at:
        newest.expires_at = expires_at
    db.commit()
    # Reload only what artifact_reference reads; the payload must stay unloaded.
    db.refresh(newest, attribute_names=["id", "execution_id", "manifest_sha256"])
    return newest


def store(
    db: Session,
    *,
    values: dict[str, Any],
    quota_bytes: int,
    require_execution_open: bool = True,
) -> models.FlowArtifact:
    """Serialize account writes and enforce retained ciphertext quota.

    External capability PUTs pass ``require_execution_open=True``. Controller
    retention after a terminal failure passes False so recovery artifacts can
    still commit.
    """
    _lock_for_put(
        db,
        account_id=values["account_id"],
        execution_id=values["execution_id"],
        require_execution_open=require_execution_open,
    )
    now = datetime.now()
    values.setdefault("created_at", now)
    values.setdefault("updated_at", now)
    size = (
        db.query(_retained_bytes_expr())
        .filter(models.FlowArtifact.account_id == values["account_id"])
        .scalar()
    )
    ciphertext = values.get("ciphertext")
    manifest = values.get("manifest")
    metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
    # A metadata-only workspace checkpoint has no ciphertext. Zero incoming
    # bytes cannot push the account further over the quota, so a full quota
    # still accepts it. Any other missing payload is a caller bug: charging
    # zero would let it bypass the quota.
    metadata_only_workspace = (
        values.get("kind") == "workspace"
        and ciphertext is None
        and isinstance(metadata, dict)
        and metadata.get("metadata_only") is True
    )
    if metadata_only_workspace:
        incoming = 0
    elif isinstance(ciphertext, (bytes, bytearray)):
        incoming = len(ciphertext)
    else:
        raise TypeError("artifact ciphertext must be bytes")
    if incoming > 0 and size + incoming > quota_bytes:
        raise ArtifactQuotaExceeded(
            retained_bytes=size, quota_bytes=quota_bytes, incoming_bytes=incoming
        )
    artifact = models.FlowArtifact(**values)
    db.add(artifact)
    db.commit()
    db.refresh(artifact)
    return artifact


def get(
    db: Session, *, artifact_id: UUID, account_id: UUID, flow_id: UUID, thread_id: str
) -> models.FlowArtifact | None:
    """Never return an artifact outside the exact authorized thread."""
    return (
        db.query(models.FlowArtifact)
        .filter(
            models.FlowArtifact.id == artifact_id,
            models.FlowArtifact.account_id == account_id,
            models.FlowArtifact.flow_id == flow_id,
            models.FlowArtifact.thread_id == thread_id,
        )
        .first()
    )


def latest(
    db: Session,
    *,
    account_id: UUID,
    flow_id: UUID,
    thread_id: str,
    execution_id: UUID,
    kind: str,
) -> models.FlowArtifact | None:
    """Return the most recent fully committed checkpoint, including loss metadata."""
    return (
        db.query(models.FlowArtifact)
        .filter(
            models.FlowArtifact.account_id == account_id,
            models.FlowArtifact.flow_id == flow_id,
            models.FlowArtifact.thread_id == thread_id,
            models.FlowArtifact.execution_id == execution_id,
            models.FlowArtifact.kind == kind,
        )
        .order_by(
            models.FlowArtifact.created_at.desc(),
            models.FlowArtifact.updated_at.desc(),
        )
        .first()
    )


def checkpoint_stamp(
    db: Session, *, account_id: UUID, execution_id: UUID
) -> tuple[UUID, datetime] | None:
    """Identify an execution's newest workspace checkpoint without its payload.

    Re-uploading an unchanged workspace keeps the row and advances
    ``updated_at``, so a changed stamp means a capture committed since.

    Args:
        db: Database session.
        account_id: Owning account.
        execution_id: Execution whose checkpoint is read.

    Returns:
        The artifact id and its last write, or None without a checkpoint.
    """
    row = (
        db.query(models.FlowArtifact.id, models.FlowArtifact.updated_at)
        .filter(
            models.FlowArtifact.account_id == account_id,
            models.FlowArtifact.execution_id == execution_id,
            models.FlowArtifact.kind == "workspace",
        )
        .order_by(
            models.FlowArtifact.created_at.desc(),
            models.FlowArtifact.updated_at.desc(),
        )
        .first()
    )
    return (row[0], row[1]) if row is not None else None


def restorable(artifact: models.FlowArtifact | None, *, now: datetime) -> bool:
    """Whether a checkpoint can still be downloaded for a resume.

    Args:
        artifact: Newest checkpoint, if any.
        now: Current time, timezone aware.

    Returns:
        False when it is absent, expired or its payload was released.
    """
    if artifact is None:
        return False
    manifest = artifact.manifest if isinstance(artifact.manifest, dict) else {}
    metadata = manifest.get("metadata")
    if artifact.ciphertext is None:
        if not (
            isinstance(metadata, dict)
            and metadata.get("metadata_only") is True
            and artifact.availability == "available"
        ):
            return False
        return bool(artifact.expires_at > now)
    return bool(artifact.expires_at > now or artifact.legal_hold)


def lease(
    db: Session, *, artifact: models.FlowArtifact, until: datetime
) -> models.FlowArtifact:
    """Renew the artifact lease in a transaction shared with cleanup."""
    row = (
        db.query(models.FlowArtifact)
        .filter(models.FlowArtifact.id == artifact.id)
        .populate_existing()
        .with_for_update()
        .one()
    )
    manifest: dict[str, Any] = row.manifest if isinstance(row.manifest, dict) else {}
    meta = manifest.get("metadata") if isinstance(manifest, dict) else None
    metadata_only = (
        isinstance(meta, dict)
        and meta.get("metadata_only") is True
        and row.availability == "available"
    )
    if row.ciphertext is None and not metadata_only:
        raise ValueError("artifact_expired")
    row.lease_until = until
    db.commit()
    db.refresh(row)
    return row


def cleanup(db: Session, *, now: datetime) -> int:
    """Release expired unleased payloads while retaining honest availability.

    A row under a legal hold is skipped whatever its ``expires_at`` says. The
    hold has to block payload expiry, not only deletion: an evidence pack a
    regulator may ask for has to still be downloadable, and "the record row
    survived but the bytes are gone" is not what anyone means by a hold.
    """
    count = (
        db.query(models.FlowArtifact)
        .filter(
            models.FlowArtifact.expires_at <= now,
            models.FlowArtifact.legal_hold.is_(False),
            or_(
                models.FlowArtifact.lease_until.is_(None),
                models.FlowArtifact.lease_until <= now,
            ),
            or_(
                models.FlowArtifact.ciphertext.isnot(None),
                and_(
                    models.FlowArtifact.ciphertext.is_(None),
                    models.FlowArtifact.availability == "available",
                ),
            ),
        )
        .update(
            {
                models.FlowArtifact.ciphertext: None,
                models.FlowArtifact.availability: "expired",
            },
            synchronize_session=False,
        )
    )
    db.commit()
    return count


def end_read(db: Session) -> None:
    """End a read-only transaction before a slow upload body is consumed.

    Commit, not rollback: nothing is pending, and a commit keeps the caller's
    outer transaction (and a test's savepoint) intact.
    """
    db.commit()


def rollback(db: Session) -> None:
    """Release the upload transaction after validation or quota rejection."""
    db.rollback()
