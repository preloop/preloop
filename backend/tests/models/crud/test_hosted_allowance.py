"""Allowance lines, notices and the split of built-in model spend."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, delete, select, text
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import hosted_allowance as allowance
from preloop.models.crud import hosted_spend as ledger

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)
MONTH = date(2026, 12, 1)
TEN = Decimal("10")


@pytest.fixture
def account_id(db_engine: Engine) -> Iterator[UUID]:
    identifier = uuid4()
    with Session(db_engine) as db:
        db.add(models.Account(id=identifier, organization_name="Example"))
        db.commit()
    yield identifier
    with Session(db_engine) as db:
        db.execute(
            delete(models.ApiUsage).where(models.ApiUsage.account_id == identifier)
        )
        db.execute(delete(models.Account).where(models.Account.id == identifier))
        db.commit()


def cross(
    db: Session, account_id: UUID, spent: str, limit: Decimal = TEN
) -> models.HostedAllowanceNotice | None:
    row = allowance.record_crossing(
        db,
        account_id=account_id,
        basis="monthly",
        period=MONTH,
        spent=Decimal(spent),
        limit=limit,
        now=NOW,
    )
    db.commit()
    return row


@pytest.mark.parametrize(
    ("spent", "line"),
    [
        ("0", None),
        ("4.9999999999", None),
        ("5", 50),
        ("7.4999999999", 50),
        ("7.5", 75),
        ("8.9999999999", 75),
        ("9", 90),
        ("9.9999999999", 90),
        ("10", 100),
        ("64", 100),
    ],
)
def test_lines_are_exact(spent: str, line: int | None) -> None:
    assert allowance.highest_crossed(Decimal(spent), TEN) == line


def test_an_allowance_of_zero_has_no_lines() -> None:
    assert allowance.highest_crossed(Decimal("1"), Decimal("0")) is None


def test_each_line_is_recorded_once(db_engine: Engine, account_id: UUID) -> None:
    with Session(db_engine) as db:
        seen = [cross(db, account_id, s) for s in ("4", "5", "6", "7.5", "9", "10")]
        assert [row and row.threshold for row in seen] == [None, 50, None, 75, 90, 100]
        assert cross(db, account_id, "30") is None
        assert all(row.also_crossed == [] for row in seen if row)


def test_a_jump_records_only_the_highest_line(
    db_engine: Engine, account_id: UUID
) -> None:
    with Session(db_engine) as db:
        first = cross(db, account_id, "5")
        jump = cross(db, account_id, "12")
        assert first and jump
        assert (jump.threshold, jump.also_crossed) == (100, [75, 90])
        assert len(allowance.list_notices(db, account_id=account_id)) == 2


def test_a_raised_allowance_has_its_own_lines(
    db_engine: Engine, account_id: UUID
) -> None:
    """Used up at 10 says nothing about a new 40, a cut to 5 says nothing new."""
    with Session(db_engine) as db:
        assert cross(db, account_id, "10")
        assert cross(db, account_id, "11", Decimal("40")) is None
        half = cross(db, account_id, "20", Decimal("40"))
        assert half and half.threshold == 50
        full = cross(db, account_id, "40", Decimal("40"))
        assert full and full.also_crossed == [75, 90]
        assert cross(db, account_id, "41", Decimal("5")) is None


def test_two_workers_record_one_notice(db_engine: Engine, account_id: UUID) -> None:
    def attempt(_: int) -> bool:
        with Session(db_engine) as db:
            return cross(db, account_id, "5") is not None

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(attempt, range(4))) == 1


def test_an_introduction_is_sent_once_ever(db_engine: Engine, account_id: UUID) -> None:
    with Session(db_engine) as db:
        for month, spent in ((date(2026, 11, 1), "64"), (MONTH, "70")):
            row = allowance.record_introduction(
                db, account_id=account_id, period=month, spent=Decimal(spent), limit=TEN
            )
            db.commit()
            assert (row is not None) == (month.month == 11)


def test_a_claim_is_exclusive_and_failures_come_back(
    db_engine: Engine, account_id: UUID
) -> None:
    with Session(db_engine) as db, Session(db_engine) as other:
        cross(db, account_id, "5")
        row = allowance.claim_due(db, now=NOW)
        assert row and row.account_id == account_id
        assert allowance.claim_due(other, now=NOW) is None
        allowance.finish(db, row, delivered={"a": "sent", "b": "failed"}, now=NOW)
        assert row.sent_at == NOW and row.next_attempt > NOW
        again = allowance.claim_due(other, now=NOW + timedelta(hours=1))
        assert again and again.id == row.id
        allowance.finish(other, again, delivered={"a": "sent", "b": "sent"}, now=NOW)
        assert allowance.claim_due(db, now=NOW + timedelta(days=9)) is None


def test_settled_page_reads_changed_months_by_index(
    db_engine: Engine, account_id: UUID
) -> None:
    with Session(db_engine) as db:
        ledger.establish_baseline(
            db,
            account_id=account_id,
            lifetime_spent="6",
            month_spent="6",
            now=NOW,
            evidence="test",
        )
        db.commit()
        db.execute(
            text("UPDATE hosted_spend_month SET updated_at=:at WHERE account_id=:id"),
            {"at": allowance.naive_utc(NOW), "id": account_id},
        )
        db.commit()

        def read(since: datetime | None) -> list[UUID]:
            page = allowance.settled_page(db, period=MONTH, changed_since=since)
            return [row.account_id for row in page if row.account_id == account_id]

        assert read(None) == [account_id]
        assert read(NOW - timedelta(minutes=10)) == [account_id]
        assert read(NOW + timedelta(minutes=1)) == []
        names = set(
            db.scalars(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE tablename = 'hosted_spend_month'"
                )
            )
        )
        assert "ix_hosted_spend_month_changed" in names


def test_usage_is_split_for_built_in_models_only(
    db_engine: Engine, account_id: UUID
) -> None:
    with Session(db_engine) as db:
        built_in = models.AIModel(
            name="Built in",
            provider_name="openai",
            model_identifier="example",
            meta_data={"gateway": {"enabled": True}},
        )
        own = models.AIModel(
            name="Own",
            provider_name="openai",
            model_identifier="example",
            account_id=account_id,
        )
        db.add_all([built_in, own])
        db.flush()
        common = {
            "account_id": account_id,
            "endpoint": "/v1",
            "method": "POST",
            "status_code": 200,
            "duration": 1.0,
            "action_type": "model_gateway",
            "timestamp": allowance.naive_utc(NOW),
        }

        def usage(cost: float, model: models.AIModel, **extra: object) -> None:
            db.add(
                models.ApiUsage(
                    **{**common, **extra}, ai_model_id=model.id, estimated_cost=cost
                )
            )

        usage(1.5, built_in, runtime_principal_type="claude_code")
        usage(0.5, built_in, runtime_principal_type="claude_code")
        usage(9.0, own)
        usage(7.0, built_in, cost_source="subscription")
        usage(4.0, built_in, timestamp=datetime(2026, 11, 30, 23, 59))
        db.commit()
        built_in_id = built_in.id
        ids = allowance.built_in_model_ids(db, account_id=account_id)
        assert built_in_id in ids and own.id not in ids
        window = {
            "account_ids": [account_id],
            "model_ids": ids,
            "start": datetime(2026, 12, 1, tzinfo=UTC),
            "end": datetime(2027, 1, 1, tzinfo=UTC),
        }
        assert allowance.usage_total(db, **window) == Decimal("2")
        (row,) = allowance.usage_groups(db, **window)
        assert (row.cost, row.calls, row.principal_type) == (2.0, 2, "claude_code")
        assert row.day == date(2026, 12, 20)
        db.execute(
            delete(models.ApiUsage).where(models.ApiUsage.account_id == account_id)
        )
        db.execute(delete(models.AIModel).where(models.AIModel.id == built_in_id))
        db.commit()


def test_period_spend_adds_credit_at_provider_cost(
    db_engine: Engine, account_id: UUID
) -> None:
    with Session(db_engine) as db:
        empty = allowance.period_spend(db, account_id=account_id, period=MONTH)
        assert (empty.total, empty.first_metered_at) == (0, None)
        ledger.establish_baseline(
            db,
            account_id=account_id,
            lifetime_spent="10",
            month_spent="10",
            now=NOW,
            evidence="test",
        )
        for at, cost in ((datetime(2026, 12, 5), "3"), (datetime(2027, 1, 1), "8")):
            db.add(
                models.HostedCreditLedger(
                    account_id=account_id,
                    kind="consumption",
                    amount=Decimal(cost),
                    balance_after=0,
                    operation_key=str(uuid4()),
                    provider_cost=Decimal(cost),
                    actor="system",
                    created_at=at,
                )
            )
        db.commit()
        spend = allowance.period_spend(db, account_id=account_id, period=MONTH)
        assert (spend.allowance_spent, spend.credit_spent) == (10, 3)
        assert spend.total == 13 and spend.first_metered_at is not None


def test_month_helpers_cross_the_year() -> None:
    assert allowance.next_month(MONTH) == date(2027, 1, 1)
    assert allowance.previous_month(date(2027, 1, 1)) == MONTH


def test_deleting_an_account_deletes_its_notices(
    db_engine: Engine, account_id: UUID
) -> None:
    with Session(db_engine) as db:
        cross(db, account_id, "5")
        db.execute(delete(models.Account).where(models.Account.id == account_id))
        db.commit()
        notice = models.HostedAllowanceNotice
        assert (
            db.scalar(select(notice.id).where(notice.account_id == account_id)) is None
        )
