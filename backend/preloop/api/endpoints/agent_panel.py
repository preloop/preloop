"""Shared conversation events and checked Undo for the Preloop agent panel.

The panel, the session window and the Audit log read the same owner-checked
projection. Every sentence about a change comes from the audit receipt, never
from model text, so a reply that imitates a card or a receipt renders as text.
"""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.models import models
from preloop.models.crud import (
    access_request,
    action_plan,
    action_receipt,
    agent_hold,
    agent_slots,
    contribution,
    crud_flow_execution,
    flow_conversation,
    tool_sets,
)
from preloop.api.endpoints.access_requests import Reason, _status
from preloop.api.endpoints.tool_sets import _translate_errors
from preloop.models.db.session import get_db_session
from preloop.plugins.account_hooks import (
    VISIBLE_FLOW,
    AuthorizationContext,
    authorize,
    filter_viewable,
)
from preloop.services import (
    action_inverse,
    agent_choices,
    agent_draft,
    agent_guide,
    agent_openers,
    agent_setup,
    agent_suggestions,
    agent_verdict,
    console_destinations,
)
from preloop.services import builtin_conversation as agent
from preloop.services import conversation_progress, flow_conversations
from preloop.services.contribution_status import current_status
from preloop.services.execution_concurrency import QUEUED_REASON_ACCOUNT_CAP
from preloop.utils.permissions import user_holds_permission

router = APIRouter(prefix="/agent", tags=["Preloop agent"])

# The old frame and a disabled instance never expose the panel surface.
HIDDEN = frozenset({"instance_off", "old_console"})
PENDING = frozenset({"held", "ready"})


class PanelSuggestion(BaseModel):
    """A typed destination the person's own words asked for.

    The console owns the route. Only the fields of the named form travel, and
    opening it checks access and this revision again and writes nothing.
    """

    id: str = Field(min_length=32, max_length=32)
    destination: agent_suggestions.Destination
    draft: dict[str, str] = Field(default_factory=dict)
    # The object behind a value, by field, so the form opens with it chosen.
    chosen: dict[str, UUID] = Field(default_factory=dict)
    revision: str
    # The person's own words only asked to go there, so no click is needed.
    move: bool = False
    # A form their words asked for. A view that stays beside it opens it.
    opens: bool = False


class PanelMessage(BaseModel):
    """One admitted turn, keyed by its server id for merging across views."""

    id: UUID
    turn: int
    # ``server`` marks a turn whose text the server wrote after the last step.
    input_source: Literal["typed", "voice", "server"]
    text: str
    answer: str
    status: str
    suggestion: PanelSuggestion | None = None


class PanelHold(BaseModel):
    """A server-held request. The card itself is read from its own route."""

    request_id: UUID
    # held, ready, committed, cancelled, expired or failed.
    status: str
    expires_at: datetime
    audit_ids: list[UUID]
    # Who thought of the change: the person in their own words, or the agent.
    proposer: Literal["person", "agent"] = "person"


class PanelForm(BaseModel):
    """A change the person makes themselves, offered by the server.

    The agent asked for something that needs a value the person did not
    type, or that only a person may do. The offer names the console
    destination and the kinds of value left empty. It carries no value.
    """

    id: str = Field(min_length=32, max_length=32)
    destination: agent_suggestions.Destination
    title: str
    withheld: list[str]
    revision: str


class PanelField(BaseModel):
    """One value a form will open with, named as the form names it."""

    name: str
    label: str
    value: str
    shown: str


class PanelStep(BaseModel):
    """One stored step. Everything but ``sentence`` is server-written."""

    id: UUID
    destination: console_destinations.Destination
    # open: act on it now. done: the server's records show it.
    state: Literal["open", "done"]
    fields: list[PanelField]
    withheld: list[str]
    # What the agent never fills on this form.
    never: str | None
    # Everything the person still enters or decides there, from the draft.
    left: list[str] = Field(default_factory=list)
    # The agent's words, shown as plain text beside the card.
    sentence: str
    # The done line, for example "Tracker added: Support".
    line: str | None = None
    position: int
    total: int
    # The object behind a value, by field, so the form opens with it chosen.
    chosen: dict[str, str] = Field(default_factory=dict)
    # The person asked to go here, so every view moves without a click.
    move: bool = False
    # The form this turn's answer is about. A view that stays beside the page
    # opens it, so the answer and the screen say the same.
    opens: bool = False


