"""Cover Spend groups and linked audit rows, drop two audit indexes nothing fills.

``ix_api_usage_spend_groups`` carries every column the Spend groups, their
counts and the visibility pass read, on the same customer gateway predicate
as ``ix_api_usage_briefing_traffic``. A large account's month of gateway rows
lies on about as many heap pages as it has rows, so without it each Spend
read visits the heap once per receipt.

``ix_audit_log_linked_time`` lists, by time, the audit rows a timeline groups
with others: those with a change, an approval or a call id. They are a few
percent of a busy account's rows, and without it every timeline page and
count reads the JSON of every row in the window to find them.

No writer sets ``details.session_id`` on an audit row, and every writer of
``details.conversation_id`` also sets the indexed ``conversation_id``
column, which the session case now reads. Their two partial indexes cover
no rows and only cost writes.
"""

import sqlalchemy as sa
from alembic import op

from preloop.models.concurrent_index_ddl import concurrent_index_ddl

revision = "20270303_audit_spend_reads"
down_revision = "20270303_console_hidden"
branch_labels = None
depends_on = None

LINKED = "ix_audit_log_linked_time"
LINKED_DEFINITION = (
    "(account_id, timestamp, id) WHERE change_id IS NOT NULL OR "
    "(details ->> 'approval_id') IS NOT NULL OR "
    "(details ->> 'correlation_id') IS NOT NULL"
)
INDEX = "ix_api_usage_spend_groups"
# Snapshot the customer predicate of ix_api_usage_briefing_traffic.
DEFINITION = (
    "(account_id, timestamp) INCLUDE (id, user_id, api_key_id, flow_id, "
    "flow_execution_id, runtime_session_id, runtime_principal_type, "
    "runtime_principal_id, runtime_principal_name, model_alias, estimated_cost, "
    "cost_source, total_tokens) "
    "WHERE action_type = 'model_gateway' AND "
    "((meta_data ->> 'purpose') IS NULL OR "
    "(meta_data ->> 'purpose') <> 'replay_validation') AND "
    "((meta_data ->> 'purpose') IS NULL OR "
    "left(meta_data ->> 'purpose', 11) <> 'governance_')"
)
UNUSED = ("ix_audit_case_session_id", "ix_audit_case_conversation_id")


def _schema() -> str:
    """Qualify both table and index even when search_path has a fallback."""
    bind = op.get_bind()
    schema = bind.execute(sa.select(sa.func.current_schema())).scalar_one()
    return bind.dialect.identifier_preparer.quote_schema(schema)


def _build(schema: str, name: str, table: str, definition: str) -> None:
    """Build one index concurrently, replacing only an interrupted build."""
    valid = op.get_bind().scalar(
        sa.text(
            "SELECT indisvalid FROM pg_index "
            "WHERE indexrelid = to_regclass(:index) "
            "AND indrelid = to_regclass(:table)"
        ),
        {"index": f"{schema}.{name}", "table": f"{schema}.{table}"},
    )
    if valid is True:
        return
    if valid is False:
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.{name}")
    op.execute(f"CREATE INDEX CONCURRENTLY {name} ON {schema}.{table} {definition}")


def upgrade() -> None:
    """Build concurrently and replace only an interrupted build on retry."""
    with concurrent_index_ddl(op.get_context()):
        schema = _schema()
        for name in UNUSED:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {schema}.{name}")
        _build(schema, LINKED, "audit_log", LINKED_DEFINITION)
        _build(schema, INDEX, "api_usage", DEFINITION)


def downgrade() -> None:
    """Keep the additive index usable by either version during rollback.

    The two dropped audit indexes are not rebuilt: no released reader
    needs them and each build scans the whole audit table twice.
    """
