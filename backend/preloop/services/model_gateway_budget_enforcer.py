"""Basic model gateway budget checks shared by OSS and enterprise deployments.

Checks are preflight estimates, not atomic spend reservations. Concurrent calls
can exceed a limit before their final usage is recorded.

A budget that cannot be evaluated is not a budget that was exceeded. When the
price catalog has no entry for the requested model, the estimate is ``None``
and no dollar comparison is possible. That used to be a 403: an account with a
$100 monthly hard limit and $0 of spend was refused outright because a new
model (``google/gemini-3.8-flash``) had not reached the catalog yet. The
missing price is Preloop's gap, not the customer's overspend, so the request is
allowed, its spend counts as zero, the usage row keeps
``pricing_available=false``, the caller gets an ``X-Preloop-Warning``, and an
admin is paged on the existing unpriced-model path so the catalog hole gets
closed instead of being silently paid for by refused traffic.

The accepted cost of that ruling: while a model is unpriced, a hard limit does
not brake it, and the per-model alert has a 24h cooldown, so an account willing
to rotate uncatalogued aliases can run up spend no dollar comparison can see.
Every such request still lands a usage row with real token counts and
``pricing_available=false``, so it is countable after the fact and repriced
once the catalog learns the model. A volume backstop for unpriced traffic is
deliberately not part of this change.
"""

import logging
import uuid
from datetime import datetime, timezone
from decimal import ROUND_UP, Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import budget_notice, crud_managed_agent
from preloop.models.crud.budget import (
    ACCOUNT_LEVEL_SUBJECT_TYPES,
    crud_budget_policy,
    crud_budget_spend,
    get_period_end,
    get_period_start,
    spend_bucket_for_policy,
)
from preloop.plugins.account_hooks import get_budget_extension
from preloop.services.gateway_upstream_identity import (
    BUDGET_SUBJECT_GATEWAY_SUBJECT,
    per_subject_budget,
)
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_budget import ModelGatewayBudgetService
from preloop.services.model_gateway_denials import (
    BUDGET_LIMIT_EXCEEDED_CODE,
    budget_denial_error,
)
from preloop.services.model_runtime_resolver import resolve_ai_model_runtime

logger = logging.getLogger(__name__)

#: Warning code echoed to gateway clients when a hard-limit budget could not be
#: enforced because the model has no known price. Kept as the old refusal code
#: so dashboards and log filters built against it keep matching; only the
#: outcome changed from "blocked" to "allowed and flagged".
UNPRICED_BUDGET_WARNING_CODE = "budget_pricing_unavailable"


def _priced_from_provider_cost(ai_model: Any) -> bool:
    """Whether this route's usage is priced from the upstream's reported cost.

    OpenRouter returns each request's cost when usage accounting is on, so a
    model missing from the catalog is still priced once the request is
    recorded. A pre-request "no catalog price" is not a pricing gap there.
    """
    from preloop.services.openai_gateway import (
        _is_openrouter_upstream,
        _openrouter_usage_accounting_enabled,
    )

    try:
        return bool(
            _is_openrouter_upstream(ai_model) and _openrouter_usage_accounting_enabled()
        )
    except Exception:  # noqa: BLE001 - classification must not break alerting
        return False


def unpriced_budget_warning(model_alias: Optional[str]) -> str:
    """Warning text for an unpriced request under a hard-limit policy.

    Args:
        model_alias: Alias the request resolved to, for the operator who has
            to go and price it.

    Returns:
        A single-line, header-safe warning naming the code, the model, and
        what the customer's spend numbers will and will not show.
    """
    return (
        f"{UNPRICED_BUDGET_WARNING_CODE}: no known price for "
        f"'{model_alias or 'unknown'}', so its budget hard limit could not be "
        "enforced. The request was allowed and counted as $0.00 spend. "
        "Configure model pricing or a per-account price override to restore "
        "enforcement."
    )