class PanelGuide(BaseModel):
    """The latest steps of the conversation, one open step at a time."""

    turn: int
    revision: str
    steps: list[PanelStep]
    expired: bool = False
    # Every form step is done and the agent has not been told yet.
    can_continue: bool = False


class PanelVerdict(BaseModel):
    """A checked verdict and the turn it belongs to."""

    turn: int
    card: agent_verdict.VerdictCard


class PanelOpener(BaseModel):
    """One next step for this account. Every word is the server's."""

    id: str
    fact: str
    action: str
    destination: console_destinations.Destination
    label: str
    fields: dict[str, str] = Field(default_factory=dict)
    # The object behind a value, by field, so the form opens with it chosen.
    chosen: dict[str, UUID] = Field(default_factory=dict)


class PanelOpening(BaseModel):
    """What a greeting or "what can you do" is answered with, at once."""

    turn: int
    revision: str
    steps: list[PanelOpener]


class PanelChange(BaseModel):
    """One linked sentence per changed object, from the audit receipt."""

    audit_id: UUID
    change_id: UUID | None
    plan_id: UUID | None = None
    kind: Literal["change", "undo"]
    sentence: str
    object_id: str
    undo_of: UUID | None = None
    can_undo: bool = False
    undo_reason: str | None = None
    expires_at: datetime | None = None


class PanelEndable(BaseModel):
    """The person's own conversation that they can end to free a workspace."""

    conversation_id: UUID
    #: Their own first words in it.
    title: str
    #: What ending it interrupts, if anything.
    state: Literal["answered", "answering", "review"]


class PanelProgress(BaseModel):
    """What the open turn is doing, in fixed words the server owns."""

    phase: Literal[
        "queued",
        "starting",
        "connecting",
        "thinking",
        "tool",
        "writing",
        "stopping",
    ]
    label: str
    #: The turn also starts or connects a workspace, which later turns skip.
    cold: bool
    #: Not part of ``revision``: a view counts on from the first one it reads.
    elapsed_seconds: int
    #: Offered while the turn waits for a workspace.
    oldest: PanelEndable | None = None


class PanelEvents(BaseModel):
    """Bounded snapshot; ``revision`` changes whenever any part changes."""

    conversation_id: UUID
    session_id: str
    state: str
    notice: str
    turns: int
    max_turns: int
    idle_deadline: datetime | None
    pending_turn: bool
    progress: PanelProgress | None = None
    messages: list[PanelMessage]
    holds: list[PanelHold]
    forms: list[PanelForm] = Field(default_factory=list)
    guide: PanelGuide | None = None
    verdicts: list[PanelVerdict] = Field(default_factory=list)
    openings: list[PanelOpening] = Field(default_factory=list)
    can_propose: bool = False
    contribution_draft: UUID | None = None
    contribution: dict[str, str] | None = None
    plan: dict[str, str] | None = None
    review_scope: str | None = None
    changes: list[PanelChange]
    revision: str


class UndoReview(BaseModel):
    """What the person reviews before confirming an Undo."""

    description: str
    revision: str = Field(min_length=64, max_length=64)
    inverse: str


class UndoRequest(BaseModel):
    """Bind the Undo to the exact reviewed inverse and object version."""

    model_config = ConfigDict(extra="forbid")
    revision: str = Field(min_length=64, max_length=64)


class UndoReceipt(BaseModel):
    """The new audit line recorded by the inverse."""

    audit_id: UUID
    change_id: UUID
    undo_of: UUID
    undo_of_audit_id: UUID
    revision: str
    conversation_id: UUID | None


