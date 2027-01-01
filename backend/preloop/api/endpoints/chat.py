"""Verified chat connection management and authenticated provider ingress."""

from __future__ import annotations
import hashlib
import json
import os
import time
from urllib.parse import parse_qs, urlencode
import secrets
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from anyio import from_thread
from fastapi import (
    BackgroundTasks,
    Response,
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
)
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.auth.permissions import has_permission
from preloop.models import models
from preloop.models.crud import crud_chat, crud_account, crud_audit_log
from preloop.models.crud.permission import holds_permission
from preloop.services.chat_approval_context import CONTENT_SETTING, content_settings
from preloop.models.db.session import get_db_session
from preloop.services.chat_providers import (
    LINKED_APPROVER_AUTH_ERROR,
    ChatProviderConfig,
    ChatProviderError,
    ingress_limit,
    validate_mattermost_url,
    discover_mattermost_bot_user_id,
    verify_ingress,
    verify_slack_signature,
)
from preloop.services.chat_setup import SLACK_LIFECYCLE_EVENTS
from preloop.utils.audit import log_config_change
from preloop.utils.encryption import encrypt_value, decrypt_value
from preloop.utils.permissions import require_permission, ensure_permission_in_oss

router = APIRouter(prefix="/chat", tags=["Chat"])
MANAGE_PERMISSION = "manage_policies"


class ConnectionCreate(BaseModel):
    provider: Literal["slack", "mattermost", "discord"]
    workspace_id: str = Field(min_length=1, max_length=256)
    name: str = Field(default="", max_length=120)
    verification_secret: str = Field(min_length=1, max_length=1024)
    bot_token: str = Field(min_length=1, max_length=4096)
    bot_user_id: str = Field(default="", max_length=256)
    base_url: str = Field(default="", max_length=2048)

    @model_validator(mode="after")
    def default_connection_name(self) -> ConnectionCreate:
        """Allow clients to omit the display name or submit a blank input."""
        provider_name = {
            "slack": "Slack",
            "mattermost": "Mattermost",
            "discord": "Discord",
        }
        self.name = self.name.strip() or f"Preloop {provider_name[self.provider]} bot"
        return self


class ConnectionUpdate(BaseModel):
    enabled: bool | None = None
    default_flow_id: UUID | None = None


def provider_config(connection: models.ChatConnection) -> ChatProviderConfig:
    credentials = json.loads(decrypt_value(connection.credentials_encrypted))
    if connection.slack_oauth_install:
        credentials["verification_secret"] = os.getenv("CHAT_SLACK_SIGNING_SECRET", "")
    return ChatProviderConfig(
        provider=connection.provider,
        workspace_id=connection.workspace_id,
        **credentials,
    )


def require_active_account(db: Session, user: models.User) -> models.Account:
    account = crud_account.get(db, id=user.account_id)
    if account is None or not account.is_active:
        raise HTTPException(403, "Account is unavailable")
    return account


def get_connection(
    db: Session, connection_id: UUID, user: models.User
) -> models.ChatConnection:
    require_active_account(db, user)
    connection = crud_chat.connections.get(
        db, connection_id, account_id=str(user.account_id)
    )
    if connection is None:
        raise HTTPException(404, "Connection not found")
    return connection


def public_connection(
    db: Session,
    connection: models.ChatConnection,
    user: models.User,
    state: tuple[models.ChatIdentity | None, models.ChatListener | None] | None = None,
) -> dict[str, Any]:
    if state is None:
        identity = crud_chat.identity(db, connection.id, user_id=user.id)
        health = crud_chat.listeners.get_multi(db, connection_id=connection.id, limit=1)
        worker = health[0] if health else None
    else:
        identity, worker = state
    fresh = bool(
        worker and worker.lease_until and worker.lease_until > datetime.utcnow()
    )
    ready = bool(
        worker
        and worker.lease_until
        and worker.lease_until > datetime.utcnow()
        and worker.status in {"connected", "worker_ready"}
    )
    return {
        "id": str(connection.id),
        "provider": connection.provider,
        "workspace_id": connection.workspace_id,
        "slack_app_id": connection.slack_app_id,
        "open_dm_url": "https://slack.com/app_redirect?"
        + urlencode({"app": connection.slack_app_id, "team": connection.workspace_id})
        if connection.provider == "slack" and connection.slack_app_id
        else None,
        "external_user_label": (identity.provider_state or {}).get("handle")
        if identity
        else None,
        "name": connection.name,
        "enabled": connection.enabled,
        "default_flow_id": str(connection.default_flow_id)
        if connection.default_flow_id
        else None,
        "configured": True,
        "worker_ready": ready and connection.enabled,
        "worker_status": worker.status if fresh else "waiting",
        "callback_seen": bool(worker and worker.last_event_at),
        "transport": "direct_message"
        if connection.provider == "mattermost"
        and not provider_config(connection).verification_secret
        else "events",
        "linked": identity is not None,
        "approval_notifications": bool(identity and identity.approval_notifications),
        "external_user_id": identity.external_user_id if identity else None,
        "ingress_url": "/api/v1/chat/slack/events"
        if connection.slack_oauth_install
        else f"/api/v1/chat/ingress/{connection.id}",
    }