def _estimate_request_cost_with_optional_override(
    budget_service: ModelGatewayBudgetService,
    ai_model: models.AIModel,
    payload: Dict[str, Any],
) -> Optional[float]:
    """Estimate cost using the shared core pricing-override contract."""
    return budget_service._estimate_request_cost(
        ai_model,
        payload,
        pricing_override=budget_service._pricing_override_for_request(
            ai_model, payload
        ),
    )


def _resolve_managed_agent_id(
    db: Session, auth_context: ModelGatewayAuthContext
) -> Optional[uuid.UUID]:
    """Resolve the managed agent ID associated with a gateway request."""
    if not auth_context.api_key:
        return None

    context_data = (
        auth_context.api_key.context_data
        if isinstance(auth_context.api_key.context_data, dict)
        else {}
    )
    managed_agent_id = context_data.get("managed_agent_id")
    if managed_agent_id:
        try:
            return uuid.UUID(str(managed_agent_id))
        except ValueError:
            return None

    runtime_session_id = context_data.get("runtime_session_id")
    runtime_session = None
    if runtime_session_id:
        from preloop.models.crud import crud_runtime_session

        runtime_session = crud_runtime_session.get_account_session(
            db,
            account_id=str(auth_context.api_key.account_id),
            runtime_session_id=str(runtime_session_id),
        )

    from preloop.api.auth.jwt import _managed_agent_for_api_key

    managed_agent = _managed_agent_for_api_key(
        db, auth_context.api_key, runtime_session=runtime_session
    )
    return managed_agent.id if managed_agent is not None else None


def _resolve_owner_user_id(
    db: Session,
    account_id: Any,
    managed_agent_id: Optional[uuid.UUID],
) -> Optional[uuid.UUID]:
    """Resolve the owning user of a managed agent, for per-user budgets."""
    if managed_agent_id is None:
        return None
    agent = crud_managed_agent.get_for_account(
        db, account_id=str(account_id), agent_id=str(managed_agent_id)
    )
    owner_id = getattr(agent, "owner_user_id", None) if agent is not None else None
    if owner_id is None:
        return None
    try:
        return owner_id if isinstance(owner_id, uuid.UUID) else uuid.UUID(str(owner_id))
    except (TypeError, ValueError):
        return None


def _api_key_owner_user_id(
    auth_context: ModelGatewayAuthContext,
    managed_agent_id: Optional[uuid.UUID],
) -> Optional[uuid.UUID]:
    """Owner of the calling API key, for per-user budgets.

    Agent traffic counts against the agent's owner instead, so a key that
    resolves to a managed agent contributes no key owner. This mirrors the
    ``user`` spend scope recorded by ``crud_api_usage.log_gateway_request``.
    """
    api_key = auth_context.api_key
    if api_key is None or managed_agent_id is not None:
        return None
    gateway_subject = getattr(auth_context, "gateway_subject", None)
    if gateway_subject is not None:
        # Traffic a trusted upstream gateway names belongs to that developer,
        # never to the admin who owns the gateway's key: only the member the
        # subject's email linked to (if any) has user budgets that apply.
        return gateway_subject.linked_user_id
    owner_id = getattr(api_key, "user_id", None)
    if owner_id is None:
        return None
    try:
        return owner_id if isinstance(owner_id, uuid.UUID) else uuid.UUID(str(owner_id))
    except (TypeError, ValueError):
        return None


def _per_subject_default_policy(
    auth_context: ModelGatewayAuthContext,
    gateway_subject_id: uuid.UUID,
    candidates: List[models.BudgetPolicy],
) -> Optional[models.BudgetPolicy]:
    """Transient policy for the upstream key's per-subject default budget.

    ``ApiKey.context_data["per_subject_budget"]`` gives every developer behind
    a trusted upstream key the same limit unless an explicit
    ``gateway_subject`` policy names that developer. The policy is never
    persisted; it reads and records the subject's own spend bucket.
    """
    config = per_subject_budget(auth_context.api_key)
    if config is None:
        return None
    if any(
        policy.subject_type == BUDGET_SUBJECT_GATEWAY_SUBJECT
        and policy.subject_id == gateway_subject_id
        for policy in candidates
    ):
        return None
    try:
        period = models.BudgetPeriod(config["period"])
    except ValueError:
        logger.warning(
            "Ignoring per_subject_budget with unknown period on api key %s",
            getattr(auth_context.api_key, "id", None),
        )
        return None
    return models.BudgetPolicy(
        id=uuid.uuid5(gateway_subject_id, f"per_subject_budget:{period.value}"),
        account_id=auth_context.account_id,
        subject_type=BUDGET_SUBJECT_GATEWAY_SUBJECT,
        subject_id=gateway_subject_id,
        model_alias=config["model_alias"],
        period=period,
        hard_limit_usd=config["hard_limit_usd"],
        soft_limit_usd=config["soft_limit_usd"],
        notify_on_soft=False,
        notify_on_hard=False,
    )