def _visible(db: Session, user: models.User) -> dict[str, Any]:
    """Reject direct use when the instance flag or the new console is off."""
    state = agent.eligibility(db, user)
    if state["reason"] in HIDDEN:
        raise HTTPException(404, "The Preloop agent is off.")
    return state


def _sentence(row: models.AuditLog) -> str:
    """Describe a receipt in one sentence without any model-written text."""
    details = row.details if isinstance(row.details, dict) else {}
    change = details.get("change") or {}
    target = str(change.get("target") or row.resource_id or "the object")
    if row.action == "management_undo":
        return {
            "flow.resume": f"Resumed {target}.",
            "flow.pause": f"Paused {target}.",
            "invitation.cancel": f"Cancelled the invitation for {target}.",
        }.get(details.get("inverse", ""), f"Undid the change to {target}.")
    forward = details.get("forward")
    if forward == "flow.pause":
        return f"Paused {target}."
    if forward == "flow.resume":
        return f"Resumed {target}."
    if forward == "person.invite" or target.startswith("Invite "):
        return f"Invited {target.removeprefix('Invite ')}."
    return f"Changed {target}."


def _suggestion(
    db: Session, user: models.User, state: dict[str, Any], message: PanelMessage
) -> PanelSuggestion | None:
    """Offer a destination for the latest answered turn, from its words only."""
    if not agent.reachable(state) or message.status in {
        "pending",
        "failed",
        "stopping",
        "interrupted",
    }:
        return None
    authority = AuthorizationContext(account_id=user.account_id, db=db, user=user)

    def allowed(permission: str) -> bool:
        return (
            user_holds_permission(db, user, permission)
            and authorize(authority, permission, None).allowed
        )

    found = agent_suggestions.suggest(message.text, allowed)
    if not found:
        return None
    found = agent_suggestions.choose(db, user, allowed, found)
    return PanelSuggestion(
        id=found.key(str(message.id), state["revision"]),
        destination=found.destination,
        draft=found.draft,
        chosen=found.chosen,
        revision=state["revision"],
        move=agent_suggestions.asks_to_go(message.text),
        opens=bool(console_destinations.registry()[found.destination].form),
    )


def _forms(
    state: dict[str, Any], message: models.FlowConversationMessage
) -> list[PanelForm]:
    """Offer the forms the server recorded for the latest turn.

    Every field comes from the server: the reviewed title of the operation,
    a destination from the console's fixed list and server-worded kinds of
    value. Nothing the agent wrote and no value from its request is shown.
    """
    if not agent.reachable(state):
        return []
    offers = (getattr(message, "agent_usage", None) or {}).get("forms", [])
    result = []
    for offer in offers[:5]:
        destination = offer.get("form")
        if destination not in console_destinations.registry():
            continue
        material = json.dumps(
            [str(message.id), state["revision"], offer.get("operation_id"), destination]
        )
        result.append(
            PanelForm(
                id=hashlib.sha256(material.encode()).hexdigest()[:32],
                destination=destination,
                title=str(offer.get("title") or "")[:200],
                withheld=[str(kind)[:80] for kind in offer.get("withheld", [])][:5],
                revision=state["revision"],
            )
        )
    return result


