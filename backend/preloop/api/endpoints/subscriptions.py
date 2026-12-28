"""Provider subscriptions, their seats, and the reported quota for each stored login."""

from __future__ import annotations

import hmac
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Any, Dict, List, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models import models
from preloop.models.crud import (
    claude_org_seat,
    crud_ai_model,
    crud_copilot_import_connection,
    crud_user,
    provider_seat_quota,
    provider_subscription,
    provider_subscription_edits as edits,
    seat_directory,
    subscription_login_merge,
)
from preloop.models.db.session import get_db_session
from preloop.schemas.subscription_quota import (
    ParentHint,
    SubscriptionOverview,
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
    SubscriptionSignIn,
    SubscriptionSignInCheck,
    SubscriptionSignInState,
    WindowState,
)
from preloop.schemas.provider_subscription import (
    SeatEdit,
    SubscriptionCreate,
    SubscriptionEdit,
    SubscriptionChange,
)
from preloop.services import codex_device_sign_in
from preloop.services import provider_plans as plans
from preloop.services.secret_service import (
    OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
    get_secret_service,
)
from preloop.services.subscription_quota import anthropic_window_label
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)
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
    "GitHub reports Copilot premium requests per day through the Copilot usage "
    "import. It does not expose a per-seat remaining allowance, so "
    "no quota window is shown here."
)
_COPILOT_NOTE = (
    "Copilot requests do not pass through the gateway, so their allowance is "
    "never seen. Connect the Copilot usage import to see premium requests used "
    "per day."
)
#: The page of the Copilot import. Both consoles answer this address.
_COPILOT_IMPORT_HREF = "/console/spend/imports"
_CURSOR_NOTE = "Fee tracked when you add the subscription. Remaining usage is shown only in the editor and its dashboard. Cursor provides no API for this usage."


def _person(user: Optional[models.User]) -> Optional[SubscriptionPerson]:
    if user is None:
        return None
    return SubscriptionPerson(id=str(user.id), name=member_name(user))


def _sign_in_state(
    secret: models.SecretReference, provider: str
) -> Literal["required", "available"] | None:
    """Offer a sign-in only for Codex: Claude renews on the enrolled machine."""
    if provider != "openai-codex" or secret.subscription_return_started:
        return None
    service = get_secret_service()
    if service.sign_in_required_since(secret) is not None:
        return "required"
    return "available" if service.refresh_refused(secret) else None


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
    return _project(account, db, current_user)


@router.get("/seats/count")
@require_permission("view_cost")
def count_seats(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    q: str = Query("", max_length=200),
) -> dict[str, int]:
    """Count seats, including enrolled devices without a gateway login."""
    return seat_directory.count(db, account.id, q, _PROVIDER_LABELS)


@router.get("/seats")
@require_permission("view_cost")
def page_seats(
    account: Annotated[models.Account, Depends(get_account_for_user)],
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    q: str = Query("", max_length=200),
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=50),
    cursor: UUID | None = None,
    include_overview: bool = True,
) -> SubscriptionListResponse:
    """Load quota and login details for only the requested seats."""
    ids, devices, positions = seat_directory.page(
        db,
        account.id,
        q,
        _PROVIDER_LABELS,
        offset=offset,
        limit=limit,
        cursor=cursor,
    )
    result = _project(
        account,
        db,
        current_user,
        seat_ids=ids,
        org_seats=devices,
        first=include_overview and not offset and not cursor,
        search=q,
    )
    # The pager takes its next cursor from the last rendered seat. Restore
    # directory order after the separate enrollment projection.
    result.provider_subscriptions.sort(
        key=lambda g: positions.get(g.id, len(positions))
    )
    return result


