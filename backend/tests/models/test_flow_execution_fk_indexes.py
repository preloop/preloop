"""Every foreign key to a run can be looked up without scanning its table.

Deleting a run makes PostgreSQL look for rows that point at it, once per run
and per key. Without an index led by the key's column each lookup reads the
whole referencing table, so deleting a flow slows down with unrelated data.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

# A partial index only helps when the lookup (``column = value``) implies its
# predicate, which holds for ``column IS NOT NULL`` and nothing narrower.
UNINDEXED = """
SELECT c.conrelid::regclass::text || '.' || a.attname
FROM pg_constraint c
JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
WHERE c.contype = 'f' AND c.confrelid = 'flow_execution'::regclass
GROUP BY c.oid, c.conrelid, a.attname
HAVING NOT EXISTS (
    SELECT 1 FROM pg_index i
    JOIN pg_attribute lead
      ON lead.attrelid = i.indrelid AND lead.attnum = i.indkey[0]
    WHERE i.indrelid = c.conrelid AND i.indisvalid
      AND i.indkey[0] = ANY (
          SELECT unnest(conkey) FROM pg_constraint WHERE oid = c.oid
      )
      AND (
          i.indpred IS NULL
          OR pg_get_expr(i.indpred, i.indrelid)
             = '(' || quote_ident(lead.attname) || ' IS NOT NULL)'
      )
)
ORDER BY 1
"""


def test_every_key_to_a_run_is_indexed(db_session: Session) -> None:
    assert db_session.execute(text(UNINDEXED)).scalars().all() == []
