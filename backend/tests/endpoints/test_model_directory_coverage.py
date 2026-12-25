"""Price coverage in the Models directory is independent of price alerts."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, NamedTuple
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import Select, column, event, false, literal, select, union_all, values
from sqlalchemy.orm import ORMExecuteState, Session
from sqlalchemy.sql.selectable import CTE

from preloop.api.endpoints import ai_models
from preloop.models import crud, models
from preloop.plugins import account_hooks
from preloop.schemas.ai_model_pricing import AIModelPricingResponse
from preloop.services.model_directory import DirectoryCount, DirectoryPage
from preloop.utils.reporting_window import as_utc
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


def _reader_grants(user: models.User) -> tuple[CTE, ...]:
    """Supply one account-local reader to the real role and scope checks."""

    def relation(model: type[models.Base], *rows: Mapping[str, object]) -> CTE:
        """Keep empty team relations typed for the membership joins."""
        columns = model.__table__.columns
        selects = [
            select(*(literal(row.get(c.name), c.type).label(c.name) for c in columns))
            for row in rows or ({},)
        ]
        data = union_all(*selects) if rows else selects[0].where(false())
        return data.cte(model.__tablename__)

    role = uuid4()
    grants = {
        uuid4(): name for name in ("view_ai_models", "view_cost", "view_others_work")
    }
    return (
        relation(
            models.Role,
            dict(
                id=role, account_id=user.account_id, name="reader", is_system_role=False
            ),
        ),
        relation(models.UserRole, dict(user_id=user.id, role_id=role)),
        relation(
            models.Permission,
            *(dict(id=key, name=name, is_active=True) for key, name in grants.items()),
        ),
        relation(
            models.RolePermission,
            *(dict(id=uuid4(), role_id=role, permission_id=key) for key in grants),
        ),
        relation(models.Team),
        relation(models.TeamRole),
        relation(models.TeamMembership),
    )


async def _directory(
    db_session: Session,
    current: list[Receipt],
    prior: list[Receipt],
    *,
    sort: str = "name",
) -> tuple[DirectoryPage, DirectoryCount]:
    """Run both directory reads against transient account and receipt metadata."""
    account = models.Account(id=uuid4(), members_view_others_work=False)
    user = models.User(id=uuid4(), account_id=account.id, is_active=True)
    grants = _reader_grants(user)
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
            cost_source=None,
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
            state.statement = state.statement.add_cte(usage, *grants)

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
    # The row keeps its requests without a price. The count is of models that
    # have no price now, whatever this period's requests cost.
    assert row.unpriced == alerts
    assert count.unpriced == int(row.needs_price) == int(row.price == "none")
    # Spend names a model with a price now and requests without one; so does this.
    assert count.unpriced_use == int(alerts > 0 and not row.needs_price)
    assert (row.cost, count.cost, count.prior_cost) == (cost, cost, prior_cost)


@pytest.mark.asyncio
async def test_directory_failure_aliases(db_session: Session) -> None:
    """Keep only the visible window's failing aliases, even without spend."""
    start = datetime(2026, 1, 2, tzinfo=UTC)
    failed = Receipt(1, 2, "former", 503)
    usage = crud.crud_api_usage
    with (
        patch.object(
            account_hooks,
            "_authorizer",
            lambda ctx, action, resource: (
                account_hooks.Decision("deny")
                if action == "view_cost"
                else account_hooks.ALLOW
            ),
        ),
        patch.object(
            usage, "get_gateway_usage_by_model", wraps=usage.get_gateway_usage_by_model
        ) as read,
    ):
        page, count = await _directory(
            db_session,
            [failed, failed, Receipt(1, 2, "current", 502), PAID],
            [Receipt(1, 2, "earlier", 500)],
        )
    (row,) = page.items
    assert read.call_count == 2  # One grouped read each for the page and count.
    assert page.cost_withheld and count.cost_withheld
    assert row.cost is count.cost is count.prior_cost is None
    assert page.period_start == start and page.period_end == start + timedelta(days=1)
    assert {g.alias: g.failed_requests for g in row.alias_failures} == {
        "former": 2,
        "current": 1,
    }
    # The VALUES timestamps can be naive UTC or aware depending on the driver.
    assert row.last_failure is not None
    assert as_utc(row.last_failure) == start
    for group in row.alias_failures:
        assert as_utc(group.last_failure_at) == start
        assert group.failed_requests_since is None


@pytest.mark.asyncio
async def test_directory_cost_denied(db_session: Session) -> None:
    """A cost veto still prevents ordering and the prior read even with full prices."""
    vetoes = 0

    def veto(
        ctx: account_hooks.AuthorizationContext, action: str, resource: Any
    ) -> account_hooks.Decision:
        """Refuse only the account-wide spend read."""
        nonlocal vetoes
        if action == "view_cost":
            vetoes += 1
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
        assert vetoes == 2
        with pytest.raises(HTTPException) as exc:
            await _directory(db_session, [PAID], [PAID], sort="-cost")
        assert exc.value.status_code == 403
        assert exc.value.detail == "Cost is unavailable"
        assert vetoes == 3
        assert read.call_count == 2
        assert read.call_args_list[0].kwargs == read.call_args_list[1].kwargs
