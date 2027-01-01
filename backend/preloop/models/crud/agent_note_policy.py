"""Provision editable note rules and caller-bound human approval workflows."""

import logging
from typing import Any
from uuid import UUID, NAMESPACE_URL, uuid5

from sqlalchemy import and_, func, select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.models import models

LEGACY_SEED_KEY = "send_note_lineage_policy_v1"
SEED_KEY = "send_note_lineage_policy_v2"
_LEGACY_ALLOW = 'args.note_target_relation in ["descendant", "self"]'
_ALLOW = 'args.note_target_relation in ["descendant", "self", "parent"]'
_LEGACY_ALLOW_DESCRIPTION = "Allow notes to this run and the workers it started"
_ALLOW_DESCRIPTION = (
    "Allow notes to this run, its supervised workers, and its verified supervisor"
)
_APPROVAL_DESCRIPTION = (
    "Ask the sender's human before contacting another run they can control"
)
_DENY_DESCRIPTION = "Deny notes to runs the sender's human cannot control"
#: The texts of the rules every account starts with, unedited.
SEEDED_DESCRIPTIONS = (
    _LEGACY_ALLOW_DESCRIPTION,
    _ALLOW_DESCRIPTION,
    _APPROVAL_DESCRIPTION,
    _DENY_DESCRIPTION,
)

CALLER_APPROVER = "note_caller"
logger = logging.getLogger(__name__)


def _note_config(db: Session, account_id: Any) -> models.ToolConfiguration | None:
    """Read the seed marker, refreshing a row cached before the account lock."""
    return (
        db.query(models.ToolConfiguration)
        .filter_by(
            account_id=account_id,
            tool_name="send_note",
            tool_source="builtin",
            managed_agent_id=None,
        )
        .populate_existing()
        .first()
    )


def _approval_expression(allowed_relations: str) -> str:
    return f"!({allowed_relations}) && args.caller_user_can_steer_target"


def _upgrade_note_policy(config: models.ToolConfiguration) -> None:
    """Upgrade untouched defaults while preserving custom rules and edits."""
    for rule in config.access_rules:
        if rule.condition_type != "cel":
            continue
        if (
            rule.action == "allow"
            and rule.condition_expression == _LEGACY_ALLOW
            and rule.description == _LEGACY_ALLOW_DESCRIPTION
        ):
            rule.condition_expression = _ALLOW
            rule.description = _ALLOW_DESCRIPTION
        if (
            rule.action == "require_approval"
            and rule.condition_expression == _approval_expression(_LEGACY_ALLOW)
            and rule.description == _APPROVAL_DESCRIPTION
        ):
            rule.condition_expression = _approval_expression(_ALLOW)
    config.custom_config = {**(config.custom_config or {}), SEED_KEY: True}


def seed_note_policy(db: Session, *, account_id: Any) -> bool:
    """Seed once, preserving existing rules and subsequent user edits."""
    config = _note_config(db, account_id)
    if config is not None and (config.custom_config or {}).get(SEED_KEY):
        return False
    account = db.query(models.Account).filter_by(id=account_id).with_for_update().one()
    config = _note_config(db, account_id)
    if config is not None and (config.custom_config or {}).get(SEED_KEY):
        return False
    if config is not None and (config.custom_config or {}).get(LEGACY_SEED_KEY):
        _upgrade_note_policy(config)
        db.flush()
        return True
    if config is None:
        config = models.ToolConfiguration(
            account_id=account.id,
            tool_name="send_note",
            tool_source="builtin",
            is_enabled=False,
        )
        db.add(config)
        db.flush()
    workflow = (
        db.query(models.ApprovalWorkflow)
        .filter_by(
            account_id=account.id,
            name="Note sender approval",
        )
        .first()
    )
    if (
        workflow is None
        or (workflow.approval_config or {}).get("approver") != CALLER_APPROVER
    ):
        workflow = models.ApprovalWorkflow(
            account_id=account.id,
            name=(
                "Note sender approval"
                if workflow is None
                else f"Note sender approval {config.id}"
            ),
            description="Ask the human who owns the sending agent before contacting another run.",
            approval_type="standard",
            approval_mode="standard",
            approval_config={"approver": CALLER_APPROVER},
            async_approval_enabled=True,
            approvals_required=1,
        )
        db.add(workflow)
        db.flush()
    rules = [
        (
            "allow",
            _ALLOW,
            _ALLOW_DESCRIPTION,
            None,
        ),
        (
            "require_approval",
            _approval_expression(_ALLOW),
            _APPROVAL_DESCRIPTION,
            workflow.id,
        ),
        ("deny", "true", _DENY_DESCRIPTION, None),
    ]
    # Existing account rules keep their priority and continue to win.
    priority = max((r.priority for r in config.access_rules), default=0) + 1000
    for offset, (action, expression, description, workflow_id) in enumerate(rules):
        db.add(
            models.ToolAccessRule(
                account_id=account.id,
                tool_configuration_id=config.id,
                action=action,
                condition_type="cel",
                condition_expression=expression,
                description=description,
                priority=priority + offset,
                approval_workflow_id=workflow_id,
                is_enabled=True,
            )
        )
    config.custom_config = {**(config.custom_config or {}), SEED_KEY: True}
    db.flush()
    return True


