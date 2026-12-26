"""Console-only Code Mode promotion, preview and explicit review."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.endpoints.flows import _create_flow
from preloop.models import models
from preloop.models.crud import mcp_code_execution
from preloop.models.crud import mcp_code_flow as store
from preloop.models.crud.flow_decisions import require_current_permission
from preloop.models.db.session import get_db_session as get_db
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.services.builtin_conversation import human
from preloop.services.mcp_code_flows import (
    CodeFlowCreate,
    CodeFlowSnapshot,
    Parameters,
    check_text,
    enabled,
    load,
    promote,
)
from preloop.utils.audit import log_config_change
from preloop.utils.permissions import ensure_permission_in_oss, require_permission


def _console(
    response: Response,
    authorization: str = Header(default=""),
    current_user: models.User = Depends(get_current_active_user),
) -> None:
    """Never expose version contents to agents, delegated identities or caches."""
    if not enabled():
        raise HTTPException(404, "Code flows unavailable.")
    human(current_user, authorization)
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/mcp/code-flows", tags=["MCP Code Mode"], dependencies=[Depends(_console)]
)

Database = Annotated[Session, Depends(get_db)]
Owner = Annotated[models.User, Depends(get_current_active_user)]


class SaveRequest(Parameters):
    """Provide the original source because the gateway only retained its digest."""

    name: str = Field(min_length=1, max_length=120)
    source: str = Field(min_length=1, max_length=16384)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """Keep credentials and control characters out of public flow names."""
        check_text(value)
        if not value.strip() or not value.isprintable():
            raise ValueError("Provide a printable name.")
        return value.strip()


class Revision(BaseModel, strict=True, extra="forbid"):
    revision: int = Field(ge=1)


class DraftRequest(Revision, Parameters):
    """Copy the selected version with a new set of parameters, always disabled."""

    version: int = Field(ge=1)


class Activation(Revision):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class Preview(CodeFlowSnapshot):
    """An owner-only version for comparison, never a worker invocation."""

    flow_id: UUID
    name: str
    revision: int
    version: int
    latest_version: int
    is_enabled: bool
    digest: str


def _preview(flow: models.Flow, version: int, snapshot: CodeFlowSnapshot) -> Preview:
    return Preview(
        **snapshot.model_dump(),
        flow_id=flow.id,
        name=flow.name,
        revision=flow.config_revision,
        version=version,
        latest_version=flow.agent_config["code_version"],
        is_enabled=flow.is_enabled,
        digest=snapshot.review_digest(flow.id, version),
    )


def _owned(
    db: Session, user: models.User, flow_id: UUID, revision: int | None = None
) -> models.Flow:
    ensure_permission_in_oss(db, user, "edit_flows" if revision else "view_flows")
    flow = store.owned(
        db,
        account_id=user.account_id,
        owner_id=user.id,
        flow_id=flow_id,
        lock=revision is not None,
    )
    if not flow or not filter_viewable(db, user, VISIBLE_FLOW, [flow]):
        raise HTTPException(404, "Code flow not found.")
    if revision is not None:
        require_current_permission(db, user, "edit_flows")
    if revision is not None and flow.config_revision != revision:
        raise HTTPException(409, "Flow changed. Review the current version.")
    return flow


def _publish(
    db: Session,
    user: models.User,
    flow: models.Flow,
    action: str,
    digest: str | None = None,
) -> None:
    """Audit the transition without disclosing source, inputs or tool arguments."""
    store.publish(db, flow, digest)
    log_config_change(
        db,
        user=user,
        config_type="flow",
        action=action,
        new_value={
            "id": str(flow.id),
            "version": flow.agent_config["code_version"],
            "revision": flow.config_revision,
        },
    )


def _load(db: Session, flow: models.Flow, version: int) -> CodeFlowSnapshot:
    try:
        return load(db, flow, version)
    except PermissionError:
        raise HTTPException(404, "Version not found.") from None


@router.post("/from/{execution_id}")
@require_permission("create_flows")
def save_code_flow(
    execution_id: UUID, body: SaveRequest, db: Database, current_user: Owner
) -> Preview:
    """Save only the exact successful script, without prior grants or results."""
    row = mcp_code_execution.get(
        db, account_id=current_user.account_id, execution_id=execution_id
    )
    if not row or row.identity.get("user_id") != str(current_user.id):
        raise HTTPException(404, "Execution not found.")
    try:
        snapshot = promote(row, current_user.id, body.source, body)
    except ValueError:
        raise HTTPException(
            422, "Use a completed execution and its exact, credential-free source."
        ) from None
    trigger = "schedule" if body.schedule_config else "manual"
    draft = CodeFlowCreate(
        name=body.name,
        agent_type="mcp_code",
        agent_config={"code_version": 1},
        prompt_template="Reviewed Code Mode workflow",
        is_enabled=False,
        trigger_event_source=trigger,
        trigger_event_types=[trigger],
        schedule_config=body.schedule_config,
        allowed_mcp_tools=snapshot.allowed_tools(),
    )

    def attach(flow: models.Flow) -> None:
        store.append(
            db, flow, 1, snapshot.model_dump_json(), schedule=flow.schedule_config
        )

    flow = _create_flow(db, draft, current_user, before_commit=attach)
    return _preview(flow, 1, snapshot)


@router.get("/{flow_id}")
@require_permission("view_flows")
def preview_code_flow(
    flow_id: UUID, db: Database, current_user: Owner, version: int | None = None
) -> Preview:
    """Read the latest or a historical version without executing anything."""
    flow = _owned(db, current_user, flow_id)
    selected = flow.agent_config["code_version"] if version is None else version
    return _preview(flow, selected, _load(db, flow, selected))


@router.post("/{flow_id}/draft")
@require_permission("edit_flows")
def draft_code_flow(
    flow_id: UUID, body: DraftRequest, db: Database, current_user: Owner
) -> Preview:
    """Pause and append a new definition, including when restoring history."""
    flow = _owned(db, current_user, flow_id, body.revision)
    old = _load(db, flow, body.version)
    snapshot = old.model_copy(
        update={"inputs": body.inputs, "schedule_config": body.schedule_config}
    )
    version = flow.agent_config["code_version"] + 1
    store.append(
        db,
        flow,
        version,
        snapshot.model_dump_json(),
        schedule=body.schedule_config.model_dump(mode="json")
        if body.schedule_config
        else None,
    )
    _publish(db, current_user, flow, "updated")
    return _preview(flow, version, snapshot)


@router.post("/{flow_id}/activate")
@require_permission("edit_flows")
def activate_code_flow(
    flow_id: UUID, body: Activation, db: Database, current_user: Owner
) -> Preview:
    """Review the latest immutable version. Writes still need fresh approval."""
    flow = _owned(db, current_user, flow_id, body.revision)
    version = flow.agent_config["code_version"]
    snapshot = _load(db, flow, version)
    if flow.is_enabled or snapshot.review_digest(flow.id, version) != body.digest:
        raise HTTPException(409, "Review the latest disabled version.")
    require_current_permission(db, current_user, "execute_flows")
    _publish(db, current_user, flow, "enabled", body.digest)
    return _preview(flow, version, snapshot)


@router.post("/{flow_id}/disable")
@require_permission("edit_flows")
def disable_code_flow(
    flow_id: UUID, body: Revision, db: Database, current_user: Owner
) -> Preview:
    """Revoke this activation. Enabling again needs another explicit review."""
    flow = _owned(db, current_user, flow_id, body.revision)
    version = flow.agent_config["code_version"]
    _publish(db, current_user, flow, "disabled")
    return _preview(flow, version, _load(db, flow, version))
