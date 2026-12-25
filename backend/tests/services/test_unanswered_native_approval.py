"""An unanswered native-tool approval goes back to the agent that can ask.

Only on an account that never chose what silence means. Flows, headless runs
and every chosen timeout decision keep the denial.
"""

import importlib.util
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.orm import Session, sessionmaker

from preloop.models import models
from preloop.models.crud import crud_approval_workflow, crud_audit_log
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate
from preloop.services.approval_window import (
    HANDED_TO_AGENT_DETAIL,
    expiry_detail,
    handed_to_agent_on_expiry,
)
from tests.endpoints.test_agent_permission_check import (
    _issue_opencode_runtime_token,
    _post_permission_check,
)
from tests.services.test_agent_permission_service import (
    _HUMAN_ROUTE,
    _ask_without_workflow,
)

_CHOSEN = "preloop.services.agent_permission_service.timeout_decision_chosen_async"


async def _context(source: str, *, chosen: bool = False, **kwargs: Any) -> dict:
    kwargs = {
        "workflow": _HUMAN_ROUTE,
        "accepts_local_prompt": True,
        "hook_event_name": "PreToolUse",
        **kwargs,
    }
    with patch(_CHOSEN, AsyncMock(return_value=chosen)):
        _result, _db, create = await _ask_without_workflow(source, **kwargs)
    return create.await_args.kwargs["rule_context"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "kwargs"),
    [
        ("claude_code", {}),
        ("cursor", {"hook_event_name": "beforeShellExecution"}),
        ("cursor", {"hook_event_name": "beforeMCPExecution"}),
        ("codex_cli", {"hook_event_name": "PermissionRequest"}),
        (
            "claude_code",
            {
                "rule_outcome": (
                    "require_approval",
                    "Ask",
                    None,
                    {"source": "tool_access_rule", "rule_name": "Ask about shell"},
                )
            },
        ),
    ],
)
async def test_an_undecided_account_leaves_the_question_to_the_agent(
    source: str, kwargs: dict
) -> None:
    context = await _context(source, **kwargs)
    assert context["asked_locally_by"] == source
    assert handed_to_agent_on_expiry(context)
    assert expiry_detail(context, "Expired") == HANDED_TO_AGENT_DETAIL
    # The approval itself is unchanged: rules, memory and AI review still apply.
    assert context.get("approval_behavior") != "every_call"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source", "kwargs"),
    [
        ("claude_code", {"chosen": True}),
        ("claude_code", {"accepts_local_prompt": False}),
        ("claude_code", {"runs_in_flow": True}),
        ("claude_code", {"flow_id": uuid4()}),
        ("claude_code", {"flow_policy_label": "Nightly"}),
        ("claude_code", {"approvals_off": True}),
        ("cursor", {"hook_event_name": "preToolUse"}),
        ("copilot_cli", {}),
        ("opencode", {}),
        (
            "codex_cli",
            {
                "evaluation_phase": "pre_tool_use",
                "rule_outcome": (
                    "require_approval",
                    "Ask",
                    None,
                    {"source": "tool_access_rule"},
                ),
            },
        ),
    ],
)
async def test_everything_else_keeps_the_denial(source: str, kwargs: dict) -> None:
    context = await _context(source, **kwargs)
    assert not handed_to_agent_on_expiry(context)
    assert expiry_detail(context, "Expired") == "Expired"


def _route(db: Session, user: models.User, name: str, **data: Any) -> Any:
    return crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(name=name, approval_type="standard", **data),
        account_id=str(user.account_id),
    )


def test_only_a_named_decision_counts_as_chosen(
    db_session: Session, test_user: models.User
) -> None:
    seeded = _route(db_session, test_user, "Seeded")
    assert seeded.timeout_decision == "decline"
    assert seeded.timeout_decision_set is False
    crud_approval_workflow.update(
        db_session, db_obj=seeded, obj_in={"description": "Other"}
    )
    assert seeded.timeout_decision_set is False
    crud_approval_workflow.update(
        db_session, db_obj=seeded, obj_in={"timeout_decision": "decline"}
    )
    assert seeded.timeout_decision_set is True
    assert _route(
        db_session, test_user, "Written", timeout_decision="decline"
    ).timeout_decision_set


