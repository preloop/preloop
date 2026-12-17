"""Resolve realtime recipients independently of event payloads."""

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud import realtime_visibility
from preloop.services.db_executor import run_db_async

logger = logging.getLogger(__name__)


async def execution_scope(execution_id: UUID) -> tuple[UUID, UUID] | None:
    """Resolve a live delivery scope without holding up durable log storage."""
    try:
        scope: tuple[UUID, UUID] | None = await run_db_async(
            lambda db: realtime_visibility.execution_scope(db, execution_id)
        )
        return scope
    except Exception:
        logger.warning("Execution event scope unavailable")
        return None


@dataclass
class _References:
    """Collect all routing links, rejecting conflicting copies of an identity."""

    ids: dict[str, UUID] = field(default_factory=dict)
    flows: set[UUID] = field(default_factory=set)
    runs: set[UUID] = field(default_factory=set)
    sessions: set[UUID] = field(default_factory=set)
    commands: set[str] = field(default_factory=set)

    def add(self, key: str, value: Any) -> None:
        """Accept repeated envelope and payload links only if they agree."""
        if value is None:
            return
        identifier = UUID(str(value))
        if self.ids.setdefault(key, identifier) != identifier:
            raise ValueError("Conflicting event references")

    def read(self, fields: dict, *, owner_notice: bool = False) -> None:
        """Read routing fields only, never inspect arbitrary tool or turn text."""
        for key in (
            "flow_id",
            "execution_id",
            "runtime_session_id",
            "conversation_id",
            "api_usage_id",
            "approval_id",
            "audit_log_id",
        ):
            self.add(key, fields.get(key))
        if not owner_notice:
            if (
                fields.get("consent_owner_id") is not None
                or fields.get("tool_name") == "owner_consent"
                or fields.get("type") == "owner_consent"
                or fields.get("action") == "owner_consent"
            ):
                raise ValueError("Invalid audience")
            self.add("approval_id", fields.get("approval_request_id"))
        self.add("execution_id", fields.get("flow_execution_id"))
        self.add("execution_id", fields.get("current_execution_id"))
        self.add("retry_of_api_usage_id", fields.get("retry_of_api_usage_id"))
        for key in (
            "parent_execution_id",
            "root_execution_id",
            "retry_of_execution_id",
            "resume_execution_id",
            "resume_from_execution_id",
            "resume_root_execution_id",
        ):
            if fields.get(key) is not None:
                self.runs.add(UUID(str(fields[key])))
        for key in ("parent_session_id", "root_session_id", "history_session_id"):
            if fields.get(key) is not None:
                self.sessions.add(UUID(str(fields[key])))
        principal = fields.get("runtime_principal")
        principal = principal if isinstance(principal, dict) else {}
        for kind, value in (
            (fields.get("session_source_type"), fields.get("session_source_id")),
            (fields.get("runtime_principal_type"), fields.get("runtime_principal_id")),
            (principal.get("type"), principal.get("id")),
            (fields.get("subject_type"), fields.get("subject_id")),
            (fields.get("resource_type"), fields.get("resource_id")),
        ):
            if kind == "flow_execution":
                source = str(value)
                if source[36:37] in (":", "-"):
                    source = source[:36]
                self.add("execution_id", source)
            elif kind == "flow":
                self.add("flow_id", value)
            elif kind in ("runtime_session", "approval", "model_gateway"):
                self.add(
                    "api_usage_id" if kind == "model_gateway" else f"{kind}_id", value
                )
        for key, target in (
            ("flow_ids", self.flows),
            ("running_execution_ids", self.runs),
        ):
            values = fields.get(key)
            if values is not None:
                if not isinstance(values, list):
                    raise ValueError("Invalid event references")
                target.update(UUID(str(value)) for value in values)

    def read_runtime(
        self, db: Session, account_id: UUID, runtime: UUID, *, historical: bool = False
    ) -> bool:
        """Check each ancestor independently, since it can have a different run."""
        pending, seen = {runtime}, set[UUID]()
        while pending:
            current = pending.pop()
            seen.add(current)
            links = realtime_visibility.runtime_links(db, account_id, current)
            if links is None:
                return (
                    historical
                    and current == runtime
                    and realtime_visibility.session_pruned(db, current)
                )
            # Walk ancestry here with cycle detection. Ancestor executions
            # need not be the same as the current session's execution.
            links = dict(links)
            parents = (
                links.pop("parent_session_id", None),
                links.pop("root_session_id", None),
            )
            if current == runtime:
                self.read(links)
            else:
                ancestor = _References()
                ancestor.read(links)
                if not ancestor.ordinary(db, account_id):
                    return False
            for parent in parents:
                if parent is not None and parent not in seen:
                    pending.add(parent)
        return True

    def ordinary(self, db: Session, account_id: UUID) -> bool:
        """Follow stored associations before admitting a shared event."""
        ids = self.ids
        if "audit_log_id" in ids:
            receipt = realtime_visibility.audit_links(
                db, account_id, ids["audit_log_id"]
            )
            if receipt is None:
                return False
            self.read(receipt)
        for command in self.commands:
            route = realtime_visibility.command_links(db, account_id, command)
            if route is None:
                return False
            self.read(route)
        # A retry may be the only stored link to the run. Keep its verified
        # context and reject a different execution or runtime on the new call.
        for key, lookup in (
            ("approval_id", realtime_visibility.approval_links),
            ("retry_of_api_usage_id", realtime_visibility.usage_links),
            ("api_usage_id", realtime_visibility.usage_links),
        ):
            if key in ids:
                links = lookup(db, account_id, ids[key])
                if links is None:
                    return False
                self.read(links)
        for session in self.sessions:
            if session != ids.get("runtime_session_id") and not ordinary_session(
                db, account_id, session
            ):
                return False
        if "runtime_session_id" in ids and not self.read_runtime(
            db, account_id, ids["runtime_session_id"]
        ):
            return False
        if "conversation_id" in ids:
            flow = realtime_visibility.conversation_flow(
                db, account_id, ids["conversation_id"]
            )
            if flow is None:
                return False
            self.add("flow_id", flow)
        if "execution_id" in ids:
            scope = realtime_visibility.execution_scope(db, ids["execution_id"])
            if scope is None or scope[0] != account_id:
                return False
            self.add("flow_id", scope[1])
            self.runs.discard(ids["execution_id"])
        elif "flow_id" in ids:
            self.flows.add(ids["flow_id"])
        if self.flows and not realtime_visibility.ordinary_flows(
            db, account_id, self.flows
        ):
            return False
        return not self.runs or realtime_visibility.ordinary_runs(
            db, account_id, self.runs
        )


