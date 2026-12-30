"""Non-blocking advice returned with a saved flow.

A warning never blocks a save: it names an incompatible executor or a
configuration known to give unreliable results, and links to the fix.
"""

import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_ai_model, crud_flow, crud_tracker
from preloop.models.schemas.executor_eligibility import ExecutorEligibility
from preloop.schemas.openrouter import (
    STRUCTURED_RESULTS_DOCS_URL,
    pins_upstream_provider,
)
from preloop.services.litellm_routing import is_openrouter_model

logger = logging.getLogger(__name__)

OPENROUTER_UNPINNED_STRUCTURED_RESULT = "openrouter_unpinned_structured_result"
MAX_USD_UNPRICED_MODEL = "max_usd_unpriced_model"
MAX_USD_SUBSCRIPTION_ESTIMATE = "max_usd_subscription_estimate"


def tracker_trigger_source_error(
    db: Session, *, source: str | None, account_id: Any
) -> str | None:
    """Explain how to replace a Jira or Bitbucket type with its tracker ID."""
    if not isinstance(source, str) or source.strip().lower() not in {
        "jira",
        "bitbucket",
    }:
        return None
    tracker_type = models.TrackerType(source.strip().lower())
    trackers = crud_tracker.get_by_type(
        db, tracker_type=tracker_type, account_id=str(account_id)
    )
    choices = sorted(
        f"{tracker.name} ({tracker.id})"
        for tracker in trackers
        if not tracker.is_deleted
    )
    message = (
        f"Events cannot match trigger_event_source={source!r}. "
        "Set trigger_event_source to the tracker ID."
    )
    if choices:
        return f"{message} Available sources: {', '.join(choices)}."
    return f"{message} Add a {tracker_type.value} tracker in Trackers first."


def unpinned_openrouter_model(ai_model: Any) -> bool:
    """Whether a model is OpenRouter-routed with no pinned upstream provider.

    Args:
        ai_model: A model row or namespace.

    Returns:
        True when OpenRouter may pick a different host for each request.
    """
    if ai_model is None or not is_openrouter_model(ai_model):
        return False
    parameters = getattr(ai_model, "model_parameters", None)
    routing = parameters.get("provider") if isinstance(parameters, dict) else None
    return not pins_upstream_provider(routing)


def _structured_result(db: Session, flow: Any) -> bool:
    """Whether runs of ``flow`` end with a schema-bound native result."""
    from preloop.flow_presets import PRESET_SLUGS_BY_NAME
    from preloop.services.native_result import resolve_native_result

    if not getattr(flow, "result_schema", None):
        return False
    if getattr(flow, "validate_result", True) is False:
        return False
    preset = flow if getattr(flow, "is_preset", False) else None
    if getattr(flow, "source_preset_id", None):
        preset = crud_flow.get(db, id=flow.source_preset_id)
    slug = PRESET_SLUGS_BY_NAME.get(getattr(preset, "name", "") or "")
    enabled, _ = resolve_native_result(flow, preset_slug=slug)
    return enabled


def _model_ids(flow: Any) -> list[Any]:
    """The flow's model and any routing-rule models, in a stable order."""
    from preloop.services.model_routing import (
        parse_model_by_label,
        parse_model_routing,
    )

    ids: list[Any] = []
    if getattr(flow, "ai_model_id", None):
        ids.append(flow.ai_model_id)
    try:
        routing = parse_model_routing(flow.agent_config)
        by_label = parse_model_by_label(flow.agent_config)
    except Exception:  # noqa: BLE001 - save already validated routing
        routing = by_label = None
    if routing:
        ids.extend(rule.ai_model_id for rule in routing.rules if rule.ai_model_id)
    if by_label:
        ids.extend(rule.ai_model_id for rule in by_label.root if rule.ai_model_id)
    return list(dict.fromkeys(str(value) for value in ids))


