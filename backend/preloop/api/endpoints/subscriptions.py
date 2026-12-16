"""Provider subscriptions, their seats, and the reported quota for each stored login."""

from __future__ import annotations

import hmac
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models import models
from preloop.models.crud import (
    claude_org_seat,
    crud_copilot_import_connection,
    crud_user,
    provider_seat_quota,
    provider_subscription,
    subscription_login_merge,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.subscription_quota import (
    ProviderSeatRead,
    ProviderSubscriptionRead,
    SubscriptionAgent,
    SubscriptionIdentity,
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
    WindowState,
)
from preloop.services.subscription_quota import anthropic_window_label
from preloop.utils.permissions import ensure_permission_in_oss, require_permission
from preloop.utils.reporting_window import as_utc

router = APIRouter(prefix="/account/subscriptions", tags=["Subscriptions"])

_PROVIDER_LABELS = {
    "anthropic": "Claude",
    "openai": "ChatGPT / Codex",
    "github_copilot": "GitHub Copilot",
    "cursor": "Cursor",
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
    window: models.ProviderSeatQuotaWindow, provider: str, now: datetime
) -> SubscriptionQuotaWindow:
    """Describe the age and remaining allowance of this window as of now."""
    age = now - window.observed_at
    state: WindowState = "stale"
    if window.resets_at and window.resets_at < now:
        state = "reset"
    elif age <= timedelta(minutes=15):
        state = "current"
    elif age <= timedelta(days=1):
        state = "recent"
    label, minutes = window.label, window.window_minutes
    if provider == "anthropic" and label == window.window_key:
        label, minutes = anthropic_window_label(window.window_key)
    used = float(window.used_percent) if window.used_percent is not None else None
    return SubscriptionQuotaWindow(
        key=window.window_key,
        label=label,
        window_minutes=minutes,
        used_percent=used,
        resets_at=window.resets_at,
        observed_at=window.observed_at,
        source=window.source,
        scope_ref=window.scope_ref,
        at_limit=window.at_limit,
        status=window.status,
        state=state,
        remaining_percent=max(0.0, float(100 - window.used_percent))
        if window.used_percent is not None and state != "reset"
        else None,
    )


def _add_org_seats(
    groups: dict[str, ProviderSubscriptionRead],
    seats: dict[str, ProviderSeatRead],
    org_seats: list[dict],
    users: dict[str, Optional[SubscriptionPerson]],
) -> None:
    """Add seats known only from Claude organization devices.

    A seat whose email already appears on a gateway-learned Claude seat is
    left out, so each seat is listed once. The rest go in one group per
    connection, marked as having no usage routed through the gateway.

    Args:
        groups: Provider subscriptions built so far, updated in place.
        seats: Seats built so far, keyed by id.
        org_seats: Rows from ``claude_org_seat.enrolled_seats``.
        users: Account members referenced by the response, keyed by id.
    """
    known = {
        seat.email.strip().lower()
        for group in groups.values()
        if group.provider == "anthropic"
        for seat in group.seats
        if seat.email
    }
    for org_seat in org_seats:
        if org_seat["email"] in known:
            continue
        group_id = f"claude-org:{org_seat['connection_id']}"
        if group_id not in groups:
            groups[group_id] = ProviderSubscriptionRead(
                id=group_id,
                provider="anthropic",
                provider_label=_PROVIDER_LABELS["anthropic"],
                plan_label=org_seat["connection_name"],
                plan_source="claude_org",
                origin="claude_org",
                owner=None,
            )
        seat_id = f"claude-org-device:{org_seat['device_id']}"
        seats[seat_id] = ProviderSeatRead(
            id=seat_id,
            email=org_seat["email"],
            assigned_user=users.get(str(org_seat["member_user_id"])),
            identity_source="verified" if org_seat["verified"] else "claimed",
            source="claude_org",
            usage_status="no_usage_routed",
            device_count=org_seat["device_count"],
        )
        groups[group_id].seats.append(seats[seat_id])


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
    return _project(account, db)


def _directory(
    db: Session, account_id: UUID, search: str
) -> tuple[int, list[UUID | dict[str, Any]]]:
    """Filter the same ordered index for totals and pages, keeping seats intact."""
    directory = provider_subscription.seat_directory(db, account_id)
    known = {
        (row["email"] or "").strip().lower()
        for row in directory
        if row["provider"] == "anthropic"
    }
    devices = [
        row
        for row in claude_org_seat.enrolled_seats(db, account_id)
        if row["email"] not in known
    ]
    owners = {item["member_user_id"] for item in devices if item["member_user_id"]}
    names = (
        {
            str(user.id): user.full_name or user.username
            for user in crud_user.get_by_ids(
                db, account_id=str(account_id), user_ids=owners
            )
        }
        if owners
        else {}
    )
    term = search.strip().casefold()
    matches: list[UUID | dict[str, Any]] = []
    for row in directory:
        facts = [
            row["provider"],
            _PROVIDER_LABELS.get(row["provider"]),
            row["email"],
            row["plan_label"],
            row["full_name"] or row["username"],
        ]
        if term in " ".join(filter(None, facts)).casefold():
            matches.append(row["id"])
    for item in sorted(devices, key=lambda d: str(d["device_id"])):
        if (
            term
            in " ".join(
                filter(
                    None,
                    [
                        "Claude",
                        item["connection_name"],
                        item["email"],
                        names.get(str(item["member_user_id"])),
                    ],
                )
            ).casefold()
        ):
            matches.append(item)
    return len(directory) + len(devices), matches


@router.get("/seats/count")
@require_permission("view_cost")
def count_seats(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    q: str = Query("", max_length=200),
) -> dict[str, int]:
    """Count seats, including enrolled devices without a gateway login."""
    total, rows = _directory(db, account.id, q)
    return {"matched": len(rows), "total": total}


@router.get("/seats")
@require_permission("view_cost")
def page_seats(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    q: str = Query("", max_length=200),
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=50),
) -> SubscriptionListResponse:
    """Load quota and login details for only the requested seats."""
    _, rows = _directory(db, account.id, q)
    page = rows[offset : offset + limit]
    return _project(
        account,
        db,
        seat_ids=[row for row in page if isinstance(row, UUID)],
        org_seats=[row for row in page if isinstance(row, dict)],
    )


