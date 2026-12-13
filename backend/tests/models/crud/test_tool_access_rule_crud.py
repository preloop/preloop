"""Tests for ToolAccessRule CRUD operations."""

import uuid
from typing import Any, Callable

import pytest

from preloop.models import models

from sqlalchemy.orm import Session

from preloop.models.crud import crud_tool_access_rule
from preloop.models.models.tool_configuration import ToolConfiguration
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate
from preloop.models.crud import crud_approval_workflow


class TestToolAccessRuleCRUD:
    """Test CRUD operations for ToolAccessRule."""

    def _create_tool_config(
        self, db_session: Session, account_id: uuid.UUID, tool_name: str = "test_tool"
    ) -> ToolConfiguration:
        """Create a tool configuration for testing."""
        crud_approval_workflow.create(
            db_session,
            obj_in=ApprovalWorkflowCreate(name="Test Workflow", approval_type="manual"),
            account_id=str(account_id),
        )
        db_session.flush()

        tool_config = ToolConfiguration(
            tool_name=tool_name,
            tool_source="builtin",
            account_id=account_id,
        )
        db_session.add(tool_config)
        db_session.flush()
        return tool_config

    def test_reserve_position_validates_order_and_anchor(
        self, db_session: Session, create_account: Callable[..., models.Account]
    ) -> None:
        """A draft moves atomically, and stale snapshots leave priorities intact."""
        account = create_account()
        config = self._create_tool_config(db_session, account.id)
        first, second = [
            crud_tool_access_rule.create(
                db_session,
                obj_in={
                    "account_id": account.id,
                    "tool_configuration_id": config.id,
                    "action": action,
                    "priority": index,
                },
            )
            for index, action in enumerate(("deny", "require_approval"))
        ]
        scope = {"config_id": str(config.id), "account_id": str(account.id)}
        with pytest.raises(ValueError, match="order changed"):
            crud_tool_access_rule.reserve_position(
                db_session, **scope, expected_ids=[second.id, first.id], index=0
            )
        with pytest.raises(ValueError, match="approval rule has changed"):
            crud_tool_access_rule.reserve_position(
                db_session,
                **scope,
                expected_ids=[first.id, second.id],
                index=0,
                before_id=second.id,
                before_action="require_approval",
            )
        assert (first.priority, second.priority) == (0, 1)
        result = crud_tool_access_rule.reserve_position(
            db_session,
            **scope,
            expected_ids=[first.id, second.id],
            index=1,
            before_id=second.id,
            before_action="require_approval",
        )
        assert result == 1
        assert (first.priority, second.priority) == (0, 2)

    def test_create_and_get(self, db_session: Session, create_account):
        """Test creating an access rule and retrieving by ID."""
        account = create_account()
        tool_config = self._create_tool_config(db_session, account.id)

        obj_in = {
            "account_id": account.id,
            "tool_configuration_id": tool_config.id,
            "action": "require_approval",
            "priority": 0,
            "condition_type": "simple",
            "is_enabled": True,
        }
        rule = crud_tool_access_rule.create(db_session, obj_in=obj_in)
        db_session.flush()

        assert rule.id is not None
        assert rule.account_id == account.id
        assert rule.action == "require_approval"
        assert rule.priority == 0

        found = crud_tool_access_rule.get(
            db_session, id=rule.id, account_id=str(account.id)
        )
        assert found is not None
        assert found.id == rule.id

    def test_get_with_wrong_account_returns_none(
        self, db_session: Session, create_account
    ):
        """Test get with wrong account_id returns None."""
        account = create_account()
        tool_config = self._create_tool_config(db_session, account.id)

        obj_in = {
            "account_id": account.id,
            "tool_configuration_id": tool_config.id,
            "action": "allow",
            "priority": 0,
            "condition_type": "simple",
        }
        rule = crud_tool_access_rule.create(db_session, obj_in=obj_in)
        db_session.flush()

        found = crud_tool_access_rule.get(
            db_session, id=rule.id, account_id=str(uuid.uuid4())
        )
        assert found is None

    def test_get_multi_by_config(self, db_session: Session, create_account):
        """Test retrieving rules by tool configuration."""
        account = create_account()
        tool_config = self._create_tool_config(db_session, account.id)

        for i in range(3):
            crud_tool_access_rule.create(
                db_session,
                obj_in={
                    "account_id": account.id,
                    "tool_configuration_id": tool_config.id,
                    "action": "allow",
                    "priority": i,
                    "condition_type": "simple",
                },
            )
        db_session.flush()

        rules = crud_tool_access_rule.get_multi_by_config(
            db_session,
            config_id=str(tool_config.id),
            account_id=str(account.id),
        )
        assert len(rules) == 3
        assert rules[0].priority <= rules[1].priority <= rules[2].priority

    def test_get_multi_by_config_enabled_only(
        self, db_session: Session, create_account
    ):
        """Test get_multi_by_config with enabled_only filter."""
        account = create_account()
        tool_config = self._create_tool_config(db_session, account.id)

        crud_tool_access_rule.create(
            db_session,
            obj_in={
                "account_id": account.id,
                "tool_configuration_id": tool_config.id,
                "action": "allow",
                "priority": 0,
                "condition_type": "simple",
                "is_enabled": True,
            },
        )
        crud_tool_access_rule.create(
            db_session,
            obj_in={
                "account_id": account.id,
                "tool_configuration_id": tool_config.id,
                "action": "deny",
                "priority": 1,
                "condition_type": "simple",
                "is_enabled": False,
            },
        )
        db_session.flush()

        rules = crud_tool_access_rule.get_multi_by_config(
            db_session,
            config_id=str(tool_config.id),
            account_id=str(account.id),
            enabled_only=True,
        )
        assert len(rules) == 1
        assert rules[0].action == "allow"

    def test_get_first_by_config(self, db_session: Session, create_account):
        """Test get_first_by_config returns highest-priority rule."""
        account = create_account()
        tool_config = self._create_tool_config(db_session, account.id)

        crud_tool_access_rule.create(
            db_session,
            obj_in={
                "account_id": account.id,
                "tool_configuration_id": tool_config.id,
                "action": "deny",
                "priority": 10,
                "condition_type": "simple",
            },
        )
        crud_tool_access_rule.create(
            db_session,
            obj_in={
                "account_id": account.id,
                "tool_configuration_id": tool_config.id,
                "action": "require_approval",
                "priority": 0,
                "condition_type": "simple",
            },
        )
        db_session.flush()

        first = crud_tool_access_rule.get_first_by_config(
            db_session,
            config_id=str(tool_config.id),
            account_id=str(account.id),
        )
        assert first is not None
        assert first.action == "require_approval"
        assert first.priority == 0

    def test_update(self, db_session: Session, create_account):
        """Test updating an access rule."""
        account = create_account()
        tool_config = self._create_tool_config(db_session, account.id)

        rule = crud_tool_access_rule.create(
            db_session,
            obj_in={
                "account_id": account.id,
                "tool_configuration_id": tool_config.id,
                "action": "allow",
                "priority": 0,
                "condition_type": "simple",
            },
        )
        db_session.flush()

        updated = crud_tool_access_rule.update(
            db_session,
            db_obj=rule,
            obj_in={"action": "deny", "description": "Updated rule"},
        )
        assert updated.action == "deny"
        assert updated.description == "Updated rule"

    def test_remove(self, db_session: Session, create_account):
        """Test removing an access rule."""
        account = create_account()
        tool_config = self._create_tool_config(db_session, account.id)

        rule = crud_tool_access_rule.create(
            db_session,
            obj_in={
                "account_id": account.id,
                "tool_configuration_id": tool_config.id,
                "action": "allow",
                "priority": 0,
                "condition_type": "simple",
            },
        )
        db_session.flush()
        rule_id = rule.id

        removed = crud_tool_access_rule.remove(
            db_session, id=str(rule_id), account_id=str(account.id)
        )
        assert removed is not None
        assert removed.id == rule_id

        found = crud_tool_access_rule.get(
            db_session, id=rule_id, account_id=str(account.id)
        )
        assert found is None

    def test_remove_by_config(self, db_session: Session, create_account):
        """Test remove_by_config deletes all rules for a config."""
        account = create_account()
        tool_config = self._create_tool_config(db_session, account.id)

        for i in range(3):
            crud_tool_access_rule.create(
                db_session,
                obj_in={
                    "account_id": account.id,
                    "tool_configuration_id": tool_config.id,
                    "action": "allow",
                    "priority": i,
                    "condition_type": "simple",
                },
            )
        db_session.flush()

        count = crud_tool_access_rule.remove_by_config(
            db_session,
            config_id=str(tool_config.id),
            account_id=str(account.id),
        )
        assert count == 3

        rules = crud_tool_access_rule.get_multi_by_config(
            db_session,
            config_id=str(tool_config.id),
            account_id=str(account.id),
        )
        assert len(rules) == 0


