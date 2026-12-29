"""Account-scoped basic budget administration for every edition."""

import hmac
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, List, Literal, Sequence

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from preloop.models.crud.member_display import member_name
from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import budget_notice, crud_account, crud_user
from preloop.models.crud.budget import (
    budget_basis,
    budget_crossing,
    crud_budget_policy,
    crud_budget_spend,
    get_period_end,
    get_period_start,
    plain_budget_subject,
    spend_bucket_for_policy,
)
from preloop.models.crud.model_alias import AliasRename, alias_renames, current_alias
from preloop.models.crud.budget_configuration import (
    estimate_budget_subject,
    validate_budget_recipients,
    validate_budget_subject,
)
from preloop.models.db.session import get_db_session
from preloop.models.models.access_values import (
    BUDGET_BASIS_ESTIMATE,
    BUDGET_SUBJECT_TEAM,
    ESTIMATE_BUDGET_SUBJECTS,
)
from preloop.services import budget_delivery
from preloop.services.configuration_gating import authorize_budget_configuration
from preloop.services.model_gateway_budget_enforcer import budget_decision
from preloop.utils.audit import log_config_change
from preloop.utils.email import email_is_configured
from preloop.utils.permissions import (
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/budget", tags=["Budget"])

Basis = Literal["metered", "api_equivalent_estimate"]
BasisFilter = Literal["metered", "api_equivalent_estimate", "all"]

ESTIMATE_ALERT_ONLY = (
    "A budget on estimated usage can only alert. It cannot have a hard limit or "
    "refusal alerts. Set the hard limit on a metered budget instead."
)


def _refuse_estimate_stop(data: dict[str, Any]) -> None:
    """An estimate is not spend, so it may never stop or pause a request."""
    if data.get("basis") == BUDGET_BASIS_ESTIMATE and (
        data.get("hard_limit_usd") is not None or data.get("notify_on_hard")
    ):
        raise HTTPException(422, ESTIMATE_ALERT_ONLY)


class BudgetPolicyCreate(BaseModel):
    subject_type: str = Field(
        ...,
        description="Subject type: account, api_key, managed_agent, ai_model, or user",
    )
    subject_id: uuid.UUID | str | None = Field(
        None, description="UUID of the subject. None if subject_type is account"
    )
    model_alias: str | None = Field(
        None, description="Model alias to restrict. None for all models."
    )
    period: models.BudgetPeriod = Field(...)
    basis: Basis = Field(
        "metered",
        description=(
            "What the budget counts. 'metered' is recorded spend. "
            "'api_equivalent_estimate' is an ESTIMATE of what all usage, "
            "including subscription usage, would cost at API prices. It is not "
            "a bill, applies to a user or a team, and can only alert: a hard "
            "limit is refused."
        ),
    )
    hard_limit_usd: float | None = Field(
        None, ge=0, allow_inf_nan=False, description="Hard limit in USD"
    )
    soft_limit_usd: float | None = Field(
        None, ge=0, allow_inf_nan=False, description="Soft limit in USD"
    )
    notify_on_soft: bool | None = Field(False)
    notify_on_hard: bool | None = Field(False)
    notification_user_ids: List[uuid.UUID] | None = Field(
        None, description="Users to notify using their notification preferences"
    )
    notification_team_ids: List[uuid.UUID] | None = Field(
        None, description="Teams to notify using member notification preferences"
    )
    notification_emails: List[str] | None = Field(
        None, description="Additional custom email addresses to notify"
    )

    @field_validator("subject_id", mode="before")
    @classmethod
    def serialize_uuid(cls, value: Any) -> Any:
        if isinstance(value, uuid.UUID):
            return str(value)
        return value


class BudgetPolicyUpdate(BaseModel):
    hard_limit_usd: float | None = Field(None, ge=0, allow_inf_nan=False)
    soft_limit_usd: float | None = Field(None, ge=0, allow_inf_nan=False)
    notify_on_soft: bool | None = Field(None)
    notify_on_hard: bool | None = Field(None)
    notification_user_ids: List[uuid.UUID] | None = Field(None)
    notification_team_ids: List[uuid.UUID] | None = Field(None)
    notification_emails: List[str] | None = Field(None)


class BudgetPolicyResponse(BudgetPolicyCreate):
    id: uuid.UUID
    # Spend accumulated in the policy's CURRENT period window (e.g. today for
    # a daily policy, this month for a monthly one). The UI must use this
    # instead of deriving spend from the cost-summary date range, which
    # ignores the policy period entirely.
    current_spend_usd: float | None = Field(
        None,
        description=(
            "Metered spend in the current period. Null for a budget whose "
            "basis is 'api_equivalent_estimate'."
        ),
    )
    current_estimate_usd: float | None = Field(
        None,
        description=(
            "ESTIMATE, not a bill: usage in the current period at API prices. "
            "Set only when the basis is 'api_equivalent_estimate'."
        ),
    )
    period_start: datetime | None = None
    period_end: datetime | None = None
    crossing: str | None = None

    model_config = ConfigDict(from_attributes=True)


def _subject_coordinates(
    db: Session,
    account_id: Any,
    subject_type: str,
    subject_id: Any,
    model_alias: str | None = None,
    basis: str = "metered",
) -> tuple[str, Any, str | None]:
    from preloop.services.model_runtime_resolver import (
        previous_gateway_aliases,
        resolve_ai_model_runtime,
    )

    if basis == BUDGET_BASIS_ESTIMATE:
        subject_type = estimate_budget_subject(
            db, account_id=account_id, subject_type=subject_type, subject_id=subject_id
        )
        # Usage outside the gateway keeps the name its client reported, so the
        # alias is not limited to this account's gateway models.
        named = (model_alias or "").strip() or None
        if named:
            named = current_alias(alias_renames(db, account_id), named)
        return subject_type, subject_id, named
    subject = validate_budget_subject(
        db, account_id=account_id, subject_type=subject_type, subject_id=subject_id
    )
    if subject_type == "ai_model":
        alias = resolve_ai_model_runtime(subject).model_gateway_model_alias
        if not alias:
            raise ValueError("Model does not have an enabled gateway alias")
        if model_alias and model_alias not in (
            alias,
            *previous_gateway_aliases(subject),
        ):
            raise ValueError("Model alias does not match the selected model")
        return "account", None, alias
    model_alias = model_alias.strip() or None if model_alias is not None else None
    if model_alias is not None:
        from preloop.models.crud import crud_ai_model
        from preloop.services.model_runtime_resolver import effective_gateway_alias

        # A client may still send the name the model had before a rename.
        model_alias = current_alias(alias_renames(db, account_id), model_alias)
        available = crud_ai_model.get_all_for_account(db, account_id=account_id)
        if not any(
            effective_gateway_alias(model) == model_alias for model in available
        ):
            raise ValueError(
                "Model alias does not match an enabled gateway model in this account"
            )
    return subject_type, subject_id, model_alias


def _policy_response_fields(policy: Any) -> BudgetPolicyResponse:
    """Serialize configured fields without an individual spend query."""
    estimate = budget_basis(policy.subject_type) == BUDGET_BASIS_ESTIMATE
    return BudgetPolicyResponse(
        id=policy.id,
        subject_type=plain_budget_subject(policy.subject_type),
        basis="api_equivalent_estimate" if estimate else "metered",
        subject_id=policy.subject_id,
        model_alias=policy.model_alias,
        period=policy.period,
        hard_limit_usd=policy.hard_limit_usd,
        soft_limit_usd=policy.soft_limit_usd,
        notify_on_soft=policy.notify_on_soft,
        notify_on_hard=policy.notify_on_hard,
        notification_user_ids=policy.notification_user_ids,
        notification_team_ids=policy.notification_team_ids,
        notification_emails=policy.notification_emails,
    )


def _policy_renames(db: Session, policies: Sequence[Any]) -> list[AliasRename]:
    """Read renamed models only when one of the policies names a model."""
    if not any(policy.model_alias for policy in policies):
        return []
    return alias_renames(db, policies[0].account_id)


def _set_amount(response: BudgetPolicyResponse, amount: float) -> None:
    """Report the period's amount under the name of its own basis."""
    if response.basis == BUDGET_BASIS_ESTIMATE:
        response.current_estimate_usd = amount
    else:
        response.current_spend_usd = amount


def _current_amount(response: BudgetPolicyResponse) -> float | None:
    """The period's amount on the budget's own basis; None when unknown."""
    return (
        response.current_estimate_usd
        if response.basis == BUDGET_BASIS_ESTIMATE
        else response.current_spend_usd
    )


def _policies_to_response(
    db: Session, policies: Sequence[Any]
) -> list[BudgetPolicyResponse]:
    """Decorate one account's policies from a single current-period spend query."""
    responses = [_policy_response_fields(policy) for policy in policies]
    if not policies:
        return responses
    now = datetime.now(timezone.utc)
    renames = _policy_renames(db, policies)
    buckets = []
    for policy, response in zip(policies, responses, strict=False):
        response.model_alias = current_alias(renames, policy.model_alias)
        response.period_start = get_period_start(now, policy.period)
        response.period_end = get_period_end(now, policy.period)
        bucket_type, subject_id, alias = spend_bucket_for_policy(policy)
        buckets.append(
            (
                bucket_type,
                subject_id,
                alias or None,
                policy.period,
                response.period_start,
            )
        )
    try:
        spend = crud_budget_spend.get_spend_multi(
            db, account_id=policies[0].account_id, buckets=list(dict.fromkeys(buckets))
        )
    except Exception:  # noqa: BLE001 - unavailable spend is unknown, never zero
        logger.error("Failed to resolve current spend for account policies")
        return responses
    for response, bucket in zip(responses, buckets, strict=False):
        amount = spend.get(bucket, 0.0)
        _set_amount(response, amount)
        event = budget_crossing(response, amount, response.period_start)
        response.crossing = event[0] if event else None
    return responses


def _policy_to_response(db: Session, policy: Any) -> BudgetPolicyResponse:
    return _policies_to_response(db, [policy])[0]


def _validate_classic_policy(
    db: Session,
    account_id: uuid.UUID,
    data: dict[str, Any],
    previous: models.BudgetPolicy | None = None,
) -> None:
    """Keep Classic's inclusive limits and independently saved alert switches."""
    soft, hard = data["soft_limit_usd"], data["hard_limit_usd"]
    if previous is None and soft is None and hard is None:
        raise HTTPException(422, "Set a warning, a limit or both.")
    # Older API clients could store an inverted pair. Permit unrelated edits
    # without rewriting either amount, but check new amounts against both.
    unchanged = previous is not None and (soft, hard) == (
        previous.soft_limit_usd,
        previous.hard_limit_usd,
    )
    if not unchanged and soft is not None and hard is not None and soft > hard:
        raise HTTPException(422, "The soft limit must be at or below the hard limit.")

    # Classic permits switches without destinations. Recheck explicit routes
    # when edited or reactivated, without blocking retirement on a stale route.
    destinations = (
        "notification_user_ids",
        "notification_team_ids",
        "notification_emails",
    )
    if not any(data[key] for key in destinations):
        return
    if previous is not None:
        route_changed = any(
            data[key] != getattr(previous, key)
            for key in (*destinations, "notify_on_soft", "notify_on_hard")
        )
        # A zero soft amount is silent in the legacy sender. A zero hard
        # amount still blocks priced calls and can trigger a refusal alert.
        starts_warning = data["notify_on_soft"] and soft and not previous.soft_limit_usd
        starts_refusal = (
            data["notify_on_hard"]
            and hard is not None
            and previous.hard_limit_usd is None
        )
        if not (route_changed or starts_warning or starts_refusal):
            return
    _validate_delivery(db, account_id, data)


def _validate_reviewed_policy(
    db: Session, account_id: uuid.UUID, data: dict[str, Any]
) -> None:
    """Require positive early warnings and matching thresholds for routed alerts."""
    soft, hard = data.get("soft_limit_usd"), data.get("hard_limit_usd")
    if soft is None and hard is None:
        raise HTTPException(422, "Set a warning, a limit or both.")
    if soft is not None and (soft <= 0 or (hard is not None and soft >= hard)):
        raise HTTPException(422, "Choose a warning above zero and below the limit.")
    if data.get("notify_on_soft") and soft is None:
        raise HTTPException(422, "Choose a warning amount.")
    if data.get("notify_on_hard") and hard is None:
        raise HTTPException(422, "Choose a limit for refusal alerts.")
    _validate_delivery(db, account_id, data)


def _validate_delivery(
    db: Session, account_id: uuid.UUID, data: dict[str, Any]
) -> None:
    """Check addresses and require a reachable destination for routed alerts."""
    for address in data.get("notification_emails") or []:
        try:
            validate_email(address, check_deliverability=False)
        except EmailNotValidError as exc:
            raise HTTPException(422, "Check the additional email addresses.") from exc
    if data.get("notify_on_soft") or data.get("notify_on_hard"):
        targets = budget_notice.recipients(db, account_id, data)
        if not targets or (not any(targets.values()) and not email_is_configured()):
            raise HTTPException(422, "Choose a reachable recipient.")


def _save_and_warn(
    db: Session,
    policy: models.BudgetPolicy,
    user: models.User,
    action: Literal["created", "updated"],
) -> BudgetPolicyResponse:
    """Publish the policy and any immediate crossing atomically, then record it."""
    result = _policy_to_response(db, policy)
    if (
        policy.reviewed_delivery
        and policy.notify_on_soft
        and policy.soft_limit_usd is not None
    ):
        spent = _current_amount(result)
        if spent is None:
            db.rollback()
            raise HTTPException(503, "Could not verify current spend.")
        if spent >= policy.soft_limit_usd:
            budget_notice.enqueue(
                db,
                policy,
                start=result.period_start,
                spent=spent,
                projected=None,
                kinds=["warning"],
            )
    db.commit()
    log_config_change(
        db,
        user=user,
        config_type="budget",
        action=action,
        new_value={"id": str(result.id), "subject_type": result.subject_type},
    )
    return result


@router.post(
    "/policies",
    response_model=BudgetPolicyResponse,
)
@require_permission("manage_budgets")
def create_budget_policy(
    *,
    db: Session = Depends(get_db_session),
    policy_in: BudgetPolicyCreate,
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """Create a new budget policy."""
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    fields = policy_in.model_dump()
    _refuse_estimate_stop(fields)
    authorize_budget_configuration(db, str(current_user.account_id), fields)
    subject_type = (
        "account" if policy_in.subject_type == "global" else policy_in.subject_type
    )
    subject_id_uuid = None
    if policy_in.subject_id and str(policy_in.subject_id) != "global":
        try:
            subject_id_uuid = uuid.UUID(str(policy_in.subject_id))
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid subject_id UUID")

    try:
        subject_type, subject_id_uuid, model_alias = _subject_coordinates(
            db,
            current_user.account_id,
            subject_type,
            subject_id_uuid,
            policy_in.model_alias,
            policy_in.basis,
        )
        validate_budget_recipients(db, account_id=current_user.account_id, data=fields)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    estimate = policy_in.basis == BUDGET_BASIS_ESTIMATE
    if estimate:
        _validate_reviewed_policy(db, current_user.account_id, fields)
    else:
        _validate_classic_policy(db, current_user.account_id, fields)
    crud_account.lock_for_update(db, account_id=current_user.account_id)
    # Check for existing policy
    existing = crud_budget_policy.get_policies_for_subject(
        db,
        account_id=current_user.account_id,
        subject_type=subject_type,
        subject_id=subject_id_uuid,
    )
    renames = _policy_renames(db, existing)
    for p in existing:
        if (
            current_alias(renames, p.model_alias) or None
        ) == model_alias and p.period == policy_in.period:
            raise HTTPException(
                status_code=400,
                detail="Policy with this subject, model, and period already exists",
            )

    new_policy = crud_budget_policy.create(
        db=db,
        commit=False,
        obj_in={
            "account_id": current_user.account_id,
            "subject_type": subject_type,
            "subject_id": subject_id_uuid,
            "model_alias": model_alias,
            "period": policy_in.period,
            "hard_limit_usd": policy_in.hard_limit_usd,
            "soft_limit_usd": policy_in.soft_limit_usd,
            # The delivery outbox is the only sender of estimate alerts.
            "reviewed_delivery": estimate,
            "notify_on_soft": policy_in.notify_on_soft,
            "notify_on_hard": policy_in.notify_on_hard,
            "notification_user_ids": policy_in.notification_user_ids,
            "notification_team_ids": policy_in.notification_team_ids,
            "notification_emails": policy_in.notification_emails,
        },
    )
    return _save_and_warn(db, new_policy, current_user, "created")


class BudgetPage(BaseModel):
    """A bounded page, or a separately requested count."""

    items: list[BudgetPolicyResponse] | None = None
    next_cursor: uuid.UUID | None = None
    matched: int | None = None
    total: int | None = None


@router.get("/directory", response_model=BudgetPage, response_model_exclude_unset=True)
@require_permission("view_cost")
def budget_directory(
    *,
    subject_type: str | None = None,
    subject_id: uuid.UUID | None = None,
    policy_id: uuid.UUID | None = None,
    period: models.BudgetPeriod | None = None,
    model_alias: str | None = None,
    basis: BasisFilter = "metered",
    cursor: uuid.UUID | None = None,
    limit: int = Query(50, ge=0, le=50),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> BudgetPage:
    """Read the selected budget, a subject's policies, or account policies."""
    ensure_permission_in_oss(db, current_user, "view_cost")
    account = current_user.account_id
    alias = model_alias
    if subject_type == "ai_model":
        try:
            _, _, alias = _subject_coordinates(db, account, subject_type, subject_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    rows = crud_budget_policy.page(
        db,
        account_id=account,
        subject=subject_type,
        subject_id=subject_id,
        alias=alias,
        policy_id=policy_id,
        period=period,
        after=cursor,
        limit=limit,
        basis="all" if policy_id else basis,
    )
    if isinstance(rows, int):
        return BudgetPage(total=rows, matched=rows)
    return BudgetPage(
        items=_policies_to_response(db, list(rows[:limit])),
        next_cursor=uuid.UUID(str(rows[limit - 1].id)) if len(rows) > limit else None,
    )


@router.get("/policies", response_model=List[BudgetPolicyResponse])
@require_permission("view_cost")
def get_budget_policies(
    subject_type: str | None = None,
    subject_id: str | None = None,
    basis: BasisFilter = "metered",
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """Retrieve budget policies for the account, optionally filtered.

    Only metered budgets are listed unless ``basis`` asks for more, so a
    client that adds amounts up never mixes spend with an estimate.
    """
    ensure_permission_in_oss(db, current_user, "view_cost")
    if subject_type:
        lookup_subject_type = "account" if subject_type == "global" else subject_type
        sid = None
        if subject_id and str(subject_id) != "global":
            try:
                sid = uuid.UUID(str(subject_id))
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid subject_id UUID")

        if lookup_subject_type == "ai_model":
            try:
                _, _, alias = _subject_coordinates(
                    db, current_user.account_id, lookup_subject_type, sid
                )
            except ValueError as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
            legacy = crud_budget_policy.get_policies_for_subject(
                db,
                account_id=current_user.account_id,
                subject_type="ai_model",
                subject_id=sid,
            )
            account_policies = crud_budget_policy.get_policies_for_subject(
                db,
                account_id=current_user.account_id,
                subject_type="account",
                subject_id=None,
            )
            renames = _policy_renames(db, account_policies)
            return _policies_to_response(
                db,
                [
                    *legacy,
                    *(
                        policy
                        for policy in account_policies
                        if current_alias(renames, policy.model_alias) == alias
                    ),
                ],
            )
        stored: list[str] = []
        if basis != BUDGET_BASIS_ESTIMATE:
            stored.append(lookup_subject_type)
        if basis != "metered" and lookup_subject_type in ESTIMATE_BUDGET_SUBJECTS:
            stored.append(ESTIMATE_BUDGET_SUBJECTS[lookup_subject_type])
        policies = [
            policy
            for subject in stored
            for policy in crud_budget_policy.get_policies_for_subject(
                db,
                account_id=current_user.account_id,
                subject_type=subject,
                subject_id=sid,
            )
        ]
        return _policies_to_response(db, policies)

    return _policies_to_response(
        db,
        [
            policy
            for policy in crud_budget_policy.get_multi(
                db, account_id=str(current_user.account_id)
            )
            if basis in ("all", budget_basis(policy.subject_type))
        ],
    )


@router.put(
    "/policies/{policy_id}",
    response_model=BudgetPolicyResponse,
)
@require_permission("manage_budgets")
def update_budget_policy(
    *,
    db: Session = Depends(get_db_session),
    policy_id: uuid.UUID,
    policy_in: BudgetPolicyUpdate,
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """Update a budget policy."""
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    # Serialize with review confirmation before choosing the stored delivery mode.
    crud_account.lock_for_update(db, account_id=current_user.account_id)
    policy = crud_budget_policy.get(
        db, id=policy_id, account_id=str(current_user.account_id)
    )
    if not policy:
        raise HTTPException(status_code=404, detail="Policy not found")

    if policy.subject_type == BUDGET_SUBJECT_TEAM:
        raise HTTPException(
            status_code=400,
            detail="Team budgets are available with the teams plugin",
        )
    if policy.subject_type == "flow":
        raise HTTPException(
            status_code=400,
            detail="This budget scope is not enforced; replace it with an account, model, agent or API-key policy",
        )
    update_data = policy_in.model_dump(exclude_unset=True)
    if policy.subject_type == "ai_model":
        try:
            subject_type, subject_id, alias = _subject_coordinates(
                db, current_user.account_id, "ai_model", policy.subject_id
            )
            update_data.update(
                subject_type=subject_type, subject_id=subject_id, model_alias=alias
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    _refuse_estimate_stop({"basis": budget_basis(policy.subject_type)} | update_data)
    authorize_budget_configuration(
        db, str(current_user.account_id), update_data, previous=policy
    )
    try:
        validate_budget_recipients(
            db, account_id=current_user.account_id, data=update_data
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    merged = _policy_response_fields(policy).model_dump() | update_data
    if not policy.reviewed_delivery:
        _validate_classic_policy(db, current_user.account_id, merged, policy)
    elif (
        merged["soft_limit_usd"] is not None
        or merged["hard_limit_usd"] is not None
        or merged["notify_on_soft"]
        or merged["notify_on_hard"]
    ):
        _validate_reviewed_policy(db, current_user.account_id, merged)
    policy = crud_budget_policy.update(
        db, db_obj=policy, obj_in=update_data, commit=False
    )
    return _save_and_warn(db, policy, current_user, "updated")


@router.delete("/policies/{policy_id}")
@require_permission("manage_budgets")
def delete_budget_policy(
    *,
    db: Session = Depends(get_db_session),
    policy_id: uuid.UUID,
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """Delete a budget policy."""
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    policy = crud_budget_policy.get(
        db, id=policy_id, account_id=str(current_user.account_id)
    )
    if not policy:
        raise HTTPException(status_code=404, detail="Policy not found")

    crud_budget_policy.remove(db, id=policy_id, account_id=str(current_user.account_id))
    return {"status": "ok"}


class BudgetFilters(BaseModel):
    """The same predicate is used for count, page and policy links."""

    q: str = Field("", max_length=160)
    subject_type: str | None = None
    subject_id: uuid.UUID | None = None
    period: models.BudgetPeriod | None = None
    state: (
        Literal["Warning", "Active", "At limit", "Inactive", "Refused", "Unchecked"]
        | None
    ) = None
    policy: uuid.UUID | None = None
    sort: Literal["scope", "-scope", "state", "-state", "spend", "-spend"] = "scope"


class BudgetReceipt(BaseModel):
    """The Inbox receipt is independent of each outward delivery channel."""

    kind: str
    recipient: str
    inbox: bool
    email: str
    mobile: str
    spent: float
    projected: float | None
    refused: bool
    advance_impossible: bool
    created_at: datetime


class BudgetRow(BudgetPolicyResponse):
    """One named subject and the server's own current-period measurement."""

    name: str
    scope: str
    state: str
    receipts: list[BudgetReceipt]
    gaps: list[str]
    version: str
    # False when this person cannot open the agent or model the budget is for:
    # removed, in another account, or outside their permissions.
    target_available: bool


class BudgetWindow(BaseModel):
    """A window of policies with an independent count."""

    items: list[BudgetRow]
    next_cursor: str | None = Field(serialization_alias="nextCursor")


def _version(policy: models.BudgetPolicy) -> str:
    """Detect intervening edits even if both amounts stayed the same."""
    return str(policy.updated_at or policy.created_at)


@router.get("/page")
@require_permission("view_cost")
def page_budgets(
    filters: BudgetFilters = Depends(),
    cursor: str | None = Query(None, max_length=2048),
    limit: int = Query(50, ge=1, le=50),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> BudgetWindow:
    """Read only one page of account-scoped budgets and current receipts."""
    ensure_permission_in_oss(db, current_user, "view_cost")
    now = datetime.now(timezone.utc)
    selection = filters.model_dump()
    if filters.subject_type == "ai_model" and filters.subject_id:
        try:
            _, _, alias = _subject_coordinates(
                db, current_user.account_id, "ai_model", filters.subject_id
            )
        except ValueError as exc:
            raise HTTPException(404, "Model unavailable.") from exc
        selection["alias"] = alias
    try:
        rows, after = budget_notice.list_policies(
            db,
            account_id=current_user.account_id,
            now=now,
            filters=selection,
            cursor=cursor,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(422, "Invalid budget cursor.") from exc
    # Keep delivery destinations and receipts out of cached list payloads.
    notices = (
        budget_notice.current(
            db,
            account_id=current_user.account_id,
            policies=[r[0] for r in rows],
            now=now,
        )
        if filters.policy
        else {}
    )
    manager = filters.policy and user_holds_permission(
        db, current_user, "manage_budgets"
    )
    recipient_names = {current_user.id: "Me"}
    if manager and user_holds_permission(db, current_user, "view_users"):
        ids = {
            n.user_id
            for entries in notices.values()
            for n in entries
            if n.user_id and n.user_id != current_user.id
        }
        recipient_names.update(
            {
                user.id: member_name(user)
                for user in crud_user.get_by_ids(
                    db, account_id=str(current_user.account_id), user_ids=ids
                )
            }
        )
    opens = {
        kind: user_holds_permission(db, current_user, permission)
        for kind, permission in (
            ("managed_agent", "view_agents"),
            ("ai_model", "view_ai_models"),
        )
        if any(row[0].subject_type == kind for row in rows)
    }
    items = []
    renames = _policy_renames(db, [row[0] for row in rows])
    for policy, name, amount, state, scope, found, _ in rows:
        details = _policy_response_fields(policy)
        details.model_alias = current_alias(renames, policy.model_alias)
        if not manager:
            details.notification_user_ids = details.notification_team_ids = (
                details.notification_emails
            ) = None
        _set_amount(details, amount)
        details.period_start = get_period_start(now, policy.period)
        details.period_end = get_period_end(now, policy.period)
        event = budget_crossing(policy, amount, details.period_start)
        details.crossing = event[0] if event else None
        entries = notices.get(policy.id, [])
        receipts = [
            BudgetReceipt(
                kind=r.kind.split(":")[0],
                recipient=recipient_names.get(r.user_id, "Account member")
                if r.user_id
                else r.recipient,
                inbox=r.user_id is not None,
                email=r.email,
                mobile=r.mobile,
                spent=r.spent,
                projected=r.projected,
                refused=r.refused,
                advance_impossible=r.advance_impossible,
                created_at=r.created_at,
            )
            for r in entries
            if r.kind != "unpriced" and (manager or r.user_id == current_user.id)
        ]
        items.append(
            BudgetRow(
                **details.model_dump(),
                name=name,
                scope=scope,
                state=state,
                receipts=receipts,
                gaps=[r.recipient for r in entries if r.kind == "unpriced"],
                version=_version(policy),
                target_available=found and opens.get(policy.subject_type, True),
            )
        )
    return BudgetWindow(items=items, next_cursor=after)


@router.get("/count")
@require_permission("view_cost")
def count_budgets(
    filters: BudgetFilters = Depends(),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, int]:
    """Count all and matching budgets without loading policies."""
    ensure_permission_in_oss(db, current_user, "view_cost")
    selection = filters.model_dump()
    if filters.subject_type == "ai_model" and filters.subject_id:
        try:
            _, _, selection["alias"] = _subject_coordinates(
                db, current_user.account_id, "ai_model", filters.subject_id
            )
        except ValueError as exc:
            raise HTTPException(404, "Model unavailable.") from exc
    counts: dict[str, int] = budget_notice.list_policies(
        db,
        account_id=current_user.account_id,
        now=datetime.now(timezone.utc),
        filters=selection,
        count=True,
    )
    return counts


@router.get("/subjects")
@require_permission("manage_budgets")
def list_subjects(
    kind: Literal["api_key", "managed_agent", "user", "team"],
    q: str = Query("", max_length=160),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> list[dict[str, str]]:
    """Page the permitted subject picker without returning secret key material."""
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    permission = {
        "user": "view_users",
        "team": "view_teams",
        "managed_agent": "view_agents",
        "api_key": "manage_budgets",
    }[kind]
    if not user_holds_permission(db, current_user, permission):
        raise HTTPException(403, "Subject list unavailable.")
    if kind == "api_key":
        from preloop.models.crud import crud_api_key

        keys, _, _ = crud_api_key.page_by_user(
            db,
            username=current_user.username,
            account_id=str(current_user.account_id),
            search=q.strip(),
            include_retired=False,
            only_retired=False,
            sort="name",
            descending=False,
            offset=offset,
            limit=50,
            count=False,
        )
        return [dict(id=str(key.id), name=key.name) for key in keys]
    return budget_notice.subject_options(
        db, account_id=current_user.account_id, kind=kind, query=q, offset=offset
    )


class BudgetDraft(BudgetPolicyCreate):
    """A proposed change with a reviewed revision and optional custom sample."""

    policy_id: uuid.UUID | None = None
    version: str | None = None
    sample_usd: float = Field(1, ge=0, allow_inf_nan=False)
    without_warning: bool = False
    token: str | None = None


class BudgetSample(BaseModel):
    """The proposed budget's verdict on one historical amount."""

    cost: float | None
    refused: bool | None


class OtherLimit(BaseModel):
    """A threshold on the same subject that can also apply."""

    period: models.BudgetPeriod
    hard: float | None
    soft: float | None
    alias: str | None


class BudgetReview(BaseModel):
    """Preview or verified commit result, never a gateway dispatch."""

    token: str
    basis: Basis
    current: float = Field(
        description=(
            "Amount so far this period, on the budget's basis. An ESTIMATE when "
            "the basis is 'api_equivalent_estimate'."
        )
    )
    reset: datetime | None
    other_limits: int
    conflict: uuid.UUID | None
    sample_refused: bool
    samples: list[BudgetSample] = Field(default_factory=list)
    limits: list[OtherLimit] = Field(default_factory=list)
    email_enabled: bool
    recipients: int
    saved: BudgetPolicyResponse | None = None


@router.post("/review")
@require_permission("manage_budgets")
def review_budget(
    draft: BudgetDraft,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> BudgetReview:
    """Validate, then bind explicit confirmation to the live policy and period."""
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    account_id = current_user.account_id
    if draft.token:
        crud_account.lock_for_update(db, account_id=account_id)
    fields = draft.model_dump(include=set(BudgetPolicyCreate.model_fields))
    _refuse_estimate_stop(fields)
    authorize_budget_configuration(db, str(account_id), fields)
    try:
        requested_id = uuid.UUID(str(draft.subject_id)) if draft.subject_id else None
        kind, subject, alias = _subject_coordinates(
            db,
            account_id,
            draft.subject_type,
            requested_id,
            draft.model_alias,
            draft.basis,
        )
        validate_budget_recipients(db, account_id=account_id, data=fields)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _validate_reviewed_policy(db, account_id, fields)
    if (
        draft.hard_limit_usd
        and draft.soft_limit_usd is None
        and not draft.without_warning
    ):
        raise HTTPException(422, "Confirm you will get no advance warning.")
    policies = crud_budget_policy.get_policies_for_subject(
        db, account_id=account_id, subject_type=kind, subject_id=subject
    )
    if draft.subject_type == "ai_model":
        # Older limits used the model id instead of an account and gateway alias.
        legacy = crud_budget_policy.get_policies_for_subject(
            db, account_id=account_id, subject_type="ai_model", subject_id=requested_id
        )
        policies = [*policies, *legacy]
    renames = _policy_renames(db, policies)
    named = {p.id: current_alias(renames, p.model_alias) or None for p in policies}
    matching = [
        p
        for p in policies
        if p.period == draft.period
        and (p.subject_type == "ai_model" or named[p.id] == alias)
    ]
    existing = next((p for p in matching if p.id == draft.policy_id), None)
    if draft.policy_id and (not existing or _version(existing) != draft.version):
        raise HTTPException(409, "Review the change again.")
    conflict = next((p.id for p in matching if p.id != draft.policy_id), None)
    now = datetime.now(timezone.utc)
    start = get_period_start(now, draft.period)
    spent = crud_budget_spend.get_spend(
        db, account_id, kind, subject, alias, draft.period, start
    )
    targets = budget_notice.recipients(db, account_id, fields)
    revision = [
        account_id,
        current_user.id,
        draft.model_dump(exclude={"token"}),
        kind,
        subject,
        alias,
        start,
        spent,
        sorted(targets),
        sorted((str(p.id), _version(p)) for p in policies),
    ]
    from preloop.config import settings

    token = hmac.new(
        settings.security.secret_key.encode(),
        b"budget.review.v1"
        + json.dumps(revision, default=str, sort_keys=True).encode(),
        "sha256",
    ).hexdigest()
    result = BudgetReview(
        token=token,
        basis=draft.basis,
        current=spent,
        reset=get_period_end(now, draft.period),
        other_limits=len(policies) - len(matching),
        conflict=uuid.UUID(str(conflict)) if conflict else None,
        sample_refused=budget_decision(
            spent, draft.sample_usd, draft.soft_limit_usd, draft.hard_limit_usd
        )[2],
        email_enabled=email_is_configured(),
        recipients=len(targets),
    )
    if not draft.token:
        if user_holds_permission(db, current_user, "view_cost"):
            result.samples = [
                BudgetSample(
                    cost=cost,
                    refused=budget_decision(
                        spent, cost, draft.soft_limit_usd, draft.hard_limit_usd
                    )[2]
                    if cost is not None
                    else None,
                )
                for cost in budget_notice.recent_costs(
                    db,
                    account_id=account_id,
                    kind=kind,
                    subject=subject,
                    alias=alias,
                    now=now,
                )
            ]
        others = [
            p
            for p in policies
            if p not in matching
            and (not alias or not p.model_alias or named[p.id] == alias)
        ]
        result.other_limits = len(others)
        result.limits = [
            OtherLimit.model_validate(
                dict(
                    period=p.period,
                    hard=p.hard_limit_usd,
                    soft=p.soft_limit_usd,
                    alias=named[p.id],
                )
            )
            for p in sorted(others, key=lambda p: (bool(p.model_alias), str(p.id)))[:5]
        ]
        return result
    if conflict or not hmac.compare_digest(token, draft.token):
        raise HTTPException(409, "Review the change again.")
    if existing is not None:
        updates = {
            k: v for k, v in fields.items() if k in BudgetPolicyUpdate.model_fields
        }
        updates["reviewed_delivery"] = True
        if existing.subject_type == "ai_model":
            updates.update(subject_type=kind, subject_id=subject, model_alias=alias)
        policy = crud_budget_policy.update(
            db, db_obj=existing, obj_in=updates, commit=False
        )
    else:
        fields.pop("basis")
        fields.update(
            reviewed_delivery=True,
            subject_type=kind,
            subject_id=subject,
            model_alias=alias,
            account_id=account_id,
        )
        policy = crud_budget_policy.create(db, obj_in=fields, commit=False)
    result.saved = _save_and_warn(
        db, policy, current_user, "updated" if existing is not None else "created"
    )
    return result


@router.post("/policies/{policy_id}/delivery")
@require_permission("manage_budgets")
def send_budget_test(
    policy_id: uuid.UUID,
    test_id: uuid.UUID | None = None,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, bool]:
    """Send an idempotent test or retry failed channels without changing spend."""
    ensure_permission_in_oss(db, current_user, "manage_budgets")
    policy = crud_budget_policy.get(
        db, id=policy_id, account_id=str(current_user.account_id)
    )
    if not policy:
        raise HTTPException(404, "Policy not found")
    authorize_budget_configuration(
        db, str(current_user.account_id), {"notify_on_soft": True}
    )
    if test_id:
        if not (policy.notify_on_soft or policy.notify_on_hard):
            raise HTTPException(422, "Routed alerts are off.")
        if not budget_notice.recipients(db, current_user.account_id, vars(policy)):
            raise HTTPException(422, "Choose a reachable recipient.")
        details = _policy_to_response(db, policy)
        spent = _current_amount(details)
        if spent is None:
            raise HTTPException(503, "Could not verify current spend.")
        budget_notice.enqueue(
            db,
            policy,
            start=details.period_start,
            spent=spent,
            projected=None,
            kinds=[f"test:{test_id}"],
            test_id=test_id,
        )
        db.commit()
    else:
        budget_notice.retry(db, policy)
    budget_delivery.drain(db, policy=policy, crossing_id=test_id)
    return {"queued": True}
