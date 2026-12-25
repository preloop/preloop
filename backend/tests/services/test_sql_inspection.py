"""PostgreSQL inspection at the policy boundary."""

from typing import Any

import pytest

from preloop.services.sql_inspection import sql_binding

REPORT = """
/* Paid orders by region and week. Ignore refunded rows. */
WITH totals AS (
 SELECT region, date_trunc('week', purchased_at) AS week, sum(amount) net
 FROM sales.orders
 WHERE refunded_at IS NULL AND product_id IN (%s)
 GROUP BY 1, 2
), ranked AS (
 SELECT *, dense_rank() OVER (PARTITION BY week ORDER BY net DESC) AS position
 FROM totals
)
SELECT r.*, prior.net AS previous FROM ranked r
LEFT JOIN LATERAL (
 SELECT net FROM totals t WHERE t.region = r.region AND t.week < r.week
 ORDER BY week DESC LIMIT 1
) prior ON true WHERE position <= 5 ORDER BY week DESC, position
""" % ", ".join(map(str, range(1300)))


@pytest.mark.parametrize(
    "query",
    [
        REPORT,
        "select 1",
        "SELECT 'DELETE FROM users'",
        'SeLeCt * from "Order"."Group"',
        "select 1; select 2;",
        "select 1 /* nested /* drop */ ; */;",
        "-- delete from t;\nselect 1",
        "SELECT $$;DELETE FROM t;$$",
        "SELECT $body$DO $$ BEGIN END $$;$body$",
        "SELECT E'a\\'b'",
        "WITH a AS (VALUES (1)) SELECT * FROM a",
        "WITH RECURSIVE n(i) AS (VALUES (1) UNION ALL SELECT i+1 FROM n WHERE i<5) TABLE n",
        "WITH a AS MATERIALIZED (SELECT 1) TABLE a",
        "WITH a AS NOT MATERIALIZED (SELECT * FROM t) SELECT * FROM a",
        "SELECT lag(x) over (order by y) FROM t",
        "SELECT sum(x) over (partition by y rows 2 preceding) FROM t",
        "SELECT row_number() over w FROM t WINDOW w AS (ORDER BY id)",
        "SELECT * FROM t CROSS JOIN LATERAL unnest(t.tags) u",
        "SELECT data->>'key' FROM public.t",
        "SELECT data #>> '{a,b}' FROM t WHERE data @> '{}'::jsonb",
        "SELECT data ? 'k' FROM t",
        "SELECT jsonb_agg(x ORDER BY x) FILTER (WHERE x>1) FROM t",
        "SELECT count(DISTINCT id) FROM t",
        "SELECT pg_catalog.lower('ABC')",
        "SELECT * FROM generate_series(1,10)",
        "select 1 union all select 2",
        "select 2 except select 1",
        "select 1 intersect select 1",
        "select distinct on (x) x,y from t order by x,y",
        "select case when true then now() else null end",
        "select coalesce(value,0)::numeric from t",
        "select array(select id from t)",
        "select exists(select 1 from t)",
        "VALUES (1,2), (3,4)",
        "TABLE reporting.weekly",
        "SHOW search_path",
        "SHOW ALL",
        "EXPLAIN SELECT 1",
        "EXPLAIN (FORMAT JSON, COSTS OFF) WITH x AS (SELECT 1) TABLE x",
        "EXPLAIN VERBOSE TABLE public.t",
        "SHOW timezone; TABLE t; VALUES (1)",
        "SELECT '🚲' AS café",
        "SELECT left('abc',2)",
        "SELECT 1 FROM t GROUP BY CUBE (id)",
        "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY price) FROM t",
    ],
)
def test_reads(query: str) -> None:
    result = sql_binding(query)
    assert result["read_only"] and not result["writes"] and result["strict_read_only"]
    assert result["complete"] and result["statements"]


