"""Settings for running hosted agents on two Kubernetes clusters at once.

An operator who moves flow execution between clusters configures a second
("next") cluster. New runs of the listed accounts start there. Every other
operation looks up which cluster holds the Job, so runs already in flight
finish where they started. Without the second kubeconfig nothing here applies.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Optional

from kubernetes_asyncio.client.rest import ApiException

logger = logging.getLogger(__name__)

PRIMARY_CLUSTER = "primary"
NEXT_CLUSTER = "next"

#: Bound for one lookup request. A cluster that is gone must not hold a status
#: poll or a stop request for the client's default of several minutes.
CLUSTER_LOOKUP_TIMEOUT_SECONDS = 10


class ExecutionClusterLookupError(ApiException):
    """No cluster has the Job, but at least one could not be asked.

    Neither proof that the Job is gone nor that it stopped. It is an
    ``ApiException`` with a 503 status so callers that act only on 404 treat it
    like any other unanswered API request.
    """

    def __init__(self, job_name: str) -> None:
        super().__init__(
            status=503,
            reason=f"Could not determine which execution cluster holds Job {job_name}",
        )


def next_kubeconfig() -> Optional[str]:
    """Return the second cluster's kubeconfig path, or None when unused."""
    return os.getenv("PRELOOP_EXECUTION_NEXT_KUBECONFIG") or None


def starts_on_next_cluster(account_id: Any) -> bool:
    """Whether new runs of an account start on the second cluster.

    The list is a file, read again for every launch: a mounted Secret updates
    in place, so changing the list needs no restart. A missing file means no
    account, which leaves the second cluster for lookups only.

    Args:
        account_id: Account that owns the run.

    Returns:
        True when the file lists the account id or ``*``.
    """
    path = os.getenv("PRELOOP_EXECUTION_NEXT_ACCOUNTS_FILE")
    if not path:
        return False
    try:
        content = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except (OSError, UnicodeDecodeError) as exc:
        logger.error(
            "Could not read the next execution cluster's account list (%s); "
            "starting on the primary cluster",
            type(exc).__name__,
        )
        return False
    listed = {item.lower() for item in re.split(r"[\s,]+", content) if item}
    return "*" in listed or str(account_id or "").lower() in listed