class ContentUpdate(BaseModel):
    """Change one destination without overwriting a concurrent change to the other."""

    destination: Literal["direct_messages", "channels"]
    enabled: bool = Field(strict=True)


def _content_admin(db: Session, user: models.User, account: models.Account) -> bool:
    """Require a real admin grant even on installations with permissive defaults."""
    return bool(
        user.is_active
        and account.is_active
        and account.id == user.account_id
        and (
            account.primary_user_id == user.id
            or holds_permission(db, user, "manage_account")
        )
    )


@router.patch("/approval-content")
@require_permission("manage_account")
def update_approval_content(
    payload: ContentUpdate,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, bool]:
    """Save an account choice and audit only the two boolean values."""
    account = crud_account.lock_for_update(db, account_id=current_user.account_id)
    if not account or not _content_admin(db, current_user, account):
        raise HTTPException(403, "Account administrator required")
    before = content_settings(account)
    key = payload.destination
    if before[key] == payload.enabled:
        return before
    metadata = dict(account.meta_data or {})
    metadata[CONTENT_SETTING] = {
        **(metadata.get(CONTENT_SETTING) or {}),
        key: payload.enabled,
    }
    crud_account.save_metadata(db, account=account, meta_data=metadata)
    crud_audit_log.log_action(
        db,
        account_id=account.id,
        user_id=current_user.id,
        action="chat_approval_content_updated",
        resource_type="account_settings",
        resource_id=CONTENT_SETTING,
        status="success",
        details={key: {"from": before[key], "to": payload.enabled}},
        commit=False,
    )
    db.commit()
    return {**before, key: payload.enabled}


@router.get("/connections")
def list_connections(
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
    cursor: UUID | None = None,
    limit: Annotated[int | None, Query(ge=1, le=50)] = None,
    q: Annotated[str, Query(max_length=200)] = "",
    visibility: Literal["all", "linked", "notifications"] = "all",
    count_only: bool = False,
) -> dict[str, Any]:
    """Read the scoped workspace directory or count the same filtered set."""
    account = require_active_account(db, current_user)
    if visibility == "all" and limit is None and not (count_only or cursor or q):
        connections = crud_chat.connections.get_multi(
            db, account_id=str(current_user.account_id), limit=100
        )
    else:
        page = crud_chat.page_connections(
            db,
            current_user.account_id,
            current_user.id,
            visibility=visibility,
            search=q,
            cursor=cursor,
            limit=limit or 50,
            count_only=count_only,
        )
        if isinstance(page, dict):
            return page
        connections = page
    states = crud_chat.connection_states(
        db, [item.id for item in connections], current_user.id
    )
    can_manage = has_permission(current_user, MANAGE_PERMISSION, db)
    delivery_statuses = crud_chat.approval_delivery_statuses(
        db,
        current_user.account_id,
        current_user.id,
        [item.id for item in connections],
        include_channels=can_manage,
    )
    return {
        "connections": [
            {
                **public_connection(db, item, current_user, states[item.id]),
                "approval_delivery": delivery_statuses.get(item.id, {}),
            }
            for item in connections
        ],
        "can_manage": can_manage,
        "approval_content": content_settings(account)
        if visibility == "all" and _content_admin(db, current_user, account)
        else None,
        "providers_connected": crud_chat.connected_providers(
            db, current_user.account_id
        ),
    }


