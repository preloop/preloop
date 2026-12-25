"""Bounded PostgreSQL syntax inspection. Never connect to the target database."""

from dataclasses import dataclass, field
from typing import Any

from google.protobuf.message import DecodeError  # type: ignore[import-untyped]
from pg_query import PgQueryError, parse, unwrap_node
from pg_query import pg_query_pb2 as ast

SQL_TOOLS = {"execute_sql", "run_sql", "execute_query", "run_query", "query"}
SQL_ARGUMENTS = {"query", "sql", "statement"}

# Compare the final identifier even for schema-qualified and quoted calls.
UNSAFE_PREFIXES = (
    "lo_",
    "dblink",
    "pg_advisory_",
    "pg_try_advisory_",
    "pg_read_",
    "pg_ls_",
    "pg_stat_reset",
    "pg_replication_origin_",
    "pg_logical_slot_",
    "pg_backup_",
    "pg_wal_replay_",
    "pg_create_",
    "pg_drop_",
    "pg_copy_",
    "pg_import_",
    "pg_export_",
    "pg_sleep",
    "pg_file_",
    "pg_log_",
)
UNSAFE_FUNCTIONS = frozenset(
    """
    nextval setval set_config setseed pg_notify pg_cancel_backend
    pg_terminate_backend pg_reload_conf pg_rotate_logfile pg_switch_wal
    pg_promote pg_replication_slot_advance pg_logical_emit_message
    pg_stat_file pg_stat_force_next_flush pg_stat_clear_snapshot
    pg_xlog_replay_pause pg_xlog_replay_resume pg_switch_xlog
    pg_start_backup pg_stop_backup pg_sync_replication_slots
    loopen loclose loread lowrite
    query_to_xml query_to_xmlschema query_to_xml_and_xmlschema
    crosstab crosstab2 crosstab3 crosstab4 connectby
    pg_write_file pg_signal_backend pg_log_backend_memory_contexts
    pg_stat_statements_reset
    pg_prewarm autoprewarm_start_worker autoprewarm_dump_now
    pg_restore_relation_stats pg_restore_attribute_stats
    pg_clear_relation_stats pg_clear_attribute_stats
    pg_buffercache_evict pg_buffercache_evict_all pg_buffercache_evict_relation
""".split()
)
PURE_FUNCTIONS = frozenset(
    """
    abs avg bool_and bool_or ceil ceiling count dense_rank exp floor greatest
    lag lead least ln log max min mod ntile percent_rank percentile_cont
    percentile_disc power rank round row_number sqrt stddev sum trunc variance
    first_value last_value nth_value cume_dist string_agg array_agg array_length
    cardinality generate_series unnest extract date_part date_trunc age now
    timezone to_char to_date to_timestamp make_date make_interval
    ascii btrim char_length concat concat_ws initcap left length lower ltrim
    replace right rtrim split_part substring trim upper position regexp_replace
    json_agg jsonb_agg json_build_object jsonb_build_object jsonb_array_elements
    jsonb_array_elements_text jsonb_each jsonb_each_text jsonb_object_agg
    jsonb_array_length jsonb_typeof to_json to_jsonb row_to_json
""".split()
)


@dataclass(frozen=True)
class SqlProfile:
    """A trusted mapping from one upstream tool to its SQL source."""

    argument: str


def sql_profile(name: str, schema: Any, setting: Any = None) -> SqlProfile | None:
    """Match one required SQL string, or validate an explicit argument mapping."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return None
    if any(key in schema for key in ("oneOf", "allOf", "anyOf")):
        return None
    required = schema.get("required")
    props = schema.get("properties")
    if not isinstance(required, list) or not isinstance(props, dict):
        return None
    if setting is None:
        if name not in SQL_TOOLS or len(required) != 1:
            return None
        arg = required[0]
        if not isinstance(arg, str) or arg not in SQL_ARGUMENTS:
            return None
        if SQL_ARGUMENTS.intersection(props) != {arg}:
            return None
    elif isinstance(setting, dict):
        arg = setting.get("argument")
        if not isinstance(arg, str) or not arg or arg not in required:
            return None
    else:
        return None
    prop = props.get(arg)
    if not isinstance(prop, dict) or prop.get("type") != "string":
        return None
    return None if "const" in prop or "enum" in prop else SqlProfile(arg)


def _relation(*parts: str) -> str:
    """Preserve qualified, quoted and mixed-case identifiers."""

    def quote(part: str) -> str:
        if part.isidentifier() and part.isascii() and part == part.lower():
            return part
        return '"' + part.replace('"', '""') + '"'

    return ".".join(quote(part) for part in parts if part)


def _kind(node: Any) -> str:
    """Use SQL labels for the parser's utility statement names."""
    if isinstance(node, ast.SelectStmt):
        if node.HasField("into_clause"):
            return "SELECT INTO"
        return "VALUES" if node.values_lists else "SELECT"
    if isinstance(node, ast.ExplainStmt):
        if any(opt.def_elem.defname.lower() == "analyze" for opt in node.options or ()):
            return "EXPLAIN ANALYZE"
        return "EXPLAIN"
    if isinstance(node, ast.DropStmt):
        return "DROP " + str(ast.ObjectType.Name(node.remove_type)).removeprefix(
            "OBJECT_"
        )
    if isinstance(node, ast.GrantStmt):
        return "GRANT" if node.is_grant else "REVOKE"
    if isinstance(node, ast.VacuumStmt):
        return "VACUUM" if node.is_vacuumcmd else "ANALYZE"
    name = type(node).__name__.removesuffix("Stmt")
    return {
        "VariableShow": "SHOW",
        "VariableSet": "SET",
        "Create": "CREATE TABLE",
        "CreateTableAs": "CREATE TABLE AS",
        "Index": "CREATE INDEX",
        "AlterTable": "ALTER TABLE",
        "View": "CREATE VIEW",
        "CreateFunction": "CREATE FUNCTION",
    }.get(name, name.upper())


