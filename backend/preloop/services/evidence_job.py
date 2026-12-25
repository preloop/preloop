"""Sign a reviewed snapshot and rebuild it only for its single authorized claim."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from io import BytesIO
import tarfile
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.cra.evidence_pack import canonical_manifest_json
from preloop.models import models
from preloop.models.crud import audit_events, crud_approval_request
from preloop.models.crud import evidence_job as jobs
from preloop.models.crud import runtime_session_artifact as files
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.services import record_expiry, record_signing
from preloop.services.analytics_history import history_cutoff
from preloop.services.evidence_selection import EvidenceSelection, describe_event
from preloop.services.member_scope import (
    can_view_others_work,
    own_work_user_id,
    ensure_session_visible,
)
from preloop.services.retention_export import _jsonl, _member_entry, _add
from preloop.utils.permissions import user_holds_permission

SCHEMA = "preloop.audit.evidence/v1"
LIFETIME = timedelta(minutes=5)
# Browser verification hashes the complete archive and each unpacked member.
MAX_BYTES = 64 * 1024 * 1024
MAX_ROWS = 10000


@dataclass
class Snapshot:
    """The preview covers the same manifest the recipient will verify."""

    manifest: dict[str, Any]
    bodies: dict[str, bytes]
    files: dict[str, models.RuntimeSessionArtifact]
    sample: list[dict[str, Any]]

    @property
    def digest(self) -> str:
        """Hash exactly the canonical manifest bytes."""
        return record_signing.digest_of(self.manifest)


def _guard_limit(rows: int, size: int = 0) -> None:
    if rows > min(MAX_ROWS, settings.retention_export_max_rows) or size > MAX_BYTES:
        raise HTTPException(413, "Choose a smaller period or remove files.")


def verified_bytes(db: Session, file: models.RuntimeSessionArtifact) -> bytes:
    """Read a scoped payload and reject storage drift before serving bytes."""
    fresh = files.get(db, account_id=file.account_id, artifact_id=file.id)
    if not fresh or fresh.runtime_session_id != file.runtime_session_id:
        raise HTTPException(404, "File not found.")
    try:
        body = files.decrypt(fresh)
    except ValueError as exc:
        raise HTTPException(410, "File expired. Open its record.") from exc
    if len(body) != file.size_bytes or sha256(body).hexdigest() != file.sha256:
        raise HTTPException(409, "File integrity check failed.")
    return body


def _file_selection(
    db: Session,
    account: models.Account,
    user: models.User,
    selection: EvidenceSelection,
    limit: int,
) -> list[Any]:
    if not selection.include_files:
        return []
    context = AuthorizationContext(db=db, user=user, account_id=account.id)
    if (
        not user_holds_permission(db, user, "view_runtime_sessions")
        or not authorize(context, "view_runtime_sessions").allowed
    ):
        raise HTTPException(403, "You cannot download this selection.")
    if selection.runtime_session_id:
        ensure_session_visible(db, user, selection.runtime_session_id)
    rows = files.evidence_files(
        db,
        account_id=account.id,
        owner_id=own_work_user_id(db, user),
        now=datetime.now(UTC),
        limit=limit + 1,
        ids=selection.file_ids,
        filters=dict(
            created_from=selection.events.start,
            created_to=selection.events.end,
            session_cutoff=history_cutoff(db, account=account),
            runtime_session_id=selection.runtime_session_id,
        ),
    )
    _guard_limit(len(rows))
    if selection.file_ids and {r[0].id for r in rows} != set(selection.file_ids):
        raise HTTPException(403, "You cannot download this selection.")
    return list(rows)


def snapshot(
    db: Session,
    account: models.Account,
    user: models.User,
    selection: EvidenceSelection,
    *,
    job_id: UUID | None = None,
) -> Snapshot:
    """Re-evaluate filters and current permissions. Never broaden on a miss."""
    period = selection.scope == "period"
    if period and not can_view_others_work(db, user):
        raise HTTPException(403, "Full period requires account-wide access.")
    limit = min(MAX_ROWS, settings.retention_export_max_rows)
    rule = record_expiry.effective(db, account)
    filters = selection.events.model_dump()
    filters["period"] = period
    if job_id:
        filters["exclude_job"] = str(job_id)
    halt_cutoff = crud_approval_request.stale_pending_cutoff(db, account_id=account.id)
    rows = audit_events.read(
        db,
        account.id,
        filters,
        limit=limit + 1,
        export=True,
        halt_cutoff=halt_cutoff,
    )
    _guard_limit(len(rows))
    events, decisions = [], {}
    sessions = set()
    executions: set[UUID] = set()
    for entry in rows:
        event = describe_event(entry, rule, user, halt_cutoff=halt_cutoff)
        if session := event["details"].get("runtime_session_id"):
            sessions.add(str(session))
        approval = event["approval"]
        if period and approval and not entry[0].approval:
            # Period coverage uses request time, including undecided requests.
            # A linked log alone must not import an out-of-period decision.
            if not (
                selection.events.start
                <= datetime.fromisoformat(approval["requested_at"])
                < selection.events.end
            ):
                approval = None
                event.update(approval=None, decision=None, decider=None)
        if approval:
            if approval["session_id"]:
                sessions.add(approval["session_id"])
            decisions[approval["id"]] = approval
        execution = (
            event["details"].get("flow_execution_id")
            or event["details"].get("execution_id")
            or (approval and approval.get("execution_id"))
        )
        if execution and not period:
            try:
                executions.add(UUID(str(execution)))
            except ValueError:
                # External execution references cannot identify a local receipt.
                pass
        if entry[1]:
            events.append(event)
    members = {
        "events.jsonl": _jsonl(events),
        "decisions.jsonl": _jsonl(decisions.values()),
    }
    counts = {"events": len(events), "decisions": len(decisions)}
    omissions = []
    start, end = selection.events.start, selection.events.end
    receipts = []
    if period or executions:
        packs = jobs.receipts(
            db,
            account.id,
            start,
            end,
            limit + 1,
            executions=None if period else executions,
        )
        _guard_limit(len(packs))
        for pack in packs:
            receipts.append(
                {
                    "id": str(pack.id),
                    "execution_id": str(pack.execution_id),
                    "manifest_sha256": pack.manifest_sha256,
                    "flow_id": str(pack.flow_id),
                    "created_at": pack.created_at.isoformat(),
                    "sha256": pack.sha256,
                    "size_bytes": pack.size_bytes,
                    "payload_present": pack.present,
                    "availability": pack.availability,
                    "expires_at": pack.expires_at.isoformat()
                    if pack.expires_at
                    else None,
                    "retention": record_expiry.projection(
                        rule["evidence"], pack.created_at, held=pack.legal_hold
                    ),
                }
            )
        members["receipts.jsonl"] = _jsonl(receipts)
        counts["receipts"] = len(receipts)
    if period:
        holds = jobs.holds(db, account.id, start, end, limit + 1)
        _guard_limit(len(holds))
        members["holds.jsonl"] = _jsonl(
            [
                {
                    "id": str(h.id),
                    "resource_type": h.resource_type,
                    "resource_id": str(h.resource_id),
                    "placed_at": h.placed_at.isoformat(),
                    "released_at": h.released_at.isoformat() if h.released_at else None,
                }
                for h in holds
            ]
        )
        counts["holds"] = len(holds)
    if (
        selection.include_files
        and not period
        and not selection.events.session_id
        and str(selection.runtime_session_id) not in sessions
    ):
        raise HTTPException(403, "Choose a file belonging to a matching event.")
    payloads = {}
    file_records = []
    for file, _, _, held, state, stamp in _file_selection(
        db, account, user, selection, limit
    ):
        name = f"files/{file.runtime_session_id}/{file.id}"
        file_records.append(
            {
                "member": name,
                "name": file.name,
                "sha256": file.sha256,
                "size_bytes": file.size_bytes,
                "availability": state,
                "expires_at": file.expires_at.isoformat() if file.expires_at else None,
                "retention": record_expiry.projection(
                    rule["runtime_sessions"], stamp, held=held
                ),
            }
        )
        if state == "available":
            payloads[name] = file
        else:
            omissions.append({"member": name, "reason": state})
    if not selection.include_files:
        omissions.append({"member": "Session files", "reason": "Excluded by choice"})
    counts["files"] = len(payloads)
    members["files.jsonl"] = _jsonl(file_records)
    size = sum(file.size_bytes for file in payloads.values())
    if size > settings.retention_export_max_artifact_bytes:
        raise HTTPException(413, "Choose a smaller period or remove files.")
    _guard_limit(0, size + sum(map(len, members.values())))
    inventory = [_member_entry(name, body) for name, body in members.items()]
    inventory.extend(
        {"name": name, "sha256": f.sha256, "size_bytes": f.size_bytes}
        for name, f in payloads.items()
    )
    inventory.sort(key=lambda member: member["name"])
    earliest = [e["retention"] for e in [*events, *decisions.values(), *file_records]]
    earliest.extend(r["retention"] for r in receipts)
    retention = {}
    for kind, setting in rule.items():
        subset = [r for r in earliest if r["record_class"] == kind]
        if subset:
            retention[kind] = {
                "days": setting.days,
                "source": setting.source,
                "held": sum(bool(r["held"]) for r in subset),
                "eligible_at": min(
                    (r["eligible_at"] for r in subset if r["eligible_at"]), default=None
                ),
                "purge_enabled": settings.retention_purge_enabled,
                "dry_run": settings.retention_purge_dry_run,
            }
    manifest = {
        "schema": SCHEMA,
        "account_id": str(account.id),
        "selection": selection.model_dump(mode="json", exclude_defaults=True)
        | {"scope": selection.scope, "include_files": selection.include_files},
        "boundary": "start inclusive, end exclusive",
        "counts": counts,
        "redactions": ["Sensitive fields", "Hold reasons", "Evidence pack payloads"],
        "members": inventory,
        "members_digest": record_signing.digest_of(inventory),
        "omissions": omissions,
        "retention": retention,
    }
    sample = [
        {
            key: event[key]
            for key in (
                "id",
                "actor",
                "agent",
                "action",
                "decision",
                "decider",
                "resource_id",
            )
        }
        for event in events[:3]
    ]
    return Snapshot(manifest, members, payloads, sample)


def create(
    db: Session,
    account: models.Account,
    user: models.User,
    operator: UUID | None,
    selection: EvidenceSelection,
    digest: str,
) -> dict[str, Any]:
    """Sign the exact reviewed manifest, without saving any temporary bytes."""
    review = snapshot(db, account, user, selection)
    if not compare_digest(digest, review.digest) or not any(
        review.manifest["counts"].values()
    ):
        raise HTTPException(409, "Review the change again.")
    job_id, expires = uuid4(), datetime.now(UTC) + LIFETIME
    manifest = {
        **review.manifest,
        "job_id": str(job_id),
        "expires_at": expires.isoformat(),
        "owner": str(user.id),
        "operator": str(operator) if operator else None,
    }
    signature = record_signing.sign_manifest(
        db, account_id=account.id, payload_type=SCHEMA, manifest=manifest
    )
    if not signature:
        raise HTTPException(409, "Unsigned evidence. A signing key is unavailable.")
    job = models.EvidenceJob(
        id=job_id,
        account_id=account.id,
        user_id=user.id,
        operator_id=operator,
        expires_at=expires,
        selection=selection.model_dump(mode="json"),
        digest=record_signing.digest_of(manifest),
        signature=signature,
    )
    jobs.stage(db, job)
    return {
        "job_id": job_id,
        "expires_at": expires,
        "digest": job.digest,
        "key_id": signature["key_id"],
    }


def claim(
    db: Session,
    account: models.Account,
    user: models.User,
    operator: UUID | None,
    job_id: UUID,
    *,
    cancel: bool = False,
) -> bytes:
    """Reject replay, permission loss, drift, corruption and unknown or retired-key substitution."""
    job = jobs.lock(db, user, operator, job_id)
    if not job or job.expires_at <= datetime.now(UTC):
        raise HTTPException(410, "This download is no longer available.")
    if cancel:
        jobs.discard(db, job)
        return b""
    selection = EvidenceSelection.model_validate(job.selection)
    review = snapshot(db, account, user, selection, job_id=job_id)
    manifest = {
        **review.manifest,
        "job_id": str(job.id),
        "expires_at": job.expires_at.astimezone(UTC).isoformat(),
        "owner": str(user.id),
        "operator": str(operator) if operator else None,
    }
    key = record_signing.get_key_by_id(
        db, account_id=account.id, key_id=job.signature.get("key_id", "")
    )
    if (
        not key
        or not compare_digest(job.digest, record_signing.digest_of(manifest))
        or not record_signing.verify_signature_document(
            job.signature,
            public_key=key.public_key,
            payload_type=SCHEMA,
            digest=job.digest,
        )
    ):
        raise HTTPException(409, "Review the change again.")
    buffer = BytesIO()
    with tarfile.open(
        fileobj=buffer, mode="w:gz", format=tarfile.USTAR_FORMAT
    ) as archive:
        _add(archive, "manifest.json", canonical_manifest_json(manifest))
        for name, body in review.bodies.items():
            _add(archive, name, body)
        for name, file in review.files.items():
            _add(archive, name, verified_bytes(db, file))
        _add(archive, "signature.json", canonical_manifest_json(job.signature))
    if job.expires_at <= datetime.now(UTC):
        raise HTTPException(410, "This download expired.")
    jobs.discard(db, job, retrieved=True)
    return buffer.getvalue()
