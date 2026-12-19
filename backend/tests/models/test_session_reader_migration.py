"""Compatibility of the reader columns with retained session history."""

from io import StringIO

from alembic.migration import MigrationContext
from alembic.operations import Operations

from preloop.models.alembic.versions import work_16


def test_reader_columns_are_added_with_a_constant_default() -> None:
    """Keep the original tables writable without rewriting old rows or defaults."""
    sql = StringIO()
    context = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": sql}
    )
    with Operations.context(context):
        work_16.upgrade()

    statements = sql.getvalue().splitlines()
    for table in ("runtime_session_activity", "flow_conversation_message"):
        additions = [
            line
            for line in statements
            if line.startswith(f"ALTER TABLE {table} ") and "reader_revision" in line
        ]
        assert len(additions) == 1
        assert "ADD COLUMN reader_revision" in additions[0]
        assert "DEFAULT '0'" in additions[0]