def _guide(
    state: dict[str, Any],
    latest: models.FlowConversationMessage,
    rows: list[models.AgentGuideStep],
) -> PanelGuide | None:
    """Show the done lines of the latest proposal and the step that is open.

    A page has nothing to finish, so it is shown together with the step after
    it and disappears once that one is done.
    """
    if not rows:
        return None
    registry = console_destinations.registry()
    batch = [
        row
        for row in rows
        if row.batch == rows[-1].batch and row.destination in registry
    ]
    done = [row.position for row in batch if row.state == "done"]
    visible = [
        row
        for row in batch
        if row.state == "done"
        or (row.state == "open" and row.position > max(done, default=-1))
    ]
    # The console moves by itself only for the turn that was just answered: to
    # a page when the person asked to go there, and to the first form always.
    fresh = bool(batch and batch[0].turn == latest.turn and not done)
    asked = bool(
        fresh
        and latest.input_source != "server"
        and (
            agent_suggestions.asks_to_go(latest.text)
            or (latest.agent_intent or {}).get("kind") == "navigate"
        )
    )
    form = next((row for row in visible if registry[row.destination].form), None)
    steps = []
    for row in visible:
        spec = registry[row.destination]
        steps.append(
            PanelStep(
                id=row.id,
                destination=row.destination,
                state="done" if row.state == "done" else "open",
                fields=[
                    PanelField(
                        name=name,
                        label=spec.fields[name].label,
                        value=value,
                        shown=console_destinations.shown(spec.fields[name], value),
                    )
                    for name, value in row.fields.items()
                    if name in spec.fields
                ],
                withheld=row.withheld,
                never=spec.never,
                left=agent_draft.left(row),
                sentence=row.sentence,
                line=agent_guide.line(row) if row.state == "done" else None,
                position=row.position + 1,
                total=len(batch),
                chosen=agent_choices.chosen(row.fields),
                move=asked and row is visible[0],
                opens=fresh and row is form,
            )
        )
    # An unread page before a finished form is not a step that ran out.
    expired = any(
        row.state == "expired" and row.position > max(done, default=-1) for row in batch
    )
    if not steps and not expired:
        return None
    return PanelGuide(
        turn=batch[0].turn,
        revision=state["revision"],
        steps=steps,
        expired=expired,
        can_continue=agent_guide.finished(rows),
    )


def _verdicts(
    setup: agent_setup.Setup, turns: list[models.FlowConversationMessage]
) -> list[PanelVerdict]:
    """Write one card for each turn with a verdict, from the access now."""
    return [
        PanelVerdict(turn=message.turn, card=agent_verdict.card(entry, setup))
        for message in turns
        if (
            entry := agent_verdict.settled(
                (message.agent_usage or {}).get(agent_verdict.VERDICTS, [])
            )
        )
    ]


def _openings(
    db: Session,
    user: models.User,
    state: dict[str, Any],
    turns: list[models.FlowConversationMessage],
) -> list[PanelOpening]:
    """Show the stored next steps this person may still see and open."""
    stored = [
        (message.turn, steps)
        for message in turns
        if (steps := agent_openers.shown(message.agent_usage))
    ]
    if not stored or not agent.reachable(state):
        return []
    ways = agent_setup.access(db, user)
    registry = console_destinations.registry()
    return [
        PanelOpening(
            turn=turn,
            revision=state["revision"],
            steps=[
                PanelOpener(
                    **step,
                    label=registry[step["destination"]].label
                    if registry[step["destination"]].form
                    else f"Open {registry[step['destination']].label}",
                )
                for step in steps
                if agent_openers.visible(ways, step["id"], step["destination"])
            ],
        )
        for turn, steps in stored
    ]


def _changes(
    db: Session, user: models.User, thread: models.FlowConversation
) -> list[PanelChange]:
    """Project receipts and Undo lines, marking reversed changes."""
    rows = action_receipt.conversation_changes(db, user.account_id, user.id, thread.id)
    undone = {
        str((r.details or {}).get("undo_of"))
        for r in rows
        if r.action == "management_undo"
    }
    now = datetime.now(UTC)
    result = []
    for row in rows:
        details = row.details if isinstance(row.details, dict) else {}
        expires = details.get("expires_at")
        expires_at = datetime.fromisoformat(expires) if expires else None
        reason = None
        if row.action == "management_change":
            if str(row.change_id) in undone:
                reason = "This change was already undone."
            elif not details.get("inverse_ref"):
                reason = details.get("undo_reason") or action_inverse.NO_INVERSE
            elif expires_at and expires_at <= now:
                reason = "The undo window has closed."
        result.append(
            PanelChange(
                audit_id=row.id,
                change_id=row.change_id,
                plan_id=row.plan_id,
                kind="undo" if row.action == "management_undo" else "change",
                sentence=_sentence(row),
                object_id=str((details.get("change") or {}).get("id") or ""),
                undo_of=UUID(details["undo_of"]) if details.get("undo_of") else None,
                can_undo=row.action == "management_change" and reason is None,
                undo_reason=reason if row.action == "management_change" else None,
                expires_at=expires_at,
            )
        )
    return result


