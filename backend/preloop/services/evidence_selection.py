"""Use the same half-open selector for Events, counts and evidence."""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Self
from uuid import UUID

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from preloop.api.managed_credentials import is_managed_execution_credential
from preloop.models import models
from preloop.models.crud.approval_workflow import workflow_label
from preloop.models.crud import audit_events, crud_approval_request
from preloop.services import record_expiry, retention_policy
from preloop.schemas.gateway_usage import RuntimeSessionActivityItem
from preloop.services.agent_guard import redact
from preloop.services.agent_visibility import agent_fact_allowed
from preloop.services.audit.service import is_reference_record
from preloop.services.runtime_session_visibility import (
    can_view_session_cost,
    gateway_metadata,
)


class EventSelection(BaseModel):
    """No unrecognized filter may accidentally produce a broader export."""

    model_config = ConfigDict(extra="forbid", str_max_length=500)
    start: AwareDatetime
    end: AwareDatetime
    q: str = ""
    group_id: str | None = Field(default=None, min_length=1)
    actor: str = ""
    agent: str = ""
    user_id: UUID | None = None
    conversation_id: UUID | None = None
    session_id: UUID | None = None
    approval_id: UUID | None = None
    flow_execution_id: UUID | None = None
    via_agent: bool = False
    decision: str = ""
    decider: str = ""
    tool_name: str = ""
    tool: list[str] = Field(default_factory=list, max_length=100)
    outcome: list[str] = Field(default_factory=list, max_length=20)
    outcome_match: Literal["all", "any"] = "all"
    event_type: list[str] = Field(default_factory=list, max_length=50)
    min_cost: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    max_cost: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    order: Literal["newest", "oldest"] = "newest"

    @model_validator(mode="after")
    def bounds(self) -> Self:
        """Normalize offset-aware instants, preserving subsecond boundaries."""
        self.start, self.end = self.start.astimezone(UTC), self.end.astimezone(UTC)
        if self.end <= self.start:
            raise ValueError("Choose an end after start.")
        if (
            self.min_cost is not None
            and self.max_cost is not None
            and self.min_cost > self.max_cost
        ):
            raise ValueError("Choose a maximum at least as high as the minimum.")
        return self


class EvidenceSelection(BaseModel):
    """Period scope must be chosen explicitly and cannot carry event filters."""

    model_config = ConfigDict(extra="forbid")
    scope: Literal["matching", "period"] = "matching"
    events: EventSelection
    include_files: bool = False
    runtime_session_id: UUID | None = None
    file_ids: list[UUID] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def scope_check(self) -> Self:
        """Files in a filtered export must be explicitly named in one session."""
        if self.scope == "period":
            if self.events.end - self.events.start > timedelta(days=366):
                raise ValueError("Choose at most 366 days.")
            if self.events.model_dump(exclude_defaults=True, exclude={"start", "end"}):
                raise ValueError("Remove event filters before choosing Full period.")
            for stamp in (self.events.start, self.events.end):
                if stamp != stamp.replace(hour=0, minute=0, second=0, microsecond=0):
                    raise ValueError("Full period uses UTC dates.")
        if not self.include_files and (self.file_ids or self.runtime_session_id):
            raise ValueError("Enable files to select a session.")
        if self.file_ids and not self.runtime_session_id:
            raise ValueError("Select a session.")
        if self.scope == "matching" and self.include_files and not self.file_ids:
            raise ValueError("Choose the files to include.")
        if (
            self.events.session_id
            and self.include_files
            and self.runtime_session_id != self.events.session_id
        ):
            raise ValueError("Choose files from the same session.")
        if len(set(self.file_ids)) != len(self.file_ids):
            raise ValueError("Select each file once.")
        return self


