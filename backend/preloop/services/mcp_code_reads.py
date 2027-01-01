"""Explicit, revocable account choices for read-only Code Mode operations."""

import os
from contextvars import ContextVar
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.models.crud import mcp_code_reads
from preloop.services.mcp_catalogue import schema_fingerprint
from preloop.services.tool_access_intent import classify_tool

BUILTINS = frozenset({"get_issue", "get_pull_request"})
_KEY = "mcp_code_reads"
# Check the definition on the session that actually sends the request too.
live_read: ContextVar[tuple[str, str] | None] = ContextVar("code_read", default=None)


def operator_managed() -> bool:
    """Either deployment map replaces account choices, including empty maps."""
    return "PRELOOP_CODE_READS" in os.environ or "PRELOOP_CODE_WRITES" in os.environ


def eligible(name: str, hints: dict[str, Any] | None) -> bool:
    """Require positive read evidence, with no contradictory operation signals."""
    return bool(
        isinstance(hints, dict)
        and hints.get("readOnlyHint") is True
        and hints.get("destructiveHint") in (False, None)
        and classify_tool(name).kind == "read"
        and not classify_tool(name, hints).warning
    )


class CodeReadChoice(BaseModel):
    """One exact definition eligible for explicit manager selection."""

    id: str
    server: str
    name: str


class CodeReadSettings(BaseModel):
    """Visible choices and a revision for safe whole-list edits."""

    revision: str
    selected: list[str]
    tools: list[CodeReadChoice]
    unavailable: int
    locked: bool


class CodeReadSelection(BaseModel, extra="forbid", strict=True):
    """Empty selection disables script access for this account."""

    revision: str = Field(max_length=64)
    selected: list[str]


def _options(
    db: Session,
    account_id: UUID,
    tool_ids: list[UUID] | None = None,
    *,
    viewer_id: UUID | None = None,
) -> dict[str, tuple[CodeReadChoice, models.MCPTool | None]]:
    """Pin choices to account, server revision, inventory row, name and schema."""
    options: dict[str, tuple[CodeReadChoice, models.MCPTool | None]] = {}
    for name in BUILTINS:
        key = schema_fingerprint([account_id, "builtin", name])
        options[key] = CodeReadChoice(id=key, server="Preloop", name=name), None
    for tool, server, revision in mcp_code_reads.inventory(
        db, account_id, tool_ids, viewer_id=viewer_id
    ):
        if not eligible(tool.name, tool.annotations):
            continue
        key = schema_fingerprint(
            [
                account_id,
                tool.mcp_server_id,
                revision,
                tool.id,
                tool.name,
                tool.input_schema,
                tool.description,
            ]
        )
        options[key] = CodeReadChoice(id=key, server=server, name=tool.name), tool
    return options


def account_routes(db: Session, account_id: UUID) -> dict[tuple[str | None, str], str]:
    """Revalidate only selected definitions on each listing and child call."""
    account = crud.crud_account.get(db, id=account_id)
    if not account:
        return {}
    saved = (account.meta_data or {}).get(_KEY, {})
    selected = saved.get("selected", {})
    if not selected:
        return {}
    ids = [UUID(item) for item in selected.values() if item]
    effects: dict[tuple[str | None, str], str] = {}
    for key, (choice, tool) in _options(db, account_id, ids).items():
        if key not in selected:
            continue
        if tool is None:
            effects[(None, choice.name)] = "read"
        else:
            effects[(str(tool.mcp_server_id), choice.name)] = (
                "account:" + schema_fingerprint(tool.input_schema)
            )
    return effects


class SelectionConflictError(ValueError):
    """A concurrent edit or operator policy prevents this update."""


def settings(
    db: Session, user: models.User, selection: CodeReadSelection | None = None
) -> CodeReadSettings:
    """Validate an explicit selection and persist its audit event atomically."""
    account = (
        crud.crud_account.lock_for_update(db, account_id=user.account_id)
        if selection is not None
        else crud.crud_account.get(db, id=user.account_id)
    )
    if account is None:
        raise PermissionError
    metadata = account.meta_data or {}
    saved = metadata.get(_KEY, {})
    revision = saved.get("revision", "")
    previous = saved.get("selected", {})
    locked = operator_managed() or os.getenv("PRELOOP_CODE_RUNTIME", "local") not in {
        "local",
        "docker",
    }
    from preloop.services.runner_mcp import personal_id

    viewer = personal_id(user) or UUID(int=0)
    options = _options(db, account.id, viewer_id=viewer)
    hidden = mcp_code_reads.hidden_choices(
        db, account.id, viewer, [UUID(item) for item in previous.values() if item]
    )
    retained = {key: value for key, value in previous.items() if value in hidden}
    previous = {key: value for key, value in previous.items() if key not in retained}
    chosen = sorted(options.keys() & previous.keys())
    if selection is not None:
        if locked or selection.revision != revision:
            raise SelectionConflictError
        chosen = sorted(set(selection.selected))
        if set(chosen) - options.keys():
            raise ValueError("Unavailable tool")
        selected = {
            key: str(tool.id) if (tool := options[key][1]) is not None else None
            for key in chosen
        }
        selected.update(retained)
        revision = str(uuid4())
        crud.crud_account.save_metadata(
            db,
            account=account,
            meta_data={**metadata, _KEY: {"revision": revision, "selected": selected}},
        )
        crud.crud_audit_log.log_action(
            db,
            account_id=account.id,
            user_id=user.id,
            action="mcp_code_reads_updated",
            resource_type="account",
            resource_id=str(account.id),
            status="success",
            details={
                "previous": sorted(previous),
                "selected": [options[key][0].model_dump() for key in chosen],
            },
            commit=False,
        )
        db.commit()
    return CodeReadSettings(
        revision=revision,
        selected=chosen,
        unavailable=0 if selection is not None else len(previous) - len(chosen),
        locked=locked,
        tools=sorted(
            (v[0] for v in options.values()), key=lambda t: (t.server, t.name)
        ),
    )