@dataclass
class _Reading:
    """Accumulate one verdict across all statement trees, including subqueries."""

    read_only: bool = True
    pure: bool = True
    statements: list[dict[str, Any]] = field(default_factory=list)
    remaining: int = 20000

    def statement(self, node: Any, scope: frozenset[str] = frozenset()) -> None:
        """Record a top-level statement or a modifying CTE with its own targets."""
        node = unwrap_node(node)
        kind = _kind(node)
        if not isinstance(
            node, (ast.SelectStmt, ast.VariableShowStmt, ast.ExplainStmt)
        ):
            self.read_only = False
        if kind == "EXPLAIN ANALYZE":
            self.read_only = False
        relations: dict[str, None] = {}
        row: dict[str, Any] = {"kind": kind}
        self.statements.append(row)
        if isinstance(node, ast.DropStmt) and kind in {
            "DROP TABLE",
            "DROP VIEW",
            "DROP MATERIALIZED_VIEW",
            "DROP INDEX",
        }:
            for parts in node.objects:
                relations[_relation(*(p.string.sval for p in parts.list.items))] = None
        self.visit(node, scope, relations)
        row["relations"] = list(relations)

    def visit(
        self, node: Any, scope: frozenset[str], relations: dict[str, None]
    ) -> None:
        """Inspect all message fields, including subqueries and FROM functions."""
        node = unwrap_node(node)
        self.remaining -= 1
        if self.remaining < 0:
            raise ValueError("SQL node limit exceeded")
        if isinstance(node, ast.SelectStmt) and (
            node.HasField("into_clause") or node.locking_clause
        ):
            self.read_only = False
        if isinstance(node, ast.FuncCall):
            parts = [part.string.sval for part in node.funcname]
            name = parts[-1]
            if name.lower() in UNSAFE_FUNCTIONS or name.lower().startswith(
                UNSAFE_PREFIXES
            ):
                self.read_only = False
            if name not in PURE_FUNCTIONS or parts[:-1] not in ([], ["pg_catalog"]):
                self.pure = False
        if isinstance(node, ast.RangeVar):
            if node.schemaname or node.relname not in scope:
                relations[
                    _relation(node.catalogname, node.schemaname, node.relname)
                ] = None
            return
        clause = getattr(node, "with_clause", None)
        if clause and clause.ctes:
            if clause.recursive:
                scope = scope.union(c.common_table_expr.ctename for c in clause.ctes)
            for item in clause.ctes:
                cte = item.common_table_expr
                if cte.ctequery.HasField("select_stmt"):
                    self.visit(cte, scope, relations)
                else:
                    self.statement(cte.ctequery, scope)
                scope = scope.union([cte.ctename])
        for descriptor, value in node.ListFields():
            if descriptor.name == "with_clause" or descriptor.message_type is None:
                continue
            # A modification target names a physical relation even when a CTE
            # of the same name is visible to the query's source expressions.
            child_scope = (
                frozenset() if descriptor.name in {"relation", "rel"} else scope
            )
            for child in value if descriptor.is_repeated else (value,):
                self.visit(child, child_scope, relations)


def sql_binding(query: Any) -> dict[str, Any]:
    """Return policy fields for the entire input, failing closed without a prefix."""
    try:
        # The underlying C parser consumes NUL-terminated input.
        if (
            not isinstance(query, str)
            or len(query) > 65536
            or "\0" in query
            or len(query.encode()) > 65536
        ):
            raise ValueError("Invalid SQL input")
        parsed = parse(query).stmts
        if not parsed or len(parsed) > 64:
            raise ValueError("Invalid statement count")
        reading = _Reading()
        for raw in parsed:
            reading.statement(raw.stmt)
    except (PgQueryError, DecodeError, ValueError, RecursionError, OverflowError):
        reading = _Reading(read_only=False)
    return {
        "read_only": reading.read_only,
        "writes": not reading.read_only,
        "strict_read_only": reading.read_only and reading.pure,
        "statements": reading.statements,
        "complete": bool(reading.statements),
    }