def budget_user_ids(
    db: Session,
    auth_context: ModelGatewayAuthContext,
) -> Set[uuid.UUID]:
    """Users whose ``user`` budgets a gateway request counts against.

    The owner of the managed agent making the call, otherwise the owner of
    the calling API key. Plugins that budget groups of users (for example
    teams) resolve the same users.
    """
    managed_agent_id = _resolve_managed_agent_id(db, auth_context)
    users = {
        user_id
        for user_id in (
            _resolve_owner_user_id(db, auth_context.account_id, managed_agent_id),
            _api_key_owner_user_id(auth_context, managed_agent_id),
        )
        if user_id is not None
    }
    return users


def _policy_lookup_subjects(
    auth_context: ModelGatewayAuthContext,
    managed_agent_id: Optional[uuid.UUID],
    owner_user_id: Optional[uuid.UUID] = None,
) -> List[Tuple[str, Optional[uuid.UUID]]]:
    """Subjects whose configured policies should be evaluated for this request."""
    subjects: List[Tuple[str, Optional[uuid.UUID]]] = [
        ("account", None),
        ("global", None),
    ]
    if auth_context.api_key:
        subjects.append(("api_key", auth_context.api_key.id))
    if managed_agent_id is not None:
        subjects.append(("managed_agent", managed_agent_id))
    # A per-user budget applies to every agent owned by that user.
    if owner_user_id is not None:
        subjects.append(("user", owner_user_id))
    return subjects


def budget_decision(
    spent: float, cost: float, soft: float | None, hard: float | None
) -> tuple[float, bool, bool]:
    """Compare decimal USD consistently at both boundaries."""
    projected = Decimal(str(spent)) + Decimal(str(cost))
    return (
        float(projected),
        soft is not None and projected >= Decimal(str(soft)),
        hard is not None and projected > Decimal(str(hard)),
    )


