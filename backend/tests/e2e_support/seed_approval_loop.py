"""Populate a disposable local account for the approval journey in a large catalog."""

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"

from preloop.models import crud
from preloop.models.db.session import get_session_factory
from preloop.services.approval_rule_context import (
    SOURCE_AGENT_PERMISSION_HOOK,
    build_rule_context,
)


def seed(username: str) -> None:
    """Seed an existing test user with a tool catalog, rules and an expired hook."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_session_factory()() as db:
        user = crud.crud_user.get_by_username(db, username=username)
        if user is None:
            raise ValueError("Create the test user first.")
        account = str(user.account_id)
        if crud.crud_mcp_server.get_multi_by_account(db, account, limit=1):
            raise ValueError("Use a fresh test account with no servers.")
        workflow = crud.crud_approval_workflow.create(
            db,
            account_id=account,
            obj_in={
                "name": "Operations review",
                "approval_type": "manual",
                "timeout_seconds": 600,
                "approver_user_ids": [str(user.id)],
            },
        )
        config_id = uuid4()
        configs = [
            dict(
                id=config_id, account_id=account, tool_name="Bash", tool_source="agent"
            )
        ]
        rules = [
            dict(
                account_id=account,
                tool_configuration_id=config_id,
                action="require_approval",
                approval_workflow_id=workflow.id,
                description="Review shell commands",
            )
        ]
        schema = {"type": "object", "properties": {}}
        long_description = "# Commands\n\n" + "\n".join(
            f"- `operation_{i}` accepts a path and reports the current status."
            for i in range(330)
        )
        counts = dict(
            catalog=270, code=2, terminal=1, files=50, jobs=50, docs=40, tasks=37
        )
        for group, count in counts.items():
            server = crud.crud_mcp_server.create(
                db,
                obj_in=dict(
                    account_id=account,
                    name=group.title(),
                    url=f"https://{group}.example.com/mcp",
                    transport="http-streaming",
                    status="active",
                ),
                commit=False,
            )
            tools = []
            for index in range(count):
                name = (
                    ("search", "execute")[index]
                    if group == "code"
                    else "exec"
                    if group == "terminal"
                    else f"{group}_lookup_{index:03}"
                )
                description = (
                    long_description
                    if group == "terminal"
                    else f"Look up {group} records."
                )
                tools.append(
                    dict(
                        mcp_server_id=server.id,
                        name=name,
                        description=description,
                        input_schema=schema,
                        discovered_at=now.isoformat(),
                    )
                )
                key = uuid4()
                configs.append(
                    dict(
                        id=key,
                        account_id=account,
                        tool_name=name,
                        tool_source="mcp",
                        mcp_server_id=server.id,
                        tool_description=description,
                        tool_schema=schema,
                    )
                )
                if len(rules) < 400:
                    rules.append(
                        dict(
                            account_id=account,
                            tool_configuration_id=key,
                            action="allow",
                        )
                    )
            crud.crud_mcp_tool.create_many(db, rows=tools)
        crud.crud_tool_configuration.create_many(db, rows=configs)
        crud.crud_tool_access_rule.create_many(db, rows=rules)
        crud.crud_approval_request.create_many(
            db,
            rows=[
                dict(
                    account_id=account,
                    tool_configuration_id=config_id,
                    approval_workflow_id=workflow.id,
                    tool_name="Bash",
                    tool_args={"command": "pwd", "_preloop_tool_origin": "native"},
                    rule_context=build_rule_context(
                        source=SOURCE_AGENT_PERMISSION_HOOK,
                        decision="require_approval",
                        rule_name="Agent permission hook",
                    ),
                    status="expired",
                    requested_at=now - timedelta(minutes=20),
                    resolved_at=now - timedelta(minutes=10),
                    expires_at=now - timedelta(minutes=10),
                )
            ],
        )
        db.commit()


if __name__ == "__main__":
    seed(os.environ["TEST_USER_USERNAME"])
