"""Advance turn watermarks for writers from both sides of a rolling upgrade."""

from alembic import op

revision = "20270219_reader_revisions"
down_revision = "20270218_console_merge"
branch_labels = None
depends_on = None

TABLES = ("runtime_session_activity", "flow_conversation_message")


def upgrade() -> None:
    """Stamp new and edited rows without rewriting retained session history."""
    # An earlier console stamp already allocates a revision on insert. Keep
    # that value. Fresh installations use a constant zero for historical rows.
    op.execute("""
        CREATE FUNCTION stamp_session_reader_revision() RETURNS trigger
        LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
        BEGIN
            IF TG_OP = 'UPDATE' OR NEW.reader_revision = 0 THEN
                NEW.reader_revision := nextval('session_reader_revision');
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    for table in TABLES:
        op.execute(f"""
            CREATE TRIGGER stamp_reader_revision BEFORE INSERT OR UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION stamp_session_reader_revision()
        """)


def downgrade() -> None:
    """Remove the triggers while retaining the existing rows and sequence."""
    for table in TABLES:
        op.execute(f"DROP TRIGGER stamp_reader_revision ON {table}")
    op.execute("DROP FUNCTION stamp_session_reader_revision()")
