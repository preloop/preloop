# Let read-only SQL queries run

For a PostgreSQL tool such as `execute_sql`, Preloop can check the whole query
before sending it to the MCP server. An analytical query can run immediately
while a write or an unreadable query waits for approval. Preloop parses the
text locally. It never sends a test query to the database.

## Choose a preset

- **New** · Open **Rules** → **Write a rule**. In **Match**, choose one
  PostgreSQL tool and expand **SQL inspection presets**. You can also start
  from **Tools**. Open the server, choose **Actions and details** for the
  tool, then **Write a rule**. The rule editor keeps the server and tool
  selected. Presets apply to the whole tool, so start a new rule without
  an agent or a class of tools.
- **Classic** · Open **Tools** → **MCP tools**, expand the server and tool,
  then choose **Add a rule** in the decision ladder. Look under
  **Inspection presets**. The server menu also offers **Write rules for
  multiple tools**.

Expand **Example calls** to compare the outcomes without running a query or
saving rules. Check the approval workflow before adding a preset.

| Preset | Which reads run automatically? |
| --- | --- |
| Read-only queries run, anything else needs approval | The default allows reads including user-defined functions unless a known side effect is detected. |
| Require approval for unverified functions (strict) | Each explicit function call must also be on the known-pure list. |

The default keeps reporting functions and analytical extensions usable without
a prompt for every query. A user-defined function **can write data**. Choose
strict when you do not control the functions available to the database role.
For example, both presets allow `SELECT count(*) FROM orders` and hold
`SELECT nextval('invoice_seq')`. Only strict holds `SELECT custom_report()`.

Choose **Add** on one preset to save its approval rule and allow rule
immediately, in that order. In New, the draft stays open. Cancelling it
doesn't undo the preset. The workflow picker applies to the separate draft.
Existing higher-priority rules still match first. Check for an earlier
rule covering every call, and configure a tool or account approval workflow.
When switching presets, replace the previous pair so its allow rule cannot
decide the call first.

## What counts as a read

Every statement must be a `SELECT`, `VALUES`, `TABLE`, `SHOW` or `EXPLAIN`
without an `ANALYZE` option. Preloop checks nested queries and CTEs too.
It holds modifying CTEs, `SELECT INTO`, row locks such as `FOR SHARE`,
and any `EXPLAIN ANALYZE`, even when the option says `OFF`. A single write
holds the whole batch. Comments and quoted strings follow PostgreSQL syntax.

Both presets hold known side effects, including sequence changes, session
settings, backend control, advisory locks, large object access, file reads,
notifications and `dblink` calls. Qualifying or quoting the function name
does not bypass the check. Strict accepts common aggregates, window, text,
date and JSON functions by their unqualified or `pg_catalog` names.
The [function lists](https://github.com/preloop/preloop/blob/main/backend/preloop/services/sql_inspection.py)
are versioned with the inspector.

Inspection uses PostgreSQL 16 syntax. Empty input, unsupported syntax, parse
errors, embedded zero bytes and inspection limits all require approval.
Limits include 64 KiB of UTF-8 input, 64 statements, 20,000 syntax nodes
and the parser's nesting limit.

Use this only for tools that send the inspected text unchanged to PostgreSQL.
Static inspection cannot see server-side rewrites, function overloads, search
paths, views, casts or custom operators. A name on the pure list could resolve
to a different function. Use a least-privilege database role and enforce
read-only access in the database when writes must be impossible.

## Map a tool and write conditions

Preloop recognizes the original tool names `execute_sql`, `run_sql`,
`execute_query`, `run_query` and `query` with a single required string
named `query`, `sql` or `statement`. A server prefix does not change this.
For another tool, map the required SQL argument in its policy definition.

```yaml
tools:
  - name: report
    source: reports
    custom_config:
      sql_inspection:
        argument: source_text
    conditions:
      - expression: sql.writes
        condition_type: cel
        action: require_approval
      - expression: sql.read_only
        condition_type: cel
        action: allow
```

`sql.writes` includes uncertainty. The strict preset uses
`!sql.strict_read_only` and `sql.strict_read_only` instead. When the route
or mapping is unavailable, conditions referencing `sql` skip allow rules
and match deny and approval rules.

Each entry in `sql.statements` has an uppercase `kind` and a list of
`relations` referenced in the statement, including source and target tables.
PostgreSQL normalizes `TABLE` to `SELECT`. Modifying CTEs have their own
entries. A parse failure yields an empty list. For example, a deny rule can
match a delete mentioning a qualified table.

```cel
sql.statements.exists(s, s.kind == "DELETE" && "sales.orders" in s.relations)
```

Keep a lower-priority `sql.writes` approval rule for other writes and unknown
targets. A relation name is syntactic evidence. An unqualified name, alias
or view may refer to the same data.

## Review a held call

Approving a call held by an inspection condition applies to that call only.
A remembered tool approval cannot release later calls held by the condition.
The approval and its chat card show the statement kinds and relations before
the query. The policy audit records the same evidence. If the SQL cannot be
parsed, the reviewer sees that the reading is incomplete. Reference-only
storage and argument redaction also withhold derived table names.