def test_migration_recovers_choices_from_the_audit_log(
    db_session: Session, test_user: models.User
) -> None:
    routes = {
        name: _route(db_session, test_user, name)
        for name in ("Untouched", "Saved", "Saved before", "From policy", "Approves")
    }
    routes["Approves"].timeout_decision = "approve"

    def audit(resource: str, new_value: dict) -> None:
        crud_audit_log.log_action(
            db_session,
            account_id=test_user.account_id,
            action="configuration_change",
            resource_type="configuration",
            resource_id=resource,
            status="success",
            details={"config_type": resource, "new_value": new_value},
        )

    audit(
        "approval_workflow",
        {"id": str(routes["Saved"].id), "timeout_decision": "decline"},
    )
    audit("approval_workflow", {"id": str(routes["Saved before"].id), "name": "x"})
    audit("policy", {"objects": {"timeout_decisions": {"From policy": "decline"}}})
    db_session.flush()

    path = (
        Path(__file__).resolve().parents[2]
        / "preloop/models/alembic/versions/20270307_timeout_choice.py"
    )
    spec = importlib.util.spec_from_file_location("timeout_choice_migration", path)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with Operations.context(MigrationContext.configure(db_session.connection())):
        migration.downgrade()
        migration.upgrade()
    db_session.expire_all()
    assert {name for name, row in routes.items() if row.timeout_decision_set} == {
        "Saved",
        "From policy",
        "Approves",
    }


def _expired_request(db: Session, user: models.User, context: dict) -> Any:
    route = _route(db, user, f"Route {uuid4()}")
    tool = models.ToolConfiguration(
        account_id=user.account_id,
        tool_name=f"Bash-{uuid4()}",
        tool_source="agent",
        approval_workflow_id=route.id,
    )
    db.add(tool)
    db.flush()
    row = models.ApprovalRequest(
        account_id=user.account_id,
        tool_configuration_id=tool.id,
        approval_workflow_id=route.id,
        tool_name="Bash",
        tool_args={},
        status="expired",
        rule_context=context,
    )
    db.add(row)
    db.commit()
    return row


@pytest.mark.parametrize("accepts", [True, False])
@pytest.mark.parametrize("handed", [True, False])
def test_the_answer_and_the_audit_row_say_which_happened(
    client: Any,
    db_session: Session,
    test_user: models.User,
    monkeypatch: pytest.MonkeyPatch,
    accepts: bool,
    handed: bool,
) -> None:
    """The decision stays a denial; one field and the audit row tell them apart."""
    factory = sessionmaker(
        bind=db_session.connection(), join_transaction_mode="create_savepoint"
    )
    monkeypatch.setattr(
        "preloop.api.endpoints.agent_permission.get_session_factory", lambda: factory
    )
    context: dict[str, Any] = {"source": "agent_permission_hook"}
    if handed:
        context |= {"asked_locally_on_expiry": True, "asked_locally_by": "claude_code"}
    row = _expired_request(db_session, test_user, context)
    token = _issue_opencode_runtime_token(client)
    with patch(
        "preloop.api.endpoints.agent_permission.request_agent_permission",
        AsyncMock(return_value=("deny", "Approval expired", str(row.id), True)),
    ) as decide:
        response = _post_permission_check(
            client,
            token,
            {
                "source": "claude_code",
                "tool_name": "Bash",
                "tool_input": {"command": "make deploy"},
                "hook_event_name": "PreToolUse",
                "accepts_local_prompt": accepts,
            },
        )
    assert response.status_code == 200, response.text
    assert decide.await_args.kwargs["accepts_local_prompt"] is accepts
    body = response.json()
    assert (body["decision"], body["timed_out"]) == ("deny", True)
    assert body.get("ask_locally", False) is (accepts and handed)

    audit = (
        db_session.query(models.AuditLog)
        .filter(
            models.AuditLog.account_id == test_user.account_id,
            models.AuditLog.action == "tool_call",
        )
        .one()
    )
    if accepts and handed:
        assert audit.details["error_code"] == "approval_handed_back"
        assert audit.details["asked_locally"] is True
        assert "policy_decision" not in audit.details
    else:
        assert audit.details["error_code"] == "approval_expired"
        assert audit.details["policy_decision"] == "deny"