@router.post("/connections", status_code=201)
@require_permission(MANAGE_PERMISSION)
def create_connection(
    payload: ConnectionCreate,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    require_active_account(db, current_user)
    ensure_permission_in_oss(db, current_user, MANAGE_PERMISSION)
    if not has_permission(current_user, MANAGE_PERMISSION, db):
        raise HTTPException(403, "Connection management permission required")
    if payload.provider == "mattermost":
        try:
            validate_mattermost_url(payload.base_url)
            if not payload.bot_user_id:
                payload.bot_user_id = from_thread.run(
                    discover_mattermost_bot_user_id, payload.base_url, payload.bot_token
                )
        except ChatProviderError as exc:
            raise HTTPException(422, str(exc)) from exc
    if payload.provider == "discord":
        try:
            if len(bytes.fromhex(payload.verification_secret)) != 32:
                raise ValueError()
        except ValueError as exc:
            raise HTTPException(
                422, "Discord requires a 32-byte hexadecimal public key"
            ) from exc
    if payload.provider == "slack":
        try:
            crud_chat.reserve_slack_connection(
                db, current_user.account_id, payload.workspace_id
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    credentials = {
        key: getattr(payload, key)
        for key in ("verification_secret", "bot_token", "bot_user_id", "base_url")
    }
    connection = crud_chat.connections.create(
        db,
        obj_in={
            "account_id": current_user.account_id,
            "provider": payload.provider,
            "workspace_id": payload.workspace_id,
            "name": payload.name,
            "credentials_encrypted": encrypt_value(json.dumps(credentials)),
        },
    )
    log_config_change(
        db,
        user=current_user,
        config_type="chat_connection",
        action="created",
        new_value={
            "id": str(connection.id),
            "provider": connection.provider,
            "name": connection.name,
        },
    )
    return public_connection(db, connection, current_user)


@router.patch("/connections/{connection_id}")
@require_permission(MANAGE_PERMISSION)
def update_connection(
    connection_id: UUID,
    payload: ConnectionUpdate,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    require_active_account(db, current_user)
    ensure_permission_in_oss(db, current_user, MANAGE_PERMISSION)
    if not has_permission(current_user, MANAGE_PERMISSION, db):
        raise HTTPException(403, "Connection management permission required")
    connection = get_connection(db, connection_id, current_user)
    if payload.default_flow_id is not None:
        from preloop.models.crud import crud_flow

        flow = crud_flow.get(
            db, id=payload.default_flow_id, account_id=current_user.account_id
        )
        from preloop.services.read_only_review import read_only_review

        if (
            flow is None
            or not flow.chat_alias
            or not flow.is_enabled
            or read_only_review(flow.git_clone_config)
        ):
            raise HTTPException(
                422, "Default flow must be enabled and opted in to chat"
            )
    changes = payload.model_dump(exclude_unset=True)
    if "enabled" in changes and changes["enabled"] is None:
        raise HTTPException(422, "Enabled must be a boolean")
    if (
        connection.provider == "slack"
        and changes.get("enabled")
        and not connection.enabled
    ):
        try:
            crud_chat.reserve_slack_connection(
                db,
                current_user.account_id,
                connection.workspace_id,
                exclude=connection.id,
                central=connection.slack_oauth_install,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    connection = crud_chat.connections.update(db, db_obj=connection, obj_in=changes)
    if not connection.enabled:
        crud_chat.close_bindings(db, connection.id)
    return public_connection(db, connection, current_user)


@router.get("/connections/{connection_id}/slack-channels")
def slack_channels(
    connection_id: UUID,
    cursor: str = Query("", max_length=1024),
    selected_channel: str = Query("", pattern=r"^([CG][A-Z0-9]{2,30})?$"),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """List bot channels and resolve the saved destination on the first page."""
    from preloop.services.chat_setup import provider_request, slack_channel_name

    connection = get_connection(db, connection_id, current_user)
    if not connection.enabled or connection.provider != "slack":
        raise HTTPException(404, "Slack connection unavailable")
    ensure_permission_in_oss(db, current_user, "manage_approval_routes")
    if not has_permission(current_user, "manage_approval_routes", db):
        raise HTTPException(403, "Workflow management permission required")
    params = urlencode(
        {
            "types": "public_channel,private_channel",
            "exclude_archived": "true",
            "limit": 20,
            "cursor": cursor,
        }
    )
    try:
        page = from_thread.run(
            provider_request,
            provider_config(connection),
            "GET",
            "/users.conversations?" + params,
        )
    except ChatProviderError as exc:
        raise HTTPException(
            422,
            "Unable to list channels. Reinstall with the current manifest or enter a channel ID.",
        ) from exc
    channels = [{"id": c["id"], "name": c["name"]} for c in page["channels"]]
    if (
        selected_channel
        and not cursor
        and not any(channel["id"] == selected_channel for channel in channels)
    ):
        name = from_thread.run(
            slack_channel_name, provider_config(connection), selected_channel
        )
        if name:
            channels.append({"id": selected_channel, "name": name})
    return {
        "channels": channels,
        "next_cursor": page.get("response_metadata", {}).get("next_cursor", ""),
    }


class SlackLink(BaseModel):
    slack_user_id: str = Field(min_length=1, max_length=256)
    proof: str = Field(min_length=40, max_length=64)


class SlackConfirmation(SlackLink):
    approval_notifications: bool = False


@router.post("/connections/{connection_id}/slack-link/preview")
def preview_slack_link(
    connection_id: UUID,
    payload: SlackLink,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Describe the signed offer before the member consents."""
    connection = get_connection(db, connection_id, current_user)
    try:
        offer = crud_chat.slack_offer(
            db, connection, current_user, payload.proof, payload.slack_user_id
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    own = crud_chat.identity(db, connection.id, user_id=current_user.id)
    return {
        "slack_user_label": offer.payload.get("handle"),
        "slack_user_id": offer.external_user_id,
        "workspace_name": connection.name,
        "workspace_id": connection.workspace_id,
        "expires_at": offer.next_attempt_at.isoformat() + "Z",
        "already_linked": (
            "this" if own.external_user_id == offer.external_user_id else "other"
        )
        if own
        else None,
    }


@router.post("/connections/{connection_id}/slack-link")
def accept_slack_link(
    connection_id: UUID,
    payload: SlackConfirmation,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Consume an ephemeral Slack offer after explicit console confirmation."""
    connection = get_connection(db, connection_id, current_user)
    try:
        identity = crud_chat.accept_slack_link(
            db,
            connection,
            current_user,
            payload.proof,
            payload.slack_user_id,
            payload.approval_notifications,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "linked": True,
        "external_user_label": (identity.provider_state or {}).get("handle"),
    }


@router.post("/connections/{connection_id}/link-code")
def create_link_code(
    connection_id: UUID,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, str]:
    connection = get_connection(db, connection_id, current_user)
    if not connection.enabled:
        raise HTTPException(409, "Connection is disabled")
    return _issue_link_code(db, connection, current_user, approval_notifications=False)


class ApprovalPreference(BaseModel):
    """The member's private approval delivery choice."""

    enabled: bool


@router.put("/connections/{connection_id}/approval-notifications")
def set_approval_notifications(
    connection_id: UUID,
    preference: ApprovalPreference,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Update a member's preference or issue their private pairing instruction."""
    connection = get_connection(db, connection_id, current_user)
    if not connection.enabled:
        raise HTTPException(409, "Connection is disabled")
    if not preference.enabled:
        # Wait for any in-flight proof consumption before looking up its pairing.
        crud_chat.invalidate_codes(db, connection.id, current_user.id)
    identity = crud_chat.identity(db, connection.id, user_id=current_user.id)
    if preference.enabled and identity is None:
        return {
            "enabled": False,
            "link": _issue_link_code(
                db, connection, current_user, approval_notifications=True
            ),
        }
    if identity:
        crud_chat.identities.update(
            db, db_obj=identity, obj_in={"approval_notifications": preference.enabled}
        )
    return {"enabled": preference.enabled}


@router.post("/connections/{connection_id}/test-approval", status_code=202)
def send_test_approval(
    connection_id: UUID,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, str]:
    """Queue a private delivery check addressed to the signed-in member."""
    connection = get_connection(db, connection_id, current_user)
    if not connection.enabled:
        raise HTTPException(409, "Connection is disabled")
    identity = crud_chat.identity(db, connection.id, user_id=current_user.id)
    if identity is None:
        raise HTTPException(409, "Link your chat account before sending a test")
    row = crud_chat.receive(
        db,
        connection=connection,
        event_id=f"approval-test:{uuid4()}",
        external_user_id=identity.external_user_id,
        user_id=current_user.id,
        payload={"approval_test": True, "actor_id": str(current_user.id)},
    )
    return {"id": str(row.id)}


def _issue_link_code(
    db: Session,
    connection: models.ChatConnection,
    current_user: models.User,
    *,
    approval_notifications: bool,
) -> dict[str, str]:
    """Bind the pending preference to the same single-use proof as pairing."""
    crud_chat.invalidate_codes(db, connection.id, current_user.id)
    code = secrets.token_urlsafe(32)
    expires_at = datetime.utcnow() + timedelta(minutes=10)
    crud_chat.codes.create(
        db,
        obj_in={
            "account_id": current_user.account_id,
            "connection_id": connection.id,
            "user_id": current_user.id,
            "digest": hashlib.sha256(code.encode()).hexdigest(),
            "approval_notifications": approval_notifications,
            "expires_at": expires_at,
        },
    )
    return {
        "code": code,
        "expires_at": expires_at.isoformat() + "Z",
        "instruction": {
            "slack": "Send a plain direct message: link CODE",
            "teams": "Open the Preloop app in Teams and send a personal message: link CODE",
            "mattermost": "Send a private direct message to the bot: link CODE"
            if not provider_config(connection).verification_secret
            else "Run /preloop /link CODE; the command response is private.",
            "discord": "Run /preloop with message: /link CODE; the command response is private.",
        }[connection.provider],
    }


@router.delete("/connections/{connection_id}/identity", status_code=204)
def unlink_identity(
    connection_id: UUID,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> None:
    connection = get_connection(db, connection_id, current_user)
    crud_chat.invalidate_codes(db, connection.id, current_user.id)
    identity = crud_chat.identity(db, connection.id, user_id=current_user.id)
    if identity:
        crud_chat.close_bindings(
            db,
            connection.id,
            external_user_id=identity.external_user_id,
            owner_user_id=current_user.id,
        )
        crud_chat.audit_identity(db, connection, identity, linked=False)
        crud_chat.identities.delete(db, id=identity.id)


def _delivery_item(
    row: models.ChatWork,
    provider: str,
    decision: tuple[str, datetime | None, datetime | None] | None,
) -> dict[str, Any]:
    """Describe the provider post separately from the durable worker's lifecycle."""
    status, resolved, deadline = decision or (None, None, None)
    if status == "expired" and resolved is None:
        resolved = deadline
    return {
        "id": str(row.id),
        "status": row.status,
        "created_at": row.created_at.isoformat() + "Z",
        "updated_at": row.updated_at.isoformat() + "Z",
        "sent": bool(row.provider_message_id),
        "sent_at": row.payload.get("delivered_at"),
        "decision": status,
        "resolved_at": resolved.isoformat() + "Z" if resolved else None,
        "destination": row.delivery_destination(provider),
        "last_error": (
            LINKED_APPROVER_AUTH_ERROR
            if row.last_error == "Action denied or unavailable (401)"
            and row.payload.get("personal_approval")
            else row.last_error
        ),
    }


@router.get("/connections/{connection_id}/deliveries")
def list_deliveries(
    connection_id: UUID,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
    delivery_id: UUID | None = None,
    cursor: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 50,
    count_only: bool = False,
) -> dict[str, Any]:
    """Show this member's delivery history, or poll one specific test."""
    connection = get_connection(db, connection_id, current_user)
    from preloop.api.endpoints.approval_requests import check_global_approval_permission

    try:
        check_global_approval_permission(
            "view_approvals", current_user=current_user, db=db
        )
        can_view_decisions = True
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        can_view_decisions = False
    rows = crud_chat.recent_deliveries(
        db,
        account_id=current_user.account_id,
        connection_id=connection.id,
        user_id=current_user.id,
        cursor=cursor,
        limit=limit,
        count_only=count_only,
        delivery_id=delivery_id,
        include_channels=can_view_decisions
        and has_permission(current_user, MANAGE_PERMISSION, db),
    )
    if isinstance(rows, dict):
        return rows
    request_ids = {
        row.id: UUID(request_id)
        for row in rows
        if row.status != "cancelled"
        and (
            request_id := row.payload.get("slack_approval")
            or row.payload.get("approval_request_id")
        )
    }
    outcomes = (
        crud_chat.receipt_decisions(
            db, current_user.account_id, set(request_ids.values())
        )
        if request_ids and can_view_decisions
        else {}
    )
    return {
        "deliveries": [
            _delivery_item(
                row, connection.provider, outcomes.get(str(request_ids.get(row.id)))
            )
            for row in rows
        ]
    }


async def _read_ingress_body(request: Request, provider: str = "") -> bytes:
    """Read a provider body, refusing it once it passes the event limit."""
    limit = ingress_limit(provider, request.headers.get("content-type", ""))
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > limit:
            raise HTTPException(413, "Event is too large")
    return bytes(raw)


def _retire_uninstalled_slack(
    db: Session, team: str, body: dict[str, Any], event: dict[str, Any]
) -> None:
    """Release a workspace after Slack reports the managed app's removal.

    ``app_uninstalled`` retires every managed connection for the workspace;
    ``tokens_revoked`` only those whose bot user lost its token. A connection
    installed after the notice was raised is never retired by it, because
    Slack retries an undelivered event for up to an hour.

    Args:
        db: Database session.
        team: Verified Slack workspace ID.
        body: Verified event envelope.
        event: The lifecycle event.
    """
    event_time = body.get("event_time")
    if not team or not isinstance(event_time, int | float):
        return
    bots: set[str] | None = None
    if event.get("type") == "tokens_revoked":
        tokens = event.get("tokens")
        listed = tokens.get("bot") if isinstance(tokens, dict) else None
        bots = {bot for bot in listed or [] if isinstance(bot, str)}
        if not bots:
            return
    stale = []
    for row in crud_chat.managed_slack_connections(db, team):
        config = provider_config(row)
        # Slack reports whole seconds; a same-second tie retires (fails closed).
        if int(config.slack_installed_at) > event_time:
            continue
        if bots is None or config.bot_user_id in bots:
            stale.append(row.id)
    crud_chat.retire_slack_connections(db, team, stale)


@router.post("/slack/events", response_model=dict[str, Any])
def slack_app_ingress(
    request: Request, db: Session = Depends(get_db_session)
) -> dict[str, Any] | Response:
    """Route the centrally operated Slack app using the verified workspace ID."""
    raw = from_thread.run(_read_ingress_body, request, "slack")
    secret = os.getenv("CHAT_SLACK_SIGNING_SECRET", "")
    try:
        verify_slack_signature(secret, raw, request.headers, time.time())
        if (
            request.headers.get("content-type", "").split(";")[0]
            == "application/x-www-form-urlencoded"
        ):
            body = json.loads(parse_qs(raw.decode(), max_num_fields=1)["payload"][0])
            team = body["team"]["id"]
        else:
            body = json.loads(raw)
            team = body.get("team_id", "")
        if not isinstance(team, str):
            raise ValueError("Invalid Slack workspace")
        if body.get("type") == "url_verification":
            return verify_ingress(
                ChatProviderConfig("slack", team, secret, ""), raw, request.headers
            ).acknowledgement
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        raise HTTPException(401, "Invalid Slack request") from exc
    event = body.get("event") if body.get("type") == "event_callback" else None
    if isinstance(event, dict) and event.get("type") in SLACK_LIFECYCLE_EVENTS:
        _retire_uninstalled_slack(db, team, body, event)
        return {"ok": True}
    matches = crud_chat.connections.get_multi(
        db,
        provider="slack",
        workspace_id=team,
        enabled=True,
        slack_oauth_install=True,
        limit=1,
    )
    if len(matches) != 1:
        raise HTTPException(404, "Slack installation unavailable")
    return _ingest_active(db, request, matches[0], raw)


@router.post("/ingress/{connection_id}", response_model=dict[str, Any])
def ingest(
    connection_id: UUID,
    request: Request,
    db: Session = Depends(get_db_session),
) -> dict[str, Any] | Response:
    """Accept one verified provider event.

    The handler is synchronous so the session checkout stays on the
    threadpool. The request stream is read on the event loop.
    """
    connection = crud_chat.connections.get(db, connection_id)
    if connection is None:
        draft = crud_chat.drafts.get(db, connection_id)
        if draft and not draft.consumed_at and draft.expires_at > datetime.utcnow():
            account = crud_account.get(db, id=draft.account_id)
            if not account or not account.is_active:
                raise HTTPException(404, "Connection not found")
            state = json.loads(decrypt_value(draft.state_encrypted))
            from preloop.api.endpoints.chat_setup import draft_config

            raw = from_thread.run(_read_ingress_body, request)
            try:
                if draft.provider == "slack" and state.get("manual") is True:
                    # Slack checks a newly reserved URL before the app exists.
                    # Echo a bounded challenge only. Never record activity,
                    # enqueue work, or accept an identity without a signature.
                    body = json.loads(raw)
                    if (
                        isinstance(body, dict)
                        and body.get("type") == "url_verification"
                    ):
                        challenge = body.get("challenge")
                        if isinstance(challenge, str) and 0 < len(challenge) <= 256:
                            return {"challenge": challenge}
                ingress = verify_ingress(
                    draft_config(draft.provider, state), raw, request.headers
                )
                # A draft accepts provider verification challenges only.
                if (
                    draft.provider == "slack" and "challenge" in ingress.acknowledgement
                ) or (
                    draft.provider == "discord"
                    and ingress.acknowledgement == {"type": 1}
                ):
                    return ingress.acknowledgement
            except (ChatProviderError, ValueError, RecursionError):
                pass
        raise HTTPException(404, "Connection not found")
    return _ingest_active(
        db,
        request,
        connection,
        from_thread.run(_read_ingress_body, request, connection.provider),
    )


def _ingest_active(
    db: Session, request: Request, connection: models.ChatConnection, raw: bytes
) -> dict[str, Any] | Response:
    """Dispatch a verified event only for a currently active account and installation."""
    if not connection.enabled:
        raise HTTPException(404, "Connection not found")
    account = crud_account.get(db, id=connection.account_id)
    if account is None or not account.is_active:
        raise HTTPException(404, "Connection not found")
    try:
        keys = None
        if connection.provider == "teams":
            from preloop.services.teams_auth import signing_keys

            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() != "bearer":
                raise ChatProviderError("Invalid Teams token")
            keys = from_thread.run(signing_keys, token)
        ingress = verify_ingress(
            provider_config(connection), bytes(raw), request.headers, signing_keys=keys
        )
    except (ChatProviderError, ValueError) as exc:
        raise HTTPException(401, "Invalid provider request") from exc
    crud_chat.record_ingress(db, connection.id, slack_app_id=ingress.slack_app_id)
    if ingress.interaction and connection.provider == "mattermost":
        from preloop.services.mattermost_approvals import handle_action

        try:
            return handle_action(db, connection, ingress.interaction)
        except ChatProviderError as exc:
            raise HTTPException(400, "Mattermost action unavailable") from exc
    if ingress.interaction:
        from preloop.services.slack_approvals import handle_interaction

        try:
            background = BackgroundTasks()
            handle_interaction(
                db,
                connection,
                provider_config(connection),
                ingress.interaction,
                background,
            )
            return Response(status_code=200, background=background)
        except ChatProviderError as exc:
            raise HTTPException(400, "Slack interaction unavailable") from exc
    if ingress.event:
        event = ingress.event
        text = event.text
        if connection.provider == "slack":
            bot_id = provider_config(connection).bot_user_id
            mention = f"<@{bot_id}>"
            if bot_id and text.startswith(mention):
                text = text[len(mention) :].strip()
        plain_text = text if not text.startswith("/") else None
        if connection.provider in {"slack", "teams"}:
            verb = text.split(maxsplit=1)[0] if text else ""
            if text.strip() in {"end", "status"}:
                text = "/" + text.strip()
            elif (verb == "link" and len(text.split()) == 2) or verb in {
                "note",
                "message",
                "approve",
                "deny",
                "answer",
                "ask",
                "help",
            }:
                text = "/" + text.strip()
        payload = {
            "text": text,
            "private": event.is_private,
            "channel_id": event.channel_id,
            "thread_id": event.thread_id,
        }
        if (
            connection.provider in {"slack", "teams"}
            and plain_text is not None
            and not text.startswith("/link")
        ):
            payload["plain_text"] = plain_text
        if connection.provider == "teams":
            payload["service_url"] = event.service_url
            payload["provider_conversation_id"] = event.provider_conversation_id
            crud_chat.remember_delivery_state(
                db,
                connection.id,
                event.user_id,
                {
                    "service_url": event.service_url,
                    "conversation_id": event.provider_conversation_id,
                },
            )
        actor = crud_chat.principal(db, connection, event.user_id)
        if actor is not None:
            payload["actor_id"] = str(actor.id)
        if text.startswith("/link "):
            payload["link_digest"] = hashlib.sha256(
                text.split(maxsplit=1)[1].strip().encode()
            ).hexdigest()
            payload["text"] = "/link"
        crud_chat.receive(
            db,
            connection=connection,
            event_id=event.event_id,
            external_user_id=event.user_id,
            payload=payload,
        )
    return ingress.acknowledgement
