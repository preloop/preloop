"""What the earlier runs of an approval chain already did.

A run that parks for an approval is continued by a new execution. When its
session cannot be restored, that execution starts the task again and sends the
same calls again. The functions here compare such a call with what the parked
runs did, so that an approved call runs once, with the approved arguments, and
nothing is posted twice.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.services.fleet_work_refs import classify_tool_call

logger = logging.getLogger(__name__)

#: Actions that leave something for people to read on a tracker.
POSTING_ACTIONS = ("commented", "opened", "issue_opened", "reviewed")
#: Review states that a pull request receives once per task.
VERDICTS = frozenset({"approved", "changes_requested"})

CallState = Literal["pending", "running", "failed", "done"]


@dataclass(frozen=True)
class ApprovedCall:
    """A call a person approved while an earlier run was parked on it."""

    request_id: str
    tool_name: str
    arguments: dict[str, Any]
    state: CallState
    proxied: bool = False
    result: Any = None
    #: What a person changed before approving, in words for the agent.
    changed: str = ""


@dataclass(frozen=True)
class PostedCall:
    """A completed post of an earlier run. Holds no argument values."""

    tool_name: str
    digest: Optional[str]
    work_ref: dict[str, Any]
    at: Optional[str] = None


@dataclass(frozen=True)
class EarlierWork:
    """Everything the parked runs of one chain did that must not repeat."""

    approvals: tuple[ApprovedCall, ...] = ()
    posts: tuple[PostedCall, ...] = ()
    #: Digests of the calls this run was already told about once.
    told: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Decision:
    """How to answer a call instead of running it.

    ``run`` executes the approved call, ``answer`` returns its stored result,
    ``refuse`` explains why the call is not sent.
    """

    kind: Literal["run", "answer", "refuse"]
    message: str
    request_id: Optional[str] = None
    result: Any = None


def _meaningful(arguments: dict[str, Any]) -> dict[str, Any]:
    """Arguments without the empty defaults a tool wrapper fills in."""
    return {
        key: value
        for key, value in arguments.items()
        if value is not None and value is not False and value not in ("", [], {})
    }


def _same_arguments(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return json.dumps(_meaningful(left), sort_keys=True, default=str) == json.dumps(
        _meaningful(right), sort_keys=True, default=str
    )


def _same_object(
    left: Optional[dict[str, Any]], right: Optional[dict[str, Any]]
) -> bool:
    """Whether two calls do the same thing to the same tracker object."""
    if not left or not right:
        return False
    for key in ("action", "kind", "review_state"):
        if left.get(key) != right.get(key):
            return False
    repositories = (left.get("repo"), right.get("repo"))
    references = tuple(str(ref.get("ref") or "").lstrip("#!") for ref in (left, right))
    if references[0] != references[1]:
        return False
    if all(repositories):
        return repositories[0] == repositories[1]
    # A bare number names the pull request the run is about.
    return bool(references[0])


def _is_verdict(work_ref: Optional[dict[str, Any]]) -> bool:
    return bool(
        work_ref
        and work_ref.get("action") == "reviewed"
        and work_ref.get("review_state") in VERDICTS
    )


def decide(
    work: EarlierWork,
    *,
    tool_name: str,
    server_name: Optional[str],
    proxied: bool,
    arguments: dict[str, Any],
    digest: str,
) -> Optional[Decision]:
    """Compare one call with the earlier work of its chain.

    Args:
        work: What the parked runs did.
        tool_name: The name the client called.
        server_name: Server that offers the tool, when known.
        proxied: Whether the tool belongs to an external MCP server.
        arguments: The call's arguments.
        digest: Digest of ``arguments`` as stored on the activity record.

    Returns:
        The answer to give instead, or None to treat the call as new.
    """
    work_ref = classify_tool_call(server_name, tool_name, arguments)
    verdict = _is_verdict(work_ref)
    posting = bool(work_ref and work_ref.get("action") in POSTING_ACTIONS)
    told = digest in work.told
    repeat: Optional[Decision] = None

    for call in work.approvals:
        if call.tool_name != tool_name or call.proxied != proxied:
            continue
        if call.state == "failed":
            continue
        exact = _same_arguments(call.arguments, arguments)
        if not exact and not proxied:
            same = _same_object(
                classify_tool_call(None, call.tool_name, call.arguments), work_ref
            )
            if same and not posting:
                same = set(_meaningful(call.arguments)) == set(_meaningful(arguments))
        else:
            same = exact
        if not same:
            continue
        if call.state in ("pending", "running"):
            return Decision(
                "run",
                f"A person approved this {tool_name} call before the run was "
                f"paused (approval request {call.request_id}). Preloop ran it "
                "now, once, with the approved arguments. Do not send it again."
                + (
                    ""
                    if exact
                    else " The different arguments you just sent were not used."
                )
                + (f" {call.changed}" if call.changed else ""),
                request_id=call.request_id,
            )
        done = (
            f"This {tool_name} call was approved and has already run in this "
            f"task (approval request {call.request_id}). It was not run again "
            "and needs no new approval." + (f" {call.changed}" if call.changed else "")
        )
        if verdict or (exact and posting):
            return Decision("answer", done, call.request_id, call.result)
        if not told and repeat is None:
            repeat = Decision(
                "answer",
                f"{done} If you need it a second time, send the same call again.",
                call.request_id,
                call.result,
            )

    if posting:
        for post in work.posts:
            exact = post.tool_name == tool_name and post.digest == digest
            if not exact and not _same_object(post.work_ref, work_ref):
                continue
            when = f" at {post.at}" if post.at else ""
            if exact or verdict:
                return Decision(
                    "refuse",
                    f"Not sent: an earlier part of this task already did this{when} "
                    f"({describe(post)}). Do not send it again; go on with what "
                    "is left.",
                )
            if not told and repeat is None:
                repeat = Decision(
                    "refuse",
                    f"Not sent: an earlier part of this task already posted{when} "
                    f"({describe(post)}). Read what is there first. If this one "
                    "says something new, send exactly the same call again and it "
                    "goes through.",
                )
    return repeat


def describe(post: PostedCall) -> str:
    """One earlier post in a few words, without any posted text."""
    ref = post.work_ref
    target = f"{ref.get('repo') or ''}{ref.get('ref') or ''}"
    parts = [post.tool_name]
    if ref.get("review_state"):
        parts.append(str(ref["review_state"]))
    if target:
        parts.append(f"on {target}")
    return " ".join(parts)


def _approved_call(request: Any) -> Optional[ApprovedCall]:
    """One approved request, or None when its arguments cannot be read.

    A policy can keep the arguments of a held call out of the database. Such
    a call can be neither compared nor run again here, and it must not hide
    the other work of the chain.
    """
    from preloop.services.approval_edit import (
        is_edited,
        original_arguments,
        told_agent,
    )
    from preloop.services.question_schema import replay_arguments
    from preloop.services.sensitive_data.reference import tool_args_for_replay

    result = request.tool_result
    state: CallState = "done"
    if result is None:
        state = "pending"
    elif isinstance(result, dict) and result.get("_executing"):
        state = "running"
    elif isinstance(result, dict) and result.get("_error"):
        state = "failed"
    configuration = request.tool_configuration
    proxied = getattr(configuration, "tool_source", None) == "mcp"
    try:
        # A corrected call is compared as the call the agent made: a repeat of
        # that one collects the corrected result, and never runs by itself.
        arguments = tool_args_for_replay(
            original_arguments(request)
            if is_edited(request)
            else request.tool_args or {}
        )
    except RuntimeError:
        logger.info("Approval %s has no arguments to compare", request.id)
        return None
    if not proxied:
        arguments = replay_arguments(request.tool_name, arguments)
    return ApprovedCall(
        request_id=str(request.id),
        tool_name=str(request.tool_name),
        arguments=dict(arguments or {}),
        state=state,
        proxied=proxied,
        result=result if state == "done" else None,
        changed=told_agent(request, None) if is_edited(request) else "",
    )


def _posted_call(row: Any) -> PostedCall:
    metadata = row.metadata_ or {}
    return PostedCall(
        tool_name=str(row.tool_name),
        digest=metadata.get("arguments_hash"),
        work_ref=metadata["work_ref"],
        at=row.timestamp.strftime("%Y-%m-%d %H:%M UTC") if row.timestamp else None,
    )


def load_runs(
    db: Session, *, account_id: Any, execution_ids: Sequence[UUID]
) -> EarlierWork:
    """Read the approvals and posts of the given runs.

    Args:
        db: Database session.
        account_id: Account that owns the runs.
        execution_ids: Parked runs of one chain.

    Returns:
        Their approved calls and completed posts, newest approval first.
    """
    from preloop.models.crud import crud_approval_request, crud_runtime_session_activity

    if not execution_ids:
        return EarlierWork()
    approvals = crud_approval_request.approved_parks(
        db, account_id=account_id, execution_ids=execution_ids
    )
    posts = crud_runtime_session_activity.list_completed_work(
        db,
        account_id=account_id,
        execution_ids=execution_ids,
        actions=POSTING_ACTIONS,
    )
    return EarlierWork(
        approvals=tuple(
            call for call in map(_approved_call, approvals) if call is not None
        ),
        posts=tuple(_posted_call(row) for row in posts),
    )


def load(db: Session, *, account_id: Any, execution_id: Any) -> Optional[EarlierWork]:
    """What the parked runs before this one did, or None for a first run.

    Args:
        db: Database session.
        account_id: Account that owns the run.
        execution_id: The run that makes a call.

    Returns:
        The earlier work, with the calls this run was already told about.
    """
    from preloop.models.crud import crud_flow_execution, crud_runtime_session_activity

    execution = UUID(str(execution_id))
    ancestors = crud_flow_execution.park_ancestor_ids(db, execution_id=execution)
    if not ancestors:
        return None
    work = load_runs(db, account_id=account_id, execution_ids=ancestors)
    told = crud_runtime_session_activity.refused_call_digests(
        db, account_id=account_id, execution_id=execution
    )
    return EarlierWork(work.approvals, work.posts, frozenset(told))
