"""Upgrade a populated, isolated schema and roll back the provider model."""

from importlib import import_module
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Engine, text


def test_legacy_logins_upgrade_and_downgrade(db_engine: Engine) -> None:
    """protects: existing logins throughout rollout / fails_when: upgrade drops
    or doubles credentials / no_claim: production rollout duration.
    """
    migration = import_module(
        "preloop.models.alembic.versions.20270208_provider_subscriptions"
    )
    with db_engine.begin() as conn:
        schema = "provider_test_" + uuid4().hex
        conn.execute(text(f"CREATE SCHEMA {schema}"))
        conn.execute(text(f"SET LOCAL search_path TO {schema}"))
        conn.execute(text("CREATE TABLE account (id uuid PRIMARY KEY)"))
        conn.execute(text('CREATE TABLE "user" (id uuid PRIMARY KEY)'))
        conn.execute(
            text("""CREATE TABLE secret_reference (
            id uuid PRIMARY KEY, account_id uuid, meta_data jsonb, version int)""")
        )
        account = uuid4()
        conn.execute(text("INSERT INTO account VALUES (:id)"), {"id": account})
        conn.execute(
            text("""INSERT INTO secret_reference VALUES
            (gen_random_uuid(), :account, '{"credential_type":"oauth_openai_codex"}', 3),
            (gen_random_uuid(), :account, '{"credential_type":"oauth_anthropic_claude_code"}', 1),
            (gen_random_uuid(), :account, '{}', 1)"""),
            {"account": account},
        )
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            assert (
                conn.execute(
                    text("SELECT count(*) FROM provider_subscription_login")
                ).scalar_one()
                == 2
            )
            assert (
                conn.execute(
                    text(
                        "SELECT count(*) FROM provider_subscription_seat WHERE identity_source='none'"
                    )
                ).scalar_one()
                == 2
            )
            assert (
                conn.execute(
                    text(
                        "SELECT count(*) FROM provider_subscription WHERE external_ref IS NULL"
                    )
                ).scalar_one()
                == 2
            )
            migration.downgrade()
        assert (
            conn.execute(
                text("SELECT to_regclass('provider_subscription')")
            ).scalar_one()
            is None
        )
        assert (
            conn.execute(text("SELECT count(*) FROM secret_reference")).scalar_one()
            == 3
        )
        conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
