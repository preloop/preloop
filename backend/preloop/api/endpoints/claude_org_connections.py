"""Admin API for Claude organizations delivered through org managed settings.

An account admin connects a Claude Team or Enterprise organization by its
UUID. The server mints the connection's binding key, and returns the JSON
the Claude admin pastes into claude.ai managed settings. From then on every
seat of that organization can call ``/anthropic/v1/*`` with its own Claude
subscription token; see :mod:`preloop.services.gateway_claude_seat_auth`.
Account admin only, the same rule as gateway identity providers. Create,
update and delete write audit rows.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from preloop.api.endpoints.gateway_identity_providers import require_account_admin
from preloop.config import settings
from preloop.models import models
from preloop.models.crud import (
    crud_account,
    crud_api_key,
    crud_audit_log,
    crud_claude_org_connection,
    crud_gateway_subject,
    crud_user,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.claude_org_connection import (
    ClaudeOrgConnectionCreate,
    ClaudeOrgConnectionRead,
    ClaudeOrgSeat,
    ClaudeOrgConnectionUpdate,
    ClaudeOrgManagedSettings,
)
from preloop.services import gateway_claude_seat_auth
from preloop.services.claude_org_settings import (
    NOTES,
    build_org_hooks_block,
    build_org_managed_settings,
)
from preloop.services.upstream_errors import is_transient_recorded_error

router = APIRouter(
    prefix="/account/claude-org-connections",
    tags=["Claude Organization Connections"],
)

AUDIT_CREATED = "claude_org_connection_created"
AUDIT_UPDATED = "claude_org_connection_updated"
AUDIT_DELETED = "claude_org_connection_deleted"


def _get_owned(
    db: Session, account_id: Any, connection_id: UUID
) -> models.ClaudeOrgConnection:
    connection = crud_claude_org_connection.get_in_account(
        db, connection_id=connection_id, account_id=account_id
    )
    if connection is None:
        raise HTTPException(status_code=404, detail="Claude organization not found")
    return connection


def _binding_key_owner(db: Session, current_user: models.User) -> Any:
    """The account's primary user when active, otherwise the caller.

    The binding key must outlive the admin who happened to connect the
    organization, so it belongs to the account owner when there is one.
    """
    account = crud_account.get(db, id=current_user.account_id)
    owner_id = getattr(account, "primary_user_id", None)
    if owner_id is not None:
        owner = crud_user.get(db, id=owner_id)
        if owner is not None and owner.is_active:
            return owner.id
    return current_user.id


def _audit(
    db: Session, user: models.User, action: str, connection_id: Any, details: dict
) -> None:
    crud_audit_log.log_action(
        db,
        account_id=user.account_id,
        user_id=user.id,
        action=action,
        resource_type="claude_org_connection",
        resource_id=str(connection_id),
        status="success",
        details=details,
        commit=False,
    )


def _summary(connection: models.ClaudeOrgConnection) -> dict[str, Any]:
    return {
        "name": connection.name,
        "claude_organization_uuid": connection.claude_organization_uuid,
        "allowed_email_domains": list(connection.allowed_email_domains or []),
        "enabled": connection.enabled,
    }


def _utc(value: datetime) -> datetime:
    """Treat a naive database timestamp as UTC."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _read_connection(
    connection: models.ClaudeOrgConnection,
    failure: tuple[int, str | None, datetime, int | None, str | None] | None,
    seats: tuple[int, datetime] | None = None,
) -> ClaudeOrgConnectionRead:
    """Add the latest routing failure and the seats seen to the admin response.

    The seat count is how an admin learns that the pasted settings took
    effect: a seat is recorded on its first request through the gateway.
    """
    result = ClaudeOrgConnectionRead.model_validate(connection)
    if failure is not None:
        count, detail, timestamp, status_code, error_type = failure
        result.failure_count, result.last_error = count, detail
        result.last_error_at = _utc(timestamp)
        result.last_error_status_code = status_code
        result.last_error_type = error_type
        if status_code is not None:
            result.last_error_transient = is_transient_recorded_error(
                status_code, detail
            )
    if seats is not None:
        result.seat_count, latest = seats
        result.last_seat_at = _utc(latest)
    return result


def _seat_summaries(
    db: Session, account_id: Any, connections: list[models.ClaudeOrgConnection]
) -> dict[str, tuple[int, datetime]]:
    return crud_gateway_subject.summaries_for_keys(
        db, account_id=account_id, api_key_ids=[row.api_key_id for row in connections]
    )


