"""Flow chaining: start a flow when another flow's execution finishes (#1417).

A flow whose ``trigger_event_source`` is ``flow_execution`` subscribes to one
upstream flow in its own account. When an execution of the upstream reaches
SUCCEEDED or FAILED, :func:`chain_execution_finished` starts each subscriber
whose status list and optional field condition match, as a child of the
upstream execution with the lineage ``run_flow`` writes.

The subscription alone authorises the chain: the upstream needs no
``run_flow`` tool and no ``callable_flows`` entry, because no agent starts
anything. The depth, cycle, tree budget and restricted CI rules of delegation
still apply. The downstream flow's own pre-check is not evaluated on a chained
start (the same as a ``run_flow`` child); the field condition is the gate.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Mapping, Optional

from pydantic import ValidationError
from sqlalchemy.orm import Session

from preloop.models.crud import crud_flow, crud_flow_execution
from preloop.models.schemas.flow import (
    FLOW_EXECUTION_FINISHED_EVENT,
    FLOW_EXECUTION_TRIGGER_SOURCE,
    FlowExecutionTrigger,
)

logger = logging.getLogger(__name__)

#: Key of the subscription block inside ``trigger_config``.
CHAIN_CONFIG_KEY = "flow_execution"
#: ``type`` of the outcome row appended to the upstream execution's log.
CHAIN_TRIGGER_LOG_TYPE = "chain_trigger"

_STATUS_NAMES = {"SUCCEEDED": "succeeded", "FAILED": "failed"}
_UNRESOLVED = (
    "trigger_config.flow_execution.upstream_flow does not name a flow in this account"
)


class ChainTriggerConfigError(ValueError):
    """A ``flow_execution`` trigger configuration the API answers 422 for."""


def chain_status(status: Any) -> Optional[str]:
    """Map a terminal execution status to a subscription status.

    Args:
        status: Status string or enum member.

    Returns:
        ``succeeded`` or ``failed``, or None for every status that does not
        fire a chained trigger (STOPPED, TIMEOUT, CANCELLED and the rest).
    """
    name = str(getattr(status, "value", status) or "").upper()
    return _STATUS_NAMES.get(name)


def _resolve_path(payload: Any, path: str) -> Any:
    """Resolve a dotted path with the trigger service's semantics."""
    from preloop.services.flow_trigger_service import FlowTriggerService

    return FlowTriggerService._resolve_json_path(payload, path)


def _is_number(value: Any) -> bool:
    """Whether ``value`` is a JSON number; a boolean is not one."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _json_equal(left: Any, right: Any) -> bool:
    """JSON equality without coercion: ``1 == 1.0``, ``true != "true"``."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if _is_number(left) and _is_number(right):
        return bool(left == right)
    return type(left) is type(right) and bool(left == right)


def evaluate_match(match: Optional[Mapping[str, Any]], payload: Any) -> bool:
    """Evaluate a stored ``match`` condition against an upstream payload.

    A missing path is a mismatch for every operator, including ``ne``. The
    path resolver reports an explicit JSON null the same as a missing key, so
    a null field never matches either. Ordering operators match only when
    both sides are numbers and neither is a boolean.

    Args:
        match: ``{"path", "op", "value"}`` as stored, or None for no condition.
        payload: The authored upstream result document.

    Returns:
        True when there is no condition or the condition holds. A condition
        that cannot be read is a mismatch, never a match.
    """
    if match is None:
        return True
    if not isinstance(match, Mapping):
        return False
    path, op, expected = match.get("path"), match.get("op"), match.get("value")
    if not isinstance(path, str) or not path:
        return False
    actual = _resolve_path(payload, path)
    if actual is None:
        return False
    if op == "eq":
        return _json_equal(actual, expected)
    if op == "ne":
        return not _json_equal(actual, expected)
    if op == "in":
        return isinstance(expected, list) and any(
            _json_equal(actual, item) for item in expected
        )
    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_number(actual) and _is_number(expected)):
            return False
        if op == "gt":
            return bool(actual > expected)
        if op == "gte":
            return bool(actual >= expected)
        if op == "lt":
            return bool(actual < expected)
        return bool(actual <= expected)
    return False


