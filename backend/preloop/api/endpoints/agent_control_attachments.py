"""Prompt attachments and remembered approval scopes for remote control.

Attachments: a client uploads a file with
``POST /agents/{agent_id}/control/attachments`` and names the returned id in
``attachment_ids`` on the prompt. The prompt carries only metadata and a
download path; the agent's plugin fetches the bytes with its own runtime
bearer from ``GET .../control/attachments/{attachment_id}/content``, so large
files never ride on the control channel.

Approval grants: ``GET``/``DELETE /agents/{agent_id}/approval-grants`` list
and revoke the "allow for this session" / "always allow" decisions made with
``scope`` on ``/approval-requests/{id}/approve``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Optional, Sequence
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_attachment,
    crud_approval_scope_grant,
    crud_managed_agent,
)
from preloop.models.db.session import get_db_session
from preloop.services.talk_capabilities import plugin_reports_capability
from preloop.utils.permissions import ensure_permission_in_oss, require_permission

router = APIRouter()

#: Largest single attachment.
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
#: Most attachments one prompt may carry.
MAX_ATTACHMENTS_PER_PROMPT = 5
#: How long an uploaded file waits for its prompt and the plugin's fetch.
ATTACHMENT_TTL = timedelta(hours=24)
#: Image types an agent can take inline; anything else is a plain file.
IMAGE_CONTENT_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
_IMAGE_MAGIC: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
}


class AgentControlAttachmentOut(BaseModel):
    """An uploaded attachment, ready to be named on a prompt."""

    attachment_id: UUID
    filename: str
    content_type: str
    kind: str
    size: int
    expires_at: datetime


class ApprovalScopeGrantOut(BaseModel):
    """A remembered approval decision."""

    id: UUID
    managed_agent_id: UUID
    runtime_session_id: Optional[UUID] = None
    tool_name: str
    scope: str
    created_by_user_id: Optional[UUID] = None
    source_approval_request_id: Optional[UUID] = None
    created_at: datetime


def _now() -> datetime:
    """Naive UTC now, matching the DateTime columns."""
    return datetime.now(UTC).replace(tzinfo=None)


def _agent_or_404(db: Session, user: models.User, agent_id: str) -> Any:
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(user.account_id), agent_id=agent_id
    )
    if agent is None:
        raise HTTPException(status_code=404, detail="Managed agent not found")
    return agent


def _looks_like(content_type: str, data: bytes) -> bool:
    """Whether image bytes start with the signature their type claims."""
    signatures = _IMAGE_MAGIC.get(content_type, ())
    if not any(data.startswith(signature) for signature in signatures):
        return False
    return content_type != "image/webp" or data[8:12] == b"WEBP"


def _safe_filename(name: Optional[str]) -> str:
    base = (name or "attachment").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return (base or "attachment")[:255]


@router.post(
    "/agents/{agent_id}/control/attachments",
    response_model=AgentControlAttachmentOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"description": "capability_unsupported"},
        413: {"description": "attachment_too_large"},
        415: {"description": "attachment_content_mismatch"},
    },
)
@require_permission("control_managed_agent")
def upload_agent_control_attachment(
    agent_id: str,
    file: UploadFile = File(...),
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> AgentControlAttachmentOut:
    """Upload one image or file to attach to the next prompt.

    Images need the ``attachments_image`` capability; any other file needs
    ``attachments_file``. Files over 10 MB are refused. Unused uploads expire
    after 24 hours.

    Raises:
        HTTPException: 404 unknown agent, 409 missing capability, 413 too
            large, 415 image bytes that do not match their type.
    """
    ensure_permission_in_oss(db, current_user, "control_managed_agent")
    agent = _agent_or_404(db, current_user, agent_id)
    content_type = (file.content_type or "application/octet-stream").lower()
    content_type = content_type.split(";", 1)[0].strip()[:127]
    kind = "image" if content_type in IMAGE_CONTENT_TYPES else "file"
    capability = f"attachments_{kind}"
    if not plugin_reports_capability(db, agent, capability):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "capability_unsupported",
                "capability": capability,
                "message": f"This agent's plugin does not report {capability}",
            },
        )
    data = file.file.read(MAX_ATTACHMENT_BYTES + 1)
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(
            status_code=413,
            detail={"code": "attachment_too_large", "limit": MAX_ATTACHMENT_BYTES},
        )
    if kind == "image" and not _looks_like(content_type, data):
        raise HTTPException(
            status_code=415, detail={"code": "attachment_content_mismatch"}
        )
    now = _now()
    crud_agent_control_attachment.delete_expired(db, now=now)
    row = crud_agent_control_attachment.create_attachment(
        db,
        account_id=current_user.account_id,
        managed_agent_id=agent.id,
        created_by_user_id=current_user.id,
        filename=_safe_filename(file.filename),
        content_type=content_type,
        kind=kind,
        data=data,
        expires_at=now + ATTACHMENT_TTL,
    )
    return AgentControlAttachmentOut(
        attachment_id=row.id,
        filename=row.filename,
        content_type=row.content_type,
        kind=row.kind,
        size=row.size,
        expires_at=row.expires_at,
    )


def attachment_download_path(agent_id: Any, attachment_id: Any) -> str:
    """Path the plugin fetches an attachment's bytes from."""
    return f"/api/v1/agents/{agent_id}/control/attachments/{attachment_id}/content"


