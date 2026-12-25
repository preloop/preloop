"""Reversibility against the same schema used for the API tests."""

from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Engine, inspect


def test_price_constraints(db_engine: Engine) -> None:
    """protects=rollback / fails_when=constraints persist or cannot return / no_claim=lock duration."""
    migration = import_module(
        "preloop.models.alembic.versions.20270308_provider_prices"
    )
    with (
        db_engine.connect() as conn,
        Operations.context(MigrationContext.configure(conn)),
    ):

        def constraints() -> set[str]:
            """Read the manual price guard names without modifying any user rows."""
            inspector = inspect(conn)
            names = {
                check["name"]
                for table, _, _ in migration._CHECKS
                for check in inspector.get_check_constraints(table)
            }
            return names | {
                idx["name"]
                for idx in inspector.get_indexes("provider_subscription_seat")
            }

        expected = {name for _, name, _ in migration._CHECKS} | {
            "uq_provider_manual_email"
        }
        assert expected <= constraints()
        migration.downgrade()
        assert expected.isdisjoint(constraints())
        migration.upgrade()
        assert expected <= constraints()