def describe_event(
    item: tuple[Any, ...],
    rules: dict[str, retention_policy.RetentionSetting],
    user: models.User,
    *,
    halt_cutoff: datetime | None,
    expanded: bool = False,
) -> dict[str, Any]:
    """Show an approval alongside the caller, even when the decider is unknown.

    ``halt_cutoff`` is ``crud_approval_request.stale_pending_cutoff``, read once
    for the whole page or export.
    """
    entry, log, actor, approval, decider, consent, undone, agent_owner, requester = item
    details = redact(log.details or {}) if log else {}
    if log and log.details:
        # The display mask can replace a stored redaction marker. Flag the
        # change so the rule action can distinguish a literal "Hidden" value.
        if expanded and log.action == "tool_call":
            key = (
                "tool_args" if log.details.get("tool_args") is not None else "arguments"
            )
            if details.get(key) != log.details.get(key):
                details["tool_args_redacted"] = True
        # Numeric metering counts are safe even though credential redaction
        # deliberately masks any field containing "token".
        for key in ("total_tokens", "prompt_tokens", "completion_tokens"):
            if isinstance(log.details.get(key), int):
                details[key] = log.details[key]
        # So is the label a person gave a key, when the text itself is clean.
        if isinstance(label := log.details.get("api_key_name"), str):
            details["api_key_name"] = redact({"label": label})["label"]
    client = details.get("runtime_principal_type") == "mcp_oauth"
    recorded = details.get("runtime_principal_name") if client else None
    approved_name = approval.managed_agent_name if approval else None
    approval_actor = None
    if (
        approved_name
        and not approval.managed_agent_id
        and audit_events.SIGNED_IN in approved_name
    ):
        approval_actor = audit_events.client_actor(approved_name, requester)
        approved_name = None
        if not log or log.action == "approval_created":
            recorded = recorded or approval_actor
            actor = actor or requester
    actor = audit_events.client_actor(recorded, actor) or actor
    agent = None if client else audit_events.stored_agent(details) or approved_name
    # A call made with an agent's own credential has no person behind it. The
    # agent is the actor of its calls and of the request they opened; what the
    # server then did about that request stays the system's own act.
    agent_acted = bool(
        log
        and not actor
        and agent
        and (audit_events.stored_agent(details) or log.action == "approval_created")
    )
    via = bool(log and log.acting_agent_id)
    owner = bool(log and log.user_id == user.id)
    state = approval.status if approval else None
    if approval and crud_approval_request.is_stale_pending(
        approval,
        now=datetime.now(UTC).replace(tzinfo=None),
        halt_cutoff=halt_cutoff,
    ):
        # Nobody can decide it any more, whether or not the sweep has run.
        state = "expired"
    decision = state if approval else details.get("decision")
    if approval and approval.decided_by_ai and not decider:
        decider = "Automated decision"
    expiry = record_expiry.projection(
        rules["audit"] if log else rules["approvals"],
        entry.stamp if log else approval.requested_at,
        held=bool(not log and approval.legal_hold),
    )
    approval_info = None
    if approval:
        # Keep the decision in the audit record. The summary and rule can
        # contain the same workspace snapshot as the private approval.
        private = consent is not None or approval.tool_name == "owner_consent"
        show_payload = not private or (
            consent is not None
            and consent.account_id == user.account_id == approval.account_id
            and consent.owner_user_id == user.id
            and not is_managed_execution_credential(user)
        )
        approval_info = {
            "id": str(approval.id),
            "status": state,
            "did_not_run": approval.did_not_run,
            "awaiting_poll": approval.awaiting_poll,
            "tool": approval.tool_name,
            "execution_id": approval.execution_id,
            "agent": approved_name,
            **({"actor": approval_actor} if approval_actor else {}),
            "summary": approval.summary if show_payload else None,
            "decided_by_ai": bool(approval.decided_by_ai),
            "auto_approved_reason": approval.auto_approved_reason,
            "expires_at": record_expiry.utc(approval.expires_at).isoformat()
            if approval.expires_at
            else None,
            "connection": approval.server_name,
            "session_id": str(approval.runtime_session_id)
            if approval.runtime_session_id
            else None,
            "workflow": str(approval.approval_workflow_id),
            "workflow_name": workflow_label(approval.approval_workflow)
            if show_payload
            and approval.approval_workflow
            and approval.approval_workflow.account_id == user.account_id
            else None,
            "rule": redact(approval.rule_context) if show_payload else None,
            "decider": decider,
            "requested_at": record_expiry.utc(approval.requested_at).isoformat(),
            "resolved_at": record_expiry.utc(approval.resolved_at).isoformat()
            if approval.resolved_at
            else None,
            "retention": record_expiry.projection(
                rules["approvals"],
                approval.requested_at,
                held=bool(approval.legal_hold),
                pending=approval.status == "pending",
            ),
        }
    reason = None
    if via:
        if undone:
            reason = "This change was already undone."
        elif not owner:
            reason = "Only the person who made this change can undo it."
        elif not log.change_id or not details.get("inverse_ref"):
            reason = (
                details.get("undo_reason") or "This change has no recorded inverse."
            )
        elif details.get("expires_at") and record_expiry.utc(
            datetime.fromisoformat(details["expires_at"])
        ) <= datetime.now(UTC):
            reason = "The undo window has closed."
    # An inverse is resolved from the receipt, never from a browser-supplied payload.
    details.pop("inverse_ref", None)
    if via and isinstance(details.get("change"), dict):
        details["change"].pop("inverse_ref", None)
    return {
        "id": str(entry.id),
        "group": entry.group_id,
        "timestamp": record_expiry.utc(entry.stamp).isoformat(),
        "action": log.action if log else "approval_" + approval.status,
        "resource_type": log.resource_type if log else "approval",
        "resource_id": log.resource_id if log else approval.tool_name,
        "status": log.status if log else approval.status,
        "actor": actor or (agent if agent_acted else None),
        "actor_kind": "person" if actor else "agent" if agent_acted else None,
        "user_id": str(log.user_id) if log and log.user_id else None,
        "agent": agent,
        "agent_owner": agent_owner,
        "decider": decider,
        "decision": decision,
        "approval": approval_info,
        "via_agent": via,
        "conversation_id": str(log.conversation_id)
        if via and log.conversation_id
        else None,
        "change_id": str(log.change_id) if via and log.change_id else None,
        "undo_reason": reason,
        "details": details,
        "retention": expiry,
        "chain_seq": log.chain_seq if log else None,
        "row_hash": log.row_hash if log else None,
        "prev_hash": log.prev_hash if log else None,
        "redacted_row_hash": log.redacted_row_hash if log else None,
        "redaction_event_id": str(log.redaction_event_id)
        if log and log.redaction_event_id
        else None,
    }