def _resolve_upstream(db: Session, *, reference: str, account_id: Any) -> Optional[Any]:
    """Resolve an upstream reference inside ``account_id``: id, then name/slug."""
    from preloop.services.flow_delegation import resolve_callable_flow

    try:
        as_id: Optional[uuid.UUID] = uuid.UUID(str(reference))
    except (ValueError, AttributeError, TypeError):
        as_id = None
    if as_id is not None:
        found = crud_flow.get(db, id=str(as_id), account_id=account_id)
        if found is not None and str(found.account_id) == str(account_id):
            return found
    return resolve_callable_flow(db, reference=reference, account_id=account_id)


def _first_error(exc: ValidationError) -> str:
    """One readable message naming the offending field."""
    error = exc.errors()[0]
    location = ".".join(str(part) for part in error.get("loc", ()))
    field = f"trigger_config.{CHAIN_CONFIG_KEY}"
    if location:
        field = f"{field}.{location}"
    message = str(error.get("msg", "is invalid"))
    return f"{field}: {message.removeprefix('Value error, ')}"


def validate_flow_execution_trigger(
    db: Session,
    *,
    trigger_event_source: Optional[str],
    trigger_config: Optional[Dict[str, Any]],
    account_id: Any,
    flow_id: Optional[Any],
    flow: Any,
) -> Optional[Dict[str, Any]]:
    """Validate and normalise a ``flow_execution`` trigger before it is saved.

    Args:
        db: Database session.
        trigger_event_source: The effective source of the flow being saved.
        trigger_config: The effective ``trigger_config`` of that flow.
        account_id: The caller's account; the upstream must live in it.
        flow_id: Id of the flow being saved, None on create.
        flow: The flow being saved (row or create payload), used to refuse a
            triage or read-only review flow as the downstream.

    Returns:
        ``trigger_config`` to store. Unchanged when the flow has no
        ``flow_execution`` source and no block; otherwise a copy whose block
        carries the resolved ``upstream_flow_id`` and no ``upstream_flow``.

    Raises:
        ChainTriggerConfigError: The configuration is rejected; the message
            names the field.
    """
    config = trigger_config if isinstance(trigger_config, dict) else {}
    block = config.get(CHAIN_CONFIG_KEY)
    chained = trigger_event_source == FLOW_EXECUTION_TRIGGER_SOURCE
    if not chained:
        if block is not None:
            raise ChainTriggerConfigError(
                f"trigger_config.{CHAIN_CONFIG_KEY} is only valid when "
                f"trigger_event_source is '{FLOW_EXECUTION_TRIGGER_SOURCE}'"
            )
        return trigger_config
    if not isinstance(block, dict):
        raise ChainTriggerConfigError(
            f"trigger_config.{CHAIN_CONFIG_KEY} is required when "
            f"trigger_event_source is '{FLOW_EXECUTION_TRIGGER_SOURCE}'"
        )
    try:
        parsed = FlowExecutionTrigger.model_validate(block)
    except ValidationError as exc:
        raise ChainTriggerConfigError(_first_error(exc)) from exc

    from preloop.services.flow_result_schema import flow_result_schema
    from preloop.services.issue_triage_controller import is_triage_flow
    from preloop.services.read_only_review import read_only_review

    # A triage flow refuses a parent and a read-only review runs only as a
    # restricted CI execution, so neither subscription could ever fire.
    if flow is not None and is_triage_flow(db, flow):
        raise ChainTriggerConfigError(
            "trigger_event_source: a triage flow cannot be triggered by "
            "another flow's result"
        )
    clone_config = getattr(flow, "git_clone_config", None)
    if hasattr(clone_config, "model_dump"):
        # A create or update payload carries a GitCloneConfig model, which
        # read_only_review does not read; a stored row carries a dict.
        clone_config = clone_config.model_dump()
    if flow is not None and read_only_review(clone_config):
        raise ChainTriggerConfigError(
            "trigger_event_source: a read-only review flow cannot be "
            "triggered by another flow's result"
        )

    reference = parsed.upstream_flow or parsed.upstream_flow_id
    if not reference:
        raise ChainTriggerConfigError(
            f"trigger_config.{CHAIN_CONFIG_KEY}.upstream_flow is required"
        )
    upstream = _resolve_upstream(db, reference=reference, account_id=account_id)
    if upstream is None:
        # Same message for a flow of another account and one that does not
        # exist: a save must not confirm what another account holds.
        raise ChainTriggerConfigError(_UNRESOLVED)
    if flow_id is not None and str(upstream.id) == str(flow_id):
        raise ChainTriggerConfigError(
            f"trigger_config.{CHAIN_CONFIG_KEY}.upstream_flow: a flow cannot "
            "be triggered by its own result"
        )
    if parsed.match is not None and flow_result_schema(upstream) is None:
        raise ChainTriggerConfigError(
            f"trigger_config.{CHAIN_CONFIG_KEY}.match needs a result schema "
            f"with validation on for the upstream flow '{upstream.name}'"
        )

    stored: Dict[str, Any] = {
        "upstream_flow_id": str(upstream.id),
        "on_status": list(parsed.on_status),
    }
    if parsed.match is not None:
        stored["match"] = parsed.match.model_dump()
    normalised = dict(config)
    normalised[CHAIN_CONFIG_KEY] = stored
    return normalised


