"""Re-price historical gateway usage rows from stored token counts.

Repricing recomputes ``ApiUsage.estimated_cost`` from each row's persisted
tokens and ``meta_data["usage_details"]`` using the CURRENT price catalog and
account overrides. It exists to:

- fill in rows recorded as unpriced (e.g. before the model appeared in the
  price catalog, or streaming rows recorded with 0 tokens pre-fix),
- apply a newly created/edited price override retroactively on demand.

Budget-spend buckets are deliberately NOT rewritten: spend was charged at
request time and repricing is analytics-only. Rows priced as ``subscription``
are skipped — their $0 cost is correct by construction. Rows whose cost came
from the provider itself are equally off-limits: ``provider`` (the upstream
reported the request's actual cost), ``reconciled`` (backfilled from the
provider's daily activity ledger) and ``imported`` (external spend ingested
as-is) are actuals, and a catalog ESTIMATE must never overwrite an actual —
not even on a full ``only_unpriced=False`` recompute.
"""

from __future__ import annotations

import hmac
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Sequence, Union

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_ai_model, crud_api_usage
from preloop.services.model_price_catalog import lookup_model_price_now
from preloop.services.model_pricing import (
    CostEstimate,
    _iter_litellm_model_candidates,
    estimate_ai_model_usage_cost_detailed,
)
from preloop.services.openrouter_generation_cost import OpenRouterGenerationCostLookup
from preloop.services.pricing_overrides import resolve_pricing_override

logger = logging.getLogger(__name__)

#: Cost sources a catalog estimate must never overwrite. ``subscription`` is
#: correct-by-construction $0; the rest are provider-side actuals.
PROTECTED_COST_SOURCES = frozenset(
    {"subscription", "provider", "reconciled", "imported"}
)


@dataclass
class RepriceResult:
    """Outcome of a repricing run."""

    rows_examined: int = 0
    rows_updated: int = 0
    rows_skipped: int = 0
    cost_before: float = 0.0
    cost_after: float = 0.0
    dry_run: bool = False
    provider_lookup: dict[str, int] = field(default_factory=dict)


def _pricing_observed_at(meta_data: Any, fallback: datetime) -> datetime:
    """Reuse the original pricing instant when a stream crossed a time band."""
    snapshot = (
        meta_data.get("pricing_snapshot") if isinstance(meta_data, dict) else None
    )
    value = snapshot.get("observed_at") if isinstance(snapshot, dict) else None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc)
        except ValueError:
            # Malformed legacy snapshots must not block repricing; use the
            # usage row's timestamp below, as for missing or naive snapshots.
            pass
    return fallback


def _pricing_metadata(
    meta: dict[str, Any], estimate: CostEstimate, override: Optional[dict]
) -> dict[str, Any]:
    """Keep historical pricing provenance consistent with the resolved cost."""
    patch: dict[str, Any] = {
        "pricing_snapshot": estimate.pricing_snapshot,
        "pricing_override_id": override.get("id")
        if override and estimate.source == "override"
        else None,
    }
    budget = meta.get("budget")
    if isinstance(budget, dict):
        # Preserve the request-time decision and limits; only its price
        # availability is superseded by this analytics repair.
        patch["budget"] = {**budget, "pricing_available": estimate.cost is not None}
    return patch


