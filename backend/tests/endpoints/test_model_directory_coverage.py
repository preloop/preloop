"""Price coverage in the Models directory is independent of price alerts."""

from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, NamedTuple
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import Select, column, event, values
from sqlalchemy.orm import ORMExecuteState, Session

from preloop.api.endpoints import ai_models
from preloop.models import crud, models
from preloop.plugins import account_hooks
from preloop.schemas.ai_model_pricing import AIModelPricingResponse
from preloop.services.model_directory import DirectoryCount, DirectoryPage
from tests.conftest import maybe_await


class Receipt(NamedTuple):
    """One request in a model's usage history."""

    cost: float | None
    tokens: int | None
    alias: str = "batch"
    status: int = 200


PAID = Receipt(4.5, 80)
ZERO = Receipt(0, 10)
MISSING = Receipt(None, 0)


async def _directory(
    db_session: Session,
    current: list[Receipt],
    prior: list[Receipt],
    *,
    sort: str = "name",
) -> tuple[DirectoryPage, DirectoryCount]:
    """Run both directory reads against transient account and receipt metadata."""
    account = models.Account(id=uuid4())
    user = models.User(id=uuid4(), account_id=account.id, is_active=True)
    model = models.AIModel(
        id=uuid4(),
        name="Batch",
        account_id=account.id,
        provider_name="custom",
        model_identifier="batch",
    )
    rate = AIModelPricingResponse(ai_model_id=str(model.id), source="catalog")
    start = datetime(2026, 1, 2, tzinfo=UTC)
    day = timedelta(days=1)

    # Supply only query-local metadata to the real aggregate. No persisted
    # accounts, registrations, or gateway activity are needed.
    def receipt(at: datetime, item: Receipt) -> dict[str, object]:
        """Provide the columns read by the grouped usage query."""
        return dict(
            id=uuid4(),
            account_id=account.id,
            ai_model_id=model.id,
            model_alias=item.alias,
            provider_name=model.provider_name,
            action_type="model_gateway",
            timestamp=at,
            status_code=item.status,
            prompt_tokens=item.tokens,
            completion_tokens=0,
            total_tokens=item.tokens,
            estimated_cost=item.cost,
            cache_read_tokens=0,
            cache_creation_tokens=0,
            meta_data={},
        )

    rows = [
        *(receipt(start, item) for item in current),
        *(receipt(start - day, item) for item in prior),
        dict(receipt(start, PAID), account_id=uuid4()),
        dict(receipt(start, MISSING), action_type="imported_usage", status_code=500),
        dict(receipt(start, MISSING), ai_model_id=uuid4()),
        dict(receipt(start, MISSING), meta_data={"purpose": "replay_validation"}),
        dict(receipt(start - day, MISSING), meta_data={"purpose": "governance_review"}),
    ]
    usage = (
        values(*(column(key, getattr(models.ApiUsage, key).type) for key in rows[0]))
        .data([tuple(row[key] for key in rows[0]) for row in rows])
        .cte(models.ApiUsage.__tablename__)
    )

    @event.listens_for(db_session, "do_orm_execute")
    def supply_receipts(state: ORMExecuteState) -> None:
        """Shadow only this session's reads, leaving the underlying tables alone."""
        if isinstance(state.statement, Select):
            state.statement = state.statement.add_cte(usage)

    with (
        patch.object(crud.crud_account, "get", return_value=account),
        patch.object(crud.crud_managed_agent, "active_reader", return_value=True),
        patch.object(
            ai_models, "_visible_overview_models", return_value=([model], set())
        ),
        patch.object(
            ai_models, "get_effective_pricing_bulk", return_value={str(model.id): rate}
        ),
        patch.object(
            crud.crud_runtime_session, "count_active_sessions_by_model", return_value={}
        ),
    ):
        read = partial(
            ai_models.get_model_directory,
            sort=sort,
            db=db_session,
            current_user=user,
            start_date=start,
            end_date=start + day,
            q="",
            cursor=None,
            limit=10,
        )
        try:
            page = await maybe_await(read())
            count = await maybe_await(read(count_only=True))
        finally:
            event.remove(db_session, "do_orm_execute", supply_receipts)

    assert isinstance(page, DirectoryPage) and page.usage_available
    assert isinstance(count, DirectoryCount)
    return page, count


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("current", "prior", "cost", "prior_cost", "alerts"),
    [
        pytest.param([], [], 0, 0, 0, id="idle"),
        pytest.param([ZERO], [ZERO], 0, 0, 0, id="recorded-zero"),
        pytest.param([MISSING], [PAID], None, 4.5, 0, id="no-usage"),
        pytest.param([PAID, MISSING], [ZERO], None, 0, 0, id="mixed"),
        pytest.param([PAID], [PAID, MISSING], 4.5, None, 0, id="prior-gap"),
        pytest.param(
            [PAID, Receipt(None, None, "former")],
            [MISSING],
            None,
            None,
            0,
            id="renamed",
        ),
        pytest.param([Receipt(None, 0, status=503)], [], None, 0, 0, id="failed-gap"),
        pytest.param([Receipt(0, 0, status=503)], [], 0, 0, 0, id="failed-zero"),
        pytest.param([Receipt(None, 6)], [], None, 0, 1, id="price-alert"),
    ],
)
async def test_directory_cost_coverage(
    db_session: Session,
    current: list[Receipt],
    prior: list[Receipt],
    cost: float | None,
    prior_cost: float | None,
    alerts: int,
) -> None:
    """Require every receipt in each window without losing activity or alerts."""
    page, count = await _directory(db_session, current, prior, sort="cost")
    (row,) = page.items
    assert row.failures == sum(item.status >= 400 for item in current)
    assert not (page.cost_withheld or row.cost_withheld or count.cost_withheld)
    assert row.requests == count.requests == len(current)
    assert row.tokens == count.tokens == sum(item.tokens or 0 for item in current)
    assert row.unpriced == count.unpriced == alerts
    assert (row.cost, count.cost, count.prior_cost) == (cost, cost, prior_cost)


@pytest.mark.asyncio
async def test_directory_cost_denied(db_session: Session) -> None:
    """A cost veto still prevents ordering and the prior read even with full prices."""

    def veto(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Refuse only the account-wide spend read."""
        if action == "view_cost":
            return account_hooks.Decision("deny")
        return account_hooks.ALLOW

    usage = crud.crud_api_usage
    with (
        patch.object(account_hooks, "_authorizer", veto),
        patch.object(
            usage, "get_gateway_usage_by_model", wraps=usage.get_gateway_usage_by_model
        ) as read,
    ):
        page, count = await _directory(db_session, [PAID], [PAID])
        (row,) = page.items
        assert row.cost_withheld and page.cost_withheld and count.cost_withheld
        assert row.cost is count.cost is count.prior_cost is None
        assert (count.requests, count.tokens) == (1, 80)
        with pytest.raises(HTTPException) as exc:
            await _directory(db_session, [PAID], [PAID], sort="-cost")
        assert exc.value.status_code == 403
        assert read.call_count == 2
        assert read.call_args_list[0].kwargs == read.call_args_list[1].kwargs
