"""Weekly GitHub reviewer coverage from local controller and provider evidence."""

import logging
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any, cast
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from preloop.api.loop_safety import run_db_off_loop
from preloop.models import models
from preloop.models.crud import reviewer_week as facts
from preloop.services.project_discovery import repository_web_host

logger = logging.getLogger(__name__)
WEEK = timedelta(days=7)
HISTORY = timedelta(days=28)
SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
Head = tuple[str, str]


def _head(number: Any, sha: Any) -> Head | None:
    """Accept only a complete GitHub PR number and commit identity."""
    n, h = str(number), str(sha).lower()
    if re.fullmatch(r"[1-9][0-9]{0,18}", n) and SHA.fullmatch(h):
        return n, h
    return None


async def record_trigger_match(
    db: Session,
    flow: models.Flow,
    project_id: str | None,
    event: dict[str, Any],
    *,
    admitted: bool = False,
) -> None:
    """Record a matched PR webhook before dispatch, even when no run is created."""
    from preloop.services.event_review import event_review_posting_configured

    config = getattr(flow, "agent_config", None)
    if (
        event.get("source") != "github"
        or not project_id
        or not isinstance(config, dict)
        or config.get("weekly_assessment_project_id") != project_id
    ):
        return
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return
    pull = payload.get("pull_request")
    if not isinstance(pull, dict) or not pull:
        return
    repo_data = payload.get("repository")
    head_data = pull.get("head")
    if not isinstance(repo_data, dict) or not isinstance(head_data, dict):
        return
    repo = repo_data.get("full_name")
    if not isinstance(repo, str) or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return
    head = _head(pull.get("number"), head_data.get("sha"))
    if not head:
        return
    stage = "matched"
    if admitted:
        stage = "admitted"
    elif event_review_posting_configured(flow):
        stage = "awaiting_admission"
    try:
        await run_db_off_loop(
            lambda: facts.record_match(
                db,
                account=cast(UUID, flow.account_id),
                tracker_id=event.get("tracker_id"),
                delivery_id=event.get("delivery_id"),
                data={
                    "flow_id": str(flow.id),
                    "stage": stage,
                    "project_id": project_id,
                    "number": head[0],
                    "head": head[1],
                    "repository": repo.lower(),
                },
            )
        )
    except SQLAlchemyError:
        logger.warning(
            "Could not record reviewer trigger evidence for flow %s", flow.id
        )


def _utc(value: datetime | str | None) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _before(value: datetime | str | None, end: datetime) -> bool:
    """Whether a retained timestamp establishes a fact before the cutoff."""
    at = _utc(value)
    return at is not None and at < end


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None or end < start:
        return None
    return (end - start).total_seconds()


Proof = tuple[datetime, str, str]
Target = tuple[UUID, Head]


def _delivery_evidence(
    db: Session, account: UUID, run_ids: list[UUID], repository: str, end: datetime
) -> tuple[dict[Target, list[Proof]], set[Target]]:
    """Index only the controller/provider evidence available before the cutoff."""
    proofs: dict[Target, list[Proof]] = defaultdict(list)
    publishing: set[Target] = set()
    for row in (
        facts.publications(db, account, run_ids, repository, end) if run_ids else []
    ):
        key = _head(row.number, row.head)
        if not key:
            continue
        target = row.execution_id, key
        platform = hasattr(row, "review_state")
        at = _utc(row.at)
        if (
            at
            and at < end
            and (
                not platform or (row.state == "posted" and row.review_state == "posted")
            )
        ):
            proofs[target].append(
                (
                    at,
                    "platform_posted_at" if platform else "receipt_created_at",
                    str(row.id),
                )
            )
        elif (
            platform
            and _before(row.updated_at, end)
            and (row.state == "publishing" or row.retryable)
        ):
            publishing.add(target)

    return proofs, publishing