def _project(
    account: models.Account,
    db: Session,
    current_user: models.User,
    *,
    first: bool = True,
    search: str = "",
    seat_ids: list[UUID] | None = None,
    org_seats: list[dict[str, Any]] | None = None,
) -> SubscriptionListResponse:
    """Share the existing permission-scoped projection with the legacy list."""
    entries = (
        provider_subscription.list_for_account(db, account.id, seat_ids=seat_ids)
        if seat_ids is not None
        else provider_subscription.list_for_account(db, account.id)
    )
    if seat_ids is not None:
        # Keep the database cursor order even when a group has several logins.
        position = {key: i for i, key in enumerate(seat_ids)}
        entries.sort(key=lambda entry: position[entry["seat"].id])
    inventory = None
    if seat_ids is not None:
        ids = None if first else list({entry["subscription"].id for entry in entries})
        inventory = provider_subscription.directory_billing(db, account.id, ids)
        # A team can be purchased before any named seats exist. Include these
        # cards on the first page without consuming a seat cursor.
        for plan, members in inventory.items():
            facts = f"{plan.provider} {_PROVIDER_LABELS.get(plan.provider, '')} {plan.plan_label or ''}"
            if not members and search.strip().casefold() in facts.casefold():
                entries.append(
                    dict(
                        subscription=plan,
                        seat=None,
                        login=None,
                        secret=None,
                        agents=[],
                        models=[],
                    )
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
        if entry["seat"] is not None
        and (user_id := (entry["seat"].last_reading or {}).get("user_id"))
    )
    user_ids.update(entry["subscription"].owner_user_id for entry in entries)
    user_ids.update(
        entry["seat"].assigned_user_id for entry in entries if entry["seat"] is not None
    )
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
    if inventory is None:
        # The Classic list already has its seats. Count each one once even
        # when several credentials point to the same seat.
        inventory = {}
        counted: set[UUID] = set()
        for entry in entries:
            members = inventory.setdefault(entry["subscription"], [])
            member = entry["seat"]
            if member is not None and member.id not in counted:
                members.append((member, 1))
                counted.add(member.id)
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
        sub_id = str(sub.id)
        if sub_id not in groups:
            reason = None
            if login is not None and seat.identity_source == "none":
                if login.identity_failures >= 7:
                    reason = "Identity lookup paused after seven attempts. Renew the login to try again."
                elif login.identity_status == "failed":
                    reason = "The login identity could not be read. Preloop retries after a day."
                else:
                    reason = "The login is waiting for its identity lookup."
            members = inventory[sub]
            price = plans.resolve_price(sub)
            monthly = plans.grouped_monthly_cost(sub, members)
            groups[sub_id] = ProviderSubscriptionRead(
                price=price,
                monthly_cost=monthly.quantize(Decimal("0.01"))
                if monthly is not None
                else None,
                monthly_cost_reason=(price.reason or "needs_price")
                if monthly is None
                else None,
                plan_key=sub.plan_key,
                catalog_date=plans.CATALOG.as_of,
                seats_seen=sum(n for _, n in members),
                seats_purchased=sub.seats_purchased,
                started_on=sub.started_on,
                ended_on=sub.ended_on,
                note=sub.note,
                id=sub_id,
                provider=sub.provider,
                provider_label=label,
                plan_label=sub.plan_label,
                plan_source=sub.plan_source,
                origin=sub.origin,
                owner=users.get(str(sub.owner_user_id)),
                unresolved_reason=reason,
            )
        if seat is None:
            continue
        seat_id = str(seat.id)
        if seat_id not in seats:
            seats[seat_id] = ProviderSeatRead(
                id=seat_id,
                email=seat.email,
                tier=seat.seat_tier,
                price_override=seat.price_amount,
                price=plans.resolve_price(sub, seat),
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
                sign_in=_sign_in_state(secret, provider),
                owners=list(owners.values()),
                models=[
                    SubscriptionModel(id=str(m.id), name=m.name)
                    for m in entry["models"]
                ],
                agents=agents,
                quota=quota_read,
                created_at=secret.created_at,
                last_reading_at=last_reading,
                last_used_at=entry.get("last_used_at"),
                stale=now
                - max(
                    as_utc(t)
                    for t in (
                        secret.created_at,
                        entry.get("last_used_at"),
                        entry.get("refreshed"),
                    )
                    if t
                )
                >= timedelta(days=30),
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
            href=_COPILOT_IMPORT_HREF,
            href_label=(
                "Open the Copilot import" if copilot else "Connect the Copilot import"
            ),
        ),
        SubscriptionProviderNote(
            provider="cursor",
            label="Cursor",
            tracked=False,
            subscriptions=0,
            note=_CURSOR_NOTE,
        ),
    ]
    overview = None
    if first:
        overview = SubscriptionOverview()
        today = now.date()
        for item, members in inventory.items():
            if (item.ended_on and item.ended_on < today) or (
                item.started_on and item.started_on > today
            ):
                continue
            overview.active += 1
            overview.seats += sum(n for _, n in members)
            cost = plans.grouped_monthly_cost(item, members)
            if cost is None:
                overview.unpriced += 1
            else:
                overview.monthly[item.currency] = overview.monthly.get(
                    item.currency, Decimal(0)
                ) + cost.quantize(Decimal("0.01"))
        if not inventory and not groups and not search:
            hint = provider_subscription.parent_overview(db, account, current_user)
            if hint and user_holds_permission(db, hint[0], "view_cost"):
                overview.parent = ParentHint(name=hint[1], count=hint[2])
    return SubscriptionListResponse(
        overview=overview,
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


def _codex_login(db: Session, user: models.User, secret_id: UUID) -> models.AIModel:
    """Return a model of this account that uses the given Codex login."""
    ensure_permission_in_oss(db, user, "edit_ai_models")
    model = crud_ai_model.first_using_login(db, secret_id=secret_id)
    if (
        model is None
        or model.account_id != user.account_id
        or model.credential_type != OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE
        or model.credentials_secret is None
        or model.credentials_secret.subscription_return_started
    ):
        raise HTTPException(404, detail="Codex login not found")
    return model


@router.post(
    "/logins/{secret_id}/sign-in",
    responses={
        404: {"description": "Codex login not found"},
        502: {"description": "OpenAI did not start a sign-in"},
    },
)
@require_permission("edit_ai_models")
def start_login_sign_in(
    secret_id: UUID,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubscriptionSignIn:
    """Start a new sign-in for a stored Codex login and return OpenAI's code.

    The person enters the code on OpenAI's page. The stored login keeps its
    place until the sign-in is done, so an abandoned one changes nothing.
    """
    _codex_login(db, current_user, secret_id)
    db.rollback()
    try:
        started = codex_device_sign_in.start(secret_id, current_user.id)
    except codex_device_sign_in.DeviceSignInError as exc:
        raise HTTPException(502, detail=str(exc)) from exc
    return SubscriptionSignIn(
        verification_url=started.verification_url,
        user_code=started.user_code,
        interval=started.interval,
        expires_at=started.expires_at,
        handle=started.handle,
    )


@router.post(
    "/logins/{secret_id}/sign-in/check",
    responses={
        404: {"description": "Codex login not found"},
        409: {"description": "Expired code, other ChatGPT account, or refused"},
    },
)
@require_permission("edit_ai_models")
def check_login_sign_in(
    secret_id: UUID,
    body: SubscriptionSignInCheck,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubscriptionSignInState:
    """Store the new login once the person has entered the code."""
    model = _codex_login(db, current_user, secret_id)
    current = get_secret_service().resolve_ai_model_credentials(model, db=db)
    expected = str(((current.payload if current else None) or {}).get("account_id", ""))
    user_id, model_id = current_user.id, model.id
    db.rollback()
    try:
        login = codex_device_sign_in.check(body.handle, secret_id, user_id)
    except codex_device_sign_in.DeviceSignInError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    if login is None:
        return SubscriptionSignInState(status="pending")
    if expected and login["account_id"] and login["account_id"] != expected:
        raise HTTPException(
            409,
            detail=(
                "That is a different ChatGPT account. Sign in with the account "
                "this subscription belongs to."
            ),
        )
    model = _codex_login(db, current_user, secret_id)
    if expected and not login["account_id"]:
        login["account_id"] = expected
    credential_type = login.pop("type")
    try:
        crud_ai_model.update(
            db,
            db_obj=model,
            obj_in={
                "credential_type": credential_type,
                "credential_payload": login,
                "expected_login_id": secret_id,
            },
        )
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    log_config_change(
        db,
        user=current_user,
        config_type="secret_reference",
        action="replaced",
        old_value={"id": str(secret_id)},
        new_value={
            "id": str(secret_id),
            "ai_model_id": str(model_id),
            "by": "codex_device_sign_in",
        },
    )
    return SubscriptionSignInState(status="done")


@router.get("/members")
@require_permission("manage_budgets")
def list_assignable_members(
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[SubscriptionPerson]:
    """List active account members without exposing user administration data."""
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    return [
        SubscriptionPerson(id=str(key), name=name)
        for key, name in provider_subscription.assignment_options(
            db, current_user.account_id
        )
    ]


@router.get("/plans")
@require_permission("view_cost")
def list_plans(
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> plans.Catalog:
    """Return the dated catalog used for prefill and estimates."""
    return plans.CATALOG


def _write(
    db: Session,
    actor: models.User,
    sub_id: UUID | None,
    body: SubscriptionEdit | SeatEdit | None,
    *,
    seat_id: UUID | None = None,
) -> SubscriptionChange:
    """Map scoped edit errors to stable, credential-free HTTP failures."""
    ensure_permission_in_oss(db, actor, "manage_budgets")
    values = body.model_dump(exclude_unset=True) if body else {}
    try:
        if seat_id or isinstance(body, SeatEdit):
            assert sub_id is not None
            key = edits.edit_seat(
                db, actor, sub_id, seat_id, values, delete=body is None
            )
        else:
            key = edits.edit_subscription(
                db, actor, sub_id, values, delete=body is None
            )
        return SubscriptionChange(id=key, subscription_id=sub_id or key)
    except edits.EditConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("")
@require_permission("manage_budgets")
def create_subscription(
    body: SubscriptionCreate,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubscriptionChange:
    """Create a provider subscription in the caller's account."""
    return _write(db, current_user, None, body)


@router.patch("/{subscription_id}")
@require_permission("manage_budgets")
def update_subscription(
    subscription_id: UUID,
    body: SubscriptionEdit,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubscriptionChange:
    """Update a provider subscription in the caller's account."""
    return _write(db, current_user, subscription_id, body)


@router.delete("/{subscription_id}")
@require_permission("manage_budgets")
def delete_subscription(
    subscription_id: UUID,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubscriptionChange:
    """Delete a provider subscription in the caller's account."""
    return _write(db, current_user, subscription_id, None)


@router.post("/{subscription_id}/seats")
@require_permission("manage_budgets")
def create_seat(
    subscription_id: UUID,
    body: SeatEdit,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubscriptionChange:
    """Create a provider seat in the caller's account."""
    return _write(db, current_user, subscription_id, body)


@router.patch("/{subscription_id}/seats/{seat_id}")
@require_permission("manage_budgets")
def update_seat(
    subscription_id: UUID,
    seat_id: UUID,
    body: SeatEdit,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubscriptionChange:
    """Update a provider seat in the caller's account."""
    return _write(db, current_user, subscription_id, body, seat_id=seat_id)


@router.delete("/{subscription_id}/seats/{seat_id}")
@require_permission("manage_budgets")
def delete_seat(
    subscription_id: UUID,
    seat_id: UUID,
    current_user: models.User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SubscriptionChange:
    """Delete a provider seat in the caller's account."""
    return _write(db, current_user, subscription_id, None, seat_id=seat_id)
