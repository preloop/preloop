"""Reviewed Code Mode definitions. No stored authority or execution payloads."""

import json
import os
import re
from hashlib import sha256
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from preloop.models import models
from preloop.models.crud import mcp_code_flow as store
from preloop.models.crud.flow_decisions import require_current_permission
from preloop.models.schemas.flow import FlowCreate, ScheduleConfig
from preloop.plugins.account_hooks import VISIBLE_FLOW, filter_viewable
from preloop.services.mcp_code_contract import CodeExecute
from preloop.services.mcp_code_trace import ChildReceipt
from preloop.utils.redaction import redact_dict
from preloop.utils.secret_scrubbing import scrub_secrets
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session


def enabled() -> bool:
    """Only deployments explicitly opting in can save or run code flows."""
    from preloop.services.mcp_code_worker import runtime

    return os.getenv("PRELOOP_CODE_FLOWS") == "1" and runtime() in {"local", "docker"}


Scalar = str | int | float | bool | None
_SENSITIVE = re.compile(
    r"""(?ix)(?:password|passwd|secret|token|credential|api[_-]?key|authorization|cookie|private[_-]?key|session[_-]?id)["']?\s*[:=]|\bbearer\s+\S+|-----BEGIN [\w ]*PRIVATE KEY|flow_[A-Za-z0-9_-]{43}|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"""
)


def check_text(text: str) -> None:
    """Reject recognized credentials rather than modifying reviewed bytes."""
    if scrub_secrets(text) != text or _SENSITIVE.search(text):
        raise ValueError("Remove credentials before saving.")


class CodeFlowCreate(FlowCreate):
    """Internal marker. Generic FlowCreate requests cannot promote scripts."""


class Parameters(BaseModel, extra="forbid", strict=True):
    """Only nonsecret scalar parameters may be configured outside the source."""

    inputs: dict[str, Scalar] = Field(default_factory=dict)
    schedule_config: ScheduleConfig | None = None

    @model_validator(mode="after")
    def validate_parameters(self) -> "Parameters":
        """Deny ambiguous keys, secrets and additional schedule inputs."""
        encoded = json.dumps(
            self.inputs, allow_nan=False, ensure_ascii=False, separators=(",", ":")
        )
        if (
            len(encoded.encode()) > 8192
            or redact_dict(self.inputs) != self.inputs
            or any(
                key in {"__proto__", "constructor", "prototype"} for key in self.inputs
            )
            or (self.schedule_config and self.schedule_config.payload is not None)
        ):
            raise ValueError("Use up to 8 KiB of plain, nonsecret inputs.")
        if any(
            isinstance(v, (int, float)) and abs(v) > 2**53 - 1
            for v in self.inputs.values()
        ):
            raise ValueError("Provide large identifiers as strings.")
        check_text(encoded)
        return self


