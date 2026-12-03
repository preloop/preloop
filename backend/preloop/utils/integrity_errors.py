"""Catalog details of a database integrity error, safe to log and return."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from sqlalchemy.exc import IntegrityError

#: SQLSTATE of a foreign key violation.
FOREIGN_KEY_VIOLATION = "23503"


@dataclass(frozen=True)
class IntegrityDiagnostics:
    """What an integrity error names, without the statement or row values.

    Attributes:
        sqlstate: The five character SQLSTATE, for example ``23503``.
        constraint: The violated constraint's name.
        table: The table the server reports: for a foreign key violation on
            delete, the table whose rows still refer to the deleted row.
    """

    sqlstate: Optional[str]
    constraint: Optional[str]
    table: Optional[str]


def integrity_error_diagnostics(exc: IntegrityError) -> IntegrityDiagnostics:
    """Read the SQLSTATE, constraint and table from a driver error.

    Args:
        exc: The SQLAlchemy error wrapping the driver's exception.

    Returns:
        The names the server reported; each is ``None`` when the driver does
        not expose it.
    """
    orig = getattr(exc, "orig", None)
    # psycopg reports names on ``orig.diag``. SQLAlchemy's asyncpg adapter
    # raises its own error ``from`` the asyncpg one, which carries the names.
    diag = getattr(orig, "diag", None)
    raw = getattr(orig, "__cause__", None) or orig
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return IntegrityDiagnostics(
        sqlstate=sqlstate or getattr(raw, "sqlstate", None),
        constraint=getattr(diag, "constraint_name", None)
        or getattr(raw, "constraint_name", None),
        table=getattr(diag, "table_name", None) or getattr(raw, "table_name", None),
    )