def resolve_attachments(
    db: Session, account_id: Any, agent_id: Any, ids: Sequence[Any]
) -> list[dict[str, Any]]:
    """Turn prompt ``attachment_ids`` into envelope entries for the plugin.

    Args:
        db: Database session.
        account_id: Caller's account.
        agent_id: Agent the prompt goes to.
        ids: Attachment ids named on the prompt.

    Returns:
        One dict per attachment, in request order, with ``attachment_id``,
        ``filename``, ``content_type``, ``kind``, ``size`` and ``url`` (path
        the plugin fetches with its runtime bearer).

    Raises:
        HTTPException: 422 for too many ids, or an id that is unknown, expired
            or uploaded for another agent.
    """
    if not ids:
        return []
    if len(ids) > MAX_ATTACHMENTS_PER_PROMPT:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "too_many_attachments",
                "limit": MAX_ATTACHMENTS_PER_PROMPT,
            },
        )
    try:
        wanted = [UUID(str(value)) for value in ids]
    except ValueError:
        raise HTTPException(
            status_code=422, detail={"code": "attachment_not_found"}
        ) from None
    rows = {
        row.id: row
        for row in crud_agent_control_attachment.get_live(
            db,
            account_id=UUID(str(account_id)),
            managed_agent_id=UUID(str(agent_id)),
            ids=wanted,
            now=_now(),
        )
    }
    missing = [str(value) for value in wanted if value not in rows]
    if missing:
        raise HTTPException(
            status_code=422,
            detail={"code": "attachment_not_found", "attachment_ids": missing},
        )
    return [
        {
            "attachment_id": str(rows[value].id),
            "filename": rows[value].filename,
            "content_type": rows[value].content_type,
            "kind": rows[value].kind,
            "size": rows[value].size,
            "url": attachment_download_path(agent_id, rows[value].id),
        }
        for value in wanted
    ]