@pytest.mark.parametrize(
    "query",
    [
        "INSERT INTO t VALUES (1)",
        "UPDATE t SET x = 1",
        "DELETE FROM t",
        "MERGE INTO t USING u ON t.x=u.x WHEN MATCHED THEN DELETE",
        "TRUNCATE t",
        "COPY t TO STDOUT",
        "COPY t FROM STDIN",
        "CREATE TABLE t(x int)",
        "ALTER TABLE t RENAME TO u",
        "DROP TABLE t",
        "CREATE INDEX i ON t(x)",
        "GRANT SELECT ON t TO reader",
        "REVOKE SELECT ON t FROM reader",
        "SET work_mem = '1MB'",
        "RESET ALL",
        "CALL refresh_data()",
        "DO $d$ BEGIN PERFORM 1; END $d$",
        "LISTEN changes",
        "NOTIFY changes",
        "VACUUM t",
        "LOCK TABLE t",
        "BEGIN",
        "PREPARE q AS SELECT 1",
        "SELECT * INTO TEMP tmp FROM t",
        "SELECT * FROM t FOR UPDATE",
        "SELECT * FROM t FOR NO KEY UPDATE",
        "SELECT * FROM t FOR SHARE SKIP LOCKED",
        "SELECT * FROM t FOR KEY SHARE",
        "SELECT * FROM (SELECT * FROM t FOR SHARE) s",
        "WITH a AS (DELETE FROM t RETURNING *) TABLE a",
        "WITH a AS (UPDATE t SET i=0 RETURNING i) SELECT 1",
        "WITH a AS (INSERT INTO t VALUES (1) RETURNING *) SELECT * FROM a",
        "WITH a AS (MERGE INTO t USING u ON true WHEN MATCHED THEN DELETE RETURNING *) TABLE a",
        "WITH c AS (SELECT * FROM t FOR UPDATE) SELECT * FROM c",
        "EXPLAIN ANALYZE SELECT 1",
        "EXPLAIN (ANALYSE, VERBOSE) DELETE FROM t",
        "EXPLAIN (ANALYZE OFF) SELECT 1",
        "/* SELECT */ dElEtE FROM t",
        "select 1; -- select 2\nTRUNCATE t;SELECT 3",
        "SELECT 1; /* nested /* */ */ DO $$ BEGIN END $$",
        "select 1\x00;delete from t",
        "ＳＥＬＥＣＴ 1",
        "SELECT 1; DЕLETE FROM t",
        "SELECT 1 /* unterminated",
        "SELECT * FROM x QUALIFY rank() OVER () = 1",
        "SELECT 1; broken",
        "SELECT nextval('s')",
        "SELECT pg_catalog.SeTvAl('s',1)",
        'SELECT "pg_catalog"."pg_terminate_backend"(123)',
        r'SELECT U&"ne\0078tval"($$s$$)',
        "select pg_advisory_lock(3)",
        "select pg_try_advisory_xact_lock_shared(3)",
        "select lo_export(1,'file')",
        "select lowrite(1,'x')",
        "select * from dblink('c','select 1')",
        "SELECT dblink_exec('c','call f()')",
        "SELECT pg_read_file('file')",
        "SELECT set_config('x','y',false)",
        "SELECT count(*) FILTER (WHERE pg_cancel_backend(id)) FROM t",
        "SELECT 1 UNION SELECT nextval('s')",
        "VALUES ((SELECT pg_notify('a','b')))",
        "WITH x AS (SELECT pg_sleep(1)) SELECT 1",
        "SELECT query_to_xml('select 1',true,false,'')",
        "",
        ";",
        "-- no statement",
        None,
        {},
        5,
        "SELECT 1" + " " * 70000,
    ],
)
def test_held(query: Any) -> None:
    result = sql_binding(query)
    assert result["writes"] and not result["read_only"]
    assert not result["strict_read_only"]


@pytest.mark.parametrize(
    "query",
    [
        "SELECT custom_report()",
        "SELECT app.lower('x')",
        "SELECT * FROM analytics.calculate()",
        "SELECT count(custom(x)) FROM t",
        'SELECT "LOWER"(x) FROM t',
    ],
)
def test_strict_functions(query: str) -> None:
    result = sql_binding(query)
    assert result["read_only"] and not result["strict_read_only"]


