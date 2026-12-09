"""Account-scoped default names allocated within enrollment transactions."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.utils.agent_name import default_agent_name

from .expected_device import crud_expected_device


def allocate_agent_name(
    db: Session,
    *,
    account_id: UUID,
    kind: str,
    host: str,
    os_user: str | None,
) -> str:
    """Add the OS user when another user has reported this kind on this host.

    Callers write the resulting name and identity in the same transaction.
    The account lock serializes concurrent reports and enrollments.
    """
    crud_expected_device.lock_account(db, account_id=account_id)
    if os_user:
        agent = models.ManagedAgent
        candidate = models.DiscoveredAgentCandidate
        other_users = (
            select(agent.enrollment_os_user)
            .where(
                agent.account_id == account_id,
                agent.agent_kind == kind,
                agent.enrollment_hostname == host,
                agent.enrollment_os_user != os_user,
            )
            .union_all(
                select(candidate.os_user).where(
                    candidate.account_id == account_id,
                    candidate.agent_kind == kind,
                    candidate.hostname == host,
                    candidate.os_user != os_user,
                )
            )
            .limit(1)
        )
        if db.scalar(other_users) is not None:
            return default_agent_name(kind, host, os_user)
    return default_agent_name(kind, host)
