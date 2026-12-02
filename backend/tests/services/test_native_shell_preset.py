"""Examples exercise the actual tool rule evaluator without running commands."""

import pytest
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_approval_workflow, crud_tool_access_rule
from preloop.models.crud.tool_configuration import get_tool_config_for_route
from preloop.services.native_shell_preset import (
    DESTRUCTIVE_SHELL_PRESET,
    SHELL_TOOLS,
    ShellStarterRule,
    install_destructive_shell_rules,
)
from preloop.services.policy_evaluator import evaluate_cel_expression


@pytest.mark.parametrize(
    "rule", DESTRUCTIVE_SHELL_PRESET.rules, ids=lambda rule: rule.id
)
def test_checked_examples(rule: ShellStarterRule) -> None:
    assert rule.condition
    for sample in rule.checked_against:
        assert (
            evaluate_cel_expression(rule.condition, {"command": sample.command})
            is sample.matches
        ), sample.command


@pytest.mark.parametrize(
    ("command", "matched"),
    [
        ("git checkout -- ./example.txt", "discard-git-work"),
        ("git reset --hard HEAD~1", "discard-git-work"),
        ("git clean -fd", "discard-git-work"),
        ("git stash drop", "discard-git-work"),
        ("git stash clear", "discard-git-work"),
        ("git push -f origin example", "force-push"),
        ("git push origin +example", "force-push"),
        ("git push origin --delete example", "delete-git-ref"),
        ("git push origin :refs/tags/example", "delete-git-ref"),
        ("git tag -d example", "delete-git-ref"),
        ("rm -fr ../example", "recursive-remove"),
        ("rm -rf ./*", "recursive-remove"),
        ("mysql -e 'DROP TABLE example_events'", "drop-or-truncate"),
        ("echo 'git reset --hard'", None),
        ("git reset --soft HEAD~1", None),
        ("git clean -n", None),
        ("git stash list", None),
        ("rm -f ./example.txt", None),
    ],
)
def test_shell_preset_cases(command: str, matched: str | None) -> None:
    assert [
        rule.id
        for rule in DESTRUCTIVE_SHELL_PRESET.rules
        if evaluate_cel_expression(rule.condition, {"command": command})
    ] == ([matched] if matched is not None else [])


def test_installation_binds_each_tool_to_the_workflow_once(
    db_session: Session, test_user: models.User
) -> None:
    account_id = str(test_user.account_id)
    workflow = crud_approval_workflow.create(
        db_session, account_id=account_id, obj_in={"name": "Shell review"}
    )
    expected = len(SHELL_TOOLS) * len(DESTRUCTIVE_SHELL_PRESET.rules)
    assert install_destructive_shell_rules(
        db_session, account_id=account_id, workflow_id=workflow.id
    ) == {"created": expected, "updated": 0, "existing": 0}
    assert install_destructive_shell_rules(
        db_session, account_id=account_id, workflow_id=workflow.id
    ) == {"created": 0, "updated": 0, "existing": expected}
    replacement = crud_approval_workflow.create(
        db_session, account_id=account_id, obj_in={"name": "Additional review"}
    )
    assert install_destructive_shell_rules(
        db_session, account_id=account_id, workflow_id=replacement.id
    ) == {"created": 0, "updated": expected, "existing": 0}
    for tool in SHELL_TOOLS:
        config = get_tool_config_for_route(
            db_session, account_id=account_id, tool_source="agent", tool_name=tool
        )
        assert config is not None
        rows = crud_tool_access_rule.get_multi_by_config(
            db_session, account_id=account_id, config_id=str(config.id)
        )
        assert len(rows) == len(DESTRUCTIVE_SHELL_PRESET.rules)
        assert all(row.approval_workflow_id == replacement.id for row in rows)
