"""Rows for the tests of what a decision does next.

An agent of the signed-in person with a connected sidecar on
``example-host``, its sessions, a supervised worker and a hook-recorded
approval. Everything is synthetic.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from preloop.models import models
from preloop.services import continuation, session_grant
from preloop.utils.approval_origin import SESSION_GRANT_MARKER

CALL = {"command": "git push origin main"}


def utcnow() -> datetime:
    """Naive UTC, as the models store it."""
    return datetime.now(UTC).replace(tzinfo=None)


def committed_owner(db: Session) -> models.User:
    """An account and its owner, for tests that use separate connections.

    The owner role matters where roles are enforced: without it nobody may
    resume or start a session, and the decision is only kept.
    """
    from preloop.models.crud import (
        crud_account,
        crud_role,
        crud_user,
        crud_user_role,
    )

    account = crud_account.create(
        db, obj_in={"organization_name": "Race", "is_active": True}
    )
    user = crud_user.create(
        db,
        obj_in={
            "account_id": account.id,
            "email": f"{uuid.uuid4().hex}@example.com",
            "username": f"race-{uuid.uuid4().hex}",
            "is_active": True,
            "email_verified": True,
            "hashed_password": "x",
            "user_source": "local",
        },
    )
    role = crud_role.get_by_name(db, name="owner")
    if role:
        crud_user_role.create(db, obj_in={"user_id": user.id, "role_id": role.id})
    return user


def agent(db: Session, user: models.User, **values: Any) -> models.ManagedAgent:
    """A Claude Code agent enrolled on ``example-host`` with a connected sidecar."""
    from preloop.models.crud import crud_managed_agent_enrollment

    connection = uuid.uuid4()
    fields: dict[str, Any] = {
        "owner_user_id": user.id,
        "agent_kind": "claude_code",
        "session_source_type": "claude_code",
        "session_source_id": f"example-{uuid.uuid4().hex[:8]}",
        "display_name": "Example agent",
        "enrollment_hostname": "example-host",
        "lifecycle_updated_at": utcnow(),
        "last_seen_at": utcnow(),
        "control_connection_id": connection,
        "control_last_heartbeat_at": datetime.now(UTC),
        **values,
    }
    row = models.ManagedAgent(account_id=user.account_id, **fields)
    db.add(row)
    db.flush()
    crud_managed_agent_enrollment.create_for_agent(
        db,
        account_id=row.account_id,
        agent_id=row.id,
        created_by_user_id=user.id,
        enrollment_type="runtime_plugin_control",
        adapter_key="claude_code",
        validation_result={
            "control_channel_configured": True,
            "talk_connection_id": str(connection),
            "talk_capabilities": {"followup_prompts": True, "start_directory": True},
        },
        commit=False,
    )
    return row


def session(
    db: Session, owner: models.ManagedAgent, **values: Any
) -> models.RuntimeSession:
    """An ended session of the agent with its own native id and directory."""
    fields: dict[str, Any] = {
        "session_source_type": "claude_code",
        "session_source_id": f"{owner.session_source_id}:native-{uuid.uuid4().hex[:8]}",
        "runtime_principal_type": "claude_code",
        "runtime_principal_id": owner.session_source_id,
        "start_directory": "/work/example",
        "started_at": utcnow(),
        "last_activity_at": utcnow(),
        "ended_at": utcnow(),
        "control_owned": True,
        **values,
    }
    row = models.RuntimeSession(account_id=owner.account_id, **fields)
    db.add(row)
    db.flush()
    return row


def spawn(
    db: Session, worker: models.RuntimeSession, **values: Any
) -> models.SessionSpawn:
    """The finalized invocation of a worker that ran on ``example-host``."""
    fields: dict[str, Any] = {
        "alias": "docs",
        "task": "Refresh the docs",
        "host": "example-host.example.com",
        "claimed_at": utcnow(),
        "exited_at": utcnow(),
        "finalized_at": utcnow(),
        "exit_code": 0,
        **values,
    }
    row = models.SessionSpawn(
        account_id=worker.account_id,
        runtime_session_id=worker.id,
        parent_session_id=worker.parent_session_id,
        ticket_hash=uuid.uuid4().hex,
        ticket_expires_at=utcnow(),
        **fields,
    )
    db.add(row)
    db.flush()
    return row


def approval(
    db: Session,
    asker: models.RuntimeSession,
    owner: models.ManagedAgent,
    *,
    status: str = "approved",
    tool_input: dict[str, Any] | None = None,
    resolved: timedelta = timedelta(0),
    **values: Any,
) -> models.ApprovalRequest:
    """A hook-recorded approval of one native call of ``asker``."""
    from preloop.models.crud import crud_approval_workflow
    from preloop.models.models.tool_configuration import ToolConfiguration
    from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate

    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(
            name=f"Calls {uuid.uuid4().hex[:6]}", approval_type="manual"
        ),
        account_id=str(asker.account_id),
    )
    db.flush()
    config = ToolConfiguration(
        tool_name=f"Bash-{uuid.uuid4().hex[:6]}",
        tool_source="agent",
        account_id=asker.account_id,
        approval_workflow_id=workflow.id,
    )
    db.add(config)
    db.flush()
    call = CALL if tool_input is None else tool_input
    fields: dict[str, Any] = {
        "tool_args": {
            **call,
            SESSION_GRANT_MARKER: session_grant.grant_marker("Bash", call),
        },
        "resolved_at": (datetime.now(UTC) - resolved).replace(tzinfo=None)
        if status != "pending"
        else None,
        "managed_agent_id": owner.id,
        "runtime_session_id": asker.id,
        **values,
    }
    row = models.ApprovalRequest(
        account_id=asker.account_id,
        tool_configuration_id=config.id,
        approval_workflow_id=workflow.id,
        tool_name="Bash",
        status=status,
        requested_at=datetime.now(UTC),
        approval_token=f"late-{uuid.uuid4()}",
        **fields,
    )
    db.add(row)
    db.flush()
    return row


class Sent:
    """Records what a continuation would send, and refuses on request."""

    def __init__(self, *refuse: str) -> None:
        self.refuse = set(refuse)
        self.calls: list[tuple[str, Any, str, dict[str, Any]]] = []

    @property
    def kinds(self) -> list[str]:
        """What was sent, in order."""
        return [call[0] for call in self.calls]

    def text(self, kind: str) -> str:
        """The text of the one message of a kind."""
        [found] = [call[2] for call in self.calls if call[0] == kind]
        return found

    def delivery(
        self,
        db: Session,
        *,
        user: Any,
        request: Any,
        hold: Any,
        metadata: Any = None,
        compose: Any = None,
        continued: Any = None,
        wake_agent_id: uuid.UUID | None = None,
    ) -> continuation.Delivery:
        """Stand in for ``continuation.control_delivery``."""

        def refused(extra: dict[str, Any], reason: str) -> Any:
            if continued is not None:
                db.rollback()
                continued.refused(extra)
            return continuation.DeliveryError(reason)

        def started(kind: str) -> Any:
            def send(step: continuation.Step, text: str) -> tuple[str, bool, None, Any]:
                extra = metadata(step) if metadata else {}
                if compose is not None:
                    text = compose(step, text, extra)
                if kind in self.refuse:
                    # As the prompt route does when it refuses.
                    db.rollback()
                    raise refused(extra, f"The {kind} was refused")
                if user is None:
                    raise refused(extra, "Only a signed-in person can send a prompt.")
                if continued is not None:
                    continued.accepted(extra)
                self.calls.append((kind, step, text, extra))
                session_id = step.session_id if kind == "resume" else None
                return f"cmd-{kind}", False, None, session_id

            return send

        def to_session(session_id: Any, text: str) -> tuple[str, bool, None]:
            self.calls.append(("session", session_id, text, {}))
            return "cmd-session", False, None

        def keep(session_id: Any, text: str) -> tuple[str, datetime]:
            self.calls.append(("keep", session_id, text, {}))
            return "note-kept", datetime.now(UTC) + timedelta(hours=24)

        return continuation.Delivery(
            to_session=to_session,
            resume=started("resume"),
            start=started("start"),
            hold=hold,
            keep=keep,
        )