def _assess_head(
    key: Head,
    events: list[Any],
    executions: list[Any],
    in_ledger: bool,
    proofs: dict[Target, list[Proof]],
    publishing: set[Target],
    end: datetime,
) -> dict[str, Any]:
    """Assess one exact head, counting every attempt and only its first delivery."""
    executions = sorted(executions, key=lambda r: (r.created_at, r.id))
    # An admitted webhook or CI binding also proves eligibility for older runs.
    eligible = any(e.stage in (None, "matched", "admitted") for e in events) or any(
        r.webhook_delivery_key or r.binding_version in ("1", "2") for r in executions
    )
    start_times = [
        (
            _utc(e.received_at) or _utc(e.timestamp),
            "webhook_received_at" if e.received_at else "trigger_matched_at",
        )
        for e in events
    ]
    start_times.extend(
        (_utc(r.received_at), "webhook_received_at")
        for r in executions
        if r.received_at
    )
    observed, source = min(start_times) if start_times else (None, None)
    receipts = [p for r in executions for p in proofs[r.id, key]]
    first, receipt_source, receipt_id = (
        min(receipts) if receipts else (None, None, None)
    )
    latency = _seconds(observed, first)
    run_details = []
    pending = False
    for r in executions:
        finished = _utc(r.end_time)
        terminal = finished is not None and finished < end
        pending |= not terminal or (r.id, key) in publishing
        captured = _utc(r.captured_at)
        capture = "unknown"
        if captured and captured < end:
            capture = "captured"
        elif (
            terminal
            and _before(r.updated_at, end)
            and captured is None
            and r.capture in ("absent", "captured")
        ):
            capture = r.capture
        status = "in_flight"
        if terminal:
            status = r.status if _before(r.updated_at, end) else "ended"
        delivery = min(proofs[r.id, key], default=None)
        run_details.append(
            {
                "id": str(r.id),
                "status": status,
                "first_confirmed_delivery_at": delivery[0] if delivery else None,
                "created_at": _utc(r.created_at),
                "retry_of": r.retry_of_execution_id,
                "capture": capture,
                "queue_seconds": _seconds(
                    _utc(r.created_at), _utc(r.launch_requested_at)
                )
                if _before(r.launch_requested_at, end)
                else None,
            }
        )
    if first:
        state = "delivered"
    elif pending:
        state = "pending"
    elif executions:
        state = "unconfirmed"
    elif eligible:
        state = "missed"
    else:
        state = "unknown"
    return {
        "number": int(key[0]),
        "head_sha": key[1],
        "eligibility": "eligible" if eligible else "unknown",
        "trigger_matches": sum(
            e.timestamp >= end - WEEK and e.stage != "admitted" for e in events
        ),
        "in_pr_ledger": in_ledger,
        "trigger_at": observed,
        "trigger_time_source": source,
        "attempts": run_details,
        "state": state,
        "first_delivery_at": first,
        "delivery_time_source": receipt_source,
        "receipt_id": receipt_id,
        "latency_seconds": latency,
    }