def reprice_single_row(
    db: Session,
    *,
    api_usage_id: Union[uuid.UUID, str],
    repriced_by: str = "live_price_lookup",
) -> bool:
    """Re-price one gateway usage row against current prices/overrides.

    Used by the live price lookup to fix the row that triggered it. Follows
    the same rules as the bulk path: rows with a protected cost source
    (subscription $0s and provider-side actuals) are left alone and budget
    spend is never rewritten.

    Args:
        db: Database session.
        api_usage_id: Target ``ApiUsage`` row id.
        repriced_by: Provenance recorded in ``meta_data.repriced_by``.

    Returns:
        True when the row was updated with a new cost/source.
    """
    row = crud_api_usage.get(db, id=api_usage_id)
    if row is None or row.cost_source in PROTECTED_COST_SOURCES:
        return False
    if not row.ai_model_id:
        return False
    ai_model = crud_ai_model.get(db, id=str(row.ai_model_id))
    if ai_model is None or row.account_id is None:
        return False

    resolved = resolve_pricing_override(
        db,
        account_id=row.account_id,
        ai_model=ai_model,
        requested_alias=row.model_alias,
    )
    pricing_override = dict(resolved) if resolved is not None else None
    meta = row.meta_data if isinstance(row.meta_data, dict) else {}
    usage_details = meta.get("usage_details")
    estimate = estimate_ai_model_usage_cost_detailed(
        ai_model,
        prompt_tokens=int(row.prompt_tokens or 0),
        completion_tokens=int(row.completion_tokens or 0),
        total_tokens=int(row.total_tokens or 0),
        usage_details=usage_details if isinstance(usage_details, dict) else None,
        pricing_override=pricing_override,
        observed_at=_pricing_observed_at(meta, row.timestamp),
    )
    pricing_meta = _pricing_metadata(meta, estimate, pricing_override)
    if (
        estimate.cost == row.estimated_cost
        and estimate.source == row.cost_source
        and all(meta.get(key) == value for key, value in pricing_meta.items())
    ):
        return False

    crud_api_usage.update_cost_fields(
        db,
        api_usage_id=row.id,
        estimated_cost=estimate.cost,
        cost_source=estimate.source,
        meta_data_patch={
            "repriced_at": datetime.now(timezone.utc).isoformat(),
            "previous_estimated_cost": row.estimated_cost,
            "previous_cost_source": row.cost_source,
            "repriced_by": repriced_by,
            **pricing_meta,
        },
    )
    if row.flow_execution_id is not None:
        # The stored per-execution cost rollup was computed before this row
        # gained a price; refresh it so the per-run number stays equal to the
        # sum of its usage rows (issue #209).
        sync_execution_rollups(db, [row.flow_execution_id])
    return True


def sync_execution_rollups(
    db: Session,
    execution_ids: Sequence[Union[uuid.UUID, str]],
    progress: Optional[Callable[[], None]] = None,
    *,
    commit: bool = True,
) -> int:
    """Refresh stored per-execution cost rollups after repricing.

    Public entry point for any path that re-prices `api_usage` rows outside
    this module (e.g. the ledger backfill) and needs the per-execution
    rollups to follow.

    Args:
        db: Database session.
        execution_ids: Flow execution ids whose rollups may be stale.
        progress: Optional heartbeat during a long scan.
        commit: False to publish the repair, its audit and invalidation together.

    Returns:
        Number of executions whose rollup was recomputed.
    """
    from preloop.services.execution_metrics import sync_execution_cost_rollup

    synced = 0
    for execution_id in execution_ids:
        if progress:
            progress()
        try:
            if sync_execution_cost_rollup(db, str(execution_id)):
                synced += 1
        except Exception:  # noqa: BLE001 - a rollup miss must not fail repricing
            logger.error("Failed to sync cost rollup for execution %s", execution_id)
    if synced and commit:
        db.commit()
    return synced


