"""Frozen management calls and server-only release of verified decisions."""

import hashlib
import hmac
import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from fastmcp.exceptions import ToolError
from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.models import models
from preloop.models.crud import agent_hold
from preloop.services.agent_guard import Change, Effect


def digest(value: Any) -> str:
    """Sign canonical data with a domain-specific prefix."""
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    return hmac.new(
        settings.security.secret_key.encode(),
        b"preloop.management.v1\0" + encoded,
        hashlib.sha256,
    ).hexdigest()


@dataclass(frozen=True)
class Projection:
    """Result of a trusted handler-specific projection over a scoped pre-read."""

    changes: tuple[Change, ...]
    effects: tuple[Effect, ...]
    workflows: frozenset[str] = frozenset()
    requires_consent: bool = False


@dataclass(frozen=True)
class WritePlan:
    """Authorized intent for one exact call, supplied by the server.

    The projection must resolve all children, defaults, masked fields and
    uniqueness. For an ``atomic`` plan the version check must lock the
    affected objects or parent until the handler commits, and only
    single-transaction handlers qualify: the receipt commits with the effect.

    A plan that is not atomic makes no such claim about its handler. Its
    request is consumed before the handler runs, so it is single use, and its
    receipt is written only after the handler reports success. Such a plan
    always waits for the person's confirmation.
    """

    read_operation_id: str
    read_path: dict[str, Any]
    read_query: dict[str, Any]
    project: Callable[[Any], Projection]
    lock_and_verify: Callable[[Session, tuple[Change, ...]], bool]
    atomic: bool = True


@dataclass(frozen=True)
class HoldRecord:
    """A stored request as plain values, safe to use after its session closes.

    ``run_db_async`` rolls back and closes the session when the operation
    returns. A row read there is expired, and its next attribute read fails.
    """

    user_id: UUID
    digest: str
    status: str
    expires_at: datetime
    payload: dict[str, Any]
    receipts: list[dict[str, str]]
    denied: bool


def read(
    db: Session, account_id: UUID, user_id: UUID, request_id: UUID
) -> HoldRecord | None:
    """Copy one request out of the session, within its account and owner."""
    row = agent_hold.get(db, account_id, user_id, request_id)
    if row is None:
        return None
    return HoldRecord(
        user_id=row.user_id,
        digest=row.digest,
        status=row.status,
        expires_at=row.expires_at,
        payload=deepcopy(row.payload),
        receipts=deepcopy(row.receipts),
        denied=agent_hold.denied(db, row),
    )


@dataclass(frozen=True)
class Decisions:
    """Verified interactive consent and completed workflow quorums from the host."""

    digest: str
    requester: UUID | None
    workflows: frozenset[str]
    expires_at: datetime
    verify_review: Callable[[Session, models.User, models.AgentHold], None] | None = (
        None
    )

    approval_ids: tuple[str, ...] = ()

    def covers(self, row: models.AgentHold | HoldRecord) -> bool:
        """A requester decision never satisfies an independent workflow."""
        return (
            self.expires_at > datetime.now(UTC)
            and hmac.compare_digest(self.digest, row.digest)
            and (not row.payload["consent"] or self.requester == row.user_id)
            and self.workflows.issuperset(row.payload["workflows"])
        )


def batch_payload(
    item: dict[str, Any], payload: dict[str, Any], approvals: list[str]
) -> dict[str, Any]:
    """Bind the final hold to the approved call, its route and its position."""
    route = item["policy"].get("route")
    workflows = set(payload["workflows"])
    if item["policy"]["workflow"]:
        if not route or len(approvals) != 1 or workflows - {route["id"]}:
            raise ToolError("Missing workflow proof.")
        workflows.add(route["id"])
    elif approvals or workflows:
        raise ToolError("Unexpected workflow proof.")
    return {
        **payload,
        "workflows": sorted(workflows),
        "plan_id": item["plan_id"],
        "plan_index": item["index"],
        **({"approval_ids": approvals} if approvals else {}),
    }


