"""The last thing a supervised worker did, for the person deciding about it.

A session records a tool call in up to three places. A captured model call
keeps what was asked and, in the next model call, what came back. A runner
session keeps both on its own rows. A governed call keeps names and sizes on
the timeline and its arguments in the audit log, which has its own permission.
This module reads the newest call from them. It writes nothing.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.models.crud import crud_runtime_session_activity
from preloop.schemas.gateway_usage import RuntimeSessionActivityItem
from preloop.services.agent_guard import redact

#: Longest tool name, input or output that is returned.
PART_LIMIT = 500
#: What the capture policy leaves in place of content.
WITHHELD = frozenset({"***REDACTED***", "[REDACTED]"})
#: Where the supported harnesses put the parts of a call.
INPUT_KEYS = ("input", "arguments", "args")
OUTPUT_KEYS = ("content", "output", "result")
ID_KEYS = ("tool_use_id", "toolCallId", "call_id", "id")

# A capture may be cut inside a key, and then the closing line that the
# redactor looks for is missing.
_OPEN_PRIVATE_KEY = re.compile(r"(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*")


class LastStep(BaseModel):
    """The newest recorded tool call of a session."""

    tool: str | None = Field(None, description="Tool name.")
    input: str | None = Field(
        None,
        description=(
            "What the tool was asked to do, redacted and cut to 500 characters. "
            "Null when it was not recorded or may not be read."
        ),
    )
    output: str | None = Field(
        None,
        description=(
            "What came back, redacted and cut to 500 characters. Null when "
            "nothing was recorded."
        ),
    )


@dataclass(frozen=True)
class _Call:
    """One recorded call before redaction."""

    at: datetime
    tool: str | None
    input: Any = None
    output: Any = None
    call_id: str | None = None


def _parsed(value: Any) -> Any:
    """Read text that holds a JSON object or list. Other values stay as is."""
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            pass
    return value


def _shown(value: Any) -> str | None:
    """Redact a recorded value as the server does for tool text, then cut it.

    The order matters: a secret cut in half no longer looks like one.
    """
    from preloop.services.model_gateway_events import redact_sensitive_text

    value = _parsed(value)
    if isinstance(value, (dict, list)):
        value = json.dumps(redact(value), ensure_ascii=False, default=str)
    if not isinstance(value, str) or value.strip() in WITHHELD:
        return None
    text, _ = redact_sensitive_text(value)
    text = _OPEN_PRIVATE_KEY.sub("***REDACTED***", text).strip()
    if len(text) > PART_LIMIT:
        text = text[: PART_LIMIT - 1] + "…"
    return text or None


def _first(source: Mapping[str, Any], keys: Iterable[str]) -> Any:
    """The first of these keys that holds something."""
    return next((source[key] for key in keys if source.get(key)), None)


def _content(value: Any) -> Any:
    """The text of a tool result, which may be a list of content blocks."""
    if isinstance(value, dict) and "content" in value:
        value = value["content"]
    if isinstance(value, list):
        texts = [
            block["text"]
            for block in value
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        ]
        return "\n".join(texts) if texts else value
    return value


def _text(entry: Mapping[str, Any]) -> str | None:
    """The captured text. Without content capture only its length is kept."""
    text = entry.get("text")
    return text if isinstance(text, str) else None


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _captured(rows: Iterable[tuple[datetime, Any]]) -> list[_Call]:
    """The calls of the newest model answer that asked for a tool, last first.

    Args:
        rows: Time and stored tool entries per model call, newest first.
    """
    results: dict[str, Any] = {}
    for at, stored in rows:
        entries = [
            entry
            for entry in (stored if isinstance(stored, list) else [])
            if isinstance(entry, dict)
        ]
        for entry in entries:
            if entry.get("kind") == "result" and entry.get("call_id"):
                # The capture stores a list of content blocks as JSON text.
                found = _parsed(_text(entry))
                results.setdefault(
                    entry["call_id"],
                    _content(found) if isinstance(found, list) else found,
                )
        # A request repeats older calls. Only the answer holds a new one.
        asked = [
            entry
            for entry in entries
            if entry.get("kind") == "call" and entry.get("source") == "response"
        ]
        if asked:
            return [
                _Call(
                    at=_utc(at),
                    tool=entry.get("name"),
                    input=_text(entry),
                    output=results.get(entry.get("call_id") or ""),
                    call_id=entry.get("call_id"),
                )
                for entry in reversed(asked)
            ]
    return []


def _runner_data(metadata: Any) -> dict[str, Any]:
    """The harness event kept on a runner session's row."""
    payload = metadata.get("payload") if isinstance(metadata, dict) else None
    data = payload.get("data") if isinstance(payload, dict) else None
    return data if isinstance(data, dict) else {}


