"""Every open read the agent can dispatch, checked for another member's text.

The account has two members with the same work: a session of their own agent
(title, summary, opening prompt, alias, terminal labels), a hosted
conversation, a run started by hand, a held tool call, an answered question,
an audit entry, a note and a content-rule hit. Each piece of text carries its
own marker. The whole application is mounted, and every open read the broker
can dispatch is called through the real bridge and the real handlers as the
agent of one of the two members.

The agent may bring back the other member's tool arguments, agent reasoning
and audit details, as content. Nothing else of theirs may come back, and the
person's own session names must.
"""

import json
import os
import re
import socket
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastmcp.exceptions import ToolError
from preloop.models import models
from preloop.models.crud import (
    crud_agent_control_command,
    crud_api_usage,
    crud_approval_event,
    crud_approval_workflow,
    crud_flow_execution,
    crud_managed_agent,
    crud_runtime_session,
    crud_session_search_document,
    crud_user,
)
from preloop.models.crud import flow_conversation as threads
from preloop.models.crud.policy_notice_hit import crud_policy_notice_hit
from preloop.models.crud.session_search_document import SessionSearchChunk
from preloop.models.schemas.flow_execution import FlowExecutionCreate
from preloop.models.schemas.tool_configuration import ApprovalWorkflowCreate
from preloop.services import agent_reads
from preloop.services.operation_classifier import Operation, OperationClass, ReadKind
from sqlalchemy.orm import Session

from .agent_read_world import NOT_EXERCISED, PATH, QUERY, shared_ids
from .agent_acting_support import Desk, _flow
from .agent_test_support import build_rig

# What each member typed, or what was written from it. One marker per place.
TYPED = (
    "title",
    "summary",
    "prompt",
    "alias",
    "pane",
    "tab",
    "workspace",
    "terminal",
    "conversation",
    "reply",
    "byhand",
    "handreply",
    "question",
    "answer",
    "comment",
    "vote",
    "excerpt",
    "note",
)
# Written by a member's agent, not typed by the member. Readable as content
# whoever the session belongs to.
AGENT_WORDS = ("toolargs", "reasoning", "request", "audit")


def marker(tag: str, name: str) -> str:
    """One marker, short enough for an alias and plain enough to pass a mask."""
    return f"zq{tag}{name}"


@dataclass
class Member:
    """One member's seeded work, by the id each read takes."""

    user: models.User
    tag: str
    ids: dict[str, str] = field(default_factory=dict)
    runs: dict[str, str] = field(default_factory=dict)