def _progress(
    db: Session,
    user: models.User,
    thread: models.FlowConversation,
    turns: list[models.FlowConversationMessage],
) -> PanelProgress | None:
    """Read the open turn's step, and what its run waits for without a slot."""
    queued, label, oldest = False, conversation_progress.QUEUED, None
    if thread.state == "starting":
        run = flow_conversation.current_execution(db, thread)
        queued = bool(run and run.queued_reason == QUEUED_REASON_ACCOUNT_CAP)
    if queued:
        label, oldest = _waiting_for(db, user, thread)
    step = conversation_progress.progress(
        thread, turns[-1] if turns else None, queued=queued, waiting_for=label
    )
    if step is None:
        return None
    return PanelProgress(**step, oldest=oldest if step["phase"] == "queued" else None)


def _waiting_for(
    db: Session, user: models.User, thread: models.FlowConversation
) -> tuple[str, PanelEndable | None]:
    """Say what holds the workspaces, from what this person may see.

    Flows they may not see and other people's conversations are only "other
    work": no name, no number and no text of theirs.
    """
    wait = agent_slots.waiting_behind(db, thread)
    seen = (
        filter_viewable(db, user, VISIBLE_FLOW, wait.flows)
        if agent_setup.permission_check(db, user)("view_flows")
        else []
    )
    label = conversation_progress.queued_label(
        flow_runs=len(seen),
        conversations=len(wait.own),
        others=wait.others or len(seen) < len(wait.flows),
        closing=wait.closing,
    )
    if wait.closing or not wait.own:
        return label, None
    row = wait.own[0]
    first = flow_conversation.messages(db, row.id, limit=1)
    return label, PanelEndable(
        conversation_id=row.id,
        title=" ".join(first[0].text.split())[:80] if first else "",
        state="review"
        if row.id in wait.reviews
        else "answered"
        if row.state == "waiting"
        else "answering",
    )


