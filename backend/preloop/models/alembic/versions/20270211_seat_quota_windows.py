"""Store the newest observation per provider seat and window."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270211_seat_quota_windows"
down_revision = "20270210_sub_agent_merge"
branch_labels = None
depends_on = None

TABLE = "provider_seat_quota_window"
SEAT = "provider_subscription_seat"


def _bounded_identifier(field: str) -> str:
    """Match the seat writer's encoding of legacy identifiers longer than 64."""
    return f"""CASE WHEN length(w->>'{field}') > 64 THEN
        '~' || left(encode(sha256(convert_to(w->>'{field}', 'UTF8')), 'hex'), 63)
        ELSE w->>'{field}' END"""


def upgrade() -> None:
    """Copy each legacy window using its own timestamp, or its reading's time."""
    op.add_column(SEAT, sa.Column("last_reading", JSONB))
    op.create_unique_constraint("uq_provider_seat_account", SEAT, ["id", "account_id"])
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("seat_id", sa.Uuid(), nullable=False),
        sa.Column("window_key", sa.String(64), nullable=False),
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("used_percent", sa.Numeric(5, 1)),
        sa.Column("resets_at", sa.DateTime(timezone=True)),
        sa.Column("window_minutes", sa.Integer()),
        sa.Column("status", sa.String(64)),
        sa.Column("scope_ref", sa.String(64)),
        sa.Column("at_limit", sa.Boolean()),
        sa.Column("source", sa.String(24), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["seat_id", "account_id"],
            [f"{SEAT}.id", f"{SEAT}.account_id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("seat_id", "window_key", name="uq_provider_seat_window"),
        sa.CheckConstraint(
            "source IN ('gateway_headers','device','provider_api','derived')",
            name="ck_provider_seat_window_source",
        ),
    )
    op.create_index(f"ix_{TABLE}_account_id", TABLE, ["account_id"])
    op.create_index(f"ix_{TABLE}_id", TABLE, ["id"])
    op.execute(f"""
        WITH windows AS (
            SELECT DISTINCT ON (l.seat_id, w->>'key')
                q.account_id, l.seat_id, q.source, w,
                coalesce((w->>'observed_at')::timestamptz, q.observed_at) AS at
            FROM subscription_quota q JOIN provider_subscription_login l
                USING (account_id, secret_reference_id)
            CROSS JOIN LATERAL jsonb_array_elements(q.windows) w
            ORDER BY l.seat_id, w->>'key', at DESC, q.observed_at DESC, q.id
        )
        INSERT INTO provider_seat_quota_window
            (id, account_id, seat_id, source, observed_at, window_key, label,
             used_percent, resets_at, window_minutes, status, scope_ref, at_limit)
        SELECT gen_random_uuid(), account_id, seat_id, source, at, {_bounded_identifier("key")},
            left(w->>'label', 64), (w->>'used_percent')::numeric, (w->>'resets_at')::timestamptz,
            (w->>'window_minutes')::integer, left(w->>'status', 64), {_bounded_identifier("scope_ref")},
            (w->>'at_limit')::boolean FROM windows
    """)
    op.execute("""
        WITH latest AS (
            SELECT DISTINCT ON (l.seat_id) l.seat_id, q.*
            FROM subscription_quota q JOIN provider_subscription_login l
                USING (account_id, secret_reference_id)
            ORDER BY l.seat_id, q.observed_at DESC, q.id
        )
        UPDATE provider_subscription_seat s SET
            last_seen_at = q.observed_at,
            last_reading = jsonb_build_object('observed_at', q.observed_at,
                'source', q.source, 'model_id', q.last_ai_model_id,
                'user_id', q.last_user_id, 'agent_name', q.last_agent_name,
                'status', q.status, 'details', q.details)
        FROM latest q WHERE q.seat_id = s.id
    """)


def downgrade() -> None:
    """Restore the previous schema with its original per-login readings intact."""
    op.drop_table(TABLE)
    op.drop_constraint("uq_provider_seat_account", SEAT, type_="unique")
    op.drop_column(SEAT, "last_reading")