def hydrate_alibaba_prices_for_repricing(
    *,
    account_id: Union[uuid.UUID, str],
    start: datetime,
    end: datetime,
    max_catalogs: int = 4,
    max_duration_seconds: float = 30,
    progress: Optional[Callable[[], None]] = None,
) -> dict[str, int]:
    """Prepare bounded native catalog reads, then close DB before network I/O.

    Reviewed regional tariffs are read by the estimator automatically. Native
    recovery is only a fallback for missing billing dimensions, once per
    account/host/service-site, never once per usage row. Unknown historical
    cache modes remain unknown: hydration must not manufacture request context.
    """
    from preloop.config import settings
    from preloop.models.db.session import get_db_session
    from preloop.services.alibaba_price_catalog import (
        CatalogRefreshStatus,
        native_catalog_target,
        prepare_refresh,
        refresh_prepared,
    )
    from preloop.services.alibaba_pricing import is_alibaba, tariff_for

    if (
        max_catalogs <= 0
        or max_duration_seconds <= 0
        or not getattr(settings, "model_price_live_lookup_enabled", True)
    ):
        return {}
    prepared_catalogs = []
    seen: set[tuple[str, str]] = set()
    summary: dict[str, int] = {}
    session_generator = get_db_session()
    db = next(session_generator)
    try:
        ai_models = crud_api_usage.list_models_for_repricing(
            db,
            account_id=account_id,
            start=start,
            end=end,
        )
        for ai_model in ai_models:
            if not is_alibaba(ai_model):
                continue
            tariff = tariff_for(ai_model)
            tariffs = tariff.tiers or (tariff,) if tariff is not None else ()
            if tariffs and all(
                item.implicit_read is not None
                and item.explicit_read is not None
                and item.creation is not None
                for item in tariffs
            ):
                continue
            target = native_catalog_target(ai_model)
            if target is not None and target in seen:
                continue
            prepared = prepare_refresh(ai_model)
            if isinstance(prepared, CatalogRefreshStatus):
                summary[prepared.value] = summary.get(prepared.value, 0) + 1
                continue
            key = (prepared.url, prepared.service_site)
            if key in seen:
                continue
            seen.add(key)
            prepared_catalogs.append(prepared)
            if len(prepared_catalogs) >= max_catalogs:
                break
    finally:
        db.close()
        session_generator.close()
    deadline = time.monotonic() + max_duration_seconds
    for prepared in prepared_catalogs:
        # Each paginated download is bounded below the durable job's lease;
        # renew between catalogs without retaining the preparation session.
        if progress:
            progress()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            summary["time_budget_exhausted"] = 1
            break
        status = refresh_prepared(prepared, max_duration_seconds=remaining)
        summary[status.value] = summary.get(status.value, 0) + 1
        if progress:
            progress()
    return summary


class StaleReviewError(ValueError):
    """The proposed changes no longer match the reviewed usage."""


class PriceReview:
    """Bind the whole ordered scan to one person, rate revision and UTC range."""

    def __init__(
        self,
        db: Session,
        account_id: str,
        user_id: uuid.UUID,
        revision: str,
        expected: str | None,
    ) -> None:
        from preloop.config import settings
        from preloop.models.crud import crud_model_price_override

        self.expected = expected
        self.changes: dict[str, int] = {}
        self.digest = hmac.new(
            settings.security.secret_key.encode(), b"usage.review.v1", "sha256"
        )
        self.add(account_id, user_id, revision)
        self.overrides = crud_model_price_override.list_for_account(
            db, account_id=account_id, active_only=True
        )

    def add(self, *values: Any) -> None:
        """Hash individual rows without retaining the usage set in memory."""
        self.digest.update(json.dumps(values, sort_keys=True, default=str).encode())

    def rate(
        self, model: models.AIModel, alias: str | None, observed: datetime
    ) -> dict[str, Any] | None:
        """Apply the historical override window, including its exclusive end."""
        from preloop.services.pricing_overrides import (
            _matches,
            _sort_key,
            alias_candidates,
        )

        if not observed.tzinfo:
            observed = observed.replace(tzinfo=timezone.utc)
        for candidate in alias_candidates(model, alias):
            matched = [
                o
                for o in self.overrides
                if _matches(o, ai_model=model, alias=candidate, observed_at=observed)
            ]
            if matched:
                winner = min(matched, key=_sort_key)
                return {**winner.to_pricing_dict(), "id": str(winner.id)}
        return None


