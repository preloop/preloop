"""Local stack for the flow change proposal browser journey.

``serve`` runs the unmodified application factory against an isolated local
PostgreSQL database. ``seed`` uses the CRUD layer to create a synthetic account
with a reviewing flow, a target flow with recorded spend, a running execution of
the reviewing flow, and the runtime credential that execution receives from
``create_flow_runtime_token``. The browser spec then files the proposal over
the real MCP endpoint and accepts it in the console. No model provider,
tracker API or external service is contacted.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse
from uuid import uuid4

os.environ["PRELOOP_DISABLE_TELEMETRY"] = "true"

PASSWORD = "synthetic-flow-review-password"


def require_local_database() -> None:
    """Refuse to write fixtures anywhere but an isolated local test database."""
    if os.environ.get("TESTING") != "true":
        raise RuntimeError("The browser harness requires TESTING=true")
    url = urlparse(os.environ["DATABASE_URL"])
    if url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("The browser harness requires a local test database")
    if "flow_review" not in url.path:
        raise RuntimeError("Use a local database whose name contains flow_review")


def seed() -> dict[str, str]:
    """Create the reviewing flow, its target and the execution's runtime token."""
    from preloop.api.auth.jwt import get_password_hash
    from preloop.models import schemas
    from preloop.models.crud import (
        crud_account,
        crud_flow,
        crud_flow_execution,
        crud_organization,
        crud_project,
        crud_tracker,
        crud_tracker_scope_rule,
        crud_user,
    )
    from preloop.models.db.session import get_db_session
    from preloop.schemas.flow_change import FLOW_DEFINITION_TOOLS
    from preloop.services.flow_runtime_token import create_flow_runtime_token

    require_local_database()
    sessions = get_db_session()
    db = next(sessions)
    try:
        suffix = uuid4().hex[:12]
        account = crud_account.create(
            db, obj_in={"organization_name": "Example flow review account"}
        )
        email = f"reviewer-{suffix}@example.com"
        user = crud_user.create(
            db,
            obj_in={
                "account_id": account.id,
                "username": f"reviewer-{suffix}",
                "email": email,
                "full_name": "Jane Doe",
                "is_active": True,
                "email_verified": True,
                "hashed_password": get_password_hash(PASSWORD),
                "user_source": "local",
            },
        )
        crud_account.update(db, db_obj=account, obj_in={"primary_user_id": user.id})
        tracker = crud_tracker.create(
            db,
            obj_in={
                "name": "Example tracker",
                "tracker_type": "github",
                "url": "https://github.example.com",
                "api_key": "synthetic-unused-token",
                "account_id": account.id,
                "is_active": True,
            },
        )
        org = crud_organization.create(
            db,
            obj_in={
                "name": "Example",
                "identifier": f"example-{suffix}",
                "tracker_id": tracker.id,
            },
        )
        project = crud_project.create(
            db,
            obj_in={
                "name": "Example project",
                "identifier": "example-project",
                "organization_id": org.id,
            },
        )
        crud_tracker_scope_rule.create(
            db,
            obj_in={
                "tracker_id": tracker.id,
                "scope_type": "ORGANIZATION",
                "rule_type": "INCLUDE",
                "identifier": org.identifier,
            },
        )
        tools = [{"name": tool["name"]} for tool in FLOW_DEFINITION_TOOLS]

        def flow(name: str) -> object:
            return crud_flow.create(
                db,
                flow_in=schemas.FlowCreate.model_validate(
                    {
                        "name": name,
                        # Manual flows keep the stack's scheduler idle.
                        "trigger_event_source": "manual",
                        "trigger_project_ids": [str(project.id)],
                        "prompt_template": "Report usage",
                        "agent_type": "openhands",
                        "agent_config": {"limits": {"max_usd": 10}},
                        "allowed_mcp_tools": tools,
                    }
                ),
                account_id=account.id,
                commit=False,
                created_by_user_id=user.id,
            )

        reviewer = flow("Weekly flow review")
        target = flow("Usage report")
        now = datetime.now(UTC)
        crud_flow_execution.create(
            db,
            schemas.FlowExecutionCreate(
                flow_id=target.id,
                status="SUCCEEDED",
                start_time=now - timedelta(hours=2),
                end_time=now - timedelta(hours=1),
                estimated_cost=8.5,
            ),
        )
        run = crud_flow_execution.create(
            db, schemas.FlowExecutionCreate(flow_id=reviewer.id, status="RUNNING")
        )
        db.commit()
        token, _ = create_flow_runtime_token(db, flow=reviewer, execution_id=run.id)
        if not token:
            raise RuntimeError("Runtime token was not issued")
        db.commit()
        return {
            "username": user.username,
            "password": PASSWORD,
            "runtime_token": token,
            "project_id": str(project.id),
            "flow_id": str(target.id),
        }
    finally:
        sessions.close()


def main() -> None:
    """Serve the application or seed one synthetic review scenario."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["serve", "seed"])
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    require_local_database()
    if args.command == "seed":
        print(json.dumps(seed()))
        return

    # Keep TESTING=true for the seeding guard, but run the ordinary local-stack
    # startup so the MCP session manager and NATS connection are live.
    os.environ["TESTING"] = "false"

    import uvicorn

    from preloop.api.app import create_app

    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