class ModelGatewayBudgetEnforcer:
    """Enforce basic BYOK budgets with optional commercial extension hooks."""

    def enforce_or_raise(
        self,
        db: Session,
        auth_context: ModelGatewayAuthContext,
        ai_model: models.AIModel,
        payload: Dict[str, Any],
    ) -> Optional[str]:
        """Check budgets and raise 429 if a priced hard limit is exceeded.

        Args:
            db: Database session.
            auth_context: Authenticated gateway principal.
            ai_model: The model the request resolved to.
            payload: The gateway request body.

        Returns:
            A warning to surface to the caller when the request was allowed
            but a configured hard limit could not be enforced (no known
            price), or ``None`` when every applicable budget was evaluated.

        Raises:
            BudgetDenialError: 429 when a priced request would cross a
                configured hard limit.
        """
        # 1. Estimate cost
        budget_service = ModelGatewayBudgetService(db, auth_context)
        estimated_cost = _estimate_request_cost_with_optional_override(
            budget_service,
            ai_model,
            payload,
        )
        if estimated_cost is not None and estimated_cost <= 0:
            return None

        if estimated_cost is not None:
            self._enforce_additional_constraints(
                db, auth_context, ai_model, payload, estimated_cost=estimated_cost
            )

        now = datetime.now(timezone.utc)
        account_id = auth_context.account_id

        model_alias = resolve_ai_model_runtime(
            ai_model
        ).model_gateway_model_alias or payload.get("model")

        provider = (ai_model.provider_name or "openai").lower()

        # Read candidate policies before resolving optional attribution. Accounts
        # without policies pay one indexed policy query and no agent/owner reads.
        gateway_subject = getattr(auth_context, "gateway_subject", None)
        candidates = crud_budget_policy.get_gateway_policies(
            db,
            account_id=account_id,
            ai_model_id=ai_model.id,
            model_alias=model_alias,
            api_key_id=auth_context.api_key.id if auth_context.api_key else None,
            gateway_subject_id=(
                gateway_subject.id if gateway_subject is not None else None
            ),
        )
        if gateway_subject is not None:
            default_policy = _per_subject_default_policy(
                auth_context, gateway_subject.id, candidates
            )
            if default_policy is not None:
                candidates = list(candidates) + [default_policy]
        # Policies of other accounts that also cover this request, such as an
        # ancestor's (account hook H5). Their spend lives under their own
        # account, so each is read from ``policy.account_id`` below.
        extension = get_budget_extension()
        if extension is not None:
            extra = list(
                extension.extra_policies(
                    db,
                    account_id=account_id,
                    auth_context=auth_context,
                    ai_model=ai_model,
                    model_alias=model_alias,
                )
                or []
            )
            if extra:
                candidates = list(candidates) + extra
        if not candidates:
            return None
        subject_types = {policy.subject_type for policy in candidates}
        managed_agent_id = (
            _resolve_managed_agent_id(db, auth_context)
            if subject_types.intersection({"managed_agent", "user"})
            else None
        )
        owner_user_id = (
            _resolve_owner_user_id(db, account_id, managed_agent_id)
            if "user" in subject_types
            else None
        )
        # A per-user budget covers the agents the user owns and the API keys
        # the user owns (the same users the spend is recorded against).
        budget_users = (
            {
                user_id
                for user_id in (
                    owner_user_id,
                    _api_key_owner_user_id(auth_context, managed_agent_id),
                )
                if user_id is not None
            }
            if "user" in subject_types
            else set()
        )
        policies_by_id = {
            policy.id: policy
            for policy in candidates
            if (
                policy.subject_type != "managed_agent"
                or (
                    managed_agent_id is not None
                    and policy.subject_id == managed_agent_id
                )
            )
            and (policy.subject_type != "user" or policy.subject_id in budget_users)
            and (
                policy.subject_type != BUDGET_SUBJECT_GATEWAY_SUBJECT
                or (
                    gateway_subject is not None
                    and policy.subject_id == gateway_subject.id
                )
            )
        }

        evaluations: List[
            Tuple[
                models.BudgetPolicy,
                datetime | None,
                Any,
            ]
        ] = []
        buckets_to_fetch: List[
            Tuple[
                str,
                Optional[uuid.UUID],
                Optional[str],
                models.BudgetPeriod,
                Optional[datetime],
            ]
        ] = []
        seen_buckets: set[
            Tuple[
                str,
                Optional[uuid.UUID],
                Optional[str],
                models.BudgetPeriod,
                Optional[datetime],
            ]
        ] = set()
        # Buckets of other accounts' policies (hook H5), keyed by that account.
        foreign_buckets: Dict[str, List[Any]] = {}
        own_account = str(account_id)

        unenforceable_hard_limit = False
        for policy in policies_by_id.values():
            if (
                policy.model_alias
                and policy.model_alias != model_alias
                and not (
                    policy.subject_type == "ai_model"
                    and ai_model.id is not None
                    and policy.subject_id == ai_model.id
                )
            ):
                continue

            if estimated_cost is None and policy.hard_limit_usd is not None:
                # Warn, never block: an uncatalogued price is Preloop's gap.
                unenforceable_hard_limit = True

            period = models.BudgetPeriod(policy.period)
            p_start = get_period_start(now, period)
            spend_type, spend_id, spend_model_alias = spend_bucket_for_policy(policy)
            if policy.subject_type == "ai_model" and policy.subject_id is not None:
                # Legacy ID-only policies consume this model's rollup, not the
                # account-wide rollup selected by a missing stored alias.
                spend_model_alias = model_alias
            spend_model_alias = spend_model_alias or None
            bucket_key = (
                spend_type,
                spend_id,
                spend_model_alias,
                period,
                p_start,
            )
            policy_account = str(policy.account_id or account_id)
            if policy_account != own_account:
                evaluations.append((policy, p_start, (policy_account, bucket_key)))
                if bucket_key not in foreign_buckets.setdefault(policy_account, []):
                    foreign_buckets[policy_account].append(bucket_key)
                continue
            evaluations.append((policy, p_start, bucket_key))
            if bucket_key not in seen_buckets:
                seen_buckets.add(bucket_key)
                buckets_to_fetch.append(bucket_key)

        # Unpriced requests remain usable whatever the policy says: no dollar
        # comparison is possible, so nothing can be shown to be exceeded. A
        # hard limit that went unenforced is reported to the caller and paged
        # to admins; a soft-only limit is silent, as it always was.
        if estimated_cost is None:
            if not unenforceable_hard_limit:
                return None
            try:
                budget_notice.record_gateway_crossings(
                    db,
                    [
                        dict(
                            policy=p,
                            start=start,
                            spent=0.0,
                            projected=None,
                            kinds=["unpriced"],
                            gap_alias=model_alias or "unknown",
                        )
                        for p, start, _ in evaluations
                        if p.hard_limit_usd is not None
                        and p.created_at is not None
                        and str(p.account_id) == own_account
                    ],
                )
            except SQLAlchemyError:
                logger.warning("Could not record an unchecked budget")
            self._alert_unpriced_model(
                db,
                account_id=account_id,
                ai_model=ai_model,
                model_alias=model_alias,
                provider=provider,
            )
            return unpriced_budget_warning(model_alias)

        spend_map: Dict[Any, float] = {}
        if buckets_to_fetch:
            spend_map = crud_budget_spend.get_spend_multi(
                db=db, account_id=account_id, buckets=buckets_to_fetch
            )
        for foreign_account, foreign in foreign_buckets.items():
            foreign_spend = crud_budget_spend.get_spend_multi(
                db=db, account_id=uuid.UUID(foreign_account), buckets=foreign
            )
            for foreign_key, amount in foreign_spend.items():
                spend_map[(foreign_account, foreign_key)] = amount

        events: list[dict[str, Any]] = []
        denied = None
        for policy, start, key in evaluations:
            current_spend = spend_map.get(key, 0.0)
            projected_spend, warned, blocked = budget_decision(
                current_spend,
                estimated_cost,
                float(policy.soft_limit_usd)
                if policy.soft_limit_usd is not None
                else None,
                float(policy.hard_limit_usd)
                if policy.hard_limit_usd is not None
                else None,
            )
            display_subject_type = (
                "account"
                if policy.subject_type in ACCOUNT_LEVEL_SUBJECT_TYPES
                else policy.subject_type
            )
            kinds = []
            if warned and policy.notify_on_soft:
                kinds.append("warning")
            if blocked and policy.notify_on_hard:
                kinds.append("refusal")
            if (
                kinds
                and getattr(policy, "reviewed_delivery", False)
                and (
                    policy.notification_user_ids
                    or policy.notification_team_ids
                    or policy.notification_emails
                )
            ):
                events.append(
                    dict(
                        policy=policy,
                        start=start,
                        spent=current_spend,
                        projected=projected_spend,
                        kinds=kinds,
                    )
                )
            elif kinds:
                # Preserve the existing extension sender and strict warning boundary.
                for kind in kinds:
                    threshold = (
                        policy.soft_limit_usd
                        if kind == "warning"
                        else policy.hard_limit_usd
                    )
                    if kind == "warning" and (
                        not threshold or projected_spend <= threshold
                    ):
                        continue
                    if current_spend <= threshold:
                        self._notify_budget_limit(
                            policy_id=policy.id,
                            account_id=policy.account_id,
                            subject_type=display_subject_type,
                            subject_id=str(policy.subject_id)
                            if policy.subject_id
                            else None,
                            limit_type="soft" if kind == "warning" else "hard",
                            limit_usd=threshold,
                            current_spend_usd=projected_spend,
                        )
            if blocked and denied is None:
                period_end = get_period_end(now, models.BudgetPeriod(policy.period))
                denied = budget_denial_error(
                    provider,
                    BUDGET_LIMIT_EXCEEDED_CODE,
                    (
                        "Model gateway budget exceeded: "
                        f"{display_subject_type} {policy.period.name} hard limit "
                        f"of ${policy.hard_limit_usd:.2f} reached "
                        f"(current spend ${current_spend:.2f}, "
                        f"projected ${projected_spend:.2f})"
                    ),
                    (
                        max(1, int((period_end - now).total_seconds()))
                        if period_end is not None
                        else None
                    ),
                )

        # A refusal in any scope wins. Store all affected warnings atomically.
        for event in events:
            event["refused"] = denied is not None
        try:
            budget_notice.record_gateway_crossings(db, events)
        finally:
            if denied is not None:
                raise denied
        return None

    @staticmethod
    def _alert_unpriced_model(
        db: Session,
        *,
        account_id: Any,
        ai_model: models.AIModel,
        model_alias: Optional[str],
        provider: str,
    ) -> None:
        """Page admins that a budget went unenforced for want of a price.

        Reuses the recording path's alert so the (model, provider) cooldown,
        the cross-replica dedup marker and the "is this a customer-owned
        endpoint we will never catalog" filter are shared rather than
        reimplemented. Never raises: a missing alert must not cost the
        customer their request.

        Args:
            db: Database session.
            account_id: Account whose budget could not be evaluated.
            ai_model: The model the request resolved to.
            model_alias: Alias recorded for the request.
            provider: Normalized provider name.
        """
        if not model_alias:
            return
        try:
            from preloop.services.unpriced_model_alert import (
                notify_unpriced_model,
                should_page_unpriced_model,
            )

            if not should_page_unpriced_model(ai_model):
                return
            if _priced_from_provider_cost(ai_model):
                # No catalog price before the request is expected here: the
                # recording path prices the row from the provider's reported
                # cost and pages only if a request with tokens stays unpriced.
                return
            notify_unpriced_model(
                db,
                account_id=str(account_id),
                model_alias=model_alias,
                provider_name=provider,
                total_tokens=0,
                ai_model=ai_model,
            )
        except Exception:  # noqa: BLE001 - alerting never fails a request
            logger.error(
                "Unpriced-budget alert failed for provider %s alias %s",
                provider,
                model_alias,
            )

    def _enforce_additional_constraints(
        self,
        db: Session,
        auth_context: ModelGatewayAuthContext,
        ai_model: models.AIModel,
        payload: Dict[str, Any],
        *,
        estimated_cost: float,
    ) -> None:
        """Extension point for hosted credit and subscription enforcement."""

    def _notify_budget_limit(self, **kwargs: Any) -> None:
        """Extension point for commercial notification delivery."""