def is_seeded_allow(expression: Any, description: Any) -> bool:
    """Whether an allow rule reads exactly as this module seeded it.

    Args:
        expression: The rule's condition.
        description: The rule's description.

    Returns:
        True for an unedited seeded allow rule.
    """
    return (expression, description) in (
        (_ALLOW, _ALLOW_DESCRIPTION),
        (_LEGACY_ALLOW, _LEGACY_ALLOW_DESCRIPTION),
    )


def seeded_rule() -> Any:
    """Match a tool rule exactly as this module seeded it.

    An edited rule no longer matches, so it reads as the account's own. The
    nullable columns are compared as empty text: the condition is always true
    or false, so its negation finds a rule without a description too.

    Returns:
        A condition on ``ToolAccessRule``.
    """
    rule, config = models.ToolAccessRule, models.ToolConfiguration
    signatures = [
        (action, expression, description)
        for allow, allowed in (
            (_ALLOW, _ALLOW_DESCRIPTION),
            (_LEGACY_ALLOW, _LEGACY_ALLOW_DESCRIPTION),
        )
        for action, expression, description in (
            ("allow", allow, allowed),
            ("require_approval", _approval_expression(allow), _APPROVAL_DESCRIPTION),
        )
    ] + [("deny", "true", _DENY_DESCRIPTION)]
    return and_(
        rule.is_enabled.is_(True),
        func.coalesce(rule.condition_type, "") == "cel",
        tuple_(
            rule.action,
            func.coalesce(rule.condition_expression, ""),
            func.coalesce(rule.description, ""),
        ).in_(signatures),
        rule.tool_configuration_id.in_(
            select(config.id).where(
                config.account_id == rule.account_id,
                config.tool_name == "send_note",
                config.tool_source == "builtin",
                config.managed_agent_id.is_(None),
            )
        ),
    )


def seed_all_note_policies(db: Session) -> int:
    """Backfill independently; failed accounts are logged and retried next boot."""
    account_ids = [row.id for row in db.query(models.Account.id).all()]
    count = 0
    for account_id in account_ids:
        try:
            seeded = seed_note_policy(db, account_id=account_id)
            db.commit()
            count += int(seeded)
        except SQLAlchemyError:
            db.rollback()
            logger.error("Failed to seed note policy for account %s", account_id)
    return count


def caller_approval_workflow(
    db: Session,
    *,
    account_id: Any,
    workflow_id: Any,
    user_id: Any,
) -> Any:
    """Bind a caller-template workflow to one human using an ordinary workflow row.

    Separate rows keep notification recipients and decision permissions identical
    without ever mutating a shared template during concurrent calls.
    """
    workflow = (
        db.query(models.ApprovalWorkflow)
        .filter_by(
            id=workflow_id,
            account_id=account_id,
        )
        .first()
    )
    if (
        workflow is None
        or (workflow.approval_config or {}).get("approver") != CALLER_APPROVER
    ):
        return workflow_id
    if not user_id:
        return None
    user = (
        db.query(models.User)
        .filter_by(id=UUID(str(user_id)), account_id=account_id, is_active=True)
        .first()
    )
    if user is None:
        return None
    # Serialize creation for this account and deterministic workflow identity.
    db.query(models.Account).filter_by(id=account_id).with_for_update().one()
    bound_id = uuid5(NAMESPACE_URL, f"preloop:note-approval:{workflow.id}:{user.id}")
    bound = (
        db.query(models.ApprovalWorkflow)
        .filter_by(id=bound_id, account_id=account_id)
        .first()
    )
    if bound is None:
        bound = models.ApprovalWorkflow(
            id=bound_id,
            account_id=account_id,
            name=f"Note sender approval {user.id}",
            description="Human approval for notes sent by this user's agents.",
            approval_type="standard",
            approval_mode="standard",
            approver_user_ids=[user.id],
            approver_team_ids=[],
            approvals_required=1,
            approval_config={"note_caller_user_id": str(user.id)},
            require_reason=workflow.require_reason,
            timeout_seconds=workflow.timeout_seconds,
            wake_after_approval=workflow.wake_after_approval,
            blocking_wait_seconds=workflow.blocking_wait_seconds,
            async_approval_enabled=workflow.async_approval_enabled,
        )
        db.add(bound)
        db.commit()
    else:
        changed = False
        for field in (
            "timeout_seconds",
            "wake_after_approval",
            "blocking_wait_seconds",
            "async_approval_enabled",
            "require_reason",
        ):
            value = getattr(workflow, field)
            if getattr(bound, field) != value:
                setattr(bound, field, value)
                changed = True
        if changed:
            db.commit()
    return bound.id