@router.get("", response_model=List[ClaudeOrgConnectionRead])
def list_claude_org_connections(
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> List[ClaudeOrgConnectionRead]:
    """List the account's connected Claude organizations."""
    connections = crud_claude_org_connection.list_for_account(
        db, account_id=current_user.account_id
    )
    failures = crud_audit_log.claude_seat_failure_summaries(
        db,
        account_id=current_user.account_id,
        api_key_ids=[row.api_key_id for row in connections],
    )
    seats = _seat_summaries(db, current_user.account_id, connections)
    return [
        _read_connection(
            row,
            failures.get(str(row.api_key_id)),
            seats.get(str(row.api_key_id)),
        )
        for row in connections
    ]


@router.post(
    "",
    response_model=ClaudeOrgConnectionRead,
    status_code=status.HTTP_201_CREATED,
    responses={409: {"description": "Organization already connected to this account"}},
)
def create_claude_org_connection(
    payload: ClaudeOrgConnectionCreate,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgConnectionRead:
    """Connect a Claude organization; one organization maps to one account."""
    if crud_claude_org_connection.get_for_account_org(
        db,
        account_id=current_user.account_id,
        claude_organization_uuid=payload.claude_organization_uuid,
    ):
        raise HTTPException(
            status_code=409, detail="This Claude organization is already connected"
        )
    api_key, _secret = crud_api_key.create_runtime_key(
        db,
        name=f"Claude organization: {payload.name}",
        account_id=current_user.account_id,
        user_id=_binding_key_owner(db, current_user),
        scopes=[],
        context_data={"claude_organization_uuid": payload.claude_organization_uuid},
        commit=False,
    )
    try:
        connection = crud_claude_org_connection.create_for_account(
            db,
            account_id=current_user.account_id,
            api_key_id=api_key.id,
            fields=payload.model_dump(),
            commit=False,
        )
        _audit(db, current_user, AUDIT_CREATED, connection.id, _summary(connection))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="This Claude organization is already connected"
        ) from exc
    db.refresh(connection)
    gateway_claude_seat_auth.default_profile_cache.clear()
    return ClaudeOrgConnectionRead.model_validate(connection)


@router.patch("/{connection_id}", response_model=ClaudeOrgConnectionRead)
def update_claude_org_connection(
    connection_id: UUID,
    payload: ClaudeOrgConnectionUpdate,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgConnectionRead:
    """Rename, change allowed domains, or enable and disable a connection."""
    connection = _get_owned(db, current_user.account_id, connection_id)
    changes = {k: v for k, v in payload.model_dump(exclude_unset=True).items()}
    if any(value is None for value in changes.values()):
        raise HTTPException(status_code=422, detail="Fields cannot be null")
    crud_claude_org_connection.update_connection(
        db, connection=connection, fields=changes, commit=False
    )
    _audit(db, current_user, AUDIT_UPDATED, connection.id, _summary(connection))
    db.commit()
    db.refresh(connection)
    failures = crud_audit_log.claude_seat_failure_summaries(
        db, account_id=current_user.account_id, api_key_ids=[connection.api_key_id]
    )
    seats = _seat_summaries(db, current_user.account_id, [connection])
    return _read_connection(
        connection,
        failures.get(str(connection.api_key_id)),
        seats.get(str(connection.api_key_id)),
    )


@router.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_claude_org_connection(
    connection_id: UUID,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> None:
    """Disconnect; seats get 401 on their next request.

    The binding key is deactivated, not deleted, so usage and gateway
    subjects recorded under it stay readable.
    """
    connection = _get_owned(db, current_user.account_id, connection_id)
    api_key = crud_api_key.get(db, id=connection.api_key_id)
    summary = _summary(connection)
    crud_claude_org_connection.delete_connection(
        db, connection=connection, commit=False
    )
    if api_key is not None:
        api_key.is_active = False
        db.add(api_key)
    _audit(db, current_user, AUDIT_DELETED, connection_id, summary)
    db.commit()


@router.get("/{connection_id}/seats", response_model=List[ClaudeOrgSeat])
def list_claude_org_seats(
    connection_id: UUID,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> List[ClaudeOrgSeat]:
    """Seats that have called the gateway through this connection, newest first.

    Capped at 200 rows; ``seat_count`` on the connection is the full count.
    """
    connection = _get_owned(db, current_user.account_id, connection_id)
    subjects = crud_gateway_subject.list_for_key(
        db, account_id=current_user.account_id, api_key_id=connection.api_key_id
    )
    return [
        ClaudeOrgSeat(
            email=row.email,
            linked_user_id=row.linked_user_id,
            first_seen_at=_utc(row.first_seen_at),
            last_seen_at=_utc(row.last_seen_at),
        )
        for row in subjects
    ]


@router.get(
    "/{connection_id}/managed-settings", response_model=ClaudeOrgManagedSettings
)
def get_claude_org_managed_settings(
    connection_id: UUID,
    request: Request,
    current_user: models.User = Depends(require_account_admin),
    db: Session = Depends(get_db_session),
) -> ClaudeOrgManagedSettings:
    """The JSON for claude.ai > Claude Code > Managed settings."""
    connection = _get_owned(db, current_user.account_id, connection_id)
    base_url = (settings.preloop_url or "").strip().rstrip("/") or str(
        request.base_url
    ).rstrip("/")
    return ClaudeOrgManagedSettings(
        tool_governance_settings=build_org_managed_settings(base_url),
        managed_settings=build_org_managed_settings(
            base_url,
            gateway_claude_seat_auth.connection_header_value(connection.id),
        ),
        hooks_block=build_org_hooks_block(),
        notes=list(NOTES),
    )
