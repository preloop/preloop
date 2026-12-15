"""Seed a disposable local account for the tool sets console walkthrough."""

import argparse
import os
from datetime import UTC, datetime

from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_mcp_server, crud_mcp_tool, crud_user
from preloop.models.db.session import get_session_factory


def seed(db: Session, user: models.User) -> None:
    """Populate an empty account with two synthetic, offline MCP inventories."""
    if crud_mcp_server.get_multi_by_account(db, str(user.account_id), limit=1):
        raise ValueError("Choose a test account with an empty server list.")
    discovered = datetime.now(UTC).isoformat()
    for server_name, prefix, tools in (
        ("Issue desk", "desk", (("list_issues", True), ("reply_to_issue", False))),
        ("Knowledge base", "kb", (("search_articles", True), ("edit_article", None))),
    ):
        server = crud_mcp_server.create(
            db,
            obj_in={
                "account_id": user.account_id,
                "name": server_name,
                "tool_prefix": prefix,
                "url": f"http://127.0.0.1:1/{prefix}",
                "status": "active",
            },
        )
        crud_mcp_tool.replace_inventory(
            db,
            server_id=server.id,
            tools=[
                {
                    "name": name,
                    "description": name.replace("_", " ").capitalize(),
                    "input_schema": {"type": "object", "properties": {}},
                    "annotations": {"readOnlyHint": hint} if hint is not None else None,
                    "discovered_at": discovered,
                }
                for name, hint in tools
            ],
        )
        db.commit()


def main() -> None:
    """Populate the local account named on the command line."""
    os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username")
    args = parser.parse_args()
    if make_url(os.environ["DATABASE_URL"]).host not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        parser.error("Use a local development database.")
    with get_session_factory()() as db:
        user = crud_user.get_by_username(db, username=args.username)
        if user is None:
            parser.error("Seed the test user first.")
        seed(db, user)


if __name__ == "__main__":
    main()