def matches_subject(subject: str, data: dict) -> bool:
    """Require the broker subject and the decoded routing fields to agree."""
    if subject.startswith("flow-updates."):
        execution = data.get("execution_id")
        return bool(
            execution
            and data.get("account_id")
            and subject == f"flow-updates.{execution}"
        )
    if subject.startswith("account-updates."):
        account = data.get("account_id")
        return bool(account and subject == f"account-updates.{account}")
    return True


def ordinary_session(db: Session, account_id: UUID, session_id: UUID) -> bool:
    """Authorize a legacy session attachment without revealing private timing."""
    try:
        return _References(ids={"runtime_session_id": session_id}).ordinary(
            db, account_id
        )
    except ValueError:
        return False


def ordinary_session_end(
    db: Session, account_id: UUID, session_id: UUID | None, fields: dict
) -> bool:
    """Check both the saved runtime and the source carried by a close event."""
    try:
        refs = _References()
        refs.add("runtime_session_id", session_id)
        refs.read(fields)
        runtime = refs.ids.pop("runtime_session_id", None)
        if runtime is not None:
            if not refs.read_runtime(db, account_id, runtime, historical=True):
                return False
        elif "execution_id" not in refs.ids:
            return False
        if (
            fields.get("reason") == "execution_finished"
            and "execution_id" not in refs.ids
        ):
            return False
        return refs.ordinary(db, account_id)
    except (ValueError, TypeError):
        return False


def routing_fields(data: dict, payload: dict) -> Iterator[dict]:
    """Visit wire references only, leaving arbitrary user content untouched."""
    for fields in (data, payload):
        yield fields
        for key in ("details", "metadata", "fleet_context", "gateway_subject"):
            nested = fields.get(key)
            if isinstance(nested, dict):
                yield nested


async def event_visible(data: dict, account_id: str | None) -> bool:
    """Check publication independently of topics and the listener count."""
    return await event_links(data, account_id) is not None


async def event_links(data: dict, account_id: str | None) -> _References | None:
    """Return checked links, including associations found only in storage."""
    payload = data.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    kind = data.get("type")
    owner_notice = bool(
        account_id
        and data.get("consent_owner_id")
        and data.get("tool_name") == "owner_consent"
        and isinstance(kind, str)
        and kind.startswith("approval_")
    )
    if kind == "agent_log_line" and not all(
        data.get(key) for key in ("account_id", "flow_id", "execution_id")
    ):
        return None
    try:
        refs = _References()
        from preloop.services.execution_realtime import LIFECYCLE_TYPES

        topic = data.get("topic")
        for fields in routing_fields(data, payload):
            if fields.get("account_id") not in (None, account_id):
                return None
            refs.read(fields, owner_notice=fields is data and owner_notice)
        if topic == "agent_control":
            for message in (
                payload,
                payload.get("agent_payload"),
                payload.get("payload"),
            ):
                if isinstance(message, dict):
                    refs.read(message)
                    if message.get("command_id") is not None:
                        refs.commands.add(str(message["command_id"]))
        runtime_notice = topic == "runtime_sessions" or any(
            isinstance(value, str) and value.startswith("runtime_session_")
            for value in (kind, payload.get("action"))
        )
        if runtime_notice:
            refs.add("runtime_session_id", payload.get("id"))
        if (
            kind in LIFECYCLE_TYPES
            or topic == "flow_executions"
            or data.get("sequence_domain") == "execution"
            or "fleet_context" in payload
        ) and "execution_id" not in refs.ids:
            return None
        if not (refs.ids or refs.flows or refs.runs or refs.sessions or refs.commands):
            return None if runtime_notice else refs
        if not account_id:
            return None
        account = UUID(account_id)
        allowed = await run_db_async(lambda db: refs.ordinary(db, account))
        return refs if allowed is True else None
    except (ValueError, TypeError, AttributeError):
        return None
    except Exception:
        logger.warning("Realtime event scope unavailable")
        return None
