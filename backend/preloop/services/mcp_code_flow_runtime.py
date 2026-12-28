"""Dispatch an activated Code Mode version through the governed MCP gateway."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from preloop.api.loop_safety import run_db_off_loop
from preloop.models import models
from preloop.models.crud import crud_flow, crud_flow_execution
from preloop.models.db.session import get_session_factory
from preloop.models.models.flow_execution import (
    MATRIX_OVERRIDES_KEY,
    ROUTING_RECORD_KEY,
)
from preloop.services import flow_runtime_token

if TYPE_CHECKING:
    from preloop.services.dynamic_fastmcp import DynamicFastMCP
    from preloop.services.mcp_code_flows import CodeFlowSnapshot

REVISION = "_code_flow_revision"


def admit(db: Session, flow: models.Flow, *, owner_id: UUID | None = None) -> int:
    """Pin the reviewed revision at admission. Manual starts require its owner."""
    from preloop.services.mcp_code_flows import resolve_snapshot

    revision = flow.config_revision
    snapshot = resolve_snapshot(db, flow, revision)
    if owner_id is not None and snapshot.owner_id != owner_id:
        raise PermissionError("Only the reviewed owner can start this flow.")
    return revision


@lru_cache(maxsize=1)
def _gateway() -> DynamicFastMCP:
    """Workers run independently of the HTTP app and need its registered tools."""
    from preloop.services.dynamic_fastmcp_http import get_current_user_context
    from preloop.services.initialize_mcp import initialize_mcp_with_tools

    gateway = initialize_mcp_with_tools()
    gateway.set_user_context_provider(get_current_user_context)
    return gateway


@dataclass(frozen=True)
class _Run:
    account_id: UUID
    flow_id: UUID
    execution_id: UUID
    revision: int
    worker_id: str | None
    attempt_id: UUID
    session_id: UUID

    def snapshot(self, db: Session) -> CodeFlowSnapshot:
        """Check the durable claim and current owner, including after a hold."""
        from preloop.services.mcp_code_flows import resolve_snapshot

        execution = crud_flow_execution.get(
            db, id=self.execution_id, account_id=str(self.account_id), refresh=True
        )
        if (
            execution is None
            or execution.flow_id != self.flow_id
            or execution.status != "RUNNING"
            or execution.runtime_attempt_id != self.attempt_id
            or execution.orchestrator_worker_id != self.worker_id
            or execution.external_effect_claimed_at is None
            or execution.stop_requested_at is not None
            or execution.flow_revision != self.revision
        ):
            raise PermissionError
        flow = crud_flow.get(
            db, id=self.flow_id, account_id=self.account_id, refresh=True
        )
        event = execution.trigger_event_details or {}
        route = event.get(ROUTING_RECORD_KEY) or {}
        if (
            flow is None
            or flow.agent_type != "mcp_code"
            or flow.ai_model_id is not None
            or event.get(REVISION) != self.revision
            or event.get("source") != flow.trigger_event_source
            or MATRIX_OVERRIDES_KEY in event
            or route.get("agent_type") != "mcp_code"
            or route.get("ai_model_id") is not None
            or route.get("source") != "default"
        ):
            raise PermissionError
        return resolve_snapshot(db, flow, self.revision)

    def recheck(self) -> None:
        """Each gateway child uses a new transaction, even on a shielded task."""
        with get_session_factory()() as db:
            self.snapshot(db)

    def mint(
        self, db: Session, flow: models.Flow
    ) -> tuple[CodeFlowSnapshot, str, UUID]:
        crud_flow_execution.record_runtime_attempt(
            db,
            account_id=self.account_id,
            flow_id=self.flow_id,
            execution_id=self.execution_id,
            attempt_id=self.attempt_id,
        )
        snapshot = self.snapshot(db)
        token, key_id = flow_runtime_token.create_flow_runtime_token(
            db,
            flow=flow,
            execution_id=self.execution_id,
            attempt_id=self.attempt_id,
            owner_user_id=snapshot.owner_id,
            runtime_session_id=self.session_id,
        )
        if not token or not key_id:
            raise PermissionError
        return snapshot, token, key_id

    async def dispatch(
        self, snapshot: CodeFlowSnapshot, token: str, key_id: UUID
    ) -> str:
        from preloop.services import mcp_code_gateway
        from preloop.services.dynamic_fastmcp_http import code_flow_caller
        from preloop.services.mcp_code_pins import run_pinned

        request_id = str(self.execution_id)
        async with code_flow_caller(token, self.recheck) as caller:
            if (
                caller.account_id != str(self.account_id)
                or caller.user_id != str(snapshot.owner_id)
                or caller.api_key_id != str(key_id)
                or caller.flow_id != str(self.flow_id)
                or caller.runtime_session_id != str(self.session_id)
                or caller.flow_execution_id != request_id
                or caller.runtime_principal_type != "flow_execution"
                or caller.runtime_principal_id != request_id
            ):
                raise PermissionError
            with run_pinned(snapshot):
                reply = await mcp_code_gateway.handle(
                    _gateway(),
                    caller,
                    "execute",
                    {
                        "source": snapshot.source,
                        "mode": snapshot.mode,
                        "request_id": request_id,
                    },
                )
        result = reply.structured_content or {}
        if (
            reply.is_error
            or result.get("execution_id") != request_id
            or result.get("duplicate")
        ):
            return "FAILED"
        if result.get("state") == "withheld":
            return "WITHHELD"
        return "SUCCEEDED" if result.get("state") == "completed" else "FAILED"


async def run_code_flow(
    db: Session,
    flow: models.Flow,
    execution: models.FlowExecution,
    worker_id: str | None,
    session_id: UUID,
) -> dict[str, Any]:
    """Never replay an interrupted worker or publish gateway content to a flow."""
    run = _Run(
        flow.account_id,
        flow.id,
        execution.id,
        flow.config_revision,
        worker_id,
        uuid4(),
        session_id,
    )
    state = "FAILED"
    try:
        if not await run_db_off_loop(
            lambda: crud_flow_execution.claim_external_effect(
                db, execution_id=run.execution_id, worker_id=worker_id
            ),
            session=db,
        ):
            raise PermissionError
        try:
            snapshot, token, key_id = await run_db_off_loop(
                lambda: run.mint(db, flow), session=db
            )
            state = await run.dispatch(snapshot, token, key_id)
        finally:
            await run_db_off_loop(
                lambda: flow_runtime_token.revoke_flow_runtime_tokens(
                    db,
                    account_id=run.account_id,
                    execution_id=run.execution_id,
                    attempt_id=run.attempt_id,
                ),
                session=db,
            )
    except Exception:
        # Worker, auth and validation exceptions may include private data.
        db.rollback()
        state = "FAILED"
    if state == "WITHHELD":
        # The runner delivered a protected receipt. Never infer the underlying
        # operation outcome or signal a retry from this envelope.
        return {
            "status": "SUCCEEDED",
            "output_summary": f"Protected receipt delivered. Outcome withheld. Owner must reconcile before retrying /console/code-executions/{run.execution_id}",
        }
    return {
        "status": "SUCCEEDED" if state == "SUCCEEDED" else "FAILED",
        "output_summary": f"Code Mode {state.lower()}. Owner review /console/code-executions/{run.execution_id}",
    }