@pytest.mark.parametrize(
    "enabled,explicit_workflow,default_workflow,matching_account,matching_config,expected",
    [
        (True, True, False, True, True, True),
        (True, False, True, True, True, True),
        (True, False, False, True, True, False),
        (False, True, True, True, True, False),
        (True, True, True, False, True, False),
        (True, True, True, True, False, False),
    ],
)
def test_has_approval_path_scope(
    db_session: Session,
    create_account: Callable[..., Any],
    enabled: bool,
    explicit_workflow: bool,
    default_workflow: bool,
    matching_account: bool,
    matching_config: bool,
    expected: bool,
) -> None:
    """Only enabled scoped rules with an explicit or fallback workflow qualify."""
    account = create_account()
    workflow = crud_approval_workflow.create(
        db_session,
        obj_in=ApprovalWorkflowCreate(name="Example approval", approval_type="manual"),
        account_id=str(account.id),
    )
    config = models.ToolConfiguration(
        tool_name="get_issue",
        tool_source="builtin",
        account_id=account.id,
    )
    db_session.add(config)
    db_session.flush()
    crud_tool_access_rule.create(
        db_session,
        obj_in={
            "account_id": account.id,
            "tool_configuration_id": config.id,
            "action": "allow",
            "priority": 0,
            "condition_type": "simple",
            "is_enabled": enabled,
            "approval_workflow_id": workflow.id if explicit_workflow else None,
        },
    )
    assert (
        crud_tool_access_rule.has_approval_path(
            db_session,
            config_ids=[str(config.id) if matching_config else str(uuid.uuid4())],
            account_id=str(account.id) if matching_account else str(uuid.uuid4()),
            has_default_workflow=default_workflow,
        )
        is expected
    )
    assert not crud_tool_access_rule.has_approval_path(
        db_session,
        config_ids=[],
        account_id=str(account.id),
        has_default_workflow=default_workflow,
    )
