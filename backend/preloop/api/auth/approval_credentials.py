"""Credential requirements for authenticated approval decisions."""

import hashlib
from collections.abc import Callable
from datetime import UTC
from typing import Any, TypeVar
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from preloop.api.managed_credentials import is_runtime_key
from preloop.models import models
from preloop.models.crud import crud_audit_log
from preloop.schemas.auth import TokenData

DECISION_SCOPE = "decide_approvals"


def session_digest(token: str, verified: TokenData | None = None) -> str:
    """Identify a verified bearer across rotations when login claims permit."""
    identity = token
    if verified is not None:
        sid = verified.sid or verified.claims.get("login_session_id")
        if sid:
            identity = f"sid:{sid}"
        elif type(verified.claims.get("auth_time")) is int:
            # Existing console logins keep the original authentication time on refresh.
            identity = f"login:{verified.sub}:{verified.claims['auth_time']}"
    return hashlib.sha256(identity.encode()).hexdigest()


def requester_fields(user: models.User) -> dict[str, Any]:
    """Return the credential identifiers attached by authentication."""
    key = vars(user).get("_auth_api_key")
    if key is not None:
        return {"api_key_id": key.id}
    return {"requester_session_digest": vars(user).get("_auth_session_digest")}


def _deny(
    db: Session,
    *,
    account_id: UUID,
    user_id: UUID | None,
    resource_type: str,
    resource_id: str | None,
    key_id: UUID | None,
    code: str,
    message: str,
) -> None:
    """Persist a denial before returning it to the caller."""
    crud_audit_log.log_action(
        db,
        account_id=account_id,
        user_id=user_id,
        action="approval_decision",
        resource_type=resource_type,
        resource_id=resource_id,
        status="denied",
        details={"reason_code": code, "api_key_id": str(key_id) if key_id else None},
    )
    raise HTTPException(403, detail={"code": code, "message": message})


Handler = TypeVar("Handler", bound=Callable[..., Any])


def decision_endpoint(func: Handler) -> Handler:
    """Mark a handler whose API key scope must be checked during authentication."""
    func.__dict__["requires_decision_credential"] = True
    return func


def is_decision_route(request: Request | None) -> bool:
    """Identify the matched endpoint independently of the request URL."""
    return (
        request is not None
        and getattr(
            request.scope.get("endpoint"), "requires_decision_credential", False
        )
        is True
    )


def require_decision_key_scope(
    db: Session,
    key: models.ApiKey,
    *,
    resource_type: str = "approval_request",
    resource_id: str | None = None,
) -> None:
    """Enforce the decision scope before generic REST scope checks."""
    if key_has_decision_scope(key):
        return
    _deny(
        db,
        account_id=key.account_id,
        user_id=key.user_id,
        resource_type=resource_type,
        resource_id=resource_id,
        key_id=key.id,
        code="api_key_scope_denied",
        message=f"Approval decisions require a key with the {DECISION_SCOPE} scope.",
    )


def key_has_decision_scope(key: models.ApiKey) -> bool:
    """Check a key for display without logging a denial or attempting a vote."""
    scopes = key.scopes
    return (
        isinstance(scopes, (tuple, list))
        and DECISION_SCOPE in scopes
        and not is_runtime_key(key)
        and not any(
            isinstance(scope, str) and (scope.startswith("mcp:") or scope == "*")
            for scope in scopes
        )
    )


def is_pairing_key(key: models.ApiKey | None) -> bool:
    """Recognize the key a phone got when a person paired it in the console.

    Pairing alone writes the ``device_token`` entry, after the decision scope
    when the person granted it. Any other scope or a runtime binding means the
    key does something else.
    """
    scopes = getattr(key, "scopes", None)
    if not isinstance(scopes, (tuple, list)) or not scopes or is_runtime_key(key):
        return False
    *granted, device = scopes
    return (
        isinstance(device, dict)
        and set(device) == {"device_token"}
        and all(scope == DECISION_SCOPE for scope in granted)
    )


def require_decision_credential(
    db: Session, user: models.User, approval: models.ApprovalRequest
) -> None:
    """Refuse a vote from the credential recorded when the request was raised."""
    key = vars(user).get("_auth_api_key")
    if key is not None:
        require_decision_key_scope(db, key, resource_id=str(approval.id))
    denial = requester_denial(user, approval)
    if denial:
        code, message = denial
        _deny(
            db,
            account_id=user.account_id,
            user_id=user.id,
            resource_type="approval_request",
            resource_id=str(approval.id),
            key_id=key.id if key is not None else None,
            code=code,
            message=message,
        )


def requester_denial(
    user: models.User, approval: models.ApprovalRequest
) -> tuple[str, str] | None:
    """Return a credential refusal without recording a decision on a case read."""
    key = vars(user).get("_auth_api_key")
    if (
        approval.api_key_id is None
        and approval.requester_session_digest
        == models.ApprovalRequest.UNKNOWN_LEGACY_REQUESTER
    ):
        # Original sign-in time survives refresh. A paired chat action is bound
        # to its decision route and could never have raised the request.
        if key is None and vars(user).get("_auth_bound_channel_action"):
            return None
        started = (
            key.created_at.replace(tzinfo=UTC).timestamp()
            if key is not None
            else (vars(user).get("_auth_context") or {}).get("auth_time")
        )
        if (
            isinstance(started, (float, int))
            and started > approval.requested_at.replace(tzinfo=UTC).timestamp()
        ):
            return None
        return (
            "unknown_requester_credential",
            "Sign in again or use a decision key issued after this request.",
        )
    if any(
        value and getattr(approval, name, None) == value
        for name, value in requester_fields(user).items()
    ):
        return (
            "requester_credential",
            "Use a different credential to decide this approval request.",
        )
    return None