@pytest.fixture
def desk(
    db_session: Session, test_user: models.User, monkeypatch: pytest.MonkeyPatch
) -> Desk:
    """The rig on the whole application, with no bound on one turn's reads.

    No read may leave the process: a name outside this machine does not
    resolve, so a handler that reaches for a tracker or a provider fails.
    """
    rig = build_rig(db_session, test_user, monkeypatch, whole=True)
    resolve = socket.getaddrinfo

    def local(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in ("127.0.0.1", "::1", "localhost", None):
            raise socket.gaierror(f"the sweep does not reach {host}")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", local)
    count = threads.count_turn

    def unbounded(
        db: Session, conversation_id: Any, turn: int, key: str, **kw: Any
    ) -> bool:
        return count(
            db, conversation_id, turn, key, limit=10**12, amount=kw.get("amount", 1)
        )

    monkeypatch.setattr(threads, "count_turn", unbounded)
    return Desk(rig, rig.app.state.dynamic_mcp.management_bridge)


def _seed(desk: Desk, user: models.User, tag: str, flow: models.Flow) -> Member:
    """Give one member a session, a conversation, runs, calls and a rule hit."""
    db, account = desk.rig.db, user.account_id
    member = Member(user, tag)
    at = datetime.now(UTC) - timedelta(minutes=5)
    naive = at.replace(tzinfo=None)

    def mark(name: str) -> str:
        return marker(tag, name)

    agent = crud_managed_agent.create_custom_agent(
        db, account_id=account, display_name=f"Agent {tag}", owner_user_id=user.id
    )
    session = crud_runtime_session.create(
        db,
        obj_in={
            "account_id": account,
            "session_source_type": agent.session_source_type,
            "session_source_id": f"{agent.session_source_id}:{uuid4().hex}",
            "runtime_principal_type": agent.session_source_type,
            "runtime_principal_id": agent.session_source_id,
            "title": f"{mark('title')} draft the letter",
            "summary": f"{mark('summary')} of the session",
            "alias": mark("alias"),
            "cwd": "/home/example/work",
            "terminal_location": {
                "multiplexer": "tmux",
                "workspace_id": "w1",
                "tab_id": "t1",
                "pane_id": "p1",
                "pane_label": mark("pane"),
                "tab_label": mark("tab"),
                "workspace_label": mark("workspace"),
                "terminal_title": mark("terminal"),
                "state": "idle",
                "device_id": "device-1",
                "observed_at": at.isoformat(),
            },
            "started_at": naive,
            "last_activity_at": naive,
        },
    )
    agent.runtime_session_id = session.id
    crud_session_search_document.replace_source_chunks(
        db,
        account_id=account,
        runtime_session_id=session.id,
        source_kind="transcript_message",
        source_id=str(uuid4()),
        occurred_at=at,
        chunks=[SessionSearchChunk(content=f"{mark('prompt')} opening", role="user")],
        commit=False,
    )
    db.add(
        models.RuntimeSessionActivity(
            account_id=account,
            runtime_session_id=session.id,
            activity_type="transcript_message",
            timestamp=naive,
            summary=f"{mark('prompt')} opening",
            metadata_={"role": "user"},
        )
    )
    crud_api_usage.create(
        db,
        obj_in={
            "account_id": account,
            "action_type": "model_gateway",
            "endpoint": "/v1/messages",
            "method": "POST",
            "duration": 0.1,
            "status_code": 200,
            "runtime_session_id": session.id,
            "runtime_principal_type": agent.session_source_type,
            "runtime_principal_id": agent.session_source_id,
            "ai_model_id": desk.rig.model.id,
            "total_tokens": 34,
            "estimated_cost": 0.01,
            "model_alias": "example",
        },
    )
    # A hosted conversation with an ordinary flow, and a run it delegated.
    thread = uuid4()
    spoken = crud_flow_execution.create(
        db,
        obj_in=FlowExecutionCreate.model_validate(
            {
                "flow_id": flow.id,
                "status": "SUCCEEDED",
                "trigger_event_details": {
                    "_conversation_id": str(thread),
                    "_conversation_owner_user_id": str(user.id),
                    "_conversation_message": mark("conversation"),
                },
                "resolved_input_prompt": f"Review\n\n{mark('conversation')}",
                "model_output_summary": mark("reply"),
            }
        ),
    )
    db.add(
        models.FlowConversation(
            id=thread,
            account_id=account,
            flow_id=flow.id,
            owner_user_id=user.id,
            execution_id=spoken.id,
            state="waiting",
            turns=1,
            max_turns=30,
            idle_timeout_seconds=600,
        )
    )
    db.flush()
    db.add(
        models.FlowConversationMessage(
            conversation_id=thread,
            request_id=uuid4(),
            turn=1,
            text=mark("conversation"),
            answer=mark("reply"),
            status="completed",
            execution_id=spoken.id,
        )
    )
    delegated = crud_flow_execution.create(
        db,
        obj_in=FlowExecutionCreate.model_validate(
            {
                "flow_id": flow.id,
                "status": "SUCCEEDED",
                "parent_execution_id": spoken.id,
                "root_execution_id": spoken.id,
                "trigger_event_details": {"triggered_by": "flow"},
                "resolved_input_prompt": mark("conversation"),
                "model_output_summary": mark("reply"),
            }
        ),
    )
    by_hand = crud_flow_execution.create(
        db,
        obj_in=FlowExecutionCreate.model_validate(
            {
                "flow_id": flow.id,
                "status": "SUCCEEDED",
                "trigger_event_details": {
                    "triggered_by": user.username,
                    "trigger_type": "manual",
                    "inputs": {"request": mark("byhand")},
                },
                "resolved_input_prompt": f"Review\n\n{mark('byhand')}",
                "model_output_summary": mark("handreply"),
            }
        ),
    )
    # A tool call held for approval, and a question the member answered.
    workflow = crud_approval_workflow.create(
        db,
        obj_in=ApprovalWorkflowCreate(name=f"Ask {tag}", approval_type="manual"),
        account_id=str(account),
    )
    db.flush()
    config = models.ToolConfiguration(
        tool_name=f"bash_{tag}",
        tool_source="builtin",
        account_id=account,
        approval_workflow_id=workflow.id,
    )
    db.add(config)
    db.flush()
    shared = {
        "account_id": account,
        "tool_configuration_id": config.id,
        "approval_workflow_id": workflow.id,
        "requested_at": naive,
        "managed_agent_id": agent.id,
        "runtime_session_id": session.id,
    }
    held = models.ApprovalRequest(
        **shared,
        execution_id=f"call-{tag}-1",
        tool_name="bash",
        tool_args={"command": f"echo {mark('toolargs')}"},
        agent_reasoning=f"{mark('reasoning')} the plan needs it",
        summary=f"{mark('request')} run a command",
        status="pending",
    )
    asked = models.ApprovalRequest(
        **shared,
        execution_id=f"call-{tag}-2",
        tool_name="ask_user",
        tool_args={"question": f"{mark('question')} which customer?"},
        status="approved",
        item_kind="question",
        approver_comment=mark("comment"),
        structured_answer={"answer": mark("answer")},
        resolved_at=naive,
        responses=[
            {
                "user_id": str(user.id),
                "decision": "approved",
                "comment": mark("comment"),
                "timestamp": at.isoformat(),
            }
        ],
    )
    db.add_all([held, asked])
    db.flush()
    # The same answer as the timeline of the request records it. The broker
    # dispatches no read of that timeline today, so the marker only has to
    # stay away: the owner's side is tested on the read itself.
    crud_approval_event.record(
        db,
        approval_request_id=asked.id,
        account_id=account,
        event_type="vote_received",
        detail="Approved",
        comment=mark("vote"),
        actor_id=user.id,
        commit=False,
    )
    entry = models.AuditLog(
        account_id=account,
        user_id=user.id,
        action="tool_call",
        resource_type="tool",
        resource_id="bash",
        status="success",
        details={
            "tool_name": "bash",
            "tool_args": {"command": f"echo {mark('audit')}"},
            "runtime_session_id": str(session.id),
        },
        timestamp=naive,
    )
    db.add(entry)
    db.flush()
    note = crud_agent_control_command.create_note(
        db,
        account_id=account,
        managed_agent_id=agent.id,
        runtime_session_id=session.id,
        note_id=uuid4().hex,
        body=mark("note"),
        envelope={"parts": [{"kind": "text", "text": mark("note")}]},
        author_display=user.username,
        author_auth_method="jwt",
        created_by_user_id=user.id,
        expires_at=None,
        commit=False,
    )
    crud_policy_notice_hit.record(
        db,
        account_id=account,
        user_id=user.id,
        target="model.request",
        rule_id=f"rule-{tag}",
        rule_description="Mentions a codename",
        text_sha256="0" * 64,
        excerpt=f"{mark('excerpt')} around the match",
        runtime_session_id=session.id,
    )
    db.flush()
    member.ids = {
        "agent_id": str(agent.id),
        "runtime_session_id": str(session.id),
        "session_id": str(session.id),
        "conversation_id": str(thread),
        "execution_id": str(spoken.id),
        "request_id": str(asked.id),
        "note_id": str(note.command_id),
        "entry_id": str(entry.id),
        "user_id": str(user.id),
    }
    member.runs = {"delegated": str(delegated.id), "by_hand": str(by_hand.id)}
    return member


def _found(value: Any, needle: str, at: str = "") -> set[str]:
    """Where in a reply a marker appears, by field path."""
    if isinstance(value, dict):
        return {
            place
            for key, child in value.items()
            for place in _found(child, needle, f"{at}.{key}" if at else str(key))
        }
    if isinstance(value, list):
        return {place for child in value for place in _found(child, needle, at + "[]")}
    return {at} if isinstance(value, str) and needle in value.lower() else set()


def _reads(desk: Desk) -> list[Operation]:
    """Every open read the broker can dispatch on this application."""
    manifest, http = desk.bridge.manifest, desk.bridge.http
    return sorted(
        (
            op
            for op in manifest.operations.values()
            if op.kind == OperationClass.READ
            and op.method == "GET"
            and op.read_kind in (ReadKind.PLAIN, ReadKind.CONTENT)
            and op.operation_id in http.handlers
        ),
        key=lambda op: op.template,
    )


@dataclass
class Sweep:
    """What one pass over the reads brought back."""

    reads: int = 0
    answered: set[str] = field(default_factory=set)
    # Closed for this person, by route and by whose object and which run.
    closed: set[tuple[str, str, str]] = field(default_factory=set)
    unanswered: dict[str, str] = field(default_factory=dict)
    # Marker -> the reads it came back through, and the field paths.
    seen: dict[str, dict[str, set[str]]] = field(default_factory=dict)

    def through(self, tag: str, name: str) -> set[str]:
        """The reads one marker came back through."""
        return set(self.seen.get(marker(tag, name), {}))


async def _sweep(desk: Desk, members: list[Member], shared: dict[str, str]) -> Sweep:
    """Call every read once per member whose ids it takes, and per run."""
    result = Sweep()
    markers = [
        marker(member.tag, name)
        for member in members
        for name in (*TYPED, *AGENT_WORDS)
    ]
    for op in _reads(desk):
        result.reads += 1
        short = op.template.removeprefix("/api/v1/")
        names = re.findall(r"{(\w+)}", op.template)
        wanted, over = QUERY.get(short, {}), PATH.get(short, {})
        needs = {name for name in names if name not in over} | {
            part
            for value in (*wanted.values(), *over.values())
            for part in re.findall(r"{(\w+)}", value)
        }
        fills: list[tuple[str, str, dict[str, str]]] = []
        for member in members:
            ids = {**shared, **member.ids}
            if needs & set(member.ids):
                fills.append((member.tag, "spoken", ids))
                if "execution_id" in needs:
                    fills += [
                        (member.tag, name, {**ids, "execution_id": run})
                        for name, run in member.runs.items()
                    ]
        for tag, run, ids in fills or [("", "", dict(shared))]:
            missing = sorted(needs - set(ids))
            if missing:
                result.unanswered[short] = "no seeded " + ", ".join(missing)
                continue
            arguments: dict[str, Any] = {"operation_id": op.operation_id}
            if names:
                arguments["path"] = {
                    name: over[name].format(**ids) if name in over else ids[name]
                    for name in names
                }
            if wanted:
                arguments["query"] = {
                    key: value.format(**ids) for key, value in wanted.items()
                }
            try:
                got = await desk.bridge.invoke(desk.caller, "preloop_call", arguments)
            except ToolError as exc:
                result.unanswered[short] = str(exc)
                continue
            if got.get("status") == "closed":
                result.closed.add((short, tag, run))
                continue
            result.answered.add(short)
            for text in markers:
                places = _found(got, text)
                if places:
                    result.seen.setdefault(text, {}).setdefault(short, set()).update(
                        places
                    )
    return result


# Where the person's own typing must come back: the reads that list or show
# a session, an agent's sessions, usage by session and the approval list.
SESSION_READS = {
    "runtime-sessions",
    "runtime-sessions/{runtime_session_id}",
    "ai-models/{model_id}/runtime-sessions",
    "agents/{agent_id}",
}
OWN: dict[str, set[str]] = {
    "title": SESSION_READS
    | {
        "sessions/resolve",
        "account/gateway-usage/summary",
        "ai-models/{model_id}/summary",
        "cost/summary",
        "approval-requests",
    },
    "alias": SESSION_READS | {"operator-notes/session-targets"},
    "pane": SESSION_READS,
    "tab": SESSION_READS,
    "workspace": SESSION_READS,
    "terminal": SESSION_READS,
    "question": {"approval-requests"},
    "answer": {"approval-requests"},
    "comment": {"approval-requests"},
    "note": {"operator-notes", "operator-notes/{note_id}"},
    "conversation": {
        "flow-conversations/{conversation_id}/turns",
        "flows/executions/{execution_id}",
    },
    "reply": {
        "flow-conversations/{conversation_id}/turns",
        "flows/executions/{execution_id}",
    },
}
# Not sent for anyone, the person included: the opening prompt and the
# summary of a session, and the text a content rule matched. And what a run
# started by hand was given and answered, because such a run stores a display
# name and no owner id, so nobody can be shown to have typed it.
NOBODY = ("prompt", "summary", "excerpt", "byhand", "handreply")
# Reads that answer on some builds or databases and not on others: access
# rules come with a plugin, and the presets are whatever the database holds.
BUILD_DEPENDENT = {"policies/access-directory", "flows/presets"}
RUN = "flows/executions/{execution_id}"


@pytest.mark.asyncio
async def test_every_open_read_keeps_a_members_text_with_that_member(
    desk: Desk,
) -> None:
    """No open read brings back another member's typing; the person's own stays."""
    db = desk.rig.db
    flow = _flow(desk.rig, "Helpdesk")
    colleague = crud_user.create(
        db,
        obj_in={
            "account_id": desk.rig.user.account_id,
            "username": "colleague",
            "email": "colleague@example.com",
            "hashed_password": "unused",
            "is_active": True,
        },
    )
    theirs = _seed(desk, colleague, "theirs", flow)
    mine = _seed(desk, desk.rig.user, "mine", flow)
    shared = shared_ids(desk, flow)
    desk.open("What is going on in my account?")
    got = await _sweep(desk, [theirs, mine], shared)
    # A handler that failed and rolled back would have removed the seed and
    # left every later read with nothing to bring back.
    db.expire_all()
    assert crud_runtime_session.get_account_session(
        db,
        account_id=str(colleague.account_id),
        runtime_session_id=theirs.ids["runtime_session_id"],
    )

    problems: list[str] = []
    # 1. Nothing another member typed, through any read.
    for name in TYPED:
        for read, places in got.seen.get(marker("theirs", name), {}).items():
            problems.append(f"theirs {name}: {read} {sorted(places)}")
    # What their agent passed to a tool, why, and the audit of it are
    # readable, and only as content: wrapped, labelled and recorded.
    for name in AGENT_WORDS:
        reads = got.seen.get(marker("theirs", name), {})
        if not reads:
            problems.append(f"theirs {name}: did not come back")
        for read, places in reads.items():
            if not all(place.startswith("outside_content.") for place in places):
                problems.append(f"theirs {name}: plain data in {read} {sorted(places)}")
    # 2. Every read of something another member typed to is closed, and the
    # person's own conversation and run are open to them.
    for op in _reads(desk):
        if op.operation_id not in agent_reads.OWN_ONLY:
            continue
        short = op.template.removeprefix("/api/v1/")
        if short in got.unanswered and (short, "theirs", "spoken") not in got.closed:
            continue
        for run in ("spoken", *theirs.runs) if "execution_id" in short else ("spoken",):
            if (short, "theirs", run) not in got.closed:
                problems.append(f"open for another member: {short} ({run})")
    for run in ("spoken", "delegated"):
        if (RUN, "mine", run) in got.closed:
            problems.append(f"closed for its owner: {RUN} ({run})")
    # 3. The person's own work comes back where it is theirs to read.
    for name, reads in OWN.items():
        lost = reads - got.through("mine", name)
        if lost:
            problems.append(f"mine {name}: missing from {sorted(lost)}")
    # 4. What is sent for nobody, with the reason beside ``NOBODY``.
    for name in NOBODY:
        for tag in ("mine", "theirs"):
            for read in got.through(tag, name):
                problems.append(f"{tag} {name}: {read}")
    if (RUN, "mine", "by_hand") not in got.closed:
        problems.append("a run started by hand has no stored owner and was read")
    # 5. Every read was exercised, or is listed with the reason it was not.
    for read, reason in sorted(got.unanswered.items()):
        if read not in NOT_EXERCISED:
            problems.append(f"not exercised and not listed: {read} ({reason})")
    for read in sorted(set(NOT_EXERCISED) - set(got.unanswered) - BUILD_DEPENDENT):
        problems.append(f"listed as not exercised, but it answered: {read}")
    assert not problems, "\n".join(problems)
    assert got.reads == len(got.answered | set(got.unanswered)) + len(
        {read for read, _, _ in got.closed} - got.answered - set(got.unanswered)
    )
    if os.environ.get("AGENT_READ_SWEEP_REPORT"):
        print(
            f"\nSWEEP reads={got.reads} answered={len(got.answered)} "
            f"closed={sorted({read for read, _, _ in got.closed})} "
            f"unanswered={len(got.unanswered)}"
        )
        print(json.dumps({k: sorted(v) for k, v in got.seen.items()}, indent=1))
