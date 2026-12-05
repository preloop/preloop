"""Keep local classifier models loaded with a periodic ping (#2779).

A local model server unloads an idle model (Ollama after 5 minutes by
default). Loading it again took 9 to 39 seconds in the #2760 measurements,
longer than the classifier's 10 second default ``timeout_ms``, so the first
guarded request after an unload is denied. This module sends a one-token
generation to each model that needs to stay loaded, more often than the
server unloads it.

Which models: the local model of every classifier that sets
``keep_warm: true``, and of every classifier an enabled rule uses (a
sensitive-data rule's ``classifiers`` or a model I/O rule's classifier
binding). A model shared by several classifiers or accounts' rules is pinged
once per pass.

How: through the same transport as classifier calls
(:mod:`.transport`), so the runner tunnel for runner models and the
auxiliary client for private endpoints. Like a classifier call it never goes
through the gateway endpoint, is never evaluated against policy, never
captured, and writes no usage row. The message is a fixed constant and
carries no account content.

Bounds: a model is claimed with a database lease before its ping, so at most
one ping per model is in flight across processes; the lease outlives the
ping's own timeout and expires on its own if the pinger dies. Pings in one
pass run on a small thread pool, each under ``PING_TIMEOUT_S``.

Each ping's outcome is stored on ``local_model_keep_warm`` (last attempt,
success, failure and reason code, latency). Nothing is pinged while the
classifier detector is disabled in the process, and a model that no longer
passes the locality check is never pinged.
"""

from __future__ import annotations

import concurrent.futures
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.services.classifier_detector import classifier_detector_enabled
from preloop.services.classifier_detector.client import (
    ClassifierCall,
    ClassifierTransport,
    ClassifierTransportError,
    ClassifierUnavailableError,
)

logger = logging.getLogger(__name__)

#: ``purpose`` stamped on the ping's call metadata.
KEEP_WARM_PURPOSE = "classifier_keep_warm"

#: The whole prompt. A constant: the ping never carries account content.
PING_MESSAGES: List[Dict[str, str]] = [{"role": "user", "content": "ok"}]

#: Reply budget. One token is enough to make the server load the weights.
PING_MAX_TOKENS = 1

#: Seconds one ping may take, cold load included (measured up to 39 s).
PING_TIMEOUT_S = 60.0

#: How long a claimed model stays leased if its ping never reports back.
LEASE = timedelta(seconds=PING_TIMEOUT_S * 2)

#: Pings of one pass that run at the same time.
MAX_PARALLEL_PINGS = 4

#: Failure reason codes stored on the state row.
FAILURE_TIMEOUT = "timeout"
FAILURE_UPSTREAM = "upstream_error"


@dataclass
class KeepWarmTarget:
    """One local model to ping, and why.

    Attributes:
        account_id: Account that owns the model.
        ai_model_id: The model row.
        alias: Gateway alias the classifier names.
        classifiers: Classifier names that put the model on the list.
        transport: Transport built while the session was open.
    """

    account_id: UUID
    ai_model_id: UUID
    alias: str
    classifiers: List[str] = field(default_factory=list)
    transport: Optional[ClassifierTransport] = None


@dataclass
class KeepWarmResult:
    """What one pass did.

    Attributes:
        targets: Models that needed a ping.
        pinged: Pings that succeeded.
        failed: Pings that failed.
        skipped_in_flight: Models another process was already pinging.
        skipped_unavailable: Models whose transport could not be built.
    """

    targets: int = 0
    pinged: int = 0
    failed: int = 0
    skipped_in_flight: int = 0
    skipped_unavailable: int = 0

    def as_dict(self) -> Dict[str, int]:
        """Counts for the task result and logs."""
        return {
            "targets": self.targets,
            "pinged": self.pinged,
            "failed": self.failed,
            "skipped_in_flight": self.skipped_in_flight,
            "skipped_unavailable": self.skipped_unavailable,
        }


def warm_classifier_names(sensitive: Any, model_io_rules: Iterable[Any]) -> List[str]:
    """Classifiers whose model should stay loaded.

    Args:
        sensitive: The account's ``SensitiveDataConfig``.
        model_io_rules: The account's stored model I/O rules.

    Returns:
        Names of defined classifiers with ``keep_warm`` set or used by an
        enabled rule, in definition order.
    """
    defined = sensitive.classifier_names()
    if not defined:
        return []
    used: Set[str] = set()
    for rule in sensitive.enabled_rules():
        used.update(getattr(rule, "classifiers", None) or [])
    for rule in model_io_rules:
        if not getattr(rule, "enabled", True):
            continue
        name = rule.classifier_name()
        if name:
            used.add(name)
    names: List[str] = []
    for name in defined:
        config = sensitive.classifier(name)
        if config is not None and (config.keep_warm or name in used):
            names.append(name)
    return names


