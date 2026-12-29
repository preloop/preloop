"""Rebuild Optimize previews from authorized results, never from client edits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.services import session_reader
from preloop.services.context_analysis import GatewayCallEvent
from preloop.services.context_optimization import CONTEXT_OPTIMIZATION_KEY
from preloop.models.crud.model_alias import equivalent_aliases
from preloop.services.model_runtime_resolver import gateway_model_alias_candidates
from preloop.services.replay_savings_service import (
    REPLAY_MAX_SPEND_USD,
    build_payload_cost_estimator,
)
from preloop.services.session_optimization import ACTION_PERMISSIONS
from preloop.services.session_optimization_scope import (
    Selection,
    eligible_models,
    fingerprint,
    reader_key,
    resolve_selection,
    verification_target,
)
from preloop.services.subject_governance import (
    get_subject_governance,
    is_tool_enabled_for_subject,
    set_subject_governance,
)
from preloop.services.work_selection import holds_permission


class OptimizationReview(BaseModel):
    """Specify a saved suggestion and a subset of its proposed tools."""

    model_config = ConfigDict(extra="forbid")
    job_id: UUID
    suggestion_id: str
    operation: Literal["verify", "apply"]
    tools: list[str] = Field(default_factory=list)
    revision: str | None = None
    consented: bool = False


@dataclass
class Proposal:
    """Keep the request body server-side, returning only the preview."""

    preview: dict[str, Any]
    suggestion: dict[str, Any]
    candidate: dict[str, Any] | None = None
    event: GatewayCallEvent | None = None
    model: models.AIModel | None = None
    draft: dict[str, Any] | None = None
    verification_revision: int = 0


def _verification(
    choices: list[models.AIModel],
    rows: list[Any],
    suggestion: dict[str, Any],
) -> Proposal:
    """Use one affected request from the selected turns, preferring cited calls."""
    match = verification_target(rows, suggestion)
    if not match:
        raise HTTPException(422, "No retained request supports this change.")
    event, turn, candidate = match
    target = event.payload["request"]
    # Replaying on a different default could disclose the stored request to
    # another provider. Only an unambiguous recorded route can be verified.
    recorded_id = event.payload.get("ai_model_id")
    matches = [
        choice
        for choice in choices
        if target["model"] in gateway_model_alias_candidates(choice)
    ]
    if len(matches) != 1 or (recorded_id and str(matches[0].id) != recorded_id):
        raise HTTPException(422, "The recorded model is unavailable for verification.")
    model = matches[0]
    trials = 3
    estimate = 2 * trials * build_payload_cost_estimator(model)(target)
    preview = dict(
        provider=model.provider_name,
        model=model.name,
        turn=turn,
        trials=trials,
        cap=REPLAY_MAX_SPEND_USD,
        estimate=estimate,
        event_id=event.event_id,
        compacted=bool(event.payload.get("body_compaction")),
    )
    return Proposal(
        preview,
        suggestion,
        candidate=candidate,
        event=event,
        model=model,
    )


def edit_preview(
    db: Session,
    account: models.Account,
    suggestion: dict[str, Any],
) -> Proposal:
    """Read the exact current values and construct the next-call diff."""
    action = suggestion["action"]
    kind = action["type"]
    params = action["params"]
    subject_id = params.get("subject_id")
    changes: list[dict[str, Any]] = []
    draft = None
    if kind == "set_budget":
        alias = params.get("model_alias")
        names = equivalent_aliases(db, account.id, alias) if alias else [alias]
        policies = crud.crud_budget_policy.get_policies_for_subject(
            db, account.id, params["subject_type"], UUID(subject_id)
        )
        policy = next(
            (
                p
                for p in policies
                if p.period.value == params["period"] and p.model_alias in names
            ),
            None,
        )
        changes.append(
            dict(
                name=f"{params['period'].capitalize()} hard limit",
                before=f"${policy.hard_limit_usd:.2f}"
                if policy and policy.hard_limit_usd is not None
                else "No limit",
                after=f"${params['hard_limit_usd']:.2f}",
            )
        )
    elif kind == "disable_builtin_tools":
        for name in params["tool_names"]:
            config = crud.crud_tool_configuration.get_by_tool_name_and_source(
                db, account_id=str(account.id), tool_name=name, tool_source="builtin"
            )
            enabled = config is None or config.is_enabled
            changes.append(
                dict(
                    name=name,
                    before="Enabled" if enabled else "Disabled",
                    after="Disabled",
                )
            )
    else:
        scope = dict(subject_type=params["subject_type"], subject_id=subject_id)
        settings = get_subject_governance(account.meta_data or {}, **scope)
        if kind == "scope_tools":
            overrides = dict(settings.get("tool_enabled_overrides") or {})
            for name in params["tool_names"]:
                enabled = is_tool_enabled_for_subject(
                    account.meta_data,
                    tool_name=name,
                    subject_context={"managed_agent_id": subject_id},
                )
                changes.append(
                    dict(
                        name=name,
                        before="Shown" if enabled else "Hidden",
                        after="Hidden",
                    )
                )
                overrides[name] = False
            settings["tool_enabled_overrides"] = overrides
            draft = set_subject_governance(
                account.meta_data or {}, **scope, config=settings
            )
        else:
            current = settings.get(CONTEXT_OPTIMIZATION_KEY) or {}
            for key, label in (
                ("dedupe_tool_results", "Remove duplicate tool results"),
                ("strip_noise", "Strip repeated noise"),
                ("max_tool_result_chars", "Tool result character limit"),
            ):
                if key in params:
                    changes.append(
                        dict(
                            name=label,
                            before=current.get(key, "Default"),
                            after=params[key],
                        )
                    )
    return Proposal(dict(changes=changes), suggestion, draft=draft)


def review(
    db: Session,
    account: models.Account,
    user: models.User,
    session_id: str,
    request: OptimizationReview,
) -> Proposal:
    """Check current reader, model, action and target rights on every request."""
    viewer = reader_key(db, user, session_id)
    if not holds_permission(db, user, "edit_ai_models"):
        raise HTTPException(403, "You need permission to edit models.")
    job = crud.crud_optimization_job.get_for_session(
        db,
        job_id=request.job_id,
        account_id=account.id,
        runtime_session_id=session_id,
    )
    if (
        not job
        or job.viewer_key != viewer
        or not job.result
        or job.status != "succeeded"
    ):
        raise HTTPException(404, "Analysis unavailable.")
    choices = eligible_models(db, user)
    verify = request.operation == "verify"
    _, key, window = resolve_selection(
        db,
        account,
        session_id,
        Selection.model_validate(job.selection),
        choices,
        payloads=verify,
    )
    if key != job.scope_key:
        raise HTTPException(409, "The recorded turns changed. Review again.")
    suggestion = next(
        (s for s in job.result["suggestions"] if s["id"] == request.suggestion_id), None
    )
    if not suggestion or not suggestion.get("action"):
        raise HTTPException(422, "Select a change.")
    if verify:
        proposal = _verification(choices, window["rows"], suggestion)
        proposal.verification_revision = job.verification_revision
    else:
        action = suggestion["action"]
        kind = action["type"]
        permission = ACTION_PERMISSIONS.get(kind)
        if not permission or not holds_permission(db, user, permission):
            raise HTTPException(
                403, "You no longer have permission to make this change."
            )
        params = action["params"]
        if kind != "disable_builtin_tools":
            row = session_reader.resolve(db, user, session_id)
            if not row.agent_id or str(row.agent_id) != params.get("subject_id"):
                raise HTTPException(403, "This agent is unavailable to you.")
        if kind in ("scope_tools", "disable_builtin_tools"):
            if not request.tools or not set(request.tools) <= set(params["tool_names"]):
                raise HTTPException(422, "Select at least one tool.")
            params = {**params, "tool_names": sorted(set(request.tools))}
            suggestion = {**suggestion, "action": {**action, "params": params}}
        proposal = edit_preview(db, account, suggestion)
    proposal.preview["revision"] = fingerprint(
        viewer,
        job.id,
        suggestion,
        request.operation,
        proposal.preview,
        proposal.model.id if proposal.model else None,
        proposal.verification_revision,
    )
    return proposal
