"""Bind only independently authenticated session events to a principal."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.schemas.discovered_extension import ExtensionIdentity


def record_load(
    db: Session,
    *,
    account_id: UUID,
    agent_id: UUID,
    session_id: UUID,
    fingerprint: str,
    identity: ExtensionIdentity,
    observed_at: datetime,
) -> models.ExtensionLoadLink:
    """Record a trusted load only for the active account, session and device.

    The caller must supply authenticated context. Shared ingest keys and seat
    records cannot establish this link.

    Raises:
        ValueError: The session, principal or device does not match.
    """
    agent, session, candidate = (
        models.ManagedAgent,
        models.RuntimeSession,
        models.DiscoveredAgentCandidate,
    )
    if not db.scalar(
        select(agent.id)
        .join(session, session.id == agent.runtime_session_id)
        .join(candidate, candidate.managed_agent_id == agent.id)
        .where(
            agent.account_id == account_id,
            session.account_id == account_id,
            candidate.account_id == account_id,
            agent.id == agent_id,
            session.id == session_id,
            agent.agent_kind == identity.agent_kind,
            candidate.agent_kind == identity.agent_kind,
            candidate.workstation_fingerprint == fingerprint,
            session.ended_at.is_(None),
            agent.lifecycle_state == "active",
        )
    ) or identity.extension_id.strip().casefold() in {
        "redacted",
        "[redacted]",
        "unknown",
        "",
    }:
        raise ValueError("No matching authenticated load context")
    row = models.ExtensionLoadLink(
        account_id=account_id,
        agent_id=agent_id,
        session_id=session_id,
        fingerprint=fingerprint,
        observed_at=observed_at,
        **identity.model_dump(),
    )
    db.add(row)
    db.flush()
    return row