def chain_config_warnings(
    db: Session, flow: Any, *, account_id: Any
) -> List[Dict[str, Any]]:
    """Non-blocking advice for a saved chained flow.

    Args:
        db: Database session.
        flow: The saved flow.
        account_id: Account the upstream has to resolve in.

    Returns:
        ``chain_upstream_missing`` when the stored upstream no longer exists
        in the account, ``chain_upstream_untyped`` when a condition points at
        an upstream that no longer has an enforced result schema.
    """
    from preloop.services.flow_result_schema import flow_result_schema

    if getattr(flow, "trigger_event_source", None) != FLOW_EXECUTION_TRIGGER_SOURCE:
        return []
    config = getattr(flow, "trigger_config", None)
    block = config.get(CHAIN_CONFIG_KEY) if isinstance(config, dict) else None
    if not isinstance(block, dict):
        return []
    upstream_id = block.get("upstream_flow_id")
    upstream = (
        _resolve_upstream(db, reference=str(upstream_id), account_id=account_id)
        if upstream_id
        else None
    )
    if upstream is None or str(upstream.id) != str(upstream_id):
        return [
            {
                "code": "chain_upstream_missing",
                "message": (
                    "The upstream flow this flow is triggered by no longer "
                    "exists, so it will not start. Choose another upstream "
                    "flow or another trigger."
                ),
            }
        ]
    if block.get("match") and flow_result_schema(upstream) is None:
        return [
            {
                "code": "chain_upstream_untyped",
                "message": (
                    f"The upstream flow '{upstream.name}' no longer has a "
                    "result schema with validation on, so the result field "
                    "condition never matches and this flow will not start."
                ),
            }
        ]
    return []


def _upstream_payload(execution: Any, flow: Any) -> Dict[str, Any]:
    """The upstream result as its schema saw it, ``{}`` when there is none."""
    from preloop.services.flow_result_schema import (
        authored_result_document,
        flow_result_schema,
    )

    result = getattr(execution, "result", None)
    if not isinstance(result, Mapping):
        return {}
    return authored_result_document(result, flow_result_schema(flow))


def _schema_valid(execution: Any, flow: Any) -> Optional[bool]:
    """``true``/``false`` under an enforced schema, None without one."""
    from preloop.services.flow_result_schema import flow_result_schema

    if flow_result_schema(flow) is None:
        return None
    validation = getattr(execution, "result_schema_validation", None)
    return isinstance(validation, Mapping) and validation.get("valid") is True


def _trigger_details(
    *,
    execution: Any,
    flow: Any,
    status: Any,
    payload: Dict[str, Any],
    root_execution_id: Any,
    depth: int,
    ceiling: Optional[float],
) -> Dict[str, Any]:
    """Trigger snapshot of the chained run: payload, upstream and lineage."""
    from preloop.services.flow_delegation_budget import (
        COST_CEILING_KEY,
        DELEGATION_DETAILS_KEY,
    )

    return {
        "source": FLOW_EXECUTION_TRIGGER_SOURCE,
        "type": FLOW_EXECUTION_FINISHED_EVENT,
        "payload": dict(payload),
        "upstream": {
            "execution_id": str(execution.id),
            "flow_id": str(flow.id),
            "flow_name": str(flow.name),
            "status": str(getattr(status, "value", status)).upper(),
            "failure_category": getattr(execution, "failure_category", None),
            "result_schema_valid": _schema_valid(execution, flow),
        },
        DELEGATION_DETAILS_KEY: {
            "parent_execution_id": str(execution.id),
            "root_execution_id": str(root_execution_id),
            "parent_flow_id": str(flow.id),
            "parent_flow_name": str(flow.name),
            "depth": depth,
            "label": None,
            "timeout_seconds": None,
            "correlation_id": None,
            COST_CEILING_KEY: ceiling,
        },
    }