def event_page(
    db: Session,
    account: models.Account,
    user: models.User,
    filters: EventSelection | None,
    *,
    reference: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Resolve a deep link without scanning earlier pages or relying on local time."""
    located = audit_events.locate(db, account.id, reference) if reference else None
    if reference and not located:
        raise HTTPException(404, "Event not in this range. Clear filters.")
    before = None
    if cursor:
        try:
            stamp, uid = cursor.split("|")
            before = (datetime.fromisoformat(stamp), UUID(uid))
        except ValueError as exc:
            raise HTTPException(422, "Invalid event cursor.") from exc
    halt_cutoff = crud_approval_request.stale_pending_cutoff(db, account_id=account.id)
    rows = audit_events.read(
        db,
        account.id,
        filters.model_dump() if filters else {},
        limit=limit + 1,
        before=before,
        group=located[0] if located else None,
        halt_cutoff=halt_cutoff,
    )
    rules = record_expiry.effective(db, account)

    items = [
        describe_event(
            row,
            rules,
            user,
            halt_cutoff=halt_cutoff,
            expanded=located is not None,
        )
        for row in rows[:limit]
    ]
    if not can_view_session_cost(db, user):
        for item in items:
            item["details"] = gateway_metadata(item["details"], can_view_cost=False)
    if located and not cursor:
        items.sort(key=lambda i: i["id"] != reference)
    if located and not cursor and all(i["id"] != reference for i in items):
        # A long lifecycle can put the requested child beyond the first page.
        focused = audit_events.read(
            db, account.id, {"reference": reference}, group=located[0], limit=1
        )
        if focused:
            items.insert(
                0,
                describe_event(
                    focused[0], rules, user, halt_cutoff=halt_cutoff, expanded=True
                ),
            )
    last = rows[limit - 1][0] if len(rows) > limit else None
    return {
        "items": items,
        "nextCursor": f"{last.stamp.isoformat()}|{last.id}" if last else None,
        "focus_at": record_expiry.utc(located[1]).isoformat() if located else None,
    }


#: Characters of a call's arguments that a list of calls carries. The audit
#: event has the rest.
ARGUMENT_PREVIEW = 4000


def _preview(value: Any, left: int) -> tuple[Any, int]:
    """Copy as much of ``value`` as fits; below zero left, something was cut."""
    if left <= 0:
        return None, -1
    if isinstance(value, dict):
        kept = {}
        for key, child in value.items():
            left -= len(str(key))
            part, left = _preview(child, left)
            if part is not None or left >= 0:
                kept[key] = part
            if left < 0:
                break
        return kept, left
    if isinstance(value, list):
        items = []
        for child in value:
            part, left = _preview(child, left)
            if part is not None or left >= 0:
                items.append(part)
            if left < 0:
                break
        return items, left
    if isinstance(value, str) and len(value) > left:
        return value[:left] + "…", -1
    return value, left - len(str(value))


def attach_arguments(
    db: Session,
    user: models.User,
    account_id: UUID,
    session_id: str,
    items: list[RuntimeSessionActivityItem],
) -> None:
    """Show what each call was asked to do, exactly as the audit log shows it.

    The timeline keeps only names and sizes. The audit log keeps the values,
    masked when they were stored, and may be read with its own permission. A
    reader without it is told so, and not whether the values exist.

    Args:
        db: Database session.
        user: The reader.
        account_id: Account of the session.
        session_id: Runtime session whose timeline is read.
        items: The page's items. Tool calls among them are changed in place.
    """
    calls = [item for item in items if item.activity_type == "tool_call"]
    if not calls:
        return
    if not agent_fact_allowed(db, user, "view_audit_logs"):
        for item in calls:
            item.arguments_state = "withheld"
        return
    ids = {
        id(item): str(key)
        for item in calls
        if (key := item.metadata.get("call_id") or item.metadata.get("correlation_id"))
    }
    stamps = [record_expiry.utc(item.timestamp) for item in calls]
    # A row is written when its call ends. The decision can be hours older,
    # because the call waited for a person.
    waited = max(
        (
            int(item.metadata.get("duration_ms") or 0)
            for item in calls
            if isinstance(item.metadata.get("duration_ms") or 0, (int, float))
        ),
        default=0,
    )
    found = audit_events.call_arguments(
        db,
        account_id,
        session_id,
        set(ids.values()),
        start=min(stamps) - timedelta(milliseconds=waited) - timedelta(days=1),
        end=max(stamps) + timedelta(hours=1),
    )
    for item in calls:
        event_id, stored = found.get(ids.get(id(item), ""), (None, None))
        if stored is None:
            item.arguments_state = "absent"
            continue
        item.audit_event_id = str(event_id)
        if is_reference_record(stored):
            item.arguments_state = "names_only"
            continue
        item.arguments, left = _preview(redact(stored), ARGUMENT_PREVIEW)
        item.arguments_state = "recorded" if left >= 0 else "cut"