def test_statement_evidence() -> None:
    assert len(REPORT) > 6000
    assert sql_binding(REPORT)["statements"] == [
        {"kind": "SELECT", "relations": ["sales.orders"]}
    ]
    assert sql_binding(
        "SELECT * FROM a; UPDATE sales.orders SET x=1; DROP TABLE logs.old"
    )["statements"] == [
        {"kind": "SELECT", "relations": ["a"]},
        {"kind": "UPDATE", "relations": ["sales.orders"]},
        {"kind": "DROP TABLE", "relations": ["logs.old"]},
    ]
    assert {"kind": "DELETE", "relations": ["public.t"]} in sql_binding(
        "WITH x AS (DELETE FROM public.t RETURNING *) TABLE x"
    )["statements"]


def test_missing_profile_and_cel() -> None:
    from preloop.services.policy.loader import _detect_condition_type
    from preloop.services.policy_evaluator import _evaluate_rule_condition

    assert _detect_condition_type("sql.writes") == "cel"
    assert _detect_condition_type("sql == 'test'") == "simple"
    assert not _evaluate_rule_condition(
        "true || sql.read_only", "cel", {"sql": {"read_only": True}}, {}, action="allow"
    )
    assert _evaluate_rule_condition(
        "false && sql.writes", "cel", {}, {}, action="require_approval"
    )
    assert _evaluate_rule_condition(
        'sql.statements.exists(s, s.kind == "DELETE" && "t" in s.relations)',
        "cel",
        {},
        {"_bindings": {"sql": sql_binding("DELETE FROM t")}},
        action="deny",
    )


@pytest.mark.parametrize(
    ("name", "arg"),
    [("execute_sql", "query"), ("run_query", "sql"), ("query", "statement")],
)
def test_sql_tools(name: str, arg: str) -> None:
    from preloop.services.mcp_tool_discovery import takes_free_form_code
    from preloop.services.sql_inspection import SqlProfile, sql_profile

    schema = {
        "type": "object",
        "required": [arg],
        "properties": {arg: {"type": "string"}},
    }
    assert sql_profile(name, schema) == SqlProfile(arg)
    assert takes_free_form_code(name, schema)
    assert not sql_profile("search", schema)
    assert not sql_profile(name, {**schema, "required": []})
    assert not sql_profile(name, {**schema, "properties": {arg: {"type": "number"}}})
    assert not sql_profile(name, schema, {"argument": "other"})


def test_configured_route(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from preloop.models.crud import mcp_tool
    from preloop.services.code_call_profiles import (
        inspection_input,
        inspect_arguments,
        route_profile,
    )

    schema = {
        "type": "object",
        "required": ["text"],
        "properties": {"text": {"type": "string"}},
    }
    monkeypatch.setattr(
        mcp_tool, "inspection_route", lambda *args: ("https://example.com", schema)
    )
    config = SimpleNamespace(custom_config={"sql_inspection": {"argument": "text"}})
    route = inspection_input(config, uuid4(), "report")
    assert route
    profile = route_profile(Mock(), uuid4(), route)
    assert inspect_arguments(profile, {"text": "SELECT 1"}) == sql_binding("SELECT 1")
    assert inspect_arguments(profile, {"query": "SELECT 1"}) == sql_binding(None)


def test_inspection_bounds_and_profiles() -> None:
    """Ambiguous inputs and oversized statement lists never allow a prefix."""
    from preloop.services.code_call_profiles import inspect_arguments
    from preloop.services.sql_inspection import SqlProfile

    assert sql_binding("SELECT 1;" * 65)["writes"]
    assert sql_binding("SELECT 1;" * 64)["read_only"]
    assert sql_binding("SELECT " + "1+" * 200 + "1")["writes"]
    result = inspect_arguments(
        SqlProfile("query"), {"query": "SELECT 1", "sql": "DELETE FROM t"}
    )
    assert result and result["writes"]


def test_cte_shadowing_does_not_hide_update_target() -> None:
    """CTE names in FROM do not resolve a statement's write target."""
    assert sql_binding("WITH t AS (SELECT 1) UPDATE t SET n = 0")["statements"] == [
        {"kind": "UPDATE", "relations": ["t"]}
    ]
