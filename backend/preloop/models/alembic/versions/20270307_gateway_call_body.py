"""Store the content of each gateway call once, in partitions that can be dropped.

Creates empty tables only. Rows written before this revision keep their
content where it is and readers fall back to it.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270307_gateway_call_body"
down_revision = "20270307_notification_switches"
branch_labels = None
depends_on = None

#: This month and two years ahead. The hourly maintenance pass adds the rest.
MONTHS = 26

_COMPRESSED = (
    ("gateway_request_context", "body"),
    ("gateway_call_body", "body"),
    ("gateway_call_body", "preview"),
)


def upgrade() -> None:
    """Create the shared context and the partitioned body table."""
    op.create_table(
        "gateway_request_context",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "account_id",
            sa.UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("body", postgresql.JSONB(), nullable=False),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "account_id", "sha256", name="uq_gateway_request_context_account_sha"
        ),
    )
    op.create_index(
        "ix_gateway_request_context_last_seen",
        "gateway_request_context",
        ["last_seen", "id"],
    )
    op.create_table(
        "gateway_call_body",
        sa.Column("api_usage_id", sa.UUID(), nullable=False),
        sa.Column("expires_month", sa.Date(), nullable=False),
        sa.Column(
            "account_id",
            sa.UUID(),
            sa.ForeignKey("account.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "runtime_session_id",
            sa.UUID(),
            sa.ForeignKey("runtime_session.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "flow_execution_id",
            sa.UUID(),
            sa.ForeignKey("flow_execution.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("body", postgresql.JSONB(), nullable=True),
        sa.Column("preview", postgresql.JSONB(), nullable=True),
        sa.Column(
            "tools_context_id",
            sa.UUID(),
            sa.ForeignKey(
                "gateway_request_context.id", deferrable=True, initially="IMMEDIATE"
            ),
            nullable=True,
        ),
        sa.Column(
            "system_context_id",
            sa.UUID(),
            sa.ForeignKey(
                "gateway_request_context.id", deferrable=True, initially="IMMEDIATE"
            ),
            nullable=True,
        ),
        sa.Column("prompt_sha256", sa.String(64), nullable=True),
        sa.Column("prompt_id", sa.UUID(), nullable=True),
        *(
            sa.Column(
                name, sa.Boolean(), nullable=False, server_default=sa.text("false")
            )
            for name in ("has_request", "has_tools", "has_system")
        ),
        sa.Column(
            "request_roles",
            postgresql.ARRAY(sa.String()),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
        *(
            sa.Column(name, sa.Integer(), nullable=False, server_default=sa.text("0"))
            for name in ("content_bytes", "context_bytes")
        ),
        sa.PrimaryKeyConstraint("api_usage_id", "expires_month"),
        sa.CheckConstraint(
            "num_nonnulls(runtime_session_id, flow_execution_id) = 1",
            name="ck_gateway_call_body_owner",
        ),
        postgresql_partition_by="RANGE (expires_month)",
    )
    for name, columns in (
        ("ix_gateway_call_body_session", ["runtime_session_id", "occurred_at"]),
        ("ix_gateway_call_body_execution", ["flow_execution_id"]),
        (
            "ix_gateway_call_body_account_ts",
            ["account_id", "occurred_at", "api_usage_id"],
        ),
        ("ix_gateway_call_body_tools", ["tools_context_id"]),
        ("ix_gateway_call_body_system", ["system_context_id"]),
    ):
        op.create_index(name, "gateway_call_body", columns)
    op.create_index(
        "ix_gateway_call_body_prompt",
        "gateway_call_body",
        ["prompt_sha256"],
        postgresql_where=sa.text("prompt_sha256 IS NOT NULL"),
    )
    # A PostgreSQL built without lz4 keeps its default compression. Set before
    # the partitions exist: they copy the setting from the parent.
    op.execute(
        "DO $$ BEGIN IF (SELECT 'lz4' = ANY(enumvals) FROM pg_settings "
        "WHERE name = 'default_toast_compression') THEN "
        + " ".join(
            f"EXECUTE 'ALTER TABLE {table} ALTER COLUMN {column} SET COMPRESSION lz4';"
            for table, column in _COMPRESSED
        )
        + " END IF; END $$"
    )
    # Content without an end date has a partition of its own. The default one
    # stays almost empty: attaching a new month scans it under a lock.
    op.execute(
        "CREATE TABLE gateway_call_body_keep PARTITION OF gateway_call_body "
        "FOR VALUES FROM ('9999-12-01') TO (MAXVALUE)"
    )
    op.execute(
        "CREATE TABLE gateway_call_body_other PARTITION OF gateway_call_body DEFAULT"
    )
    op.execute(
        f"""
        DO $$
        DECLARE
            starts date;
        BEGIN
            FOR step IN 0..{MONTHS - 1} LOOP
                starts := (date_trunc('month', timezone('utc', now()))
                           + make_interval(months => step))::date;
                EXECUTE format(
                    'CREATE TABLE %I PARTITION OF gateway_call_body '
                    'FOR VALUES FROM (%L) TO (%L)',
                    'gateway_call_body_' || to_char(starts, 'YYYYMM'),
                    starts,
                    (starts + interval '1 month')::date
                );
            END LOOP;
        END $$
        """
    )


def downgrade() -> None:
    """Drop both tables. Content stored since the upgrade is lost."""
    op.drop_table("gateway_call_body")
    op.drop_table("gateway_request_context")