_AGENT_PRICE_REFUSAL = "Fix price and token limits before asking the Preloop agent."


def uses_agent_hosted_tariff(model: Any) -> bool:
    """Only operator-owned rows can opt into verified hosted pricing."""
    meta = model.meta_data
    return (
        model.account_id is None
        and isinstance(meta, dict)
        and ("hosted_metering" in meta or bool(meta.get("hosted")))
    )


def pays_for_own_model(model: Any, account_id: Any) -> bool:
    """Whether this account's own key pays for the model.

    The agent's price bound, reservation and daily cap limit what the
    deployment pays, so they do not apply to such a model. The stored row
    decides. A model without an owner, with another one, or that runs on the
    server's own cloud identity stays bounded, as does one without a key.

    Args:
        model: The stored model row, or its gateway snapshot.
        account_id: The account the conversation belongs to.

    Returns:
        True only when the account owns the model and its stored key.
    """
    return (
        model.account_id is not None
        and str(model.account_id) == str(account_id)
        and model.credentials_secret_id is not None
        and not model.uses_ambient_credentials
    )


def _hosted_agent_maximum(model: Any, payload: dict[str, Any]) -> Decimal:
    """Price the full verified text bounds with the ledger's USD precision."""
    from urllib.parse import urlsplit

    from preloop.models.crud.hosted_spend import money
    from preloop.services.built_in_models import is_available_built_in_model
    from preloop.services.hosted_reservation_recovery import measured_cost, tariff_for
    from preloop.services.litellm_routing import model_api_base

    refusal = _AGENT_PRICE_REFUSAL
    config = model.meta_data.get("hosted_metering")
    if (
        not is_available_built_in_model(model)
        or not isinstance(config, dict)
        or config.get("text_context_bound_verified") is not True
        or getattr(model, "runner_id", None) is not None
        or getattr(model, "endpoint_type", None) == "runner"
        or getattr(model, "model_kind", "llm") != "llm"
    ):
        raise ValueError(refusal)

    for field, expected in (
        ("fixed_provider", model.provider_name),
        ("fixed_model_identifier", model.model_identifier),
    ):
        if (
            not isinstance(expected, str)
            or not expected
            or any(c.isspace() for c in expected)
            or config.get(field) != expected
        ):
            raise ValueError(refusal)
    if model.model_identifier.rpartition("/")[2].lower() in {"", "auto", "router"}:
        raise ValueError(refusal)
    base = config.get("fixed_api_base")
    if not isinstance(base, str) or any(c.isspace() for c in base):
        raise ValueError(refusal)
    parsed = urlsplit(base)
    endpoint = model_api_base(model)
    if (
        not isinstance(endpoint, str)
        or base.rstrip("/") != endpoint.rstrip("/")
        or parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.fragment
    ):
        raise ValueError(refusal)

    inputs = config.get("max_input_tokens")
    outputs = config.get("max_output_tokens")
    if any(type(n) is not int or n <= 0 for n in (inputs, outputs)):
        raise ValueError(refusal)
    if any(type(payload.get(key, 1)) is not int for key in ("n", "best_of")):
        raise ValueError(refusal)
    for key in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
        if key in payload and (
            type(payload[key]) is not int or not 0 < payload[key] <= outputs
        ):
            raise ValueError(refusal)

    try:
        # The ledger rounds each rate before multiplication and the sum after.
        rates = {key: money(value) for key, value in tariff_for(model).items()}
        maximum = measured_cost(rates, inputs, outputs)
    except (ValueError, ArithmeticError) as exc:
        raise ValueError(refusal) from exc
    if not 0 < maximum < 10**10:
        raise ValueError(refusal)
    return maximum