def reprice_gateway_usage(
    db: Session,
    *,
    account_id: Union[uuid.UUID, str],
    start: datetime,
    end: datetime,
    only_unpriced: bool = True,
    dry_run: bool = False,
    batch_size: int = 500,
    review: PriceReview | None = None,
    progress: Optional[Callable[[], None]] = None,
) -> RepriceResult:
    """Re-price gateway usage rows in a time window.

    Note on cost: after the repricing pass, every execution with gateway
    usage in the window gets its stored cost rollup re-derived one at a time
    (two queries per execution). This keeps the heal path on the exact same
    code and semantics as the live rollup sync at the price of O(N)
    round-trips — acceptable for an operator-triggered backfill.

    The in-request path, including dry-run, may spend up to ``max_calls``
    provider reads (default 50) recovering unresolved OpenRouter generation
    costs. The durable worker uses the same budget so a preview matches the
    committed pass.

    Args:
        db: Database session.
        account_id: Account whose rows are repriced.
        start: Window start (inclusive).
        end: Window end (exclusive).
        only_unpriced: When True (default), only rows without a resolved
            cost are touched (NULL cost, or tagged ``unpriced`` with a stray
            stored cost); when False every non-protected row is recomputed
            against current pricing (retroactive override application).
            Rows whose ``cost_source`` is in :data:`PROTECTED_COST_SOURCES`
            are never rewritten in either mode.
        dry_run: Compute and report without persisting.
        batch_size: Rows fetched per query page.
        review: Pin local rates and row outcomes until a single atomic commit.
        progress: Optional worker lease check before each row and rollup.

    Returns:
        Aggregate counts and the before/after cost totals for examined rows.
    """
    try:
        if review is None:
            hydrate_alibaba_prices_for_repricing(
                account_id=account_id, start=start, end=end, progress=progress
            )
    except Exception:  # noqa: BLE001 - failed recovery must not prevent local repricing
        logger.error("Alibaba catalog preflight failed")
    if progress:
        progress()
    result = RepriceResult(dry_run=dry_run)
    generation_lookup = OpenRouterGenerationCostLookup(db, account_id=str(account_id))
    model_cache: Dict[str, Optional[models.AIModel]] = {}
    override_cache: Dict[str, Optional[dict]] = {}
    # Models already offered to the live upstream lookup, so a backfill over
    # thousands of rows performs at most one lookup per model, not per row.
    lookup_attempted: set[str] = set()
    repriced_at = datetime.now(timezone.utc).isoformat()
    pending_updates = 0

    for row in crud_api_usage.iter_gateway_rows_for_repricing(
        db,
        account_id=account_id,
        start=start,
        end=end,
        only_unpriced=only_unpriced,
        batch_size=batch_size,
        lock=review is not None and not dry_run,
    ):
        if progress:
            progress()
        if review:
            review.add(
                row.id,
                row.timestamp,
                row.ai_model_id,
                row.model_alias,
                row.estimated_cost,
                row.cost_source,
                row.prompt_tokens,
                row.completion_tokens,
                row.total_tokens,
            )
        result.rows_examined += 1
        result.cost_before += float(row.estimated_cost or 0.0)

        if row.cost_source in PROTECTED_COST_SOURCES:
            result.rows_skipped += 1
            result.cost_after += float(row.estimated_cost or 0.0)
            continue

        model_id = str(row.ai_model_id) if row.ai_model_id else None
        if model_id is None:
            result.rows_skipped += 1
            result.cost_after += float(row.estimated_cost or 0.0)
            continue
        if model_id not in model_cache:
            model_cache[model_id] = crud_ai_model.get(db, id=model_id)
        ai_model = model_cache[model_id]
        if ai_model is None:
            result.rows_skipped += 1
            result.cost_after += float(row.estimated_cost or 0.0)
            continue

        # Use a unit separator so aliases containing ":" cannot collide.
        override_key = f"{model_id}\x1f{row.model_alias or ''}"
        if review:
            override_cache[override_key] = review.rate(
                ai_model,
                row.model_alias,
                _pricing_observed_at(row.meta_data, row.timestamp),
            )
        elif override_key not in override_cache:
            resolved = resolve_pricing_override(
                db,
                account_id=account_id,
                ai_model=ai_model,
                requested_alias=row.model_alias,
            )
            override_cache[override_key] = (
                dict(resolved) if resolved is not None else None
            )
        pricing_override = override_cache[override_key]

        meta = row.meta_data if isinstance(row.meta_data, dict) else {}
        usage_details = meta.get("usage_details")
        usage_details = usage_details if isinstance(usage_details, dict) else None

        estimate_kwargs: dict[str, Any] = {
            "prompt_tokens": int(row.prompt_tokens or 0),
            "completion_tokens": int(row.completion_tokens or 0),
            "total_tokens": int(row.total_tokens or 0),
            "usage_details": usage_details,
            "pricing_override": pricing_override,
            "observed_at": _pricing_observed_at(meta, row.timestamp),
        }
        estimate = estimate_ai_model_usage_cost_detailed(ai_model, **estimate_kwargs)

        # A row is recorded ``unpriced`` precisely when the model was missing
        # from the local price snapshot, and the snapshot ships frozen at
        # build time. Without consulting the live upstream map here, a
        # backfill re-derives the same "unpriced" for every such row and
        # reports updated=0 — the model can never become priceable by
        # repricing alone. The gateway already resolves this at record time
        # via schedule_price_lookup; this is the same lookup, run
        # synchronously because the operator is waiting on the result.
        # Registration is process-wide, so retrying the estimate afterwards
        # prices this row and every later row on the same model.
        from preloop.services.alibaba_pricing import is_alibaba

        if (
            review is None
            and estimate.cost is None
            and model_id not in lookup_attempted
            and not is_alibaba(ai_model)
        ):
            lookup_attempted.add(model_id)
            try:
                if lookup_model_price_now(
                    list(_iter_litellm_model_candidates(ai_model))
                ):
                    estimate = estimate_ai_model_usage_cost_detailed(
                        ai_model, **estimate_kwargs
                    )
            except Exception:  # noqa: BLE001 - pricing must never break a backfill
                logger.error(
                    "Live price lookup failed while repricing model %s", model_id
                )

        provider_meta_patch: dict[str, Any] = {}
        if review is None and estimate.cost is None:
            generation = generation_lookup.lookup(ai_model=ai_model, usage_row=row)
            if generation is not None:
                estimate = CostEstimate(cost=generation.cost, source="provider")
                provider_meta_patch = {
                    "usage_details": {
                        **(usage_details or {}),
                        **generation.usage_details,
                    },
                    "provider_cost_lookup": generation.provenance,
                }

        if review:
            review.add(
                estimate.cost,
                estimate.source,
                estimate.pricing_snapshot,
                pricing_override,
            )
            if estimate.cost is None:
                result.rows_skipped += 1
                result.cost_after += float(row.estimated_cost or 0)
                continue
        pricing_meta = _pricing_metadata(meta, estimate, pricing_override)
        unchanged = (
            estimate.cost == row.estimated_cost
            and estimate.source == row.cost_source
            and all(meta.get(key) == value for key, value in pricing_meta.items())
        )
        if review:
            review.add(unchanged)
        if unchanged:
            if review:
                result.rows_skipped += 1
            result.cost_after += float(row.estimated_cost or 0.0)
            continue

        result.cost_after += float(estimate.cost or 0.0)
        result.rows_updated += 1
        if review:
            change = f"{row.cost_source or 'unpriced'} → {estimate.source}"
            review.changes[change] = review.changes.get(change, 0) + 1
        if dry_run:
            continue

        if progress:
            progress()
        crud_api_usage.update_cost_fields(
            db,
            api_usage_id=row.id,
            estimated_cost=estimate.cost,
            cost_source=estimate.source,
            meta_data_patch={
                "repriced_at": repriced_at,
                "previous_estimated_cost": row.estimated_cost,
                "previous_cost_source": row.cost_source,
                **pricing_meta,
                **provider_meta_patch,
            },
            commit=False,
        )
        pending_updates += 1
        if not review and pending_updates >= batch_size:
            db.commit()
            pending_updates = 0

    if review and not dry_run:
        if not hmac.compare_digest(review.digest.hexdigest(), review.expected or ""):
            db.rollback()
            raise StaleReviewError("Review the change again.")
    if pending_updates and not dry_run and not review:
        db.commit()

    if not dry_run:
        # Stored per-execution cost rollups were written at execution end,
        # typically before these rows were priced. Re-derive every rollup the
        # window touches — not just the ones with rows updated in THIS pass —
        # so a rollup left stale by an earlier backfill also heals (#209).
        sync_execution_rollups(
            db,
            crud_api_usage.list_execution_ids_with_gateway_usage(
                db, account_id=account_id, start=start, end=end
            ),
            progress=progress,
            commit=review is None,
        )

    result.provider_lookup = dict(generation_lookup.summary)
    logger.info(
        "Repriced gateway usage for account %s: examined=%s updated=%s "
        "skipped=%s cost %.6f -> %.6f (dry_run=%s)",
        account_id,
        result.rows_examined,
        result.rows_updated,
        result.rows_skipped,
        result.cost_before,
        result.cost_after,
        dry_run,
    )
    return result