class CodeFlowSnapshot(Parameters, frozen=True):
    """An immutable allowlist and script with independently configurable inputs."""

    owner_id: UUID
    source: str
    source_digest: str
    mode: Literal["read", "interactive", "plan"]
    limits: dict[str, int]
    schemas: dict[str, str]
    effects: dict[str, str]
    servers: dict[str, str | None]
    tools: dict[str, str]

    @model_validator(mode="after")
    def check_definition(self) -> "CodeFlowSnapshot":
        """Reject a changed script, incomplete tool binding or injected secret."""
        CodeExecute.validate_source(self.source)
        check_text(self.source)
        if (
            sha256(self.source.encode()).hexdigest() != self.source_digest
            or not self.schemas
            or self.schemas.keys() != self.effects.keys()
            or self.schemas.keys() != self.servers.keys()
            or self.schemas.keys() != self.tools.keys()
        ):
            raise ValueError("Use the exact original script and tool bindings.")
        return self

    def review_digest(self, flow_id: UUID, version: int) -> str:
        """Bind explicit review to this flow and immutable version only."""
        data = [str(flow_id), version, self.model_dump(mode="json")]
        return sha256(
            json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def allowed_tools(self) -> list[dict[str, str]]:
        """Narrow the runtime token to the named operations in this version."""
        # Built-in aliases are exposed after the flow allowlist is applied.
        # Proxied names, including custom preloop_ prefixes, stay unchanged.
        names = {
            name.removeprefix("preloop_") if self.servers[key] is None else name
            for key, name in self.tools.items()
        }
        return [{"tool_name": name} for name in sorted(names)]


def promote(
    row: models.MCPCodeExecution, owner_id: UUID, source: str, parameters: Parameters
) -> CodeFlowSnapshot:
    """Project only a successful owner's script and observed capabilities."""
    if (
        row.identity.get("user_id") != str(owner_id)
        or row.state != "completed"
        or row.error
        or row.cancel_requested
        or not row.finished_at
    ):
        raise ValueError("A completed execution is required.")
    schemas: dict[str, str] = {}
    tools: dict[str, str] = {}
    servers: dict[str, str | None] = {}
    effects: dict[str, str] = {}
    for item in row.children:
        child = ChildReceipt.model_validate(item)
        key = child.tool_id
        effect = "write" if child.approval_id else "read"
        if (
            not key
            or not child.tool_name
            or not child.schema_digest
            or child.state != "completed"
            or (effect == "write" and row.mode == "read")
            or key in schemas
            and (
                schemas[key] != child.schema_digest
                or effects[key] != effect
                or tools[key] != child.tool_name
                or servers[key] != child.server_id
            )
        ):
            raise ValueError("Execution has incomplete or inconsistent bindings.")
        schemas[key] = child.schema_digest
        tools[key] = child.tool_name
        servers[key] = child.server_id
        effects[key] = effect
    return CodeFlowSnapshot(
        source=CodeExecute.prepare_source(source),
        source_digest=row.source_digest,
        limits=row.limits,
        mode=row.mode,
        owner_id=owner_id,
        effects=effects,
        servers=servers,
        schemas=schemas,
        tools=tools,
        inputs=parameters.inputs,
        schedule_config=parameters.schedule_config,
    )


def load(db: Session, flow: models.Flow, version: int) -> CodeFlowSnapshot:
    """Load exactly one version belonging to the current owner."""
    raw = store.version(db, flow, version)
    if not raw:
        raise PermissionError
    snapshot = CodeFlowSnapshot.model_validate_json(raw)
    if snapshot.owner_id != flow.created_by_user_id:
        raise PermissionError
    return snapshot


def resolve_snapshot(db: Session, flow: models.Flow, revision: int) -> CodeFlowSnapshot:
    """Recheck the live review and owner before any execution or dispatch."""
    if not enabled() or not flow.created_by_user_id:
        raise PermissionError
    current = store.owned(
        db,
        account_id=flow.account_id,
        owner_id=flow.created_by_user_id,
        flow_id=flow.id,
    )
    if not current or not current.is_enabled or current.config_revision != revision:
        raise PermissionError
    owner = store.active_owner(db, current)
    if not owner or not filter_viewable(db, owner, VISIBLE_FLOW, [current]):
        raise PermissionError
    try:
        require_current_permission(db, owner, "execute_flows")
    except HTTPException:
        raise PermissionError from None
    version = (current.agent_config or {}).get("code_version")
    if type(version) is not int:
        raise PermissionError
    snapshot = load(db, current, version)
    if (
        current.agent_config.get("code_review")
        != snapshot.review_digest(current.id, version)
        or current.allowed_mcp_tools != snapshot.allowed_tools()
        or current.allowed_mcp_servers
        or current.schedule_config
        != snapshot.model_dump(mode="json")["schedule_config"]
        or current.trigger_event_source
        != ("schedule" if snapshot.schedule_config else "manual")
    ):
        raise PermissionError
    return snapshot