@router.get(
    "/agents/{agent_id}/control/attachments/{attachment_id}/content",
    response_class=Response,
    responses={
        200: {"content": {"application/octet-stream": {}}},
        401: {"description": "Missing or invalid runtime bearer"},
        404: {"description": "Unknown, expired, or another agent's attachment"},
    },
)
def download_agent_control_attachment(
    agent_id: UUID,
    attachment_id: UUID,
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db_session),
) -> Response:
    """Serve attachment bytes to the plugin of the agent it was uploaded for.

    Authenticated with the agent's runtime bearer, the same credential as
    the control WebSocket; a user token is not accepted.
    """
    from preloop.api.endpoints.agent_control import _load_control_identity

    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Runtime bearer token required")
    identity = _load_control_identity(db, authorization[7:])
    if str(identity.managed_agent_id) != str(agent_id):
        raise HTTPException(status_code=404, detail="Attachment not found")
    rows = crud_agent_control_attachment.get_live(
        db,
        account_id=UUID(str(identity.account_id)),
        managed_agent_id=UUID(str(identity.managed_agent_id)),
        ids=[attachment_id],
        now=_now(),
        with_data=True,
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Attachment not found")
    row = rows[0]
    safe_name = row.filename.replace('"', "")
    return Response(
        content=row.data,
        media_type=row.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


def attachment_preview_path(agent_id: Any, attachment_id: Any) -> str:
    """Path a signed-in client loads an attached image's thumbnail from."""
    return f"/api/v1/agents/{agent_id}/control/attachments/{attachment_id}/preview"


@router.get(
    "/agents/{agent_id}/control/attachments/{attachment_id}/preview",
    response_class=Response,
    responses={
        200: {"content": {kind: {} for kind in sorted(IMAGE_CONTENT_TYPES)}},
        404: {"description": "Unknown, expired, non-image or another account's"},
    },
)
@require_permission("view_runtime_sessions")
def preview_agent_control_attachment(
    agent_id: str,
    attachment_id: UUID,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Response:
    """Serve an attached image to a signed-in viewer of the agent's sessions.

    Used for the thumbnail under a sent prompt. Only images are served, and
    only until the attachment expires; clients fall back to the filename.

    Raises:
        HTTPException: 404 for an unknown agent, an expired or unknown
            attachment, or one that is not an image.
    """
    ensure_permission_in_oss(db, current_user, "view_runtime_sessions")
    agent = _agent_or_404(db, current_user, agent_id)
    rows = crud_agent_control_attachment.get_live(
        db,
        account_id=current_user.account_id,
        managed_agent_id=agent.id,
        ids=[attachment_id],
        now=_now(),
        with_data=True,
    )
    if not rows or rows[0].content_type not in IMAGE_CONTENT_TYPES:
        raise HTTPException(status_code=404, detail="Attachment not found")
    row = rows[0]
    return Response(
        content=row.data,
        media_type=row.content_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.get(
    "/agents/{agent_id}/approval-grants",
    response_model=list[ApprovalScopeGrantOut],
)
@require_permission("view_approvals")
def list_approval_scope_grants(
    agent_id: str,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[ApprovalScopeGrantOut]:
    """Active "allow for this session" and "always allow" grants of an agent."""
    ensure_permission_in_oss(db, current_user, "view_approvals")
    agent = _agent_or_404(db, current_user, agent_id)
    return [
        ApprovalScopeGrantOut.model_validate(grant, from_attributes=True)
        for grant in crud_approval_scope_grant.list_active_for_agent(
            db, account_id=current_user.account_id, managed_agent_id=agent.id
        )
    ]


@router.delete(
    "/agents/{agent_id}/approval-grants/{grant_id}",
    response_model=ApprovalScopeGrantOut,
)
@require_permission("decide_approvals")
def revoke_approval_scope_grant(
    agent_id: str,
    grant_id: UUID,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ApprovalScopeGrantOut:
    """Revoke one grant; the agent's next call of that tool asks again."""
    ensure_permission_in_oss(db, current_user, "decide_approvals")
    agent = _agent_or_404(db, current_user, agent_id)
    grant = crud_approval_scope_grant.revoke(
        db,
        account_id=current_user.account_id,
        managed_agent_id=agent.id,
        grant_id=grant_id,
    )
    if grant is None:
        raise HTTPException(status_code=404, detail="Grant not found")
    return ApprovalScopeGrantOut.model_validate(grant, from_attributes=True)