def freeze(
    db: Session,
    account_id: UUID,
    user_id: UUID,
    request_id: UUID,
    payload: dict[str, Any],
    revision: str,
    *,
    expires_at: datetime | None = None,
) -> str:
    """Persist the reviewed payload and return its stable server digest."""
    expires = expires_at or datetime.now(UTC) + timedelta(minutes=10)
    frozen = {**payload, "expires_at": expires.isoformat()}
    row = agent_hold.freeze(
        db,
        account_id=account_id,
        user_id=user_id,
        request_id=request_id,
        payload=frozen,
        revision=revision,
        digest=digest(frozen),
        expires_at=expires,
        held=bool(payload["consent"] or payload["workflows"]),
    )
    check_frozen(row, payload)
    return row.digest


def check_frozen(row: models.AgentHold | HoldRecord, payload: dict[str, Any]) -> None:
    """Bind the entire re-projected consequence, scope, revision and expiry."""
    if row.expires_at <= datetime.now(UTC):
        raise ToolError("This request has expired.")
    expected = digest(
        {**payload, "expires_at": row.expires_at.astimezone(UTC).isoformat()}
    )
    if not hmac.compare_digest(expected, row.digest):
        raise ToolError("The target or policy has changed. Review it again.")


@dataclass(frozen=True)
class Mutation:
    """Private, one-request capability, consumed by the authorized HTTP handler."""

    account_id: UUID
    user_id: UUID
    request_id: UUID
    digest: str
    endpoint: Callable[..., Any]
    decisions: Decisions | None
    plan: WritePlan
    changes: tuple[Change, ...]
    # Set once this call, and no parallel one, consumed the request.
    consumed: list[bool] = field(default_factory=list, compare=False, repr=False)

    def stage(
        self, db: Session, user: models.User, handler: Callable[..., Any]
    ) -> None:
        """Lock before the effect. Never mark a call committed outside its transaction."""
        if (
            user.id != self.user_id
            or user.account_id != self.account_id
            or handler is not self.endpoint
        ):
            raise HTTPException(403, "Invalid management target")
        row = agent_hold.get(
            db, self.account_id, self.user_id, self.request_id, lock=True
        )
        if (
            not row
            or row.digest != self.digest
            or row.expires_at <= datetime.now(UTC)
            or row.status not in {"ready", "held"}
        ):
            raise HTTPException(409, "Review the change again.")
        if row.status == "held" and not (self.decisions and self.decisions.covers(row)):
            raise HTTPException(403, "Missing consent or workflow approval")
        if not self.plan.lock_and_verify(db, self.changes):
            raise HTTPException(412, "The target has changed.")
        if self.decisions and self.decisions.verify_review:
            self.decisions.verify_review(db, user, row)
        from preloop.services import action_inverse

        if self.plan.atomic:
            agent_hold.stage_receipts(db, row, action_inverse.stamp)
        elif row.status != "held" or not self.decisions:
            raise HTTPException(403, "Missing consent or workflow approval")
        else:
            agent_hold.begin(db, row)
            self.consumed.append(True)


def finish(
    db: Session,
    mutation: Mutation,
    *,
    succeeded: bool,
) -> None:
    """Close a consumed request after its handler answered, or failed to.

    Only a plan that is not atomic leaves a request consumed. An atomic
    plan's receipt was committed by its own handler.

    A call that lost to a parallel one never consumed the request. It closes
    nothing, so the winner's receipt is still written.
    """
    if mutation.plan.atomic or not mutation.consumed:
        return
    from preloop.services import action_inverse

    if succeeded:
        agent_hold.complete(
            db,
            mutation.account_id,
            mutation.user_id,
            mutation.request_id,
            mutation.digest,
            action_inverse.stamp,
        )
    else:
        agent_hold.fail(
            db,
            mutation.account_id,
            mutation.user_id,
            mutation.request_id,
            mutation.digest,
        )
