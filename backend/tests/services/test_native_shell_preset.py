"""Examples exercise the actual tool rule evaluator without running commands."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_approval_workflow, crud_tool_access_rule
from preloop.models.crud.tool_configuration import (
    get_or_create_tool_configuration_sync,
    get_tool_config_for_route,
)
from preloop.services.native_shell_preset import (
    DESTRUCTIVE_SHELL_PRESET,
    SHELL_TOOLS,
    ShellStarterRule,
    install_destructive_shell_rules,
)
from preloop.services.policy_evaluator import evaluate_cel_expression, evaluate_policy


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


def test_codex_console_preset(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """A fresh account can select the exact hook tool and gate it via the console API."""
    response = client.get("/api/v1/tools")
    assert response.status_code == 200, response.text
    native = {row["name"]: row for row in response.json() if row["source"] == "agent"}
    tools = ("functions.exec_command", "exec_command")
    for tool in tools:
        assert tool in native
        assert "Codex CLI" in native[tool]["adapters"]
        assert {"cmd", "command"} <= native[tool]["parameters"].keys()

    account_id = str(test_user.account_id)
    workflow = crud_approval_workflow.create(
        db_session, account_id=account_id, obj_in={"name": "Shell review"}
    )
    response = client.post(
        "/api/v1/tools/presets/destructive-shell",
        json={"approval_workflow_id": str(workflow.id)},
    )
    assert response.status_code == 200, response.text
    for tool in tools:
        for args, expected in [
            ({"cmd": "rm -rf /"}, "require_approval"),
            ({"command": "rm -rf /"}, "require_approval"),
            ({"cmd": "git status"}, "allow"),
            ({"command": "git status"}, "allow"),
            ({"cmd": "rm -rf /", "command": "git status"}, "require_approval"),
            ({"command": "rm -rf /", "cmd": "git status"}, "require_approval"),
        ]:
            decision = evaluate_policy(
                db_session,
                tool_name=tool,
                tool_args=args,
                account_id=account_id,
                tool_source="agent",
                record=False,
            )
            assert decision.action == expected
            if expected == "require_approval":
                assert decision.approval_workflow_id == workflow.id
                assert "Force-remove" in (decision.rule_description or "")


def test_console_codex_temporary_deny(
    client: TestClient, db_session: Session, test_user: models.User
) -> None:
    """Exercise the temporary probe through the same configuration APIs as Tools."""
    tool = "functions.exec_command"
    response = client.post(
        "/api/v1/tool-configurations",
        json={"tool_name": tool, "tool_source": "agent", "account_id": ""},
    )
    assert response.status_code == 201, response.text
    config_id = response.json()["id"]
    response = client.post(
        f"/api/v1/tool-configurations/{config_id}/access-rules",
        json={
            "action": "deny",
            "condition_type": "cel",
            "condition_expression": 'args.cmd == "echo PRELOOP_DENY_PROBE"',
        },
    )
    assert response.status_code == 201, response.text
    rule_id = response.json()["id"]
    for marker, expected in (("DENY", "deny"), ("CONTROL", "allow")):
        decision = evaluate_policy(
            db_session,
            tool_name=tool,
            tool_args={"cmd": f"echo PRELOOP_{marker}_PROBE"},
            account_id=str(test_user.account_id),
            tool_source="agent",
            record=False,
        )
        assert decision.action == expected
    response = client.delete(f"/api/v1/access-rules/{rule_id}")
    assert response.is_success, response.text


def test_reinstall_upgrades_existing_codex_rule(
    db_session: Session, test_user: models.User
) -> None:
    """Preserve the previous rule's identity and avoid stale command-only matches."""
    account_id = str(test_user.account_id)
    workflow = crud_approval_workflow.create(
        db_session, account_id=account_id, obj_in={"name": "Shell review"}
    )
    previous = crud_approval_workflow.create(
        db_session, account_id=account_id, obj_in={"name": "Previous workflow"}
    )
    config, _ = get_or_create_tool_configuration_sync(
        db_session,
        values={
            "tool_source": "agent",
            "tool_name": "exec_command",
            "account_id": account_id,
            "is_enabled": True,
        },
    )
    rule = DESTRUCTIVE_SHELL_PRESET.rules[0]
    crud_tool_access_rule.stage_starter_rules(
        db_session,
        account_id=account_id,
        config_id=config.id,
        rules=[
            {
                "action": rule.action,
                "condition_expression": rule.condition,
                "description": rule.label,
                "condition_type": "cel",
                "approval_workflow_id": previous.id,
                "is_enabled": False,
            }
        ],
    )
    (original,) = crud_tool_access_rule.get_multi_by_config(
        db_session, account_id=account_id, config_id=str(config.id)
    )
    result = install_destructive_shell_rules(
        db_session, account_id=account_id, workflow_id=workflow.id
    )
    assert result["updated"] == 1
    assert original.is_enabled
    assert original.approval_workflow_id == workflow.id
    assert "args.cmd" in original.condition_expression
    assert len(
        crud_tool_access_rule.get_multi_by_config(
            db_session, account_id=account_id, config_id=str(config.id)
        )
    ) == len(DESTRUCTIVE_SHELL_PRESET.rules)