def _record_outcome(
    db: Session,
    *,
    execution: Any,
    subscriber: Any,
    outcome: str,
    reason: Optional[str],
    execution_id: Optional[str],
) -> Dict[str, Any]:
    """Append one ``chain_trigger`` row to the upstream's log; never raises."""
    record: Dict[str, Any] = {
        "downstream_flow_id": str(subscriber.id),
        "downstream_flow_name": str(subscriber.name),
        "outcome": outcome,
        "reason": reason,
        "execution_id": execution_id,
    }
    try:
        crud_flow_execution.append_log(
            db,
            execution_id=str(execution.id),
            log_data={
                "type": CHAIN_TRIGGER_LOG_TYPE,
                "message": (
                    f"Chained flow '{subscriber.name}' {outcome}"
                    + (f": {reason}" if reason else "")
                ),
                "metadata": {"milestone": CHAIN_TRIGGER_LOG_TYPE, **record},
            },
        )
    except Exception:  # A log row must not break the chain.
        logger.debug("Could not record the chain trigger outcome", exc_info=True)
        try:
            db.rollback()
        except Exception:
            logger.debug("Rollback after a failed chain log failed", exc_info=True)
    return record


def _refusal(db: Session, execution: Any, flow: Any, subscriber: Any) -> Optional[str]:
    """First delegation rule that declines this chained start, or None.

    Mirrors ``evaluate_delegation`` without the rules that govern an agent's
    call (tool, allowlist, fan out). The budget check runs last and takes the
    tree lock, which the caller's dedupe relies on.
    """
    from preloop.services.flow_delegation_budget import (
        DelegationBudgetError,
        check_child_affordable,
        resolve_child_ceiling,
    )
    from preloop.services.flow_delegation_call import (
        ancestor_flow_ids,
        max_delegation_depth,
    )

    if any(
        getattr(execution, name, None) is not None
        for name in ("ci_principal_id", "ci_review_binding", "initiating_ci_key_id")
    ):
        return "restricted_ci"
    depth = int(getattr(execution, "delegation_depth", 0) or 0) + 1
    if depth > max_delegation_depth():
        return "depth_exceeded"
    if str(subscriber.id) in ancestor_flow_ids(db, execution):
        return "cycle_detected"
    try:
        check_child_affordable(
            db,
            parent_execution=execution,
            account_id=flow.account_id,
            ceiling_usd=resolve_child_ceiling(requested=None, entry_ceiling=None),
            target_name=subscriber.name,
        )
    except DelegationBudgetError:
        return "budget_exceeded"
    return None


def _already_started(
    db: Session, execution: Any, flow: Any, subscriber: Any, status: Any
) -> bool:
    """Whether this subscriber already has a chained child for this status."""
    wanted = str(getattr(status, "value", status)).upper()
    children = crud_flow_execution.get_children(
        db, parent_execution_id=execution.id, account_id=flow.account_id
    )
    for child in children:
        if str(child.flow_id) != str(subscriber.id):
            continue
        details = getattr(child, "trigger_event_details", None)
        if not isinstance(details, Mapping):
            continue
        upstream = details.get("upstream")
        if (
            details.get("source") == FLOW_EXECUTION_TRIGGER_SOURCE
            and isinstance(upstream, Mapping)
            and upstream.get("status") == wanted
        ):
            return True
    return False


