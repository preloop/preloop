"""Local statement budgets for independent console requests."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from .audit_chain import postgres_sqlstate


@contextmanager
def bounded(db: Session, milliseconds: int = 2000) -> Iterator[None]:
    """Cancel slow statements without poisoning the caller's transaction.

    Args:
        db: Request session.
        milliseconds: Maximum duration of each statement.

    Raises:
        TimeoutError: PostgreSQL cancelled a statement.
    """
    try:
        with db.begin_nested():
            previous = db.scalar(select(func.current_setting("statement_timeout")))
            db.scalar(
                select(func.set_config("statement_timeout", f"{milliseconds}ms", True))
            )
            yield
            db.scalar(select(func.set_config("statement_timeout", previous, True)))
    except OperationalError as exc:
        if postgres_sqlstate(exc) != "57014":
            raise
        raise TimeoutError("Console read timed out") from exc


@contextmanager
def report_memory(db: Session) -> Iterator[None]:
    """Allow the session references and report rows to sort in memory.

    Args:
        db: Request session. Restore its previous setting on success. A
            database failure rolls back the transaction-local setting.
    """
    previous = db.scalar(select(func.current_setting("work_mem")))
    db.scalar(select(func.set_config("work_mem", "16MB", True)))
    yield
    db.scalar(select(func.set_config("work_mem", previous, True)))
