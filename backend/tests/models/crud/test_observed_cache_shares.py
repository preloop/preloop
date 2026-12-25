"""How much of a model's input an account reads from cache."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_api_usage
from preloop.models.crud.api_usage import _CACHE_SHARE_MINIMUM

SINCE = datetime(2026, 8, 1, tzinfo=UTC)


def _model(db: Session, account_id: object, name: str) -> models.AIModel:
    """Register a synthetic model."""
    model = models.AIModel(
        account_id=account_id,
        name=name,
        provider_name="example",
        model_identifier=name,
    )
    db.add(model)
    db.flush()
    return model


def _requests(
    db: Session,
    account_id: object,
    model: models.AIModel,
    cached: int | None,
    count: int = _CACHE_SHARE_MINIMUM,
    **extra: object,
) -> None:
    """Record requests of a thousand input tokens each."""
    values = dict(
        account_id=account_id,
        ai_model_id=model.id,
        timestamp=SINCE + timedelta(days=1),
        action_type="model_gateway",
        endpoint="/v1/messages",
        method="POST",
        status_code=200,
        duration=0.1,
        prompt_tokens=1000,
        completion_tokens=1,
        total_tokens=1001,
        cache_read_tokens=cached,
    )
    values.update(extra)
    db.add_all(models.ApiUsage(**values) for _ in range(count))
    db.flush()


def test_share_counts_only_this_accounts_recent_reported_requests(
    db_session: Session, test_user: models.User
) -> None:
    """Silence about caching is not a miss, and old or foreign use is not history."""
    account = test_user.account_id
    stranger = models.Account(organization_name="Example")
    db_session.add(stranger)
    db_session.flush()
    warm, cold, silent, few, old, foreign = (
        _model(db_session, account, name)
        for name in ("warm", "cold", "silent", "few", "old", "foreign")
    )
    _requests(db_session, account, warm, 800)
    _requests(db_session, account, warm, None)
    _requests(db_session, account, warm, 5000)  # More than its input: not usable.
    _requests(db_session, account, cold, 0)
    _requests(db_session, account, silent, None)
    _requests(db_session, account, few, 900, _CACHE_SHARE_MINIMUM - 1)
    _requests(db_session, account, old, 900, timestamp=SINCE - timedelta(days=1))
    _requests(db_session, stranger.id, foreign, 900)

    shares = crud_api_usage.observed_cache_shares(
        db_session,
        account_id=account,
        ai_model_ids=[m.id for m in (warm, cold, silent, few, old, foreign)],
        since=SINCE,
    )

    assert shares == {str(warm.id): 0.8, str(cold.id): 0.0}
    assert (
        crud_api_usage.observed_cache_shares(
            db_session, account_id=account, ai_model_ids=[], since=SINCE
        )
        == {}
    )