@router.get("/conversations/{conversation_id}/events")
def conversation_events(
    conversation_id: UUID,
    response: Response,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> PanelEvents:
    """Return the owner's turns, held requests and receipts for every view.

    Each view merges by message, request and receipt id and skips duplicates,
    so a view that missed a hint catches up by reading this again. Prior
    records stay readable after the account turns the agent off.
    """
    agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    state = _visible(db, current_user)
    thread = flow_conversation.get(db, conversation_id, current_user.account_id)
    if (
        not thread
        or thread.owner_user_id != current_user.id
        or thread.flow_id != (state.get("panel_flow_id") or state["history_flow_id"])
    ):
        raise HTTPException(404, "Conversation unavailable.")
    turns = flow_conversation.messages(db, thread.id, limit=200)
    messages = [
        PanelMessage(
            id=m.id,
            turn=m.turn,
            input_source=m.input_source
            if m.input_source in {"voice", "server"}
            else "typed",
            text=m.text,
            answer=m.answer,
            status=m.status,
        )
        for m in turns
    ]
    # A launch refusal has no runtime callback. A separate conversation read
    # may already have marked the thread failed while leaving the turn pending.
    # Project only the response, never reconcile or close holds on this GET.
    failed_start = (
        bool(turns)
        and thread.state in {"starting", "stopped", "failed"}
        and not thread.end_requested
        and not thread.stop_reason
        and thread.execution_id is not None
        and turns[-1].turn == thread.turns
        and turns[-1].execution_id == thread.execution_id
        and turns[-1].status == "pending"
        and not turns[-1].answer
        and crud_flow_execution.conversation_start_failed(db, thread)
    )
    # The same holds for a run that failed later and could not report it.
    failure = (
        flow_conversations.start_failure(db, thread)
        if failed_start
        else flow_conversations.failed_run(db, thread)
    )
    if (
        failure
        and messages
        and messages[-1].status in {"pending", "working", flow_conversation.STOPPING}
    ):
        messages[-1].status = "failed"
    if messages:
        messages[-1].suggestion = _suggestion(db, current_user, state, messages[-1])
    now = datetime.now(UTC)
    holds = [
        PanelHold(
            request_id=row.request_id,
            status="expired"
            if row.status in PENDING and row.expires_at <= now
            # Sent once, with no verified outcome yet or at all.
            else "failed"
            if row.status == "applying"
            else row.status,
            expires_at=row.expires_at,
            audit_ids=[UUID(entry["audit_id"]) for entry in row.receipts]
            if state["can_audit"]
            else [],
            proposer="agent"
            if (row.payload or {}).get("proposer") == "agent"
            else "person",
        )
        for row in agent_hold.conversation_decisions(db, thread, offset=0, limit=50)
        if row.status != "held" or "plan_id" not in row.payload
    ]
    forms = _forms(state, turns[-1]) if turns else []
    guide = None
    # A turn failed, not the conversation: the next message goes on from here.
    restarts = bool(failure) or flow_conversation.restartable(thread)
    live = agent.reachable(state) and (
        restarts or thread.state not in {"ended", "failed"}
    )
    if turns and live and not thread.end_requested:
        # The one place this read writes: a step is done when the server's own
        # records show it, and the next one opens without a model call.
        guide = _guide(state, turns[-1], agent_guide.advance(db, thread.id))
    verdicts = (
        _verdicts(agent_setup.read(db, current_user), turns)
        if agent.reachable(state)
        and any((m.agent_usage or {}).get(agent_verdict.VERDICTS) for m in turns)
        else []
    )
    # Discard open reviews when either operation or preview rights change,
    # even if the owner can still read this conversation's history.
    review_scope = None
    plan = (
        action_plan.latest(db, thread)
        if state["available"]
        and {"preloop_code_mode", "preloop_call"}.issubset(state["effective_tools"])
        else None
    )
    if plan or any(h.status == "held" for h in holds):
        from preloop.services.agent_holds import digest as review_digest

        review_scope = review_digest(
            [
                state["revision"],
                state["available"],
                state["can_invite"],
                state["can_pause"],
                state["can_audit"],
                state["can_decisions"],
                tool_sets.can_manage(db, current_user),
            ]
        )
    changes = _changes(db, current_user, thread)
    proposal = contribution.latest(db, thread) if state["available"] else None
    if (
        proposal
        and turns
        and proposal.confirmed_at >= turns[-1].created_at.replace(tzinfo=UTC)
    ):
        # The person already acted on this answer. Do not offer it again.
        for verdict in verdicts:
            verdict.card.can_propose = verdict.card.open_tracker = False
    snapshot = PanelEvents(
        can_propose=state["available"],
        contribution_draft=contribution.saved(db, thread)
        if state["available"]
        else None,
        contribution=dict(
            id=str(proposal.id),
            status=current_status(proposal),
            revision=str(proposal.updated_at),
        )
        if proposal
        else None,
        conversation_id=thread.id,
        session_id=f"thread-{thread.id}",
        state="stopped" if restarts else thread.state,
        notice=failure or thread.notice,
        turns=thread.turns,
        max_turns=thread.max_turns,
        idle_deadline=None if failure else thread.idle_deadline,
        pending_turn=any(m.status in {"pending", "stopping"} for m in messages),
        progress=None if failure else _progress(db, current_user, thread, turns),
        messages=messages,
        holds=holds,
        forms=forms,
        guide=guide,
        verdicts=verdicts,
        openings=_openings(db, current_user, state, turns),
        plan=plan,
        review_scope=review_scope,
        changes=changes,
        revision="",
    )
    digest = hashlib.sha256(
        snapshot.model_dump_json(
            exclude={"revision": True, "progress": {"elapsed_seconds"}}
        ).encode()
    ).hexdigest()
    return snapshot.model_copy(update={"revision": digest})


def _undo_error(exc: action_inverse.UndoRefusedError) -> HTTPException:
    """Keep the server's reason so the row can show it."""
    return HTTPException(exc.status, str(exc))


@router.post("/changes/{change_id}/undo/preview")
def preview_undo(
    change_id: UUID,
    response: Response,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> UndoReview:
    """Show the exact inverse with the person's current rights. Changes nothing."""
    agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    _visible(db, current_user)
    try:
        review = action_inverse.preview(db, current_user, change_id)
    except action_inverse.UndoRefusedError as exc:
        raise _undo_error(exc) from exc
    return UndoReview(
        description=review.description,
        revision=review.revision,
        inverse=review.inverse,
    )


@router.post("/changes/{change_id}/undo")
def apply_undo(
    change_id: UUID,
    body: UndoRequest,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> UndoReceipt:
    """Run the reviewed inverse once, as the person, and link its new event."""
    agent.human(current_user, authorization)
    _visible(db, current_user)
    try:
        event = action_inverse.apply(db, current_user, change_id, body.revision)
    except action_inverse.UndoRefusedError as exc:
        db.rollback()
        raise _undo_error(exc) from exc
    details = event.details or {}
    if (
        event.account_id != current_user.account_id
        or event.user_id != current_user.id
        or event.action != "management_undo"
        or event.status != "success"
        or event.change_id != action_receipt.undo_id(change_id)
        or details.get("undo_of") != str(change_id)
        or not details.get("undo_of_audit_id")
    ):
        raise HTTPException(502, "Could not verify yet. Check again.")
    return UndoReceipt(
        audit_id=event.id,
        change_id=event.change_id,
        undo_of=change_id,
        undo_of_audit_id=details["undo_of_audit_id"],
        revision=body.revision,
        conversation_id=event.conversation_id,
    )


class AgentAccessAsk(BaseModel):
    """Ask about the current member's own refusal without sharing the draft."""

    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern="^[0-9a-f]{64}$")
    reason: Reason


def _refusal(db: Session, user: models.User) -> dict[str, Any]:
    """Only membership and role refusals can go to an administrator."""
    state = _visible(db, user)
    if state["reason"] not in {"rollout", "admins_only", "no_access"}:
        raise HTTPException(409, "Access changed. Check availability again.")
    state["revision"] = access_request.agent_revision(
        db, user, state["revision"], state["reason"]
    )
    return state


@router.get("/access-request")
def agent_access_status(
    response: Response,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Read the current refusal and any existing request, including after a timeout."""
    agent.human(current_user, authorization)
    response.headers["Cache-Control"] = "private, no-store"
    with _translate_errors(db):
        user = access_request.member(db, current_user.account_id, current_user.id)
        state = _refusal(db, user)
        row = access_request.pending_agent(db, user)
        return dict(
            revision=state["revision"],
            tool="Preloop agent",
            request=_status(row) if row else None,
        )


@router.post("/access-request")
def ask_agent_access(
    body: AgentAccessAsk,
    authorization: str = Header(default=""),
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, Any]:
    """Send only the reviewed reason to the existing access Inbox."""
    agent.human(current_user, authorization)
    with _translate_errors(db):
        access_request.lock_account(db, current_user.account_id)
        user = access_request.member(
            db, current_user.account_id, current_user.id, lock=True
        )
        state = _refusal(db, user)
        if state["revision"] != body.revision:
            raise HTTPException(409, "Access changed. Check availability again.")
        row = access_request.submit_agent(db, user, state["reason"], body.reason)
        receipt = _status(row)
        db.commit()
        return receipt
