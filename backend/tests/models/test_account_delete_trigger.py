"""The CI subscription trigger after ``20270120_account_delete_fks``.

Attribution of a CI-bound subscription stays immutable; the one change it now
allows is the ``SET NULL`` of ``created_by_user_id`` once that user is gone.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema

_VERSIONS = Path(__file__).parents[2] / "preloop/models/alembic/versions"


def _migration() -> object:
    spec = importlib.util.spec_from_file_location(
        "account_delete_fks", _VERSIONS / "20270120_account_delete_fks.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def bound_endpoint(db_session: Session) -> sa.Connection:
    """A disposable schema with the new trigger and one CI-bound endpoint."""
    migration = _migration()
    connection = db_session.connection()
    savepoint = connection.begin_nested()
    schema = f"account_delete_trigger_{uuid4().hex}"
    connection.execute(CreateSchema(schema))
    connection.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))
    connection.execute(sa.text('CREATE TABLE "user" (id uuid PRIMARY KEY)'))
    connection.execute(
        sa.text(
            "CREATE TABLE webhook_endpoint (id uuid PRIMARY KEY, account_id uuid, "
            "event_types jsonb, source text, approval_workflow_id uuid, "
            'created_by_user_id uuid REFERENCES "user" (id) ON DELETE SET NULL, '
            "ci_principal_id uuid, initiating_ci_key_id uuid, "
            "ci_subscription_binding jsonb)"
        )
    )
    connection.execute(
        sa.text(
            migration._TRIGGER_FUNCTION % migration._CREATOR_GONE  # type: ignore[attr-defined]
        )
    )
    connection.execute(
        sa.text(
            "CREATE TRIGGER protect_ci_subscription_binding BEFORE UPDATE ON "
            "webhook_endpoint FOR EACH ROW EXECUTE FUNCTION "
            "protect_ci_subscription_binding()"
        )
    )
    connection.execute(sa.text('INSERT INTO "user" VALUES (:u)'), {"u": USER})
    connection.execute(
        sa.text(
            "INSERT INTO webhook_endpoint (id, account_id, event_types, source, "
            "approval_workflow_id, created_by_user_id, ci_principal_id, "
            "ci_subscription_binding) VALUES (:e, :a, '[]', 'github', :w, :u, "
            ":p, '{}')"
        ),
        {"e": ENDPOINT, "a": uuid4(), "w": uuid4(), "u": USER, "p": uuid4()},
    )
    yield connection
    savepoint.rollback()


USER = uuid4()
ENDPOINT = uuid4()


def _refused(connection: sa.Connection, assignment: str) -> None:
    with connection.begin_nested() as attempt:
        with pytest.raises(sa.exc.DBAPIError, match="attribution is immutable"):
            connection.execute(
                sa.text(f"UPDATE webhook_endpoint SET {assignment} WHERE id = :e"),
                {"e": ENDPOINT},
            )
        attempt.rollback()


def test_creator_cannot_be_cleared_while_the_user_exists(
    bound_endpoint: sa.Connection,
) -> None:
    _refused(bound_endpoint, "created_by_user_id = NULL")
    _refused(bound_endpoint, "created_by_user_id = gen_random_uuid()")


@pytest.mark.parametrize(
    "assignment",
    [
        "account_id = gen_random_uuid()",
        "event_types = '[\"push\"]'",
        "source = 'gitlab'",
        "approval_workflow_id = gen_random_uuid()",
        "ci_principal_id = gen_random_uuid()",
        "ci_subscription_binding = '{\"changed\": true}'",
    ],
)
def test_other_attribution_stays_immutable(
    bound_endpoint: sa.Connection, assignment: str
) -> None:
    _refused(bound_endpoint, assignment)


def test_deleting_the_creator_nulls_the_reference(
    bound_endpoint: sa.Connection,
) -> None:
    bound_endpoint.execute(sa.text('DELETE FROM "user" WHERE id = :u'), {"u": USER})
    creator = bound_endpoint.execute(
        sa.text("SELECT created_by_user_id FROM webhook_endpoint WHERE id = :e"),
        {"e": ENDPOINT},
    ).scalar_one()
    assert creator is None
