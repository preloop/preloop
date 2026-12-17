"""Resolve realtime recipients independently of event payloads."""

import logging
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

    def add(self, key: str, value: Any) -> None:
        """Accept repeated envelope and payload links only if they agree."""
        if value is None:
            return
        identifier = UUID(str(value))
        if self.ids.setdefault(key, identifier) != identifier:
            raise ValueError("Conflicting event references")

    def read(self, fields: dict) -> None:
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
        self.add("execution_id", fields.get("flow_execution_id"))
        self.add("execution_id", fields.get("current_execution_id"))
        principal = fields.get("runtime_principal")
        principal = principal if isinstance(principal, dict) else {}
        for kind, value in (
            (fields.get("session_source_type"), fields.get("session_source_id")),
            (fields.get("runtime_principal_type"), fields.get("runtime_principal_id")),
            (principal.get("type"), principal.get("id")),
        ):
            if kind == "flow_execution":
                self.add("execution_id", str(value).partition(":")[0])
        for key, target in (
            ("flow_ids", self.flows),
            ("running_execution_ids", self.runs),
        ):
            values = fields.get(key)
            if values is not None:
                if not isinstance(values, list):
                    raise ValueError("Invalid event references")
                target.update(UUID(str(value)) for value in values)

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
            key = {
                "flow": "flow_id",
                "flow_execution": "execution_id",
                "runtime_session": "runtime_session_id",
                "approval": "approval_id",
                "model_gateway": "api_usage_id",
            }.get(str(receipt.get("resource_type")))
            if key:
                self.add(key, receipt.get("resource_id"))
        for key, lookup in (
            ("approval_id", realtime_visibility.approval_links),
            ("api_usage_id", realtime_visibility.usage_links),
            ("runtime_session_id", realtime_visibility.runtime_links),
        ):
            if key in ids:
                links = lookup(db, account_id, ids[key])
                if links is None:
                    return False
                self.read(links)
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


async def event_visible(data: dict, account_id: str | None) -> bool:
    """Authorize once per event, independently of topics and the listener count."""
    payload = data.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    if any(
        fields.get("account_id") not in (None, account_id) for fields in (data, payload)
    ):
        return False
    kind = data.get("type")
    if kind == "agent_log_line" and not all(
        data.get(key) for key in ("account_id", "flow_id", "execution_id")
    ):
        return False
    try:
        refs = _References()
        refs.read(data)
        refs.read(payload)
        if not (refs.ids or refs.flows or refs.runs):
            # A lifecycle frame without its subject cannot be classified.
            from preloop.services.execution_realtime import LIFECYCLE_TYPES

            return (
                kind not in LIFECYCLE_TYPES
                and data.get("topic") != "flow_executions"
                and not any(
                    isinstance(value, str) and value.startswith("runtime_session_")
                    for value in (kind, payload.get("action"))
                )
            )
        if not account_id:
            return False
        account = UUID(account_id)
        return await run_db_async(lambda db: refs.ordinary(db, account)) is True
    except (ValueError, TypeError, AttributeError):
        return False
    except Exception:
        logger.warning("Realtime event scope unavailable")
        return False