def account_targets(db: Session, account_id: Any) -> List[KeepWarmTarget]:
    """The local models one account needs kept warm, transports built.

    Never raises for one bad classifier: a model that no longer resolves or
    is no longer local is left out (never pinged), and the rest still are.

    Args:
        db: Open session.
        account_id: Account.

    Returns:
        One target per distinct model.
    """
    from preloop.services.classifier_detector.locality import (
        check_classifier_model,
    )
    from preloop.services.classifier_detector.transport import transport_for_model
    from preloop.services.model_content_policy import load_model_io_rules
    from preloop.services.sensitive_data.policy_store import (
        load_sensitive_data_config,
    )

    sensitive = load_sensitive_data_config(db, account_id)
    names = warm_classifier_names(sensitive, load_model_io_rules(db, account_id))
    targets: Dict[UUID, KeepWarmTarget] = {}
    for name in names:
        config = sensitive.classifier(name)
        if config is None:
            continue
        try:
            check = check_classifier_model(db, account_id, config.model)
        except Exception as exc:  # noqa: BLE001 - skip this one, keep going
            logger.warning("Keep-warm model lookup failed: %s", type(exc).__name__)
            continue
        if not check.ok or check.model is None:
            continue
        model_id = check.model.id
        target = targets.get(model_id)
        if target is None:
            target = KeepWarmTarget(
                account_id=account_id, ai_model_id=model_id, alias=config.model
            )
            try:
                target.transport = transport_for_model(db, check.model)
            except Exception as exc:  # noqa: BLE001 - recorded as unavailable
                logger.warning(
                    "Keep-warm transport failed alias=%s: %s",
                    config.model,
                    type(exc).__name__,
                )
            targets[model_id] = target
        target.classifiers.append(name)
    return list(targets.values())


def ping(transport: ClassifierTransport, alias: str) -> Optional[str]:
    """Send one keep-warm generation.

    Args:
        transport: The model's transport.
        alias: Gateway alias, for the call metadata.

    Returns:
        ``None`` on success, else a failure reason code.
    """
    call = ClassifierCall(
        model_alias=alias,
        messages=[dict(message) for message in PING_MESSAGES],
        response_format=None,
        max_tokens=PING_MAX_TOKENS,
        timeout_s=PING_TIMEOUT_S,
        metadata={"purpose": KEEP_WARM_PURPOSE},
        cache_prompt=False,
    )
    try:
        transport(call)
    except ClassifierUnavailableError as exc:
        return exc.reason
    except ClassifierTransportError as exc:
        return FAILURE_TIMEOUT if "timeout" in str(exc).lower() else FAILURE_UPSTREAM
    except Exception as exc:  # noqa: BLE001 - a ping never raises
        logger.warning("Keep-warm ping raised: %s", type(exc).__name__)
        return FAILURE_UPSTREAM
    return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def run_keep_warm(
    db: Session,
    *,
    account_ids: Optional[Iterable[Any]] = None,
    clock: Callable[[], datetime] = _now,
    max_parallel: int = MAX_PARALLEL_PINGS,
) -> KeepWarmResult:
    """One keep-warm pass over every active account with classifiers.

    Args:
        db: Database session; committed by the lease writes.
        account_ids: Restrict the pass to these accounts (tests).
        clock: Current time, aware UTC.
        max_parallel: Pings running at the same time.

    Returns:
        Counts of what the pass did.
    """
    from preloop.models.crud import crud_account, crud_local_model_keep_warm
    from preloop.services.sensitive_data.policy_store import SENSITIVE_DATA_META_KEY

    result = KeepWarmResult()
    if not classifier_detector_enabled():
        return result
    if account_ids is None:
        account_ids = crud_account.ids_with_meta_key(
            db, key=SENSITIVE_DATA_META_KEY, active_only=True
        )
    claimed: List[KeepWarmTarget] = []
    for account_id in account_ids:
        try:
            targets = account_targets(db, account_id)
        except Exception as exc:  # noqa: BLE001 - one account never stops the pass
            logger.warning("Keep-warm targets failed: %s", type(exc).__name__)
            db.rollback()
            continue
        for target in targets:
            result.targets += 1
            if target.transport is None:
                result.skipped_unavailable += 1
                continue
            if not crud_local_model_keep_warm.claim(
                db,
                account_id=target.account_id,
                ai_model_id=target.ai_model_id,
                now=clock(),
                lease=LEASE,
            ):
                result.skipped_in_flight += 1
                continue
            claimed.append(target)
    if not claimed:
        return result

    def run_one(target: KeepWarmTarget) -> tuple[Optional[str], int]:
        started = time.monotonic()
        if target.transport is None:
            return FAILURE_UPSTREAM, 0
        reason = ping(target.transport, target.alias)
        return reason, int((time.monotonic() - started) * 1000)

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=max(1, max_parallel), thread_name_prefix="classifier-keep-warm"
    ) as pool:
        outcomes = list(pool.map(run_one, claimed))
    for target, (reason, latency_ms) in zip(claimed, outcomes, strict=False):
        crud_local_model_keep_warm.release(
            db,
            ai_model_id=target.ai_model_id,
            now=clock(),
            latency_ms=latency_ms,
            failure_reason=reason,
        )
        if reason is None:
            result.pinged += 1
        else:
            result.failed += 1
        logger.info(
            "Classifier keep-warm alias=%s ok=%s reason=%s latency_ms=%d",
            target.alias,
            reason is None,
            reason,
            latency_ms,
        )
    return result
