"""Frozen selections shared by Optimize reads, workers and paid verification."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.api.auth.permissions import has_permission
from preloop.models import crud, models
from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, filter_viewable
from preloop.schemas.gateway_usage import RuntimeSessionOptimizationRequest
from preloop.services import session_reader
from preloop.services.analytics_history import history_cutoff
from preloop.services.context_analysis import GatewayCallEvent
from preloop.services.model_pricing import estimate_ai_model_usage_cost
from preloop.services.replay_savings_service import select_target_request
from preloop.services.savings_measurement import apply_candidate

Source = Literal["user", "agent", "system", "developer", "tool"]
SOURCES: list[Source] = ["user", "agent", "system", "developer", "tool"]


class Selection(BaseModel):
    """One-based Live turns, inclusive, at a frozen reader revision."""

    model_config = ConfigDict(extra="forbid")
    watermark: int | None = Field(default=None, ge=0, le=2**63 - 1)
    first: int = Field(default=1, ge=1)
    through: int | None = Field(default=None, ge=1)
    sources: list[Source] = Field(default=SOURCES, min_length=1, max_length=5)
    model_id: UUID | None = None


class ScopedAnalysis(RuntimeSessionOptimizationRequest):
    """Worker-only input. Never constructed from a client-supplied event list."""

    viewer_key: str
    scope_key: str
    selection: Selection
    turns: dict[str, tuple[str, int]] = Field(default_factory=dict)
    metered: bool = False
    verifiable: set[str] = Field(default_factory=set)


def fingerprint(*values: Any) -> str:
    """Bind immutable input and reader facts without disclosing their contents."""
    data = json.dumps(values, sort_keys=True, default=str)
    return hashlib.sha256(data.encode()).hexdigest()


def reader_key(db: Session, user: models.User, session_id: str) -> str:
    """Reauthorize the exact case before reading a cached or running job."""
    if not has_permission(user, "view_runtime_sessions", db):
        raise HTTPException(403, "This session is unavailable to you.")
    scope = session_reader.reader_scope(db, user)
    if not scope.costs:
        raise HTTPException(403, "You need access to costs to read analysis.")
    session_reader.resolve(db, user, session_id, scope=scope)
    return fingerprint(
        scope.account,
        scope.user,
        scope.own_only,
        sorted(scope.agent_ids) if scope.agent_ids is not None else None,
        sorted(scope.flow_ids) if scope.flow_ids is not None else None,
    )


def eligible_models(db: Session, user: models.User) -> list[models.AIModel]:
    """Apply account visibility, credential and model-kind checks on every use."""
    rows = crud.crud_ai_model.get_all_for_account(db, account_id=user.account_id)
    own = filter_viewable(
        db, user, VISIBLE_AI_MODEL, [m for m in rows if m.account_id == user.account_id]
    )
    choices = [
        model
        for model in [*own, *(m for m in rows if m.account_id is None)]
        if model.model_kind == "llm"
        and model.supports_server_side_generation
        and model.credentials_status in (None, "active")
    ]
    return sorted(choices, key=lambda model: not model.is_default)


def model_choice(model: models.AIModel) -> dict[str, Any]:
    """Only public routing labels and per-million prices reach the selector."""
    return dict(
        id=str(model.id),
        name=model.name,
        provider=model.provider_name,
        input_price=estimate_ai_model_usage_cost(
            model, prompt_tokens=1_000_000, completion_tokens=0, total_tokens=1_000_000
        ),
        output_price=estimate_ai_model_usage_cost(
            model, prompt_tokens=0, completion_tokens=1_000_000, total_tokens=1_000_000
        ),
    )


def resolve_selection(
    db: Session,
    account: models.Account,
    session_id: str,
    selection: Selection,
    choices: list[models.AIModel],
    *,
    payloads: bool = False,
) -> tuple[Selection, str, dict[str, Any]]:
    """Freeze the end once and invalidate a selection if its records change."""
    model_id = selection.model_id
    if model_id is None and choices:
        model_id = choices[0].id
    if model_id and not any(m.id == model_id for m in choices):
        raise HTTPException(422, "Choose a model that supports analysis.")
    sources = sorted(set(selection.sources))
    try:
        window = crud.crud_runtime_session_activity.optimization_window(
            db,
            account_id=account.id,
            runtime_session_id=UUID(session_id),
            start_date=history_cutoff(db, account=account),
            watermark=selection.watermark,
            first=selection.first,
            through=selection.through,
            sources=sources,
            payloads=payloads,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    frozen = Selection(
        model_id=model_id,
        sources=sources,
        watermark=window["watermark"],
        first=selection.first,
        through=window["through"] or None,
    )
    model = next((choice for choice in choices if choice.id == model_id), None)
    key = fingerprint(
        account.id,
        session_id,
        frozen.model_dump(),
        window["digest"],
        (model.provider_name, model.model_identifier) if model else None,
    )
    return frozen, key, window


def worker_rows(
    db: Session,
    account: models.Account,
    user: models.User,
    session_id: str,
    request: ScopedAnalysis,
) -> list[Any]:
    """Recheck visibility and the evidence after a possible queue delay."""
    if (
        account.id != user.account_id
        or not has_permission(user, "run_session_optimizations", db)
        or reader_key(db, user, session_id) != request.viewer_key
    ):
        raise HTTPException(403, "This session is unavailable to you.")
    _, key, window = resolve_selection(
        db,
        account,
        session_id,
        request.selection,
        eligible_models(db, user),
        payloads=True,
    )
    if key != request.scope_key or not window["rows"]:
        raise HTTPException(409, "The recorded turns changed. Review again.")
    return list(window["rows"])


def selected_payload(payload: dict[str, Any], sources: list[Source]) -> dict[str, Any]:
    """Exclude unselected message roles and tools from the analysis digest."""
    if set(sources) == set(SOURCES):
        return payload
    request = payload["request"]
    selected: dict[str, Any] = {}
    roles = {"assistant": "agent", "function": "tool"}
    for field in ("messages", "input"):
        messages = request.get(field)
        if isinstance(messages, list):
            selected[field] = [
                m
                for m in messages
                if isinstance(m, dict)
                and roles.get(str(m.get("role")), str(m.get("role"))) in sources
            ]
        elif "user" in sources and isinstance(messages, str):
            selected[field] = messages
    for role, fields in (
        ("system", ("system", "instructions")),
        ("user", ("prompt",)),
        ("tool", ("tools", "functions")),
    ):
        if role in sources:
            selected.update({k: request[k] for k in fields if k in request})
    result = {**payload, "request": selected}
    if "agent" not in sources:
        result.pop("response", None)
        result.pop("error_detail", None)
    return result


def verification_target(
    rows: list[Any],
    suggestion: dict[str, Any],
) -> tuple[GatewayCallEvent, int, dict[str, Any]] | None:
    """Find a cited request the proposed transformation actually changes.

    A tool suggestion inferred from the context profile may have no explicit
    citation. In that case the affected request becomes its evidence in Live.
    """
    action = suggestion.get("action") or {}
    params = action.get("params", {})
    removed: set[str] = set()
    filtered: dict[str, list[str]] = {}
    if action.get("type") in ("scope_tools", "disable_builtin_tools"):
        removed.update(params.get("tool_names", []))
    elif action.get("type") == "manage_output_filter":
        filtered[params["tool_name"]] = params["suggested_fields"]
    if not (removed or filtered):
        return None
    cited = set(suggestion.get("evidence_event_ids", []))
    events = []
    turns = {}
    for row in rows:
        event_id = str(row.id)
        if cited and event_id not in cited:
            continue
        payload = row.metadata_["request"]
        if not payload.get("messages") or not payload.get("model"):
            continue
        if (
            apply_candidate(
                payload,
                removed_tool_names=removed,
                filtered_output_fields=filtered,
            )
            != payload
        ):
            events.append(GatewayCallEvent(event_id, row.metadata_))
            turns[event_id] = row.turn
    target = select_target_request(events, removed)
    if not target or not target.get("model"):
        return None
    event = next(e for e in events if e.payload["request"] is target)
    return (
        event,
        turns[event.event_id],
        dict(removed_tool_names=sorted(removed), filtered_output_fields=filtered),
    )