def _call_ids(source: Mapping[str, Any]) -> set[str]:
    """The ids a harness gave this call, under any of the known names."""
    return {str(source[key]) for key in ID_KEYS if source.get(key)}


def _recorded(
    db: Session,
    user: models.User,
    session_id: UUID,
    row: models.RuntimeSessionActivity,
) -> _Call:
    """Read one tool call of the timeline with what is kept about it."""
    metadata = row.metadata_ or {}
    data = _runner_data(metadata)
    if data:
        result = crud_runtime_session_activity.runner_tool_result(
            db,
            account_id=user.account_id,
            runtime_session_id=session_id,
            after=row.timestamp,
            call_ids=_call_ids(data),
            id_keys=ID_KEYS,
        )
        output = (
            _content(_first(_runner_data(result.metadata_), OUTPUT_KEYS))
            if result is not None
            else None
        )
        return _Call(
            at=_utc(row.timestamp),
            tool=row.tool_name,
            input=_first(data, INPUT_KEYS),
            output=output,
        )
    from preloop.services.evidence_selection import attach_arguments

    item = RuntimeSessionActivityItem(
        activity_type="tool_call",
        timestamp=row.timestamp,
        title=row.tool_name or "Tool call",
        metadata=metadata,
    )
    attach_arguments(db, user, user.account_id, str(session_id), [item])
    # A native hook runs before the tool: its summary is a decision's reason.
    hook = metadata.get("origin") == "native_hook"
    return _Call(
        at=_utc(row.timestamp),
        tool=row.tool_name,
        input=item.arguments,
        output=None if hook else row.summary,
    )


def _same_call(
    captured: Iterable[_Call], row: models.RuntimeSessionActivity
) -> _Call | None:
    """Find the captured call that a timeline row is about.

    The id decides when both have the same one. A governed call has an id of
    its own, so the name decides then, with its server: two servers may offer a
    tool of the same name. An agent sees every governed tool on the server it
    knows as ``preloop``.
    """
    calls = list(captured)
    metadata = row.metadata_ or {}
    ids = _call_ids(metadata) | _call_ids(_runner_data(metadata))
    for call in calls:
        if call.call_id and call.call_id in ids:
            return call
    names = {
        row.tool_name,
        f"mcp__{row.server_name}__{row.tool_name}",
        f"mcp__preloop__{row.tool_name}",
    }
    return next((call for call in calls if call.tool and call.tool in names), None)


def read_last_step(
    db: Session, user: models.User, session_id: UUID | None
) -> LastStep | None:
    """Read the newest recorded tool call of a session this person may open.

    Args:
        db: Active session.
        user: The reader.
        session_id: The worker's own session, or None if it never registered.
            The caller has already found the worker visible, which is where
            private sessions are left out.

    Returns:
        The call, or None when nothing is recorded, the session is older than
        the account's history, or the reader may not open its transcript.
    """
    from preloop.services import session_reader
    from preloop.services.analytics_history import history_cutoff

    if session_id is None:
        return None
    try:
        # The check of GET /runtime-sessions/{id}/turns.
        session_reader.resolve(db, user, str(session_id))
        since = history_cutoff(db, account=user.account)
    except HTTPException:
        return None
    captured = _captured(
        crud_runtime_session_activity.captured_tools(
            db, account_id=user.account_id, runtime_session_id=session_id, since=since
        )
    )
    row = crud_runtime_session_activity.newest_tool_call(
        db, account_id=user.account_id, runtime_session_id=session_id, since=since
    )
    step = captured[0] if captured else None
    if row is not None and (step is None or _utc(row.timestamp) >= step.at):
        # The timeline row of a call follows the model answer that asked for
        # it. The capture then has the same call with its result.
        step = _same_call(captured, row) or _recorded(db, user, session_id, row)
    if step is None:
        return None
    return LastStep(
        tool=_shown(step.tool), input=_shown(step.input), output=_shown(step.output)
    )
