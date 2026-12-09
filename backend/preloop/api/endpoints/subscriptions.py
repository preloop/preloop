"""Provider subscriptions, their seats, and the reported quota for each stored login."""

from __future__ import annotations

import hmac

from datetime import datetime, timezone
from typing import Annotated, Any, Dict, List, Optional

from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models import models
from preloop.models.crud import (
    crud_copilot_import_connection,
    crud_user,
    provider_subscription,
    subscription_login_merge,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.subscription_quota import (
    ProviderSeatRead,
    ProviderSubscriptionRead,
    SubscriptionIdentity,
    SubscriptionAgent,
    SubscriptionListResponse,
    SubscriptionLoginIdentity,
    SubscriptionMergePlan,
    SubscriptionMergeRequest,
    SubscriptionModel,
    SubscriptionPerson,
    SubscriptionProviderNote,
    SubscriptionQuotaRead,
    SubscriptionQuotaWindow,
    SubscriptionRead,
)
from preloop.services.subscription_quota import anthropic_window_label
from preloop.utils.permissions import ensure_permission_in_oss, require_permission
from preloop.utils.reporting_window import as_utc

router = APIRouter(prefix="/account/subscriptions", tags=["Subscriptions"])

_PROVIDERS = {
    "oauth_anthropic_claude_code": ("anthropic", "Claude"),
    "oauth_openai_codex": ("openai-codex", "ChatGPT / Codex"),
}

_TRACKED_NOTES = {
    "anthropic": (
        "Windows come from the headers Anthropic returns on each request the "
        "gateway proxies. Which windows exist depends on the plan; some plans "
        "have no 5-hour limit."
    ),
    "openai-codex": (
        "Windows come from the headers OpenAI returns on each Codex request "
        "the gateway proxies. Which windows exist depends on the plan; some plans "
        "have no 5-hour limit. Requests that bypass the gateway are not seen."
    ),
}

_COPILOT_NOTE_CONNECTED = (
    "GitHub reports Copilot premium requests per day through the usage import "
    "on the Cost page. It does not expose a per-seat remaining allowance, so "
    "no quota window is shown here."
)
_COPILOT_NOTE = (
    "Copilot requests do not pass through the gateway, so their allowance is "
    "never seen. Connect the Copilot usage import on the Cost page to see "
    "premium requests used per day."
)
_CURSOR_NOTE = (
    "Cursor shows its monthly usage only in the editor and on its website, "
    "and publishes no API for it, so Preloop cannot show it."
)


def _person(user: Optional[models.User]) -> Optional[SubscriptionPerson]:
    if user is None:
        return None
    return SubscriptionPerson(
        id=str(user.id), name=user.full_name or user.username or str(user.id)
    )


def _read_window(
    window: Dict[str, Any], quota: models.SubscriptionQuota, now: datetime
) -> SubscriptionQuotaWindow:
    """Read current and pre-timestamp window JSON using the same response shape."""
    reading = SubscriptionQuotaWindow.model_validate(
        {
            **window,
            "observed_at": window.get("observed_at") or quota.observed_at,
            "state": "current",
        }
    )
    if quota.provider == "anthropic" and reading.label == reading.key:
        reading.label, reading.window_minutes = anthropic_window_label(reading.key)
    if reading.resets_at and as_utc(reading.resets_at) < now:
        reading.state = "reset"
    return reading


@router.get("", response_model=SubscriptionListResponse)
@require_permission("view_cost")
def list_subscriptions(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubscriptionListResponse:
    """List every subscription login on the account with its latest quota.

    Args:
        account: The caller's account.
        current_user: The caller.
        db: Database session.

    Returns:
        The stored logins, their subscription and seat membership, and provider coverage.
    """
    entries = provider_subscription.list_for_account(db, account.id)
    user_ids = {
        agent["owner_user_id"] for entry in entries for agent in entry["agents"]
    }
    user_ids.update(entry["quota"].last_user_id for entry in entries if entry["quota"])
    user_ids.update(entry["subscription"].owner_user_id for entry in entries)
    user_ids.update(entry["seat"].assigned_user_id for entry in entries)
    user_ids.discard(None)
    users = {
        u.id: _person(u)
        for u in crud_user.get_by_ids(db, account_id=str(account.id), user_ids=user_ids)
    }
    groups: dict[str, ProviderSubscriptionRead] = {}
    seats: dict[str, ProviderSeatRead] = {}
    now = datetime.now(timezone.utc)
    rows: List[SubscriptionRead] = []
    counts: Dict[str, int] = {"anthropic": 0, "openai-codex": 0}
    for entry in entries:
        provider, label = _PROVIDERS[entry["credential_type"]]
        counts[provider] += 1
        model_names = {str(m.id): m.name for m in entry["models"]}
        agents = []
        owners: Dict[str, SubscriptionPerson] = {}
        for agent in sorted(entry["agents"], key=lambda a: a["name"] or ""):
            owner = users.get(agent["owner_user_id"])
            if owner is not None:
                owners[owner.id] = owner
            agents.append(
                SubscriptionAgent(
                    id=str(agent["id"]),
                    name=agent["name"],
                    hostname=agent["hostname"],
                    owner=owner,
                    last_seen_at=agent["last_seen_at"],
                )
            )
        quota = entry["quota"]
        quota_read = None
        if quota is not None:
            last_user = users.get(quota.last_user_id)
            quota_read = SubscriptionQuotaRead(
                source=quota.source,
                status=quota.status,
                windows=[_read_window(w, quota, now) for w in quota.windows or []],
                details=quota.details or {},
                observed_at=quota.observed_at,
                last_model_name=model_names.get(str(quota.last_ai_model_id)),
                last_user_name=last_user.name if last_user else None,
                last_agent_name=quota.last_agent_name,
            )
        secret = entry["secret"]
        sub, seat, login = entry["subscription"], entry["seat"], entry["login"]
        sub_id, seat_id = str(sub.id), str(seat.id)
        if sub_id not in groups:
            reason = None
            if seat.identity_source == "none":
                if login.identity_failures >= 7:
                    reason = "Identity lookup paused after seven attempts. Renew the login to try again."
                elif login.identity_status == "failed":
                    reason = "The login identity could not be read. Preloop retries after a day."
                else:
                    reason = "The login is waiting for its identity lookup."
            groups[sub_id] = ProviderSubscriptionRead(
                id=sub_id,
                provider=sub.provider,
                provider_label=label,
                plan_label=sub.plan_label,
                plan_source=sub.plan_source,
                origin=sub.origin,
                owner=users.get(sub.owner_user_id),
                unresolved_reason=reason,
            )
        if seat_id not in seats:
            seats[seat_id] = ProviderSeatRead(
                id=seat_id,
                email=seat.email,
                assigned_user=users.get(seat.assigned_user_id),
                identity_source=seat.identity_source,
            )
            groups[sub_id].seats.append(seats[seat_id])
        seats[seat_id].login_ids.append(str(secret.id))
        last_reading = quota.observed_at if quota is not None else None
        days = (now - as_utc(last_reading or secret.created_at)).days
        rows.append(
            SubscriptionRead(
                id=str(secret.id),
                provider=provider,
                provider_label=label,
                plan=sub.plan_label,
                subscription_id=sub_id,
                seat_id=seat_id,
                identity=SubscriptionIdentity(
                    email=seat.email,
                    source=seat.identity_source,
                    status=login.identity_status,
                ),
                credential_status=secret.status,
                owners=list(owners.values()),
                models=[
                    SubscriptionModel(id=str(m.id), name=m.name)
                    for m in entry["models"]
                ],
                agents=agents,
                quota=quota_read,
                created_at=secret.created_at,
                last_reading_at=last_reading,
                idle_days=days if days >= 1 else None,
            )
        )

    rows.sort(key=lambda row: row.is_idle)
    copilot = crud_copilot_import_connection.get_for_account(db, account_id=account.id)
    providers = [
        SubscriptionProviderNote(
            provider="anthropic",
            label="Claude",
            tracked=True,
            subscriptions=counts["anthropic"],
            note=_TRACKED_NOTES["anthropic"],
        ),
        SubscriptionProviderNote(
            provider="openai-codex",
            label="ChatGPT / Codex",
            tracked=True,
            subscriptions=counts["openai-codex"],
            note=_TRACKED_NOTES["openai-codex"],
        ),
        SubscriptionProviderNote(
            provider="github-copilot",
            label="GitHub Copilot",
            tracked=False,
            subscriptions=0,
            note=_COPILOT_NOTE_CONNECTED if copilot else _COPILOT_NOTE,
        ),
        SubscriptionProviderNote(
            provider="cursor",
            label="Cursor",
            tracked=False,
            subscriptions=0,
            note=_CURSOR_NOTE,
        ),
    ]
    return SubscriptionListResponse(
        subscriptions=rows,
        providers=providers,
        provider_subscriptions=list(groups.values()),
    )


@router.post(
    "/seats/{seat_id}/merge-logins",
    responses={
        404: {"description": "Subscription seat not found"},
        409: {"description": "Ineligible seat or missing, stale, or changed preview"},
    },
)
@require_permission("manage_agents")
@require_permission("manage_budgets")
def merge_seat_logins(
    seat_id: UUID,
    request: SubscriptionMergeRequest,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubscriptionMergePlan:
    """Preview or confirm a merge of the account's logins for one provider seat."""
    for permission in ("manage_agents", "manage_budgets"):
        ensure_permission_in_oss(db, current_user, permission)
    try:
        plan = subscription_login_merge.merge_logins(
            db, account.id, current_user.id, seat_id, request
        )
    except subscription_login_merge.LoginMergeConflictError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    if plan is None:
        raise HTTPException(404, detail="Subscription seat not found")
    return plan


@router.get("/logins/{secret_id}/identity")
@require_permission("manage_own_agents")
def get_login_identity(
    secret_id: UUID,
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    email_digest: Annotated[
        str | None, Header(alias="X-Preloop-Seat-Email", pattern="^[0-9a-f]{64}$")
    ] = None,
    account_digest: Annotated[
        str | None, Header(alias="X-Preloop-Seat-Account", pattern="^[0-9a-f]{64}$")
    ] = None,
) -> SubscriptionLoginIdentity:
    """Compare the full identity without putting addresses in URLs or responses.

    The CLI hashes each normalized value with the requested login id. Two members
    may have the same masked address, and one email can belong to two workspaces.

    Args:
        secret_id: Stored subscription login selected by the onboarding plan.
        account: Account that owns the login.
        current_user: User comparing a seat for agent enrollment.
        db: Request session.
        email_digest: Optional comparison of the normalized local email.
        account_digest: Optional comparison of the local provider billing account.

    Returns:
        Masked display labels and a match, mismatch, or unknown result.

    Raises:
        HTTPException: The caller cannot enroll agents or the login is missing.
    """
    ensure_permission_in_oss(db, current_user, "manage_own_agents")
    identity = provider_subscription.login_identity(db, account.id, secret_id)
    if identity is None:
        raise HTTPException(404, detail="Subscription login not found")
    email, plan, billing_account = identity
    email = (email or "").strip().lower()
    local, sep, domain = email.rpartition("@")
    masked = f"{local[0]}***@{domain}" if sep and local and domain else None

    def digest(value: str) -> str:
        return hmac.digest(
            str(secret_id).encode(),
            f"preloop-seat-compare:v1:{value}".encode(),
            "sha256",
        ).hex()

    matches = (
        hmac.compare_digest(digest(email), email_digest)
        if masked and email_digest
        else None
    )
    if account_digest and billing_account:
        if not hmac.compare_digest(digest(billing_account), account_digest):
            matches = False
    elif account_digest and matches:
        # The email matches, but the requested billing account is still unknown.
        matches = None
    return SubscriptionLoginIdentity(
        masked_email=masked, subscription_label=plan, matches_local=matches
    )