def _max_usd_pricing_warnings(
    db: Session, flow: Any, *, account_id: Optional[Any]
) -> list[dict[str, Any]]:
    """Warn when ``max_usd`` cannot see the real spend of this flow's runs.

    A subscription login records $0 per request, so ``max_usd`` compares the
    API-equivalent catalog estimate instead. A model with neither a catalog
    price nor a pricing override records no cost at all, so ``max_usd`` never
    fires for it.
    """
    from preloop.services.flow_execution_limits import resolve_execution_limits
    from preloop.services.model_pricing import estimate_ai_model_usage_cost
    from preloop.services.pricing_overrides import resolve_pricing_override

    max_usd = resolve_execution_limits(getattr(flow, "agent_config", None)).max_usd
    if max_usd is None:
        return []
    warnings: list[dict[str, Any]] = []
    found = crud_ai_model.get_by_ids(db, _model_ids(flow))
    for model in found.values():
        if (
            account_id is not None
            and model.account_id is not None
            and str(model.account_id) != str(account_id)
        ):
            continue
        # A global model can still carry an account-level price override.
        owner = model.account_id or account_id
        override = (
            resolve_pricing_override(db, account_id=owner, ai_model=model)
            if owner
            else None
        )
        # Any token count works: the question is only whether a price exists.
        priced = (
            estimate_ai_model_usage_cost(
                model,
                prompt_tokens=1000,
                completion_tokens=1000,
                total_tokens=2000,
                pricing_override=override,
            )
            is not None
        )
        if not priced:
            warnings.append(
                {
                    "code": MAX_USD_UNPRICED_MODEL,
                    "ai_model_id": str(model.id),
                    "message": (
                        f"max_usd is {max_usd:g} but {model.name} has no price, so "
                        "its runs record no cost and the USD ceiling cannot stop "
                        "them. Add a pricing override for the model, or bound the "
                        "flow with max_total_tokens or max_turns."
                    ),
                }
            )
        elif model.is_principal_bound_oauth and not override:
            warnings.append(
                {
                    "code": MAX_USD_SUBSCRIPTION_ESTIMATE,
                    "ai_model_id": str(model.id),
                    "message": (
                        f"{model.name} uses a subscription login, so its runs "
                        "record $0 spend. max_usd is compared against the "
                        "API-equivalent catalog estimate of their tokens, not "
                        "a charge."
                    ),
                }
            )
    return warnings


def flow_config_warnings(
    db: Session,
    flow: Any,
    *,
    account_id: Optional[Any] = None,
    executor_eligibility: Optional[ExecutorEligibility] = None,
) -> list[dict[str, Any]]:
    """Advice for a saved flow; never raises.

    Warns when a schema-bound native result runs on an OpenRouter-routed model
    whose ``model_parameters.provider`` pins no upstream (neither ``only`` nor
    ``order`` with ``allow_fallbacks: false``). When review posting is on,
    also states which finding fields the result schema declares and warns
    when none of them is the finding text. Neither warning blocks a save.

    Args:
        db: Database session.
        flow: The saved flow.
        account_id: Caller's account; models outside it are skipped.
        executor_eligibility: Decision already computed by the flow read, if any.

    Returns:
        Warnings with ``code``, ``message``, ``ai_model_id`` and ``docs_url``.
    """
    try:
        from preloop.services.platform_review import review_posting_warnings

        from preloop.services.model_executor_eligibility import (
            flow_executor_eligibility,
        )

        warnings: list[dict[str, Any]] = review_posting_warnings(flow)
        owner = getattr(flow, "account_id", None)
        if (
            owner is not None
            and account_id is not None
            and str(owner) == str(account_id)
        ):
            if message := tracker_trigger_source_error(
                db, source=getattr(flow, "trigger_event_source", None), account_id=owner
            ):
                warnings.append(
                    {"code": "invalid_tracker_trigger_source", "message": message}
                )
            try:
                from preloop.services.feedback_repository import (
                    feedback_config_warnings,
                )

                warnings.extend(feedback_config_warnings(db, flow))
            except Exception:  # noqa: BLE001 - keep the other warnings
                logger.warning("feedback repository warning failed")
            try:
                from preloop.services.flow_chain_trigger import (
                    chain_config_warnings,
                )

                warnings.extend(chain_config_warnings(db, flow, account_id=owner))
            except Exception:  # noqa: BLE001 - keep the other warnings
                logger.warning("chain trigger warning failed")
        eligibility = executor_eligibility or flow_executor_eligibility(db, flow)
        if not eligibility.eligible:
            warnings.append(
                {
                    "code": eligibility.reason,
                    "message": eligibility.message,
                    "ai_model_id": str(flow.ai_model_id),
                    "docs_url": "https://docs.preloop.ai/guide/flows/model-routing/#subscription-credentials-and-execution-identity",
                }
            )
        try:
            warnings.extend(_max_usd_pricing_warnings(db, flow, account_id=account_id))
        except Exception:  # noqa: BLE001 - keep the other warnings
            logger.warning("max_usd pricing warning failed")
        if not _structured_result(db, flow):
            return warnings
        ids = _model_ids(flow)
        found = crud_ai_model.get_by_ids(db, ids)
        for model_id in ids:
            model = found.get(model_id)
            if model is None or (
                account_id is not None
                and model.account_id is not None
                and str(model.account_id) != str(account_id)
            ):
                continue
            if not unpinned_openrouter_model(model):
                continue
            warnings.append(
                {
                    "code": OPENROUTER_UNPINNED_STRUCTURED_RESULT,
                    "ai_model_id": str(model.id),
                    "message": (
                        f"Structured results on OpenRouter depend on the upstream "
                        f"provider that serves each request, and {model.name} "
                        "sets no provider preference. Set one on the model "
                        "(only, or order with allow_fallbacks false) to pin a "
                        "provider."
                    ),
                    "docs_url": STRUCTURED_RESULTS_DOCS_URL,
                }
            )
        return warnings
    except Exception:  # noqa: BLE001 - advice must never fail a save
        logger.warning("Flow config warnings failed")
        return []