def maximum_agent_cost(
    model: Any, payload: dict[str, Any], override: dict[str, Any] | None = None
) -> Decimal:
    """Bound a text request using the full context and the larger cache tariff.

    The ordinary gateway's token estimate is insufficient for a hard cap.
    Unknown, floating and incomplete tariffs fail closed. Only operator rates
    with both input and output covered qualify for this additional budget.
    """
    from preloop.services.model_context_limits import resolve_model_context_limits
    from preloop.services.model_pricing import _get_configured_pricing

    refusal = _AGENT_PRICE_REFUSAL
    if (
        payload.get("n", 1) != 1
        or payload.get("best_of", 1) != 1
        or payload.get("modalities")
        or payload.get("audio")
        or payload.get("web_search_options")
    ):
        raise ValueError(refusal)
    if uses_agent_hosted_tariff(model):
        return _hosted_agent_maximum(model, payload)

    # A system model without hosted metering can still set a generic price.
    # An account alias must never supply or discount that operator price.
    if model.account_id is None:
        override = None
    rates = override or _get_configured_pricing(model) or {}
    limits = resolve_model_context_limits(
        model_identifier=model.model_identifier,
        provider_name=model.provider_name,
        model_parameters=model.model_parameters,
    )
    if not limits.context_window or not limits.max_output_tokens:
        raise ValueError(refusal)

    def rate(key: str, fallback: Any = None) -> Decimal:
        """Reject missing, negative and non-finite prices."""
        try:
            value = Decimal(str(rates.get(key, fallback)))
        except InvalidOperation as exc:
            raise ValueError(refusal) from exc
        if not value.is_finite() or value < 0:
            raise ValueError(refusal)
        return value

    flat = rates.get("price_per_1k")
    price = rate("input_price_per_1k", flat)
    highest = max(
        price,
        rate("cache_read_input_price_per_1k", price),
        rate("cache_creation_input_price_per_1k", price),
    )
    total = (
        limits.context_window * highest
        + limits.max_output_tokens * rate("output_price_per_1k", flat)
    ) / 1000 + rate("request_price", 0)
    if not 0 < total < 10**12:
        raise ValueError(refusal)
    return total.quantize(Decimal("0.000000000001"), rounding=ROUND_UP)


