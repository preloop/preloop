"""Seed a disposable local account with seven MCP servers for console walkthroughs.

Set DATABASE_URL to a local test database and pass an existing test username.
The fixture requires an empty server list. It never contacts an upstream server.
"""

import argparse
import os
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import (
    crud_mcp_server,
    crud_mcp_tool,
    crud_tool_access_rule,
    crud_tool_configuration,
    crud_user,
)
from preloop.models.db.session import get_session_factory
from preloop.utils.audit import log_config_change

SERVERS = (
    ("Analytics", 270),
    ("Issue tracker", 88),
    ("Support", 42),
    ("Documents", 30),
    ("Calendar", 17),
    ("Code mode", 2),
    ("Command reference", 1),
)


def inventory(server: str, count: int, timestamp: str) -> list[dict[str, Any]]:
    """Return a synthetic tool inventory, including the long Markdown case."""
    names = [f"{server.lower().replace(' ', '_')}_report_{i:03}" for i in range(count)]
    if server == "Code mode":
        names = ["search", "execute"]
    elif server == "Command reference":
        names = ["exec"]
    long_description = "\n\n".join(
        f"### Operation {i}\nRead the available records for a workspace. "
        "Pass the workspace name and an optional result limit.\n\n"
        "```json\n"
        '{"workspace": "example", "limit": 10}\n'
        "```"
        for i in range(110)
    )
    descriptions = {
        "search": "Find an operation and read its input parameters.",
        "execute": "Run an operation returned by search.",
        "exec": long_description,
    }
    return [
        {
            "name": name,
            "description": descriptions.get(name, f"Read a report from {server}."),
            "input_schema": {"type": "object", "properties": {}},
            "discovered_at": timestamp,
        }
        for name in names
    ]


def seed(db: Session, user: models.User) -> None:
    """Populate the user's empty server list with 450 tools and 400 rules."""
    account_id = str(user.account_id)
    if crud_mcp_server.get_multi_by_account(db, account_id, limit=1):
        raise ValueError("Use a disposable account with an empty server list.")
    timestamp = datetime.now(timezone.utc).isoformat()
    for name, count in SERVERS:
        host = name.lower().replace(" ", "-")
        server = crud_mcp_server.create(
            db,
            obj_in={
                "account_id": user.account_id,
                "name": name,
                "url": f"https://{host}.example.com/mcp",
                "last_scan_at": timestamp,
                "status": "active",
            },
        )
        log_config_change(
            db,
            user=user,
            config_type="mcp_server",
            action="created",
            new_value={"id": str(server.id), "name": name, "url": server.url},
        )
        tools = inventory(name, count, timestamp)
        crud_mcp_tool.replace_inventory(db, server_id=server.id, tools=tools)
        if name in {"Analytics", "Issue tracker", "Support"}:
            configs = crud_tool_configuration.prepare_server_rules(
                db,
                account_id=account_id,
                server_id=str(server.id),
                upstream_names={tool["name"]: tool["name"] for tool in tools},
            )
            crud_tool_access_rule.save_batch(
                db,
                rules=[
                    {
                        "account_id": user.account_id,
                        "tool_configuration_id": config.id,
                        "action": "allow",
                        "condition_type": "cel",
                        "condition_expression": "true",
                    }
                    for config in configs.values()
                ],
            )
        else:
            db.commit()


if __name__ == "__main__":
    os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"
    if urlsplit(os.environ.get("DATABASE_URL", "")).hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        raise SystemExit("Set DATABASE_URL to a disposable local database.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    with get_session_factory()() as db:
        user = crud_user.get_by_username(db, username=parser.parse_args().username)
        if user is None:
            raise SystemExit("Create the local test user before running the fixture.")
        seed(db, user)
