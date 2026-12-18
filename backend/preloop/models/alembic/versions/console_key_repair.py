"""Supply service key columns on consoles past the inserted ancestor."""

import sqlalchemy as sa
from alembic import op

revision = "20270222_console_key_repair"
down_revision = "20270222_console_owner_repair"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add missing columns in the active schema and refuse conflicting definitions."""
    bind = op.get_bind()
    schema = bind.scalar(sa.select(sa.func.current_schema()))
    if not schema:
        raise RuntimeError("No current schema for service key repair")
    inspector = sa.inspect(bind)
    for table, definition, default in (
        (
            "mcp_server",
            sa.Column(
                "agent_key_header",
                sa.String(128),
                nullable=False,
                server_default="Authorization",
            ),
            "'Authorization'::character varying",
        ),
        (
            "upstream_connection",
            sa.Column(
                "is_service_key",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            "false",
        ),
    ):
        columns = inspector.get_columns(table, schema=schema)
        column = next((c for c in columns if c["name"] == definition.name), None)
        if column is None:
            op.add_column(table, definition, schema=schema)
        elif (
            column["nullable"]
            or column["default"] != default
            or column["type"].compile(bind.dialect)
            != definition.type.compile(bind.dialect)
        ):
            raise RuntimeError(
                f"Incompatible column {schema}.{table}.{definition.name}"
            )


def downgrade() -> None:
    """Leave service grants and their interpretation to the owning revision."""
