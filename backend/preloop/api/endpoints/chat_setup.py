"""Management-only expiring setup and explicit provider installation."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlencode
from uuid import UUID

import yaml
import httpx
from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.bounded_route import BoundedChatRoute
from preloop.api.endpoints.chat import (
    MANAGE_PERMISSION,
    public_connection,
    require_active_account,
)
from preloop.api.auth.permissions import has_permission
from preloop.models import models
from preloop.models.crud import crud_chat
from preloop.models.crud.chat import SlackConnectionConflictError
from preloop.models.db.session import end_read_transaction, get_db_session
from preloop.services.chat_providers import (
    ChatProviderConfig,
    ChatProviderError,
    slack_app_identifier,
)
from preloop.services.chat_setup import (
    discover,
    install_discord,
    slack_channel_name,
    slack_manifest,
    SLACK_BOT_SCOPES,
)
from preloop.services.slack_oauth import slack_token_revoked
from preloop.utils.audit import log_config_change
from preloop.utils.encryption import encrypt_value, decrypt_value
from preloop.utils.permissions import ensure_permission_in_oss

router = APIRouter(prefix="/chat/setup", tags=["Chat"], route_class=BoundedChatRoute)


class SetupStart(BaseModel):
    provider: Literal["slack", "mattermost", "discord", "teams"]
    bot_token: str = Field(default="", max_length=4096)
    verification_secret: str = Field(default="", max_length=1024)
    base_url: str = Field(default="", max_length=2048)
    slack_draft_id: UUID | None = None
    slack_workspace_id: str = Field(default="", max_length=256)
    slack_app_id: str = Field(default="", pattern=r"^(A[A-Z0-9]{2,31})?$")
    team_hint: str = Field(default="", max_length=2048)
    teams_app_id: UUID | None = None
    teams_app_tenant_id: UUID | None = None
    teams_developer_url: str = Field(default="", max_length=2048)
    teams_privacy_url: str = Field(default="", max_length=2048)
    teams_terms_url: str = Field(default="", max_length=2048)


class SetupFinish(BaseModel):
    workspace_id: str = Field(min_length=1, max_length=256)
    name: str = Field(default="", max_length=120)
    replace_callback: bool = False
    replace_slack_connection_id: UUID | None = None


class SlackManifestStart(BaseModel):
    app_name: str = Field(
        default="Preloop", max_length=35, pattern=r"^[^\x00-\x1f\x7f]*$"
    )


def manager(
    response: Response,
    db: Session = Depends(get_db_session),
    user: models.User = Depends(get_current_active_user),
) -> models.User:
    response.headers["Cache-Control"] = "no-store"
    require_active_account(db, user)
    ensure_permission_in_oss(db, user, MANAGE_PERMISSION)
    if not has_permission(user, MANAGE_PERMISSION, db):
        raise HTTPException(403, "Connection management permission required")
    crud_chat.purge_expired_drafts(db)
    return user


def callback(draft_id: UUID) -> str:
    # Fixed deployment origin; never derive callback from an untrusted Host header.
    from preloop.config import settings

    origin = str(settings.preloop_url).rstrip("/")
    return origin + f"/api/v1/chat/ingress/{draft_id}"


def draft_config(
    provider: str, state: dict[str, Any], workspace_id: str = ""
) -> ChatProviderConfig:
    return ChatProviderConfig(
        provider=provider,
        workspace_id=workspace_id,
        **{
            key: state.get(key, "")
            for key in (
                "bot_token",
                "verification_secret",
                "base_url",
                "bot_user_id",
                "teams_app_tenant_id",
            )
        },
    )


def get_draft(db: Session, draft_id: UUID, user: models.User) -> models.ChatSetupDraft:
    draft = crud_chat.setup_draft(db, draft_id, user.account_id, user.id)
    if draft is None:
        raise HTTPException(404, "Setup expired or unavailable; start again")
    return draft


def public_draft(draft: models.ChatSetupDraft) -> dict[str, Any]:
    state = json.loads(decrypt_value(draft.state_encrypted))
    info = state.get("discovery", {})
    url = callback(draft.id)
    if state.get("slack_oauth_install"):
        from preloop.config import settings

        url = str(settings.preloop_url).rstrip("/") + "/api/v1/chat/slack/events"
    app_name = state.get("slack_app_name", "")
    manifest = (
        slack_manifest(
            url,
            app_name or "Preloop",
            managed=bool(state.get("slack_oauth_install")),
        )
        if draft.provider == "slack"
        else None
    )
    return {
        "id": str(draft.id),
        "provider": draft.provider,
        "expires_at": draft.expires_at.isoformat() + "Z",
        "callback_url": url,
        "name": app_name or info.get("name", ""),
        "bot_username": info.get("bot_username", ""),
        "workspaces": info.get("workspaces", []),
        "install_url": info.get("install_url"),
        "callback_conflict": bool(
            info.get("interactions_endpoint_url")
            and info["interactions_endpoint_url"] != callback(draft.id)
        ),
        "manifest_yaml": yaml.safe_dump(manifest, sort_keys=False)
        if manifest and not state.get("slack_oauth_install")
        else None,
        "manifest": manifest,
        "signing_secret_required": draft.provider == "slack"
        and not state.get("verification_secret"),
    }


def oauth_configured() -> bool:
    from preloop.config import settings

    redirect = os.getenv("CHAT_SLACK_REDIRECT_URI", "")
    expected = (
        str(settings.preloop_url).rstrip("/") + "/api/v1/chat/setup/slack/callback"
    )
    return (
        os.getenv("CHAT_SLACK_OAUTH_ENABLED", "true").lower() in {"true", "1", "yes"}
        and redirect.startswith("https://")
        and redirect == expected
        and all(
            os.getenv(key)
            for key in (
                "CHAT_SLACK_CLIENT_ID",
                "CHAT_SLACK_CLIENT_SECRET",
                "CHAT_SLACK_SIGNING_SECRET",
            )
        )
    )


@router.get("/options")
def setup_options(user: models.User = Depends(manager)) -> dict[str, bool]:
    return {"slack_oauth": oauth_configured()}


@router.post("/slack/manifest", status_code=201)
def reserve_slack_manifest(
    db: Session = Depends(get_db_session),
    user: models.User = Depends(manager),
    payload: SlackManifestStart | None = None,
) -> dict[str, Any]:
    """Reserve the eventual callback before the administrator creates the app."""
    draft = crud_chat.drafts.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "user_id": user.id,
            "provider": "slack",
            "state_encrypted": encrypt_value(
                json.dumps(
                    {
                        "manual": True,
                        "slack_app_name": (payload.app_name.strip() if payload else "")
                        or "Preloop",
                    }
                )
            ),
            "expires_at": datetime.utcnow() + timedelta(minutes=30),
        },
    )
    return public_draft(draft)


@router.post("", status_code=201)
def start_setup(
    payload: SetupStart,
    db: Session = Depends(get_db_session),
    user: models.User = Depends(manager),
) -> dict[str, Any]:
    if not payload.bot_token:
        raise HTTPException(422, "A bot token is required")
    reserve = None
    if payload.slack_draft_id:
        reserve = get_draft(db, payload.slack_draft_id, user)
        if (
            reserve.provider != "slack"
            or payload.provider != "slack"
            or not payload.verification_secret
        ):
            raise HTTPException(
                422, "A reserved Slack app and Signing Secret are required"
            )
    state = payload.model_dump(
        mode="json",
        exclude={"provider", "slack_draft_id", "slack_workspace_id"},
        exclude_none=True,
    )
    if payload.provider == "teams":
        from preloop.services.teams_package import teams_manifest
        from preloop.config import settings

        if not payload.teams_app_id or not payload.teams_app_tenant_id:
            raise HTTPException(422, "Teams requires application ID and tenant ID")
        state["bot_user_id"] = str(payload.teams_app_id)
        try:
            teams_manifest(
                state["bot_user_id"],
                state["bot_user_id"],
                str(settings.preloop_url),
                **_teams_urls(state),
            )
        except ChatProviderError as exc:
            raise HTTPException(422, str(exc)) from exc
    try:
        info = (
            from_thread.run(discover, draft_config(payload.provider, state))
            if not payload.team_hint
            else from_thread.run(
                _discover_hint, draft_config(payload.provider, state), payload.team_hint
            )
        )
    except ChatProviderError as exc:
        raise HTTPException(422, str(exc)) from exc
    state["bot_user_id"] = info["bot_user_id"]
    if payload.provider == "discord":
        state["verification_secret"] = info.pop("verification_secret")
    state["discovery"] = info
    if reserve:
        if payload.slack_workspace_id not in {w["id"] for w in info["workspaces"]}:
            raise HTTPException(422, "The bot token belongs to a different workspace")
        previous = json.loads(decrypt_value(reserve.state_encrypted))
        state["slack_app_name"] = previous.get("slack_app_name", "Preloop")
        return public_draft(
            crud_chat.drafts.update(
                db,
                db_obj=reserve,
                obj_in={"state_encrypted": encrypt_value(json.dumps(state))},
            )
        )
    draft = crud_chat.drafts.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "user_id": user.id,
            "provider": payload.provider,
            "state_encrypted": encrypt_value(json.dumps(state)),
            "expires_at": datetime.utcnow() + timedelta(minutes=30),
        },
    )
    return public_draft(draft)


async def _discover_hint(config: ChatProviderConfig, hint: str) -> dict[str, Any]:
    return await discover(config, team_hint=hint)


@router.get("/{draft_id}")
def read_setup(
    draft_id: UUID,
    db: Session = Depends(get_db_session),
    user: models.User = Depends(manager),
) -> dict[str, Any]:
    return public_draft(get_draft(db, draft_id, user))


def _teams_urls(state: dict[str, Any]) -> dict[str, str]:
    """Extract only non-secret manifest URLs from encrypted setup state."""
    return {
        key: state.get("teams_" + key, "")
        for key in ("developer_url", "privacy_url", "terms_url")
    }


@router.get(
    "/{draft_id}/teams-package",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/zip": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
def download_teams_package(
    draft_id: UUID,
    db: Session = Depends(get_db_session),
    user: models.User = Depends(manager),
) -> Response:
    """Download an actor-bound draft package; credentials never enter the zip."""
    from preloop.config import settings
    from preloop.services.teams_package import teams_package

    draft = get_draft(db, draft_id, user)
    if draft.provider != "teams":
        raise HTTPException(404, "Teams package unavailable")
    state = json.loads(decrypt_value(draft.state_encrypted))
    try:
        content = teams_package(
            state["bot_user_id"],
            str(draft.id),
            str(settings.preloop_url),
            **_teams_urls(state),
        )
    except ChatProviderError as exc:
        raise HTTPException(422, str(exc)) from exc
    return Response(
        content,
        media_type="application/zip",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="preloop-teams.zip"',
        },
    )


@router.post("/{draft_id}/refresh")
def refresh_setup(
    draft_id: UUID,
    db: Session = Depends(get_db_session),
    user: models.User = Depends(manager),
) -> dict[str, Any]:
    draft = get_draft(db, draft_id, user)
    state = json.loads(decrypt_value(draft.state_encrypted))
    try:
        info = from_thread.run(discover, draft_config(draft.provider, state))
    except ChatProviderError as exc:
        raise HTTPException(422, str(exc)) from exc
    if draft.provider == "discord":
        state["verification_secret"] = info.pop("verification_secret")
    state["discovery"] = info
    draft = crud_chat.drafts.update(
        db, db_obj=draft, obj_in={"state_encrypted": encrypt_value(json.dumps(state))}
    )
    return public_draft(draft)


class SigningSecret(BaseModel):
    verification_secret: str = Field(min_length=1, max_length=1024)


@router.put("/{draft_id}/signing-secret")
def signing_secret(
    draft_id: UUID,
    payload: SigningSecret,
    db: Session = Depends(get_db_session),
    user: models.User = Depends(manager),
) -> dict[str, Any]:
    draft = get_draft(db, draft_id, user)
    if draft.provider != "slack":
        raise HTTPException(409, "This provider discovers its verification credentials")
    state = json.loads(decrypt_value(draft.state_encrypted))
    state["verification_secret"] = payload.verification_secret
    draft = crud_chat.drafts.update(
        db, db_obj=draft, obj_in={"state_encrypted": encrypt_value(json.dumps(state))}
    )
    return public_draft(draft)


@router.post("/{draft_id}/finish", status_code=201)
def finish_setup(
    draft_id: UUID,
    payload: SetupFinish,
    db: Session = Depends(get_db_session),
    user: models.User = Depends(manager),
) -> dict[str, Any]:
    previous = crud_chat.drafts.get(db, draft_id, account_id=str(user.account_id))
    existing = None
    if previous and previous.user_id == user.id and previous.consumed_at:
        existing = crud_chat.connections.get(
            db, draft_id, account_id=str(user.account_id)
        )
        if existing and existing.provider != "discord":
            return public_connection(db, existing, user)
    if existing:
        if existing.workspace_id != payload.workspace_id:
            raise HTTPException(409, "Retry installation for the original workspace")
        provider = existing.provider
        state = json.loads(decrypt_value(existing.credentials_encrypted))
    else:
        draft = get_draft(db, draft_id, user)
        provider = draft.provider
        state = json.loads(decrypt_value(draft.state_encrypted))
    config = draft_config(provider, state, payload.workspace_id)
    try:
        info = from_thread.run(discover, config)
        if info["bot_user_id"] != state.get("bot_user_id"):
            raise ChatProviderError("The bot identity changed; start setup again")
        if payload.workspace_id not in {row["id"] for row in info["workspaces"]}:
            raise ChatProviderError(
                "Add the bot to the selected workspace, then refresh"
            )
        if provider == "slack" and not state.get("verification_secret"):
            raise ChatProviderError(
                "Enter the Signing Secret from Slack → Basic Information → App Credentials"
            )
        if provider == "discord":
            state["verification_secret"] = info["verification_secret"]
            config = draft_config(provider, state, payload.workspace_id)
    except ChatProviderError as exc:
        raise HTTPException(422, str(exc)) from exc
    credentials = {
        key: state.get(key, "")
        for key in (
            "verification_secret",
            "bot_token",
            "bot_user_id",
            "base_url",
            "teams_app_tenant_id",
            "slack_refresh_token",
            "slack_token_expires_at",
            "slack_installed_at",
        )
        if key in state
    }
    if payload.replace_slack_connection_id and provider != "slack":
        raise HTTPException(422, "Only Slack connections can be replaced during setup")
    can_move_workflows = bool(payload.replace_slack_connection_id) and has_permission(
        user, "manage_approval_routes", db
    )
    try:
        if existing:
            connection = crud_chat.connections.update(
                db,
                db_obj=existing,
                obj_in={
                    "credentials_encrypted": encrypt_value(json.dumps(credentials))
                },
            )
        else:
            # The callback target is durable before ANY remote installation
            # mutation. A failed/expired consume can never orphan a callback.
            connection = crud_chat.complete_setup(
                db,
                draft_id,
                user.account_id,
                user.id,
                {
                    "provider": provider,
                    "slack_oauth_install": bool(state.get("slack_oauth_install")),
                    "slack_app_id": slack_app_identifier(state.get("slack_app_id"))
                    if provider == "slack"
                    else None,
                    "workspace_id": payload.workspace_id,
                    "name": payload.name.strip()
                    or state.get("slack_app_name")
                    or info["name"]
                    or f"Preloop {provider.title()} bot",
                    "credentials_encrypted": encrypt_value(json.dumps(credentials)),
                },
                replace_slack_connection_id=payload.replace_slack_connection_id,
                can_move_workflows=can_move_workflows,
            )
    except SlackConnectionConflictError as exc:
        raise HTTPException(
            409,
            detail={
                "message": str(exc),
                "connection_id": str(exc.connection.id),
                "same_workspace": exc.connection.workspace_id == payload.workspace_id,
            },
        ) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not existing:
        log_config_change(
            db,
            user=user,
            config_type="chat_connection",
            action="created",
            new_value={
                "id": str(connection.id),
                "provider": connection.provider,
                "name": connection.name,
            },
        )
    if provider == "discord":
        try:
            from_thread.run(
                _install_discord,
                config,
                info["application_id"],
                callback(draft_id),
                payload.replace_callback,
            )
        except ChatProviderError as exc:
            # Retain the durable target; Finish retries the idempotent install
            # even though the draft has already been consumed.
            raise HTTPException(
                422,
                "Connection saved; retry Finish to complete installation. " + str(exc),
            ) from exc
    return public_connection(db, connection, user)


async def _install_discord(
    config: ChatProviderConfig, app_id: str, url: str, replace: bool
) -> None:
    await install_discord(config, app_id, url, replace_callback=replace)


class SlackTest(BaseModel):
    channel_id: str = Field(default="", pattern=r"^([CG][A-Z0-9]{2,30})?$")
    approval: bool = False


@router.post("/slack/{connection_id}/test")
def test_slack_delivery(
    connection_id: UUID,
    payload: SlackTest,
    db: Session = Depends(get_db_session),
    user: models.User = Depends(manager),
) -> dict[str, str]:
    """Send a diagnostic message or queue a real decision with no waiting tool."""
    from preloop.api.endpoints.chat import get_connection, provider_config
    from preloop.models.crud import crud_approval_request, crud_approval_workflow
    from preloop.services.slack_approvals import slack_post

    connection = get_connection(db, connection_id, user)
    if not connection.enabled or connection.provider != "slack":
        raise HTTPException(409, "Connect Slack before testing")
    identity = crud_chat.identity(db, connection.id, user_id=user.id)
    if not payload.channel_id and not identity:
        raise HTTPException(
            422, "Link your account for a DM or enter a Slack channel ID"
        )
    channel_name = None
    if payload.channel_id:
        config = provider_config(connection)
        end_read_transaction(db)

        channel_name = from_thread.run(slack_channel_name, config, payload.channel_id)
    if not payload.approval:

        async def send() -> None:
            config = provider_config(connection)
            channel = payload.channel_id
            if not channel:
                dm = await slack_post(
                    config, "conversations.open", users=identity.external_user_id
                )
                channel = dm["channel"]["id"]
            await slack_post(
                config,
                "chat.postMessage",
                channel=channel,
                text="Slack is connected to Preloop.",
            )

        try:
            from_thread.run(send)
        except ChatProviderError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (httpx.HTTPError, TimeoutError) as exc:
            raise HTTPException(422, "Could not reach Slack. Try again.") from exc
        destination = (
            (
                f"#{channel_name}"
                if channel_name
                else f"Slack channel {payload.channel_id}"
            )
            if payload.channel_id
            else f"DM to {identity.external_user_id}"
        )
        return {"message": f"Test message sent to {destination}."}
    workflow = crud_approval_workflow.get_default(db, str(user.account_id))
    if not workflow:
        raise HTTPException(
            409, "Set a default human approval route to test its approvers"
        )
    from preloop.services.external_approval import uses_external_link

    if uses_external_link(workflow):
        raise HTTPException(
            409, "A native default approval route is required for a button test"
        )
    from preloop.api.auth.approval_credentials import requester_fields

    request = crud_approval_request.create(
        db,
        commit=False,
        obj_in={
            "account_id": user.account_id,
            "approval_workflow_id": workflow.id,
            "managed_agent_name": "Setup test",
            "tool_name": "send_refund",
            "tool_args": {"refund_amount_usd": 125},
            **requester_fields(user),
            "rule_context": {
                "rule_name": "Review refunds above 100 USD. This sample will not issue a refund.",
                "expression": "args.refund_amount_usd > 100",
                "referenced_args": ["refund_amount_usd"],
            },
            "expires_at": datetime.utcnow() + timedelta(minutes=10),
        },
    )
    if not payload.channel_id and (
        not has_permission(user, "decide_approvals", db)
        or not crud_chat.eligible_approver(db, user, request.id)
    ):
        # The sample is still uncommitted. Closing the request session discards it.
        raise HTTPException(
            422,
            "Your account is not an eligible approver of the default route. "
            "Enter a Slack channel ID to test delivery to its approvers.",
        )
    row = crud_chat.receive(
        db,
        connection=connection,
        user_id=user.id,
        event_id=f"slack-test:{request.id}",
        external_user_id=identity.external_user_id if identity else "",
        payload={
            "slack_approval": str(request.id),
            "channel_id": payload.channel_id,
            "channel_name": channel_name,
            **({} if payload.channel_id else {"actor_id": str(user.id)}),
        },
    )
    return {"message": "Sending test approval…", "delivery_id": str(row.id)}


@router.post("/slack/oauth")
def slack_oauth(
    response: Response,
    db: Session = Depends(get_db_session),
    user: models.User = Depends(manager),
) -> dict[str, str]:
    if not oauth_configured():
        raise HTTPException(404, "Slack OAuth is not configured")
    browser_proof = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    signature = hmac.new(
        browser_proof.encode(), nonce.encode(), hashlib.sha256
    ).hexdigest()
    state = nonce + "." + signature
    response.set_cookie(
        "__Host-preloop_slack_oauth",
        browser_proof,
        max_age=900,
        secure=True,
        httponly=True,
        samesite="lax",
        path="/",
    )
    draft = crud_chat.drafts.create(
        db,
        obj_in={
            "account_id": user.account_id,
            "user_id": user.id,
            "provider": "slack",
            "state_encrypted": encrypt_value("{}"),
            "expires_at": datetime.utcnow() + timedelta(minutes=15),
            "oauth_digest": hashlib.sha256(state.encode()).hexdigest(),
        },
    )
    return {
        "id": str(draft.id),
        "authorization_url": "https://slack.com/oauth/v2/authorize?"
        + urlencode(
            {
                "client_id": os.environ["CHAT_SLACK_CLIENT_ID"],
                "scope": ",".join(SLACK_BOT_SCOPES),
                "state": state,
                "redirect_uri": os.environ["CHAT_SLACK_REDIRECT_URI"],
            }
        ),
    }


async def _exchange_slack(code: str) -> dict[str, Any]:
    from preloop.services.slack_oauth import exchange_slack

    return await exchange_slack(
        {"code": code, "redirect_uri": os.environ["CHAT_SLACK_REDIRECT_URI"]}
    )


def _release_revoked_installations(
    db: Session, workspace_id: str, values: dict[str, Any]
) -> None:
    """Retire managed connections whose Slack installation has been removed.

    A completed OAuth exchange proves the app is installed in the workspace
    now. A connection that still claims the workspace keeps it unless Slack
    definitively refuses that connection's own token: the same token, a token
    Slack still accepts, or an inconclusive check all leave it in place, so
    the new owner's Finish is refused until the workspace is disconnected
    there. This covers an uninstall whose lifecycle event never arrived.

    Args:
        db: Database session.
        workspace_id: Workspace Slack just authorized.
        values: The new installation's draft values, including its token.
    """
    stale = []
    for row in crud_chat.managed_slack_connections(db, workspace_id):
        token = json.loads(decrypt_value(row.credentials_encrypted)).get(
            "bot_token", ""
        )
        if not token or hmac.compare_digest(token, values["bot_token"]):
            continue
        try:
            if from_thread.run(slack_token_revoked, token):
                stale.append(row.id)
        except ChatProviderError:
            continue
    crud_chat.retire_slack_connections(db, workspace_id, stale)


@router.get("/slack/callback", response_class=HTMLResponse)
def slack_callback(
    request: Request, state: str, code: str, db: Session = Depends(get_db_session)
) -> HTMLResponse:
    if not oauth_configured() or len(state) > 256 or len(code) > 2048:
        raise HTTPException(400, "Invalid authorization")
    proof = request.cookies.get("__Host-preloop_slack_oauth", "")
    nonce, separator, signature = state.rpartition(".")
    expected = hmac.new(proof.encode(), nonce.encode(), hashlib.sha256).hexdigest()
    if not proof or not separator or not hmac.compare_digest(signature, expected):
        raise HTTPException(403, "Return to the browser that started Slack setup")
    draft = crud_chat.oauth_draft(db, hashlib.sha256(state.encode()).hexdigest())
    if draft is None:
        raise HTTPException(400, "Authorization expired or already used")
    try:
        data = from_thread.run(_exchange_slack, code)
        values: dict[str, Any] = {
            "slack_oauth_install": True,
            "bot_token": data["access_token"],
            "verification_secret": os.environ["CHAT_SLACK_SIGNING_SECRET"],
        }
        if app_id := slack_app_identifier(data.get("app_id")):
            values["slack_app_id"] = app_id
        info = from_thread.run(discover, draft_config("slack", values))
        if info["workspaces"][0]["id"] != data.get("team", {}).get("id"):
            raise ChatProviderError("Slack workspace mismatch")
        values["slack_installed_at"] = time.time()
        if data.get("refresh_token"):
            values["slack_refresh_token"] = data["refresh_token"]
            values["slack_token_expires_at"] = time.time() + int(
                data.get("expires_in", 43200)
            )
        values.update(bot_user_id=info["bot_user_id"], discovery=info)
        _release_revoked_installations(db, info["workspaces"][0]["id"], values)
        crud_chat.drafts.update(
            db,
            db_obj=draft,
            obj_in={"state_encrypted": encrypt_value(json.dumps(values))},
        )
    except (ChatProviderError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(422, "Slack authorization failed; restart setup") from exc
    response = HTMLResponse(
        "<p>Slack authorized. Return to Chat connections and refresh setup to confirm the workspace.</p>",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'",
        },
    )
    response.delete_cookie(
        "__Host-preloop_slack_oauth",
        secure=True,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return response
