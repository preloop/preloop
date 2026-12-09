"""Upgrade and roll back real legacy readings in an isolated PostgreSQL schema."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from importlib import import_module
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Engine, insert, select, text

from preloop.models import models


def test_seat_window_upgrade_and_downgrade(db_engine: Engine) -> None:
    """protects: per-key backfill and rollback / fails_when: row clocks win or
    legacy readings change / no_claim: production migration duration.
    """
    migrations = "preloop.models.alembic.versions."
    quota = import_module(migrations + "20270211_seat_quota_windows")
    schema = "quota_test_" + uuid4().hex
    account, first, second = uuid4(), uuid4(), uuid4()
    latest = datetime.now(timezone.utc)
    older = latest - timedelta(hours=1)
    long_key = "x" * 70
    bounded = "~" + sha256(long_key.encode()).hexdigest()[:63]
    legacy = models.SubscriptionQuota.__table__
    with (
        db_engine.begin() as conn,
        Operations.context(MigrationContext.configure(conn)),
    ):
        conn.execute(text(f"CREATE SCHEMA {schema}"))
        conn.execute(text(f"SET LOCAL search_path TO {schema}"))
        for table in ("account", '"user"', "ai_model"):
            conn.execute(text(f"CREATE TABLE {table} (id uuid PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE secret_reference (id uuid PRIMARY KEY, account_id uuid, meta_data jsonb, version int)"
            )
        )
        import_module(migrations + "20270106_subscription_quota").upgrade()
        conn.execute(text("INSERT INTO account VALUES (:id)"), {"id": account})
        for secret in (first, second):
            conn.execute(
                text("""INSERT INTO secret_reference VALUES (:id, :a,
                '{"credential_type":"oauth_openai_codex"}', 1)"""),
                {"id": secret, "a": account},
            )
        import_module(migrations + "20270208_provider_subscriptions").upgrade()
        conn.execute(
            text(
                "UPDATE provider_subscription_login SET seat_id=:seat WHERE secret_reference_id=:second"
            ),
            {"seat": first, "second": second},
        )
        for secret, at, agent, windows in [
            (
                first,
                older,
                "first",
                [
                    {"key": "primary", "label": "Weekly", "used_percent": 72},
                    {"key": "scoped", "label": "Scoped", "used_percent": 40},
                    {
                        "key": long_key,
                        "label": long_key,
                        "scope_ref": long_key,
                        "status": long_key,
                        "used_percent": 12,
                    },
                ],
            ),
            (
                second,
                latest,
                "second",
                [
                    {"key": "primary", "label": "Weekly", "used_percent": 76},
                    {
                        "key": "scoped",
                        "label": "Scoped",
                        "used_percent": 10,
                        "observed_at": (older - timedelta(days=1)).isoformat(),
                    },
                ],
            ),
        ]:
            conn.execute(
                insert(legacy).values(
                    account_id=account,
                    secret_reference_id=secret,
                    provider="openai-codex",
                    source="gateway_headers",
                    windows=windows,
                    observed_at=at,
                    last_agent_name=agent,
                )
            )
        original = conn.execute(select(legacy).order_by(legacy.c.id)).all()
        quota.upgrade()
        window = models.ProviderSeatQuotaWindow.__table__
        result = conn.execute(
            select(
                window.c.window_key,
                window.c.used_percent,
                window.c.observed_at,
                window.c.source,
            ).where(window.c.seat_id == first)
        ).all()
        assert set(result) == {
            ("primary", 76, latest, "gateway_headers"),
            ("scoped", 40, older, "gateway_headers"),
            (bounded, 12, older, "gateway_headers"),
        }
        assert (
            conn.scalar(
                text(
                    "SELECT last_reading->>'agent_name' FROM provider_subscription_seat WHERE id=:id"
                ),
                {"id": first},
            )
            == "second"
        )
        assert conn.execute(
            select(window.c.label, window.c.scope_ref, window.c.status).where(
                window.c.window_key == bounded
            )
        ).one() == (long_key[:64], bounded, long_key[:64])
        quota.downgrade()
        assert (
            conn.scalar(text("SELECT to_regclass('provider_seat_quota_window')"))
            is None
        )
        assert conn.execute(select(legacy).order_by(legacy.c.id)).all() == original
        conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
