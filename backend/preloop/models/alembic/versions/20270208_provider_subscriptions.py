"""Store provider subscriptions, seats and login identities."""

from alembic import op
import sqlalchemy as sa

revision = "20270208_provider_subscriptions"
down_revision = "20270131_org_runner_owner"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the three identity tables and transactional orphan cleanup."""
    op.create_table(
        "provider_subscription",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("plan_key", sa.String(64), nullable=True),
        sa.Column("plan_label", sa.String(128), nullable=True),
        sa.Column(
            "plan_source", sa.String(16), server_default="unknown", nullable=False
        ),
        sa.Column("external_ref", sa.String(128), nullable=True),
        sa.Column("price_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("price_basis", sa.String(16), server_default="flat", nullable=False),
        sa.Column("price_source", sa.String(16), server_default="none", nullable=False),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column(
            "billing_period", sa.String(16), server_default="monthly", nullable=False
        ),
        sa.Column("seats_purchased", sa.Integer(), nullable=True),
        sa.Column("started_on", sa.Date(), nullable=True),
        sa.Column("ended_on", sa.Date(), nullable=True),
        sa.Column(
            "owner_user_id",
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("origin", sa.String(16), server_default="detected", nullable=False),
        sa.Column("note", sa.String(512), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "account_id",
            "provider",
            "external_ref",
            name="uq_provider_subscription_ref",
        ),
        sa.CheckConstraint(
            "provider IN ('anthropic', 'openai', 'github_copilot', 'cursor', 'other')",
            name="ck_provider_subscription_provider",
        ),
        sa.CheckConstraint(
            "plan_source IN ('provider', 'device', 'manual', 'unknown')",
            name="ck_provider_subscription_plan_source",
        ),
        sa.CheckConstraint(
            "price_basis IN ('flat', 'per_seat')",
            name="ck_provider_subscription_price_basis",
        ),
        sa.CheckConstraint(
            "price_source IN ('list', 'manual', 'none')",
            name="ck_provider_subscription_price_source",
        ),
        sa.CheckConstraint(
            "billing_period IN ('monthly', 'annual')",
            name="ck_provider_subscription_billing_period",
        ),
        sa.CheckConstraint(
            "origin IN ('detected', 'manual')", name="ck_provider_subscription_origin"
        ),
    )
    op.create_index("ix_provider_subscription_id", "provider_subscription", ["id"])
    op.create_index(
        "ix_provider_subscription_account_id", "provider_subscription", ["account_id"]
    )
    op.create_table(
        "provider_subscription_seat",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "subscription_id",
            sa.Uuid(),
            sa.ForeignKey("provider_subscription.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("external_account_ref", sa.String(128), nullable=True),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("seat_tier", sa.String(32), nullable=True),
        sa.Column("price_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column(
            "assigned_user_id",
            sa.Uuid(),
            sa.ForeignKey("user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("identity_source", sa.String(24), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "subscription_id", "external_account_ref", name="uq_provider_seat_ref"
        ),
        sa.CheckConstraint(
            "identity_source IN ('provider_profile', 'token_claims', 'device', 'manual', 'none')",
            name="ck_provider_subscription_seat_identity_source",
        ),
    )
    op.create_index(
        "ix_provider_subscription_seat_id", "provider_subscription_seat", ["id"]
    )
    op.create_index(
        "ix_provider_subscription_seat_account_id",
        "provider_subscription_seat",
        ["account_id"],
    )
    op.create_index(
        "ix_provider_subscription_seat_subscription_id",
        "provider_subscription_seat",
        ["subscription_id"],
    )
    op.create_table(
        "provider_subscription_login",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "account_id",
            sa.Uuid(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "seat_id",
            sa.Uuid(),
            sa.ForeignKey("provider_subscription_seat.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "secret_reference_id",
            sa.Uuid(),
            sa.ForeignKey("secret_reference.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("identity_status", sa.String(16), nullable=False),
        sa.Column("identity_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "identity_failures", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("secret_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("secret_reference_id", name="uq_provider_login_secret"),
        sa.CheckConstraint(
            "identity_status IN ('resolved', 'unresolved', 'failed')",
            name="ck_provider_subscription_login_identity_status",
        ),
    )
    op.create_index(
        "ix_provider_subscription_login_id", "provider_subscription_login", ["id"]
    )
    op.create_index(
        "ix_provider_subscription_login_account_id",
        "provider_subscription_login",
        ["account_id"],
    )
    op.create_index(
        "ix_provider_subscription_login_seat_id",
        "provider_subscription_login",
        ["seat_id"],
    )
    # The original detected assignment can be non-null. Remember a subsequent
    # operator reassignment, including clearing it, independently of audit retention.
    op.execute("""
        CREATE FUNCTION mark_provider_assignment_edited() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.assignment_edited := true;
            RETURN NEW;
        END $$;
    """)
    for table, field in (
        ("provider_subscription", "owner_user_id"),
        ("provider_subscription_seat", "assigned_user_id"),
    ):
        op.add_column(
            table,
            sa.Column(
                "assignment_edited",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            ),
        )
        op.execute(f"""
            CREATE TRIGGER mark_{table}_assignment BEFORE UPDATE OF {field} ON {table}
            FOR EACH ROW WHEN (OLD.{field} IS DISTINCT FROM NEW.{field} AND pg_trigger_depth() = 0)
            EXECUTE FUNCTION mark_provider_assignment_edited();
        """)
    # The login FK also fires this trigger when a credential is deleted by
    # another writer. Lock the parents before checking their remaining children.
    op.execute("""
        CREATE FUNCTION cleanup_provider_login_parents() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE parent_id uuid;
        BEGIN
            IF TG_OP = 'UPDATE' AND NEW.seat_id = OLD.seat_id THEN
                RETURN NULL;
            END IF;
            SELECT subscription_id INTO parent_id FROM provider_subscription_seat
                WHERE id = OLD.seat_id;
            PERFORM id FROM provider_subscription WHERE id = parent_id FOR UPDATE;
            PERFORM id FROM provider_subscription_seat WHERE id = OLD.seat_id FOR UPDATE;
            DELETE FROM provider_subscription_seat s
                WHERE id = OLD.seat_id AND identity_source <> 'manual'
                AND NOT assignment_edited AND seat_tier IS NULL AND price_amount IS NULL
                AND EXISTS (SELECT FROM provider_subscription p
                            WHERE p.id = parent_id AND p.origin = 'detected')
                AND NOT EXISTS (SELECT FROM provider_subscription_login l
                                WHERE l.seat_id = s.id);
            DELETE FROM provider_subscription p
                WHERE id = parent_id AND origin = 'detected'
                AND NOT assignment_edited AND plan_source <> 'manual' AND price_source <> 'manual'
                AND billing_period = 'monthly' AND currency = 'USD'
                AND (price_basis = 'flat' OR price_source = 'list')
                AND seats_purchased IS NULL AND note IS NULL
                AND started_on IS NULL AND ended_on IS NULL
                AND NOT EXISTS (SELECT FROM provider_subscription_seat s
                                WHERE s.subscription_id = p.id);
            RETURN NULL;
        END $$;
        CREATE TRIGGER cleanup_provider_login_parents
            AFTER DELETE OR UPDATE OF seat_id ON provider_subscription_login
            FOR EACH ROW EXECUTE FUNCTION cleanup_provider_login_parents();
    """)

    # This also covers old API instances that write during a rolling upgrade.
    # An upload creates only local rows. The worker performs the provider lookup.
    op.execute("""
        CREATE FUNCTION stage_provider_login() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            kind text := NEW.meta_data ->> 'credential_type';
            sub_id uuid := gen_random_uuid();
            seat_id uuid := gen_random_uuid();
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF (OLD.meta_data ->> 'credential_type') IS NOT DISTINCT FROM kind
                    AND OLD.account_id IS NOT DISTINCT FROM NEW.account_id THEN
                    RETURN NULL;
                END IF;
                DELETE FROM provider_subscription_login WHERE secret_reference_id = NEW.id;
            END IF;
            IF NEW.account_id IS NOT NULL AND kind IN
                ('oauth_openai_codex', 'oauth_anthropic_claude_code') THEN
                INSERT INTO provider_subscription(id, account_id, provider)
                VALUES (sub_id, NEW.account_id, CASE kind WHEN 'oauth_openai_codex'
                        THEN 'openai' ELSE 'anthropic' END);
                INSERT INTO provider_subscription_seat(id, account_id, subscription_id, identity_source)
                VALUES (seat_id, NEW.account_id, sub_id, 'none');
                INSERT INTO provider_subscription_login(id, account_id, seat_id,
                    secret_reference_id, identity_status, secret_version)
                VALUES (gen_random_uuid(), NEW.account_id, seat_id, NEW.id, 'unresolved', NEW.version);
            END IF;
            RETURN NULL;
        END $$;
        CREATE TRIGGER stage_provider_login AFTER INSERT OR UPDATE OF meta_data, account_id
        ON secret_reference FOR EACH ROW EXECUTE FUNCTION stage_provider_login();
    """)
    # Backfill only grouping keys here. Encrypted material stays in place and
    # provider calls are bounded after deployment.
    op.execute("""
        WITH imported AS (
            INSERT INTO provider_subscription(id, account_id, provider)
            SELECT id, account_id, CASE meta_data ->> 'credential_type'
                    WHEN 'oauth_openai_codex' THEN 'openai' ELSE 'anthropic' END
            FROM secret_reference WHERE account_id IS NOT NULL AND
                meta_data ->> 'credential_type' IN ('oauth_openai_codex','oauth_anthropic_claude_code')
            RETURNING id, account_id
        ), seats AS (
            INSERT INTO provider_subscription_seat(id, account_id, subscription_id, identity_source)
            SELECT id, account_id, id, 'none' FROM imported RETURNING id, account_id
        )
        INSERT INTO provider_subscription_login(id, account_id, seat_id,
                    secret_reference_id, identity_status, secret_version)
        SELECT gen_random_uuid(), seats.account_id, seats.id, r.id, 'unresolved', r.version
        FROM seats JOIN secret_reference r ON r.id = seats.id;
    """)


def downgrade() -> None:
    """Drop the grouping data, preserving all credential references."""
    op.execute("DROP TRIGGER stage_provider_login ON secret_reference")
    op.execute("DROP FUNCTION stage_provider_login()")
    op.drop_table("provider_subscription_login")
    op.execute("DROP FUNCTION cleanup_provider_login_parents()")
    op.drop_table("provider_subscription_seat")
    op.drop_table("provider_subscription")
    op.execute("DROP FUNCTION IF EXISTS mark_provider_assignment_edited()")