async def _fire_one(
    db: Session,
    *,
    execution: Any,
    flow: Any,
    status: Any,
    status_name: str,
    subscriber: Any,
    payload: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Run the rules for one subscriber and start it when they all pass."""
    from preloop.services.flow_delegation_budget import resolve_child_ceiling
    from preloop.services.flow_trigger_service import (
        FlowDispatchError,
        FlowTriggerService,
    )
    from preloop.services.kill_switch import FlowHaltActiveError

    config = subscriber.trigger_config
    block = config.get(CHAIN_CONFIG_KEY) if isinstance(config, dict) else None
    if not isinstance(block, dict):
        return None
    if status_name not in (block.get("on_status") or []):
        logger.info("Chained flow %s: status not subscribed", subscriber.id)
        return None
    match = block.get("match")
    if match is not None:
        # The condition reads a typed document: without a validation outcome
        # of valid there is nothing typed to read, so it is a mismatch.
        if _schema_valid(execution, flow) is not True or not evaluate_match(
            match, payload
        ):
            logger.info("Chained flow %s: condition did not match", subscriber.id)
            return None

    # A replayed hook for a run that already started this subscriber is a
    # no-op, checked before the rules so the replay cannot record a refusal
    # (the first child's reservation may now leave too little budget). The
    # check after the budget rule, under the tree lock, closes the race.
    if _already_started(db, execution, flow, subscriber, status):
        logger.info("Chained flow %s: already started", subscriber.id)
        return None
    reason = _refusal(db, execution, flow, subscriber)
    if reason is not None:
        return _record_outcome(
            db,
            execution=execution,
            subscriber=subscriber,
            outcome="refused",
            reason=reason,
            execution_id=None,
        )
    if _already_started(db, execution, flow, subscriber, status):
        logger.info("Chained flow %s: already started", subscriber.id)
        return None

    depth = int(getattr(execution, "delegation_depth", 0) or 0) + 1
    root_execution_id = getattr(execution, "root_execution_id", None) or execution.id
    started_id: Optional[str] = None
    try:
        result = await FlowTriggerService(db).trigger_flow(
            flow_id=subscriber.id,
            trigger_event_data=_trigger_details(
                execution=execution,
                flow=flow,
                status=status,
                payload=payload,
                root_execution_id=root_execution_id,
                depth=depth,
                ceiling=resolve_child_ceiling(requested=None, entry_ceiling=None),
            ),
            triggered_by=f"flow {flow.name}",
            parent_execution_id=execution.id,
            root_execution_id=root_execution_id,
            delegation_depth=depth,
        )
        started_id = str(result.get("id")) if isinstance(result, dict) else None
        reason = None
    except FlowDispatchError as exc:
        # The row exists; a failed hand-off is still a started execution.
        started_id = str(exc.execution_id)
        reason = None
    except FlowHaltActiveError:
        reason = "flows_halted"
    except PermissionError:
        reason = "not_authorized"
    except Exception as exc:
        logger.warning(
            "Chained flow %s could not be started (%s)",
            subscriber.id,
            type(exc).__name__,
        )
        reason = "start_failed"
    return _record_outcome(
        db,
        execution=execution,
        subscriber=subscriber,
        outcome="refused" if reason else "started",
        reason=reason,
        execution_id=started_id,
    )


async def chain_execution_finished(
    db: Session, execution: Any, flow: Any, status: Any
) -> List[Dict[str, Any]]:
    """Start the flows subscribed to ``flow`` after ``execution`` finished.

    Never raises and never changes the upstream's stored status or result.
    One subscriber's refusal or failure does not stop the others.

    Args:
        db: Database session.
        execution: The upstream execution, already terminal.
        flow: The flow that execution ran.
        status: Its terminal status. Only SUCCEEDED and FAILED fire.

    Returns:
        One outcome record per subscriber that was started or refused. A
        status or condition mismatch produces no record.
    """
    outcomes: List[Dict[str, Any]] = []
    try:
        status_name = chain_status(status)
        if status_name is None or execution is None or flow is None:
            return outcomes
        account_id = getattr(flow, "account_id", None)
        if account_id is None:
            return outcomes
        subscribers = crud_flow.get_flow_execution_subscribers(
            db, account_id=account_id, upstream_flow_id=flow.id
        )
        if not subscribers:
            return outcomes
        payload = _upstream_payload(execution, flow)
    except Exception as exc:
        logger.warning(
            "Chained triggers could not be evaluated (%s)",
            type(exc).__name__,
        )
        return outcomes
    for subscriber in subscribers:
        try:
            record = await _fire_one(
                db,
                execution=execution,
                flow=flow,
                status=status,
                status_name=status_name,
                subscriber=subscriber,
                payload=payload,
            )
        except Exception as exc:
            logger.warning(
                "Chained flow %s failed before a start (%s)",
                getattr(subscriber, "id", None),
                type(exc).__name__,
            )
            try:
                db.rollback()
            except Exception:
                logger.debug("Rollback after a chain failure failed", exc_info=True)
            continue
        if record is not None:
            outcomes.append(record)
    return outcomes