def reserve_agent_request(
    db: Session, auth: ModelGatewayAuthContext, model: Any, payload: dict[str, Any]
) -> uuid.UUID | None:
    """Pin admission to this owner's live attempt and reserve what Preloop pays.

    The conversation's bound model decides who pays, never the request: any
    other model is refused first. A model on the account's own key then needs
    no reservation. Every other model is bounded, reserved and capped.

    Args:
        db: Database session.
        auth: Authenticated gateway principal.
        model: The model the request resolved to.
        payload: The gateway request body.

    Returns:
        The reservation, or None for other traffic and for a model on the
        account's own key.

    Raises:
        BudgetDenialError: The request is not authorized or cannot be reserved.
    """
    from fastapi import HTTPException

    from preloop.models.crud import agent_reservation, agent_settings
    from preloop.services.agent_cancellation import cancel_owner
    from preloop.services.builtin_conversation import live_owner

    key = getattr(auth, "api_key", None)
    ctx = getattr(key, "context_data", None)
    if not isinstance(ctx, dict) or ctx.get("builtin_agent") is not True:
        return None
    try:
        row = agent_settings.by_execution(
            db, uuid.UUID(str(auth.account_id)), uuid.UUID(ctx["flow_execution_id"])
        )
        if (
            not row
            or str(row.owner_user_id) != ctx["conversation_owner_user_id"]
            or str(row.owner_user_id) != str(auth.user.id)
            or str(row.id) != ctx["conversation_id"]
            or str(row.flow_id) != ctx["flow_id"]
            or str(model.id) != ctx["ai_model_id"]
            or row.state not in {"starting", "working"}
        ):
            raise ValueError("This agent request is no longer authorized.")
        try:
            live_owner(db, row, attempt_id=uuid.UUID(ctx["runtime_attempt_id"]))
        except HTTPException as exc:
            if "attempt" not in str(exc.detail):
                cancel_owner(db, row.account_id, row.owner_user_id)
            raise ValueError("This agent request is no longer authorized.") from exc
        own_key = pays_for_own_model(model, row.account_id)
        maximum = None
        if not own_key:
            pricing = (
                None
                if model.account_id is None
                else ModelGatewayBudgetService(db, auth)._pricing_override_for_request(
                    model, payload
                )
            )
            maximum = maximum_agent_cost(model, payload, pricing)
        from preloop.models.crud import flow_conversation
        from preloop.services.agent_plans import LIMITS

        # One message from the person funds a bounded number of requests,
        # counting the one that read it. The turn stops at that number,
        # whoever pays: this bound is not about money.
        if not flow_conversation.count_turn(
            db, row.id, row.turns, "model_requests", limit=LIMITS.model_requests
        ):
            raise ValueError(
                "This turn reached its limit of model requests. "
                "Send a new message to continue."
            )
        if maximum is None:
            # The account's own key pays: nothing is reserved or capped.
            return None
        return agent_reservation.reserve(db, row, maximum)
    except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
        message = (
            str(exc)
            if isinstance(exc, ValueError)
            else "Cannot verify the Preloop agent budget."
        )
        raise budget_denial_error("openai", None, message) from exc
