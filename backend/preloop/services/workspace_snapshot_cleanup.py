"""Janitor for captured workspace snapshots.

Retention is a decision, not a leak. Every hosted run stores a tar.gz of
``/workspace`` on its execution row, and the Docker runner leaves a named
volume ``agent-workspace-<execution_id>`` behind. Both are kept for
``WORKSPACE_SNAPSHOT_TTL_HOURS`` (24 by default, 0 meaning "delete on the next
pass"). :func:`cleanup_workspace_artifacts`, which the scheduler publishes
hourly, clears the snapshots. The volumes are removed by
:func:`preloop.agents.docker_lifecycle.remove_expired_workspace_volumes`,
because the worker that takes the hourly task has no Docker socket on a
Compose install.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Dict, Optional

from sqlalchemy.orm import Session

from preloop.config import settings
from preloop.services.audio_storage import expire_audio
from preloop.models.crud import crud_flow_execution
from preloop.models.crud import flow_artifact as crud_flow_artifact
from preloop.models.crud import (
    runtime_session_artifact as crud_runtime_session_artifact,
)

logger = logging.getLogger(__name__)


def workspace_snapshot_cutoff(now: Optional[datetime] = None) -> datetime:
    """Return the timestamp before which snapshots are reaped."""

    ttl_hours = max(0, int(getattr(settings, "workspace_snapshot_ttl_hours", 24) or 0))
    reference = now or datetime.now(UTC).replace(tzinfo=None)
    return reference - timedelta(hours=ttl_hours)


def purge_expired_snapshots(db: Session, *, cutoff: datetime) -> int:
    """Clear ``workspace_snapshot`` on executions that ended before ``cutoff``.

    Only the blob is cleared: the execution row, its logs and its evidence
    pack stay, so history is never rewritten by retention.
    """

    return crud_flow_execution.purge_workspace_snapshots(db, cutoff=cutoff)


async def cleanup_workspace_artifacts(
    db: Session, *, now: Optional[datetime] = None
) -> Dict[str, int]:
    """Run one retention pass over snapshots and stored artifacts."""

    cutoff = workspace_snapshot_cutoff(now)
    snapshots = purge_expired_snapshots(db, cutoff=cutoff)
    stamp = now or datetime.now(UTC)
    if settings.flow_artifact_direct_upload:
        crud_flow_artifact.cleanup(db, now=stamp)
    crud_runtime_session_artifact.cleanup(db, now=stamp)
    expire_audio(db, now=stamp)
    return {"snapshots_purged": snapshots}


__all__ = [
    "cleanup_workspace_artifacts",
    "purge_expired_snapshots",
    "workspace_snapshot_cutoff",
]
