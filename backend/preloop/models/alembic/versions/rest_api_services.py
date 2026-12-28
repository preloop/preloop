"""Store REST API services and their operations."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20270314_rest_api_services"
down_revision = "20270310_mcp_code_execution"
branch_labels = None
depends_on = None


def _base_columns() -> list[sa.Column]:
    """Columns every model has."""
    return [
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "mcp_server_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mcp_server.id", ondelete="CASCADE"),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    """Add two new tables. No existing row or column changes."""
    op.create_table(
        "rest_api_service",
        *_base_columns(),
        sa.Column("read_only", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("spec_source", sa.String(16), nullable=False),
        sa.Column("spec_url", sa.String(2048), nullable=True),
        sa.Column("spec_title", sa.String(255), nullable=True),
        sa.Column("spec_version", sa.String(128), nullable=True),
        sa.Column("spec_digest", sa.String(64), nullable=True),
        sa.Column("refreshed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("mcp_server_id", name="uq_rest_api_service_server"),
        sa.CheckConstraint(
            "spec_source IN ('url', 'upload', 'manual')",
            name="ck_rest_api_service_source",
        ),
    )
    op.create_table(
        "rest_api_operation",
        *_base_columns(),
        sa.Column("method", sa.String(8), nullable=False),
        sa.Column("path", sa.String(1024), nullable=False),
        sa.Column("tool_name", sa.String(64), nullable=False),
        sa.Column("origin", sa.String(8), nullable=False),
        sa.Column("definition", postgresql.JSONB(), nullable=False),
        sa.Column("pending", postgresql.JSONB(), nullable=True),
        sa.Column("selected", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("state", sa.String(8), nullable=False, server_default="current"),
        sa.Column("unsupported", sa.Text(), nullable=True),
        sa.UniqueConstraint(
            "mcp_server_id", "method", "path", name="uq_rest_api_operation_route"
        ),
        sa.UniqueConstraint(
            "mcp_server_id", "tool_name", name="uq_rest_api_operation_tool"
        ),
        sa.CheckConstraint(
            "origin IN ('spec', 'manual')", name="ck_rest_api_operation_origin"
        ),
        sa.CheckConstraint(
            "state IN ('current', 'new', 'changed', 'removed')",
            name="ck_rest_api_operation_state",
        ),
    )


def downgrade() -> None:
    """Remove both tables. The server rows stay, without operations."""
    op.drop_table("rest_api_operation")
    op.drop_table("rest_api_service")
