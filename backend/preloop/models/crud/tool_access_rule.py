"""CRUD operations for ToolAccessRule model."""

from typing import Any, Dict, List, Optional, Sequence
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.future import select
from sqlalchemy.orm import Session

from ..models.tool_access_rule import ToolAccessRule
from ..models.tool_configuration import ToolConfiguration
from .base import CRUDBase


class CRUDToolAccessRule(CRUDBase[ToolAccessRule]):
    """CRUD operations for ToolAccessRule model."""

    def __init__(self):
        """Initialize with the ToolAccessRule model."""
        super().__init__(model=ToolAccessRule)

    def get(
        self,
        db: Session,
        id: Any,
        *,
        account_id: Optional[str] = None,
        for_update: bool = False,
    ) -> Optional[ToolAccessRule]:
        """Retrieve an access rule by its ID.

        Args:
            db: The database session.
            id: The ID of the access rule to retrieve.
            account_id: The ID of the account (required for security).
            for_update: Lock and refresh the row in the current transaction.

        Returns:
            The access rule object if found, otherwise None.
        """
        query = db.query(self.model).filter(self.model.id == id)
        if account_id:
            query = query.filter(self.model.account_id == account_id)
        if for_update:
            query = query.populate_existing().with_for_update()
        return query.first()

    def get_multi_by_config(
        self,
        db: Session,
        *,
        config_id: str,
        account_id: str,
        enabled_only: bool = False,
    ) -> List[ToolAccessRule]:
        """Retrieve all access rules for a tool configuration, ordered by priority.

        Args:
            db: The database session.
            config_id: The ID of the tool configuration.
            account_id: The ID of the account.
            enabled_only: If True, only return enabled rules.

        Returns:
            List of access rules ordered by priority (ascending).
        """
        query = db.query(self.model).filter(
            self.model.tool_configuration_id == config_id,
            self.model.account_id == account_id,
        )
        if enabled_only:
            query = query.filter(self.model.is_enabled.is_(True))
        return query.order_by(self.model.priority.asc(), self.model.id).all()

    def find_active_duplicate(
        self,
        db: Session,
        *,
        config_id: str,
        account_id: str,
        action: str,
        condition_expression: str | None,
        approval_workflow_id: str | UUID | None,
        exclude_rule_id: UUID | None = None,
    ) -> UUID | None:
        """Find an active rule with the same condition, action and workflow."""
        query = db.query(self.model.id).filter(
            self.model.tool_configuration_id == config_id,
            self.model.account_id == account_id,
            self.model.is_enabled.is_(True),
            self.model.action == action,
            func.coalesce(self.model.condition_expression, "")
            == (condition_expression or ""),
            self.model.approval_workflow_id.is_not_distinct_from(approval_workflow_id),
        )
        if exclude_rule_id is not None:
            query = query.filter(self.model.id != exclude_rule_id)
        return query.order_by(self.model.priority, self.model.id).limit(1).scalar()

    def approval_config_ids(self, db: Session, *, account_id: str) -> set[UUID]:
        """Return configurations with an enabled approval rule in one read."""
        return set(
            db.scalars(
                select(self.model.tool_configuration_id).where(
                    self.model.account_id == account_id,
                    self.model.is_enabled.is_(True),
                    self.model.action == "require_approval",
                )
            )
        )

    def has_approval_path(
        self,
        db: Session,
        *,
        config_ids: Sequence[str],
        account_id: str,
        has_default_workflow: bool,
    ) -> bool:
        """Check enabled rules for an explicit or account-default approval path.

        Args:
            db: The database session.
            config_ids: Tool configurations eligible for this discovery request.
            account_id: Account owning the rules.
            has_default_workflow: Whether a rule can fall back to account approval.

        Returns:
            Whether any eligible rule can require an approval workflow.
        """
        if not config_ids:
            return False
        query = db.query(self.model.id).filter(
            self.model.tool_configuration_id.in_(config_ids),
            self.model.account_id == account_id,
            self.model.is_enabled.is_(True),
        )
        if not has_default_workflow:
            query = query.filter(self.model.approval_workflow_id.is_not(None))
        return query.first() is not None

    def get_first_by_config(
        self,
        db: Session,
        *,
        config_id: str,
        account_id: str,
        action: Optional[str] = None,
    ) -> Optional[ToolAccessRule]:
        """Retrieve the first (highest-priority) access rule for a tool configuration.

        Args:
            db: The database session.
            config_id: The ID of the tool configuration.
            account_id: The ID of the account.
            action: Optional action filter (e.g., 'require_approval').

        Returns:
            The first matching access rule, or None.
        """
        query = db.query(self.model).filter(
            self.model.tool_configuration_id == config_id,
            self.model.account_id == account_id,
        )
        if action:
            query = query.filter(self.model.action == action)
        return query.order_by(self.model.priority.asc(), self.model.id).first()

    def get_multi_by_account(
        self,
        db: Session,
        *,
        account_id: str,
    ) -> List[ToolAccessRule]:
        """Retrieve all access rules for an account, ordered by priority.

        Args:
            db: The database session.
            account_id: The ID of the account.

        Returns:
            List of access rules for the account ordered by priority.
        """
        return (
            db.query(self.model)
            .filter(self.model.account_id == account_id)
            .order_by(self.model.priority.asc(), self.model.id)
            .all()
        )

    def stage_starter_rules(
        self,
        db: Session,
        *,
        config_id: Any,
        account_id: str,
        rules: list[dict[str, Any]],
        previous_conditions: dict[str, str] | None = None,
    ) -> tuple[int, int]:
        """Stage new or rebound approval rules and return both counts."""
        existing = self.get_multi_by_config(
            db, config_id=str(config_id), account_id=account_id
        )
        matches = {}
        for row in existing:
            matches.setdefault((row.condition_expression, row.action), row)
        missing = []
        updated = 0
        for rule in rules:
            row = matches.get((rule["condition_expression"], rule["action"]))
            if row is None and previous_conditions:
                # Upgrade only the original starter rule on explicit reinstall.
                previous = previous_conditions.get(rule["condition_expression"])
                legacy = matches.get((previous, rule["action"])) if previous else None
                if (
                    legacy is not None
                    and legacy.description == rule["description"]
                    and legacy.condition_type == rule["condition_type"]
                ):
                    row = legacy
            if row is None:
                missing.append(rule)
            elif (
                row.condition_expression != rule["condition_expression"]
                or row.approval_workflow_id != rule["approval_workflow_id"]
                or not row.is_enabled
            ):
                row.condition_expression = rule["condition_expression"]
                row.approval_workflow_id = rule["approval_workflow_id"]
                row.is_enabled = True
                updated += 1
        if not missing:
            db.flush()
            return 0, updated
        priority = next(
            (row.priority for row in existing if row.action == "allow"),
            max((row.priority for row in existing), default=-1) + 1,
        )
        for row in existing:
            if row.priority >= priority:
                row.priority += len(missing)
        for offset, rule in enumerate(missing):
            db.add(
                self.model(
                    **rule,
                    account_id=account_id,
                    tool_configuration_id=config_id,
                    priority=priority + offset,
                )
            )
        db.flush()
        return len(missing), updated

    def reorder(
        self,
        db: Session,
        *,
        config_id: UUID,
        account_id: UUID,
        previous: list[UUID],
        ordered: list[UUID],
    ) -> None:
        """Save the reviewed permutation under the caller's configuration lock.

        Raises:
            ValueError: The reviewed order is stale or the new order is incomplete.
        """
        rules = self.get_multi_by_config(
            db, config_id=str(config_id), account_id=str(account_id)
        )
        if [rule.id for rule in rules] != previous:
            raise ValueError(
                "The order changed. Review the current rules and try again."
            )
        if len(ordered) != len(previous) or set(ordered) != set(previous):
            raise ValueError("The new order must include each rule exactly once.")
        ranks = {rule_id: index for index, rule_id in enumerate(ordered)}
        for rule in rules:
            rule.priority = ranks[rule.id]
        db.commit()

    def reserve_before_approval_rule(
        self,
        db: Session,
        *,
        config_id: str,
        account_id: str,
        before_id: str,
        expected_action: str,
    ) -> int:
        """Reserve a position in the caller's locked configuration transaction.

        Args:
            db: Session used to insert the new rule before committing.
            config_id: Locked tool configuration.
            account_id: Account that owns the configuration.
            before_id: Rule that prompted the approval.
            expected_action: Its action when the editor opened.

        Returns:
            Priority for the new rule, preserving existing evaluation order.

        Raises:
            ValueError: The prompting rule is no longer an active approval rule.
        """
        rules = (
            db.query(self.model)
            .filter_by(tool_configuration_id=config_id, account_id=account_id)
            .order_by(self.model.priority, self.model.id)
            .populate_existing()
            .with_for_update()
            .all()
        )
        index = next(
            (
                i
                for i, rule in enumerate(rules)
                if str(rule.id) == before_id
                and rule.action == expected_action
                and rule.is_enabled
            ),
            None,
        )
        if index is None:
            raise ValueError("The original approval rule has changed.")
        for position, rule in enumerate(rules):
            rule.priority = position if position < index else position + 1
        return index

    def stage_blanket_removal(
        self,
        db: Session,
        *,
        config: ToolConfiguration,
        rule_id: UUID,
        expected_action: str,
    ) -> None:
        """Lock and remove one confirmed rule in the preset transaction.

        Args:
            db: Session holding the configuration lock.
            config: Account and executor that own the rule.
            rule_id: Identifier shown in the confirmation.
            expected_action: Reviewed every-call outcome.

        Raises:
            ValueError: The rule changed since review.
        """
        row = self.get(
            db, id=rule_id, account_id=str(config.account_id), for_update=True
        )
        if (
            row is None
            or row.tool_configuration_id != config.id
            or not row.is_enabled
            or row.action != expected_action
            or (row.condition_expression or "").strip() not in {"", "true"}
        ):
            raise ValueError("The every-call rule changed. Review the preset again.")
        db.delete(row)

    def stage_every_call_action(
        self,
        db: Session,
        *,
        rule: ToolAccessRule,
        expected_id: UUID,
        expected_action: str,
        action: str,
        workflow_id: Optional[UUID],
    ) -> Optional[str]:
        """Stage a reviewed action change inside the parent's batch transaction."""
        if rule.id != expected_id:
            return None
        current = self.get(
            db, id=expected_id, account_id=str(rule.account_id), for_update=True
        )
        if (
            current is None
            or not current.is_enabled
            or (current.condition_expression or "").strip() not in {"", "true"}
            or current.action != expected_action
        ):
            return None
        if current.action == action:
            return "exists"
        current.action = action
        # The text described the old action. It must not explain the new one.
        current.description = None
        current.approval_workflow_id = (
            workflow_id if action == "require_approval" else None
        )
        return "updated"

    def restore_every_call_rule(
        self,
        db: Session,
        *,
        config: ToolConfiguration,
        rule_id: UUID,
        expected_action: str,
        previous: dict[str, Any] | None,
    ) -> bool:
        """Put a tool's only rule back as it was, or remove it if it was new.

        Args:
            db: Session holding the server and configuration locks.
            config: Configuration the rule belongs to.
            rule_id: The rule that was changed.
            expected_action: The action it was changed to.
            previous: Its former action, route and description, or None when
                the tool had no rule.

        Returns:
            False, with nothing changed, when somebody edited it since.
        """
        rows = list(
            db.scalars(
                select(self.model)
                .where(
                    self.model.tool_configuration_id == config.id,
                    self.model.account_id == config.account_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(rows) != 1 or rows[0].id != rule_id:
            return False
        rule = rows[0]
        if (
            not rule.is_enabled
            or (rule.condition_expression or "").strip() not in {"", "true"}
            or rule.action != expected_action
            or rule.description
        ):
            return False
        if previous is None:
            db.delete(rule)
        else:
            for field, value in previous.items():
                setattr(rule, field, value)
        db.commit()
        return True

    def save_batch(self, db: Session, *, rules: list[dict[str, Any]]) -> None:
        """Commit staged configurations and their new rules as one batch."""
        if rules:
            db.execute(self.model.__table__.insert(), rules)
        db.commit()

    def create(self, db: Session, *, obj_in: Dict[str, Any]) -> ToolAccessRule:
        """Create a new access rule.

        Args:
            db: The database session.
            obj_in: Dictionary with the rule data.

        Returns:
            The created access rule object.
        """
        db_obj = self.model(**obj_in)
        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def update(
        self, db: Session, *, db_obj: ToolAccessRule, obj_in: Dict[str, Any]
    ) -> ToolAccessRule:
        """Update an existing access rule.

        Args:
            db: The database session.
            db_obj: The existing access rule to update.
            obj_in: Dictionary with the update data.

        Returns:
            The updated access rule object.
        """
        for field, value in obj_in.items():
            if hasattr(db_obj, field):
                setattr(db_obj, field, value)
        db.add(db_obj)
        db.commit()
        db.refresh(db_obj)
        return db_obj

    def remove(
        self, db: Session, *, id: str, account_id: str
    ) -> Optional[ToolAccessRule]:
        """Remove an access rule by its ID.

        Args:
            db: The database session.
            id: The ID of the access rule to remove.
            account_id: The ID of the account (required for security).

        Returns:
            The removed access rule if found, otherwise None.
        """
        db_obj = (
            db.query(self.model)
            .filter(
                self.model.id == id,
                self.model.account_id == account_id,
            )
            .first()
        )
        if db_obj:
            db.delete(db_obj)
            db.commit()
        return db_obj

    def remove_by_config(self, db: Session, *, config_id: str, account_id: str) -> int:
        """Remove all access rules for a tool configuration.

        Args:
            db: The database session.
            config_id: The ID of the tool configuration.
            account_id: The ID of the account.

        Returns:
            The number of deleted rules.
        """
        count = (
            db.query(self.model)
            .filter(
                self.model.tool_configuration_id == config_id,
                self.model.account_id == account_id,
            )
            .delete(synchronize_session="fetch")
        )
        db.commit()
        return count


def list_native_require_approval_tool_names(
    db: Session,
    *,
    account_id: Any,
    tool_source: str = "agent",
    actions: tuple[str, ...] = ("require_approval",),
) -> List[str]:
    """Native tools with an enabled require-approval rule.

    Includes agent-pinned configurations: the permission path resolves a
    native config by name and source without an agent filter. Conditions
    are not evaluated: the caller uses this to refuse an executor that cannot
    evaluate any of them.

    Args:
        db: Database session.
        account_id: Account id.
        tool_source: Native tool source (``agent``).
        actions: Rule actions to look for; ``deny`` too when the caller needs
            every rule a native hook enforces.

    Returns:
        Sorted distinct tool names.
    """
    from ..models.tool_configuration import ToolConfiguration

    rows = (
        db.query(ToolConfiguration.tool_name)
        .join(
            ToolAccessRule,
            ToolAccessRule.tool_configuration_id == ToolConfiguration.id,
        )
        .filter(
            ToolConfiguration.account_id == account_id,
            ToolConfiguration.tool_source == tool_source,
            ToolConfiguration.is_enabled.is_(True),
            ToolAccessRule.account_id == account_id,
            ToolAccessRule.is_enabled.is_(True),
            ToolAccessRule.action.in_(actions),
        )
        .distinct()
        .all()
    )
    return sorted(str(row[0]) for row in rows)


async def get_multi_by_config_async(
    db: Session,
    *,
    config_id: str,
    account_id: str,
    enabled_only: bool = False,
) -> List[ToolAccessRule]:
    """Async: Retrieve all access rules for a tool configuration, ordered by priority."""
    query = select(ToolAccessRule).where(
        ToolAccessRule.tool_configuration_id == config_id,
        ToolAccessRule.account_id == account_id,
    )
    if enabled_only:
        query = query.where(ToolAccessRule.is_enabled.is_(True))

    result = await db.execute(
        query.order_by(ToolAccessRule.priority.asc(), ToolAccessRule.id)
    )
    return result.scalars().all()
