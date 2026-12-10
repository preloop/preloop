"""Bind MCP tool configurations to their upstream names."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "20270215_mcp_tool_identity"
down_revision = "20270214_oauth_mcp_usage"
branch_labels = None
depends_on = None


def repair(bind: Connection, *, dry_run: bool = False) -> int:
    """Bind legacy configurations, retaining the original row and its references.

    Args:
        bind: Connection inside the migration transaction.
        dry_run: Count affected configuration rows without writing.

    Returns:
        Number of configurations to bind or fold into another configuration.
    """
    pending = """
        FROM tool_configuration c JOIN mcp_server s ON s.id = c.mcp_server_id
        WHERE c.tool_source = 'mcp' AND c.upstream_name IS NULL
    """
    count = bind.scalar(sa.text("SELECT count(*) " + pending))
    if dry_run or not count:
        return count
    # Prefer the spelling advertised on this server. A historical bare name
    # and today's exposed name resolve to the same (server, upstream) pair.
    bind.execute(
        sa.text(
            """
        CREATE TEMP TABLE mcp_config_repair ON COMMIT DROP AS
        SELECT c.id, c.account_id, c.managed_agent_id, s.id AS server_id,
               c.created_at, c.tool_name, coalesce(s.tool_prefix, '') AS prefix,
               CASE WHEN EXISTS (SELECT 1 FROM mcp_tool t
                         WHERE t.mcp_server_id = s.id AND t.name = c.tool_name)
                    THEN c.tool_name
                    WHEN starts_with(c.tool_name, s.tool_prefix || '_')
                    THEN substr(c.tool_name, length(s.tool_prefix) + 2)
                    ELSE c.tool_name END AS upstream
    """
            + pending
        )
    )
    # If both interpretations are advertised, no historical record identifies
    # which one the administrator selected. Leave the transaction intact.
    if bind.scalar(
        sa.text("""
        SELECT EXISTS (SELECT FROM mcp_config_repair r JOIN mcp_tool t
          ON t.mcp_server_id = r.server_id AND r.tool_name = r.prefix || '_' || t.name
          WHERE r.prefix <> '' AND r.upstream = r.tool_name)
    """)
    ):
        raise ValueError(
            "Ambiguous historical MCP configuration; verify its upstream name"
        )
    bind.execute(
        sa.text("""
        CREATE TEMP TABLE mcp_config_pairs ON COMMIT DROP AS
        SELECT id, first_value(id) OVER (
            PARTITION BY account_id, server_id, managed_agent_id, upstream
            ORDER BY (tool_name = upstream) DESC, created_at, id
        ) AS keeper FROM mcp_config_repair
    """)
    )
    # Consolidate settings before repointing the foreign keys. A disabled
    # configuration remains disabled and a populated workflow survives.
    if bind.scalar(
        sa.text("""
        SELECT EXISTS (SELECT FROM mcp_config_pairs p
          JOIN tool_configuration c ON c.id = p.id GROUP BY p.keeper
          HAVING count(DISTINCT c.approval_workflow_id) > 1)
    """)
    ):
        raise ValueError("Conflicting MCP configuration workflows require review")
    # A legacy workflow with no enabled rules is an unconditional gate.
    # Make it explicit when combining it with a configuration that has rules.
    bind.execute(
        sa.text("""
        INSERT INTO tool_access_rules
            (id, account_id, tool_configuration_id, action, priority,
             condition_type, is_enabled, approval_workflow_id, created_at, updated_at)
        SELECT gen_random_uuid(), c.account_id, c.id, 'require_approval', 0,
               'simple', true, c.approval_workflow_id, now(), now()
        FROM mcp_config_pairs p JOIN tool_configuration c ON c.id = p.id
        WHERE c.approval_workflow_id IS NOT NULL AND NOT EXISTS (
            SELECT FROM tool_access_rules r WHERE r.tool_configuration_id = c.id AND r.is_enabled
        ) AND EXISTS (
            SELECT FROM mcp_config_pairs q JOIN tool_access_rules r ON r.tool_configuration_id = q.id
            WHERE q.keeper = p.keeper AND q.id <> c.id AND r.is_enabled
        )
    """)
    )
    bind.execute(
        sa.text("""
        DO $$
        DECLARE pair record;
        BEGIN
          FOR pair IN
            SELECT p.id, p.keeper FROM mcp_config_pairs p
            JOIN mcp_config_repair r ON r.id = p.id WHERE p.id <> p.keeper
            ORDER BY p.keeper, r.created_at, p.id
          LOOP
            UPDATE tool_configuration k SET
                is_enabled = k.is_enabled AND d.is_enabled,
                approval_workflow_id = coalesce(k.approval_workflow_id, d.approval_workflow_id),
                justification_mode = CASE WHEN 'required' IN
                    (k.justification_mode, d.justification_mode) THEN 'required'
                    ELSE coalesce(k.justification_mode, d.justification_mode) END,
                custom_config = (coalesce(d.custom_config::jsonb, '{}') ||
                                 coalesce(k.custom_config::jsonb, '{}'))::json,
                tool_description = coalesce(k.tool_description, d.tool_description),
                tool_schema = coalesce(k.tool_schema, d.tool_schema)
            FROM tool_configuration d WHERE k.id = pair.keeper AND d.id = pair.id;

            WITH moved AS (
                SELECT id, row_number() OVER (ORDER BY priority, created_at, id) AS pos
                FROM tool_access_rules WHERE tool_configuration_id = pair.id
            ), existing AS (
                SELECT coalesce(max(priority), -1) AS last_priority
                FROM tool_access_rules WHERE tool_configuration_id = pair.keeper
            )
            UPDATE tool_access_rules r SET tool_configuration_id = pair.keeper,
                priority = existing.last_priority + moved.pos
            FROM moved, existing WHERE r.id = moved.id;
          END LOOP;
        END $$;
    """)
    )
    bind.execute(
        sa.text("""
        UPDATE approval_request a SET tool_configuration_id = p.keeper
        FROM mcp_config_pairs p WHERE p.id <> p.keeper AND a.tool_configuration_id = p.id
    """)
    )
    bind.execute(
        sa.text("""
        DELETE FROM tool_configuration c USING mcp_config_pairs p
        WHERE c.id = p.id AND p.id <> p.keeper
    """)
    )
    bind.execute(
        sa.text("""
        UPDATE tool_configuration c SET upstream_name = r.upstream,
            tool_name = concat_ws('_', nullif(r.prefix, ''), r.upstream)
        FROM mcp_config_repair r WHERE c.id = r.id
    """)
    )
    return count


def upgrade() -> None:
    """Bind existing rows and maintain the published name in the server transaction."""
    op.execute("LOCK TABLE mcp_server, tool_configuration IN SHARE ROW EXCLUSIVE MODE")
    op.add_column("tool_configuration", sa.Column("upstream_name", sa.String(255)))
    repair(op.get_bind())
    op.create_index(
        "ix_tool_config_upstream",
        "tool_configuration",
        ["mcp_server_id", "upstream_name"],
    )
    # Old clients still submit the published name. Serialize these writes with
    # server edits and keep the projection consistent for all readers.
    op.execute("""
        CREATE FUNCTION bind_mcp_config_name() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE prefix text;
        BEGIN
            IF NEW.tool_source = 'mcp' AND NEW.mcp_server_id IS NOT NULL THEN
                SELECT nullif(tool_prefix, '') INTO prefix FROM mcp_server
                WHERE id = NEW.mcp_server_id FOR SHARE;
                IF NEW.upstream_name IS NULL THEN
                    NEW.upstream_name := CASE
                        WHEN starts_with(NEW.tool_name, prefix || '_')
                        THEN substr(NEW.tool_name, length(prefix) + 2)
                        ELSE NEW.tool_name END;
                END IF;
                NEW.tool_name := concat_ws('_', prefix, NEW.upstream_name);
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER bind_mcp_config_name BEFORE INSERT OR UPDATE OF
            upstream_name, tool_name, tool_source, mcp_server_id ON tool_configuration
            FOR EACH ROW EXECUTE FUNCTION bind_mcp_config_name()
    """)
    op.execute("""
        CREATE FUNCTION publish_mcp_config_names() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE config_id uuid;
        BEGIN
            -- Move longer names first when adding characters, shorter first
            -- when removing them, respecting the existing unique constraint.
            FOR config_id IN SELECT id FROM tool_configuration
                WHERE mcp_server_id = NEW.id AND upstream_name IS NOT NULL
                ORDER BY CASE WHEN length(coalesce(NEW.tool_prefix, '')) >=
                                   length(coalesce(OLD.tool_prefix, ''))
                              THEN -length(tool_name) ELSE length(tool_name) END, id
            LOOP
                UPDATE tool_configuration SET tool_name =
                    concat_ws('_', nullif(NEW.tool_prefix, ''), upstream_name)
                    WHERE id = config_id;
            END LOOP;
            RETURN NEW;
        END $$;
        CREATE TRIGGER publish_mcp_config_names AFTER UPDATE OF tool_prefix ON mcp_server
            FOR EACH ROW WHEN (OLD.tool_prefix IS DISTINCT FROM NEW.tool_prefix)
            EXECUTE FUNCTION publish_mcp_config_names()
    """)


def downgrade() -> None:
    """Keep the current published names and consolidated rules."""
    op.execute("DROP TRIGGER publish_mcp_config_names ON mcp_server")
    op.execute("DROP FUNCTION publish_mcp_config_names()")
    op.execute("DROP TRIGGER bind_mcp_config_name ON tool_configuration")
    op.execute("DROP FUNCTION bind_mcp_config_name()")
    op.drop_index("ix_tool_config_upstream", table_name="tool_configuration")
    op.drop_column("tool_configuration", "upstream_name")