def _window(
    db: Session,
    project: models.Project,
    repository: str,
    reviewer: UUID,
    account: UUID,
    end: datetime,
) -> dict[str, Any]:
    """Assess heads observed during one half-open week, as of its own close."""
    start = end - WEEK
    tracker = project.organization.tracker
    host = repository_web_host(tracker.url or "github.com")
    base = f"https://{host}/{repository}/pull/"
    matches = facts.trigger_matches(
        db, account, project.id, reviewer, start, end, repository=repository
    )
    triggers: dict[Head, list[Any]] = defaultdict(list)
    for match in matches:
        if match.repository == repository and (key := _head(match.number, match.head)):
            triggers[key].append(match)

    pulls = facts.pull_requests(db, account, base, start, end) if host else []
    unknown_prs = []
    ledger_heads = set()
    for pull in pulls:
        number = pull.pr_key.removeprefix(base)
        key = _head(number, pull.head_sha)
        if key and _before(pull.updated_at, end):
            ledger_heads.add(key)
        else:
            unknown_prs.append(number)

    runs = facts.executions(
        db,
        account,
        project.id,
        reviewer,
        start,
        end,
        repository=repository,
        tracker_id=tracker.id,
    )
    attempts: dict[Head, list[Any]] = defaultdict(list)
    unattributed = []
    for run in runs:
        if (run.repository or "").lower() == repository and (
            key := _head(run.number, run.head)
        ):
            attempts[key].append(run)
        else:
            unattributed.append(str(run.id))

    heads = sorted(set(triggers) | ledger_heads | set(attempts))
    window_run_ids = [run.id for group in attempts.values() for run in group]
    if heads:
        for match in facts.trigger_matches(
            db,
            account,
            project.id,
            reviewer,
            start - HISTORY,
            start,
            target_heads=set(heads),
            repository=repository,
        ):
            triggers[match.number, match.head].append(match)
        for run in facts.executions(
            db,
            account,
            project.id,
            reviewer,
            start - HISTORY,
            start,
            target_heads=set(heads),
            repository=repository,
            tracker_id=tracker.id,
        ):
            attempts[run.number, run.head].append(run)
    run_ids = [run.id for group in attempts.values() for run in group]
    proofs, publishing = _delivery_evidence(db, account, run_ids, repository, end)
    costs = facts.spend(db, account, window_run_ids, end) if window_run_ids else []
    details = [
        _assess_head(
            key,
            triggers[key],
            attempts[key],
            key in ledger_heads,
            proofs,
            publishing,
            end,
        )
        for key in heads
    ]
    counts = Counter(h["state"] for h in details)
    eligible = sum(h["eligibility"] == "eligible" for h in details)
    latencies = [
        h["latency_seconds"] for h in details if h["latency_seconds"] is not None
    ]
    return {
        "from": start,
        "history_from": start - HISTORY,
        "to": end,
        "heads": details,
        "eligibility_coverage": "observed_only" if eligible else "unknown",
        "eligible_delivered_heads": sum(
            h["state"] == "delivered" and h["eligibility"] == "eligible"
            for h in details
        ),
        "eligible_heads": eligible,
        "unknown_heads": len(details) - eligible,
        "missed_heads": counts["missed"],
        "pending_heads": counts["pending"],
        "unconfirmed_heads": counts["unconfirmed"],
        "delivered_heads": counts["delivered"],
        "unresolved_pr_numbers": unknown_prs,
        "unattributed_executions": unattributed,
        "latency": {
            "median_seconds": median(latencies) if latencies else None,
            "measured_heads": len(latencies),
        },
        "cost": {
            "priced_usd": sum(r.usd for r in costs if r.usd is not None)
            if any(r.priced for r in costs)
            else None,
            "provider_reported_usd": sum(
                r.provider_usd for r in costs if r.provider_usd is not None
            )
            if any(r.provider_usd is not None for r in costs)
            else None,
            "priced_requests": sum(r.priced for r in costs),
            "requests": sum(r.requests for r in costs),
            "executions_with_prices": sum(r.priced > 0 for r in costs),
            "attributed_executions": len(window_run_ids),
        },
    }


def assessment(
    db: Session,
    *,
    account: UUID,
    project: models.Project,
    reviewer: UUID,
    as_of: datetime,
) -> dict[str, Any]:
    """Compare two consecutive seven-day windows at the same observation horizon."""
    end = as_of.astimezone(UTC)
    if not project.slug:
        raise ValueError("Reviewer assessment requires a repository slug")
    repository = project.slug.lower()
    current = _window(db, project, repository, reviewer, account, end)
    previous = _window(db, project, repository, reviewer, account, end - WEEK)
    rate_change = None
    if current["eligible_heads"] and previous["eligible_heads"]:
        rate_change = (
            current["eligible_delivered_heads"] / current["eligible_heads"]
            - previous["eligible_delivered_heads"] / previous["eligible_heads"]
        )
    missed = [h for h in current["heads"] if h["state"] == "missed"]
    recommendation = {"action": "no_change"}
    if missed:
        head = missed[0]
        recommendation = {
            "action": "inspect_trigger_dispatch",
            "reason": "A matched head had no recorded execution by the window close.",
            "number": head["number"],
            "head_sha": head["head_sha"],
        }
    return {
        "project_id": project.id,
        "reviewer_flow_id": reviewer,
        "repository": repository,
        "as_of": end,
        "current": current,
        "previous": previous,
        "eligible_delivery_rate_change": rate_change,
        "recommendation": recommendation,
    }


def report_reference(
    flow: models.Flow, execution: models.FlowExecution
) -> dict[str, str] | None:
    """Pin an optional assessment download using the saved flow and scheduler clock."""
    config = (getattr(flow, "agent_config", None) or {}).get("reviewer_week")
    if not isinstance(config, dict):
        return None
    try:
        project = UUID(str(config.get("project_id")))
        reviewer = UUID(str(config.get("reviewer_flow_id")))
    except ValueError:
        logger.warning("Invalid weekly reviewer assessment configuration")
        return None
    event = getattr(execution, "trigger_event_details", None) or {}
    payload = event.get("payload")
    window = payload.get("window") if isinstance(payload, dict) else None
    end = _utc(window.get("to")) if isinstance(window, dict) else None
    end = end or _utc(getattr(execution, "created_at", None))
    if end is None:
        return None
    return {
        "project_id": str(project),
        "reviewer_flow_id": str(reviewer),
        "as_of": end.isoformat(),
    }
