"""Upgrade and downgrade only the former generated timeout."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_approval_workflow,
    crud_audit_log,
    crud_policy_snapshot,
)


def test_move_inherited_windows(db_session: Session, test_user: models.User) -> None:
    """An explicit change before or after migration survives the round trip."""
    routes = {
        name: crud_approval_workflow.create(
            db_session,
            account_id=str(test_user.account_id),
            obj_in={
                "name": name,
                "approval_type": "standard",
                "timeout_seconds": value,
            },
        )
        for name, value in {
            "Default": 300,
            "Edited": 300,
            "Legacy": 300,
            "Legacy policy": 300,
            "Policy": 300,
            "Other": 600,
            "Inherited": None,
            "Changed later": 300,
        }.items()
    }
    for kind, details in (
        (
            "approval_workflow",
            {
                "action": "updated",
                "old_value": {"id": str(routes["Legacy"].id), "name": "Legacy"},
                "new_value": {"id": str(routes["Legacy"].id), "name": "Legacy"},
            },
        ),
        (
            "policy",
            {"new_value": {"objects": {"approval_workflows": ["Legacy policy"]}}},
        ),
    ):
        crud_audit_log.log_action(
            db_session,
            account_id=test_user.account_id,
            user_id=test_user.id,
            action="configuration_change",
            resource_type="configuration",
            resource_id=kind,
            status="success",
            details=details,
        )
    for version, value in enumerate((600, 300), start=1):
        crud_policy_snapshot.create(
            db_session,
            obj_in={
                "account_id": test_user.account_id,
                "version_number": version,
                "created_by_user_id": test_user.id,
                "snapshot_data": {
                    "approval_workflows": [
                        {"name": "Edited", "timeout_seconds": value},
                        {"name": "Policy", "timeout_seconds": 300},
                    ]
                },
            },
            commit=False,
        )
    db_session.flush()
    path = (
        Path(__file__).parents[2]
        / "preloop/models/alembic/versions/20270319_answer_windows.py"
    )
    spec = importlib.util.spec_from_file_location("answer_windows", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with Operations.context(MigrationContext.configure(db_session.connection())):
        migration.upgrade()
        db_session.expire_all()
        assert routes["Default"].timeout_seconds is None
        assert routes["Edited"].timeout_seconds == 300
        assert routes["Legacy"].timeout_seconds is None
        assert routes["Legacy policy"].timeout_seconds is None
        assert routes["Policy"].timeout_seconds is None
        assert routes["Other"].timeout_seconds == 600
        assert routes["Changed later"].timeout_seconds is None
        routes["Changed later"].timeout_seconds = 900
        db_session.flush()
        migration.downgrade()
        db_session.expire_all()
        assert routes["Default"].timeout_seconds == 300
        assert routes["Edited"].timeout_seconds == 300
        assert routes["Policy"].timeout_seconds == 300
        assert routes["Legacy"].timeout_seconds == 300
        assert routes["Inherited"].timeout_seconds is None
        assert routes["Changed later"].timeout_seconds == 900
