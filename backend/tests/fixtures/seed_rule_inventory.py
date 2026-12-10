"""Populate a fresh local test account with 450 MCP tools for rule UX tests.

Run with an existing test username. Pass --saved to start with the 143
Records approval rules already applied (400 rules across the account).
"""

import argparse
import os
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from preloop.models import crud
from preloop.models.db.session import get_db_session
from preloop.models.schemas import ToolConfigurationCreate

SERVERS = [
    ("Records", 270),
    ("Code workspace", 2),
    ("Command reference", 1),
    ("Catalog", 62),
    ("Projects", 50),
    ("Inventory", 40),
    ("Reports", 25),
]


def tool_definition(server: str, index: int) -> tuple[str, str, str, bool]:
    """Return a tool's name, description, required string argument and read hint."""
    if server == "Code workspace":
        if index == 0:
            return "search", "Find available operations.", "query", True
        return "execute", "Execute code in the workspace.", "code", False
    if server == "Command reference":
        section = (
            "## Working with records\n\n"
            "Choose a record, inspect its fields, and submit the command.\n\n"
        )
        return "exec", "Run a command.\n\n" + section * 250, "command", False
    read_only = index >= 143 if server == "Records" else index % 2 == 0
    verb = "get" if read_only else "update"
    resource = "record" if server == "Records" else server.lower()
    return (
        f"{verb}_{resource}_{index + 1:03}",
        f"{verb.capitalize()} a {resource} by identifier.",
        "id",
        read_only,
    )


def seed(db: Session, account_id: str, saved: bool) -> None:
    """Create the journey fixture in an account with an empty server inventory."""
    if crud.crud_mcp_server.get_all_by_account(db, account_id=account_id):
        raise ValueError("Choose a test account with an empty server inventory.")
    workflow = crud.crud_approval_workflow.get_default(db, account_id=account_id)
    if workflow is None:
        workflow = crud.crud_approval_workflow.create(
            db,
            account_id=account_id,
            obj_in={"name": "Manual review", "approval_type": "manual"},
        )
    discovered = datetime.now(timezone.utc).isoformat()
    extra = 80
    for server_name, count in SERVERS:
        server = crud.crud_mcp_server.create(
            db,
            obj_in={
                "account_id": account_id,
                "name": server_name,
                "url": "http://127.0.0.1:1/mcp",
            },
        )
        for index in range(count):
            name, description, argument, read_only = tool_definition(server_name, index)
            schema = {
                "type": "object",
                "properties": {argument: {"type": "string"}},
                "required": [argument],
            }
            crud.crud_mcp_tool.create(
                db,
                obj_in={
                    "name": name,
                    "mcp_server_id": server.id,
                    "description": description,
                    "discovered_at": discovered,
                    "annotations": {"readOnlyHint": read_only},
                    "input_schema": schema,
                },
            )
            if server_name in {"Code workspace", "Command reference"}:
                continue
            if server_name == "Records" and (not saved or read_only):
                continue
            config = crud.crud_tool_configuration.create(
                db,
                config_in=ToolConfigurationCreate(
                    account_id=account_id,
                    tool_source="mcp",
                    mcp_server_id=str(server.id),
                    tool_name=name,
                    upstream_name=name,
                    tool_description=description,
                    tool_schema=schema,
                ),
            )
            base: dict[str, Any] = {
                "account_id": account_id,
                "tool_configuration_id": config.id,
                "condition_type": "cel",
                "is_enabled": True,
            }
            if server_name != "Records" and extra:
                crud.crud_tool_access_rule.create(
                    db,
                    obj_in={
                        **base,
                        "action": "deny",
                        "condition_expression": 'args.id == "archived"',
                        "priority": 0,
                        "description": "Block access to archived records",
                    },
                )
                extra -= 1
            crud.crud_tool_access_rule.create(
                db,
                obj_in={
                    **base,
                    "action": "require_approval",
                    "approval_workflow_id": workflow.id,
                    "priority": 1 if server_name != "Records" else 0,
                },
            )


def main() -> None:
    """Seed an existing account in the local development database."""
    os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    parser.add_argument("--saved", action="store_true")
    args = parser.parse_args()
    if make_url(os.environ["DATABASE_URL"]).host not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        parser.error("Use a local development database.")
    for db in get_db_session():
        user = crud.crud_user.get_by_username(db, username=args.username)
        if user is None:
            parser.error("Create a test account before seeding its inventory.")
        seed(db, str(user.account_id), args.saved)


if __name__ == "__main__":
    main()