def _project(
    account: models.Account,
    db: Session,
    *,
    seat_ids: list[UUID] | None = None,
    org_seats: list[dict[str, Any]] | None = None,
) -> SubscriptionListResponse:
    """Share the existing permission-scoped projection with the legacy list."""
    entries = (
        provider_subscription.list_for_account(db, account.id, seat_ids=seat_ids)
        if seat_ids is not None
        else provider_subscription.list_for_account(db, account.id)
    )
    user_ids = {
        agent["owner_user_id"] for entry in entries for agent in entry["agents"]
    }
    windows = (
        provider_seat_quota.list_for_account(db, account.id, seat_ids=seat_ids)
        if seat_ids is not None
        else provider_seat_quota.list_for_account(db, account.id)
    )
    user_ids.update(
        UUID(user_id)
        for entry in entries
        if (user_id := (entry["seat"].last_reading or {}).get("user_id"))
    )
    user_ids.update(entry["subscription"].owner_user_id for entry in entries)
    user_ids.update(entry["seat"].assigned_user_id for entry in entries)
    if org_seats is None:
        org_seats = claude_org_seat.enrolled_seats(db, account.id)
    user_ids.update(seat["member_user_id"] for seat in org_seats)
    user_ids.discard(None)
    users = {
        str(u.id): _person(u)
        for u in crud_user.get_by_ids(db, account_id=str(account.id), user_ids=user_ids)
    }
    groups: dict[str, ProviderSubscriptionRead] = {}
    seats: dict[str, ProviderSeatRead] = {}
    now = datetime.now(timezone.utc)
    rows: List[SubscriptionRead] = []
    counts: Dict[str, int] = {"anthropic": 0, "openai-codex": 0}
    model_names = {str(m.id): m.name for entry in entries for m in entry["models"]}
    for entry in entries:
        sub, seat, login = entry["subscription"], entry["seat"], entry["login"]
        provider = "openai-codex" if sub.provider == "openai" else sub.provider
        label = _PROVIDER_LABELS.get(sub.provider, sub.provider)
        agents = []
        owners: Dict[str, SubscriptionPerson] = {}
        for agent in sorted(entry["agents"], key=lambda a: a["name"] or ""):
            owner = users.get(str(agent["owner_user_id"]))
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
        sub_id, seat_id = str(sub.id), str(seat.id)
        if sub_id not in groups:
            reason = None
            if seat.identity_source == "none" and login is not None:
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
                owner=users.get(str(sub.owner_user_id)),
                unresolved_reason=reason,
            )
        if seat_id not in seats:
            seats[seat_id] = ProviderSeatRead(
                id=seat_id,
                email=seat.email,
                assigned_user=users.get(str(seat.assigned_user_id)),
                identity_source=seat.identity_source,
                windows=[
                    _read_window(w, sub.provider, now) for w in windows.get(seat.id, [])
                ],
            )
            groups[sub_id].seats.append(seats[seat_id])
        secret = entry["secret"]
        if secret is None:
            continue
        if provider in counts:
            counts[provider] += 1
        seats[seat_id].login_ids.append(str(secret.id))
        context = seat.last_reading or {}
        quota_read = None
        last_reading = None
        if context:
            last_reading = datetime.fromisoformat(context["observed_at"])
            last_user = users.get(context.get("user_id") or "")
            quota_read = SubscriptionQuotaRead(
                source=context["source"],
                status=context.get("status"),
                windows=seats[seat_id].windows,
                details=context.get("details") or {},
                observed_at=last_reading,
                last_model_name=model_names.get(context.get("model_id") or ""),
                last_user_name=last_user.name if last_user else None,
                last_agent_name=context.get("agent_name"),
            )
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

    _add_org_seats(groups, seats, org_seats, users)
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
        An email match stays unknown when the stored billing account has not
        been resolved, whether or not the caller sent an account digest.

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
    if not billing_account:
        # Email alone cannot confirm a seat whose billing workspace is unknown.
        if matches:
            matches = None
    elif account_digest and not hmac.compare_digest(
        digest(billing_account), account_digest
    ):
        matches = False
    return SubscriptionLoginIdentity(
        masked_email=masked, subscription_label=plan, matches_local=matches
    )
