import asyncio
import inspect
from preloop.sync.config import logger
from preloop.models import models
from preloop.models.db.session import get_db_session
from preloop.models.crud import (
    crud_account,
    crud_audit_log,
    crud_issue_embedding,
    crud_tracker,
    crud_webhook,
)
from sqlalchemy.orm import Session
from preloop.services.db_executor import run_db_sync
from preloop.api.loop_safety import run_db_off_loop
from preloop.sync.scanner.core import scan_tracker
from datetime import datetime
from typing import Any, Optional, Union
from uuid import UUID

# Every task name a worker may be dispatched (one NATS subject each:
# ``preloop.sync.tasks.<name>``).
#
# The ``tasks`` JetStream stream uses WORKQUEUE retention, where consumer
# subject filters must NOT overlap. A worker pool that excludes some tasks
# therefore cannot subscribe to the `preloop.sync.tasks.*` wildcard — it has
# to enumerate the subjects it wants, which is what this registry is for.
# Add new dispatchable tasks here or a dedicated pool will silently never
# receive them.
from preloop.sync.plugin_status import missing_service, tracked_plugin_task

DISPATCHABLE_TASKS: tuple[str, ...] = (
    "scan_tracker_task",
    "poll_tracker",
    "poll_tracker_on_demand",
    "notify_admins",
    "process_webhook_event",
    "run_scheduled_flow",
    "cleanup_tracker_webhooks",
    "reprice_gateway_usage_task",
    "ingest_provider_billing",
    "ingest_copilot_usage",
    "ingest_anthropic_usage",
    "send_optimization_digest",
    "reconcile_stripe_subscriptions",
    "sync_model_catalog",
    "refresh_public_issues",
    "execute_flow",
    "resume_flow_execution",
    "cleanup_flow_workspaces",
    "maintain_gateway_activity",
    "sample_database_size",
    "reconcile_flow_feedback",
    "reconcile_azure_review_requests",
    "refresh_pull_request_records",
    "reconcile_security_maintenance",
    "expire_stale_approvals",
    "deactivate_ended_run_keys",
    "expire_pending_enrollments",
    "recover_usage_receipts",
    "prune_api_traffic",
    "sweep_classifier_verdicts",
    "keep_classifier_models_warm",
    "run_data_backfills",
    "evaluate_spend_outliers",
    "evaluate_spend_outlier_sessions",
    "governance_session_digest_sweep",
    "governance_weekly_review",
)


async def sample_database_size() -> None:
    """Record the daily storage snapshot off the worker event loop."""
    from preloop.models.crud.database_size import record_daily_storage

    from preloop.services.db_executor import run_db_async

    await run_db_async(record_daily_storage)


async def scan_tracker_task(
    tracker_id: Union[int, str],
    since: Optional[datetime] = None,
    force_update: bool = False,
) -> Optional[dict[str, Any]]:
    return await poll_tracker(tracker_id, since, force_update)


async def poll_tracker_on_demand(
    tracker_id: Union[int, str],
    since: Optional[datetime] = None,
    force_update: bool = True,
    *,
    task_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Run manual or incremental webhook discovery without the polling cooldown."""
    logger.info("Starting tracker sync: task_id=%s tracker_id=%s", task_id, tracker_id)
    try:
        if force_update:
            result = await poll_tracker(tracker_id, since, force_update)
        else:
            result = await _poll_linear_refresh(UUID(str(tracker_id)))
    except Exception:
        logger.error(
            "Tracker sync failed: task_id=%s tracker_id=%s", task_id, tracker_id
        )
        raise
    logger.info(
        "Tracker sync %s: task_id=%s tracker_id=%s",
        "completed" if result is not None and not result.get("errors", 0) else "failed",
        task_id,
        tracker_id,
    )
    return result


async def _poll_linear_refresh(tracker_id: UUID) -> Optional[dict[str, Any]]:
    """Consume one pending generation, ignoring stale or concurrent deliveries."""
    from preloop.models.crud import linear_refresh

    db = next(get_db_session())
    try:
        with linear_refresh.scan_lock(db, tracker_id) as acquired:
            request = linear_refresh.begin(db, tracker_id) if acquired else None
            if request is None:
                return {}
            generation, team = request
            result = await poll_tracker(
                str(tracker_id), bypass_cooldown=True, linear_team_id=team
            )
            if result is not None and not result.get("errors"):
                linear_refresh.finish(db, tracker_id, generation)
            return result
    finally:
        db.close()


async def poll_tracker(
    tracker_id: Union[int, str],
    since: Optional[datetime] = None,
    force_update: bool = False,
    *,
    bypass_cooldown: bool = False,
    linear_team_id: str | None = None,
) -> Optional[dict[str, Any]]:
    logger.info("Starting scan for tracker %s", tracker_id)
    db = next(get_db_session())
    try:
        tracker = crud_tracker.get(db, id=tracker_id)
        if not tracker:
            logger.error("Tracker %s not found", tracker_id)
            return None

        # Await the async scan_tracker directly
        stats = await scan_tracker(
            db,
            tracker,
            since=since,
            force_update=force_update,
            bypass_cooldown=bypass_cooldown,
            linear_team_id=linear_team_id,
        )
        crud_tracker.validate(db, id=tracker_id, is_valid=True)
        logger.info("Scan for tracker %s completed. Stats: %s", tracker_id, stats)
        return stats
    except Exception as e:
        logger.error("Error scanning tracker %s: %s", tracker_id, type(e).__name__)
        crud_tracker.validate(db, id=tracker_id, is_valid=False, message=str(e))
        return None
    finally:
        db.close()


def notify_admins(
    subject: str, message: str, message_html: Optional[str] = None
) -> None:
    """Send admin notifications via email, Slack, and Mattermost.

    Skips all notifications during testing (when TESTING=true environment variable is set).
    Includes instance URL in Slack/Mattermost notifications for context.

    Args:
        subject: Notification subject/title.
        message: Plain text message body.
        message_html: Optional HTML version of the message for email.
    """
    import os

    from preloop.utils.email import send_email  # noqa: E402
    from preloop.config import settings  # noqa: E402
    import requests

    # Skip notifications during testing
    if os.getenv("TESTING") == "true":
        logger.info("Skipping admin notification (TESTING mode)")
        return

    logger.info("Sending admin notifications")

    # Get instance URL for context in notifications
    instance_url = settings.preloop_url or "unknown instance"

    # Prefix subject with instance URL for chat notifications
    instance_prefix = f"[{instance_url}] "

    # Send email notification (only if product_team_email is configured)
    admin_email = settings.product_team_email
    if admin_email:
        # Include instance URL in email subject
        email_subject = f"{instance_prefix}{subject}"
        send_email(admin_email, email_subject, message, message_html)

    # Send Slack notification if webhook is configured
    slack_webhook = settings.slack_webhook_url
    if slack_webhook:
        try:
            # Include instance URL in Slack notification
            slack_text = f"*{instance_prefix}{subject}*\n{message}"
            slack_payload = {"text": slack_text}
            response = requests.post(slack_webhook, json=slack_payload, timeout=5)
            response.raise_for_status()
            logger.info("Slack notification sent successfully")
        except Exception as e:
            logger.error(f"Failed to send Slack notification: {type(e).__name__}")

    # Send Mattermost notification if webhook is configured
    mattermost_webhook = settings.mattermost_webhook_url
    if mattermost_webhook:
        try:
            # Include instance URL in Mattermost notification
            mattermost_text = f"**{instance_prefix}{subject}**\n{message}"
            mattermost_payload = {"text": mattermost_text}
            response = requests.post(
                mattermost_webhook, json=mattermost_payload, timeout=5
            )
            response.raise_for_status()
            logger.info("Mattermost notification sent successfully")
        except Exception as e:
            logger.error(f"Failed to send Mattermost notification: {type(e).__name__}")


def serialize_uuids(obj: Any) -> Any:
    """
    Recursively convert UUID objects to strings in a dictionary or list.
    This ensures UUIDs can be serialized to JSON for JSONB fields.
    """
    from uuid import UUID

    if isinstance(obj, UUID):
        return str(obj)
    elif isinstance(obj, dict):
        return {key: serialize_uuids(value) for key, value in obj.items()}
    elif isinstance(obj, list):
        return [serialize_uuids(item) for item in obj]
    elif isinstance(obj, tuple):
        return tuple(serialize_uuids(item) for item in obj)
    else:
        return obj


def _generate_webhook_embeddings(db: Session, request: dict[str, Any]) -> None:
    """Generate embeddings in the worker's clean, short-lived session."""
    crud_issue_embedding.create_embeddings(
        db, **request, release_connection_for_generation=True
    )


async def process_webhook_event(
    tracker_id: int,
    event_type: str,
    payload: dict[str, Any],
    embedding_requests: Optional[list[dict[str, Any]]] = None,
    _ack: Any = None,
    **kwargs: Any,
) -> None:
    """
    This task is triggered when a webhook event is received from a tracker.
    It uses the FlowTriggerService to check if any flows should be initiated.

    ``_ack`` is injected by the NATS worker (never published in the message)
    and is called once the flow-trigger stage has committed: everything the
    delivery had to durably produce exists in the database at that point, so
    the message must not be redelivered for the rest of the handler. Declared
    explicitly rather than left in ``**kwargs`` because ``kwargs`` is
    serialized into the event and persisted on the execution.
    """
    logger.info(f"Processing tracker event: {tracker_id} - {event_type}")
    logger.debug(f"Payload: {payload}")
    logger.debug(f"kwargs: {kwargs}")

    # The HTTP ingress only persists issue/comment changes and publishes this
    # task. Preserve embedding-before-flow ordering without keeping a webhook
    # request or a database connection waiting for its provider.
    for embedding_request in embedding_requests or []:
        try:
            await run_db_off_loop(
                lambda request=embedding_request: run_db_sync(
                    lambda db: _generate_webhook_embeddings(db, request)
                )
            )
        except Exception:
            # Webhook events have always continued to flow triggers after an
            # inline embedding failure. Keep that behavior in the worker.
            logger.error("Webhook embedding generation failed; forwarding event")

    db = next(get_db_session())
    try:
        tracker = crud_tracker.get(db, id=tracker_id)
        if not tracker:
            logger.error(f"Tracker {tracker_id} not found.")
            return

        from preloop.services.flow_trigger_service import FlowTriggerService
        from preloop.sync.event_normalizer import (
            normalize_event_type,
            extract_filter_fields,
        )

        # Normalize the event type from tracker-specific to standard format
        normalized_event_type = normalize_event_type(
            tracker.tracker_type, event_type, payload
        )

        # Extract filter fields for conditional triggering
        filter_fields = extract_filter_fields(tracker.tracker_type, event_type, payload)

        logger.info(
            f"Normalized event type: '{event_type}' -> '{normalized_event_type}'"
        )
        logger.debug(f"Extracted filter fields: {filter_fields}")

        # Serialize UUIDs in payload and kwargs to strings for JSON storage
        serialized_payload = serialize_uuids(payload)
        serialized_kwargs = serialize_uuids(kwargs)

        # Merge filter fields into payload for trigger_config matching
        # FlowTriggerService checks payload against trigger_config
        enriched_payload = {**serialized_payload, **filter_fields}

        event_data = {
            "source": tracker.tracker_type,  # Tracker type (github, gitlab, jira)
            "tracker_id": str(tracker.id),  # Tracker UUID for project lookup
            "type": normalized_event_type,
            "payload": enriched_payload,
            "account_id": str(tracker.account_id),
            **serialized_kwargs,
        }

        trigger_service = FlowTriggerService(db)
        await trigger_service.process_event(event_data)

        # Approval and merge times for the per-issue cost rollup. Best
        # effort and replay safe: the earliest timestamp per PR wins.
        from preloop.services.issue_cost_rollup import (
            record_pull_request_event_safely,
        )

        record_pull_request_event_safely(db, event_data)

        # Executions for this delivery are committed. Ack now so a drain,
        # crash, or ack_wait expiry later in this handler cannot replay a
        # delivery that already did its durable work. The delivery-key guard
        # in FlowTriggerService still makes a replay harmless.
        if _ack is not None:
            await _ack()
    finally:
        db.close()


async def run_scheduled_flow(
    flow_id: str, *, expected_code_revision: int | None = None
) -> None:
    """
    Handle one tick of a schedule (cron) flow trigger.

    Published by the scheduler service for flows with
    ``trigger_event_source == 'schedule'``. Delegates to
    ``FlowTriggerService.run_scheduled_tick`` which enforces the overlap
    (skip-if-previous-running) and pause-suppression policies.
    """
    logger.info("Processing scheduled tick for flow %s", flow_id)
    db = next(get_db_session())
    try:
        from preloop.services.flow_trigger_service import FlowTriggerService

        trigger_service = FlowTriggerService(db)
        outcome = await trigger_service.run_scheduled_tick(
            flow_id, expected_code_revision=expected_code_revision
        )
        logger.info("Scheduled tick for flow %s -> %s", flow_id, outcome)
    finally:
        db.close()


def reprice_gateway_usage_task(
    account_id: str,
    start: str,
    end: str,
    only_unpriced: bool = True,
    dry_run: bool = False,
    job_id: str | None = None,
) -> dict[str, object] | None:
    """Run durable repricing; retain legacy task payload compatibility.

    The NATS handler offloads this function and renews message progress.
    The DB lease fences duplicate deliveries and recovers crashed workers.
    Caught failures are terminal; a new submission retries partial repairs.
    """
    from dataclasses import asdict
    from time import monotonic

    from preloop.models.crud import crud_repricing_job
    from preloop.services.model_price_catalog import load_catalog
    from preloop.services.usage_repricing import reprice_gateway_usage

    db_generator = get_db_session()
    db = next(db_generator)
    attempt = None
    try:
        if job_id:
            crud_repricing_job.fail_exhausted(db, job_id=job_id, account_id=account_id)
            job = crud_repricing_job.claim(db, job_id=job_id, account_id=account_id)
            if job is None:
                existing = crud_repricing_job.get(db, id=job_id, account_id=account_id)
                if existing is None or existing.status in ("succeeded", "failed"):
                    return None
                # Do not ACK a live duplicate: if its owner subsequently dies,
                # the message must remain available for lease recovery.
                raise RuntimeError("Repricing job is already being processed")
            attempt = job.attempts
            request = job.request
            start, end = request["start_date"], request["end_date"]
            only_unpriced = request.get("only_unpriced", True)
            dry_run = request.get("dry_run", False)
        last_heartbeat = monotonic()

        def progress() -> None:
            nonlocal last_heartbeat
            if job_id and attempt is not None and monotonic() - last_heartbeat >= 60:
                if not crud_repricing_job.heartbeat(
                    db, job_id=job_id, account_id=account_id, attempt=attempt
                ):
                    raise RuntimeError("Repricing worker lease was superseded")
                last_heartbeat = monotonic()

        load_catalog()
        # Claim writes have committed; release subsequent read state before
        # native catalog preflight. Scalar job/request data above is retained.
        db.rollback()
        result = reprice_gateway_usage(
            db,
            account_id=account_id,
            start=datetime.fromisoformat(start),
            end=datetime.fromisoformat(end),
            only_unpriced=only_unpriced,
            dry_run=dry_run,
            progress=progress,
        )
        payload = asdict(result)
        if not dry_run and result.rows_updated:
            # Repriced rows change closed windows: expire cached cost reads.
            crud_account.bump_cost_revision(db, account_id=account_id, commit=True)
        if job_id and attempt is not None:
            if not crud_repricing_job.finish(
                db,
                job_id=job_id,
                account_id=account_id,
                attempt=attempt,
                result=payload,
            ):
                raise RuntimeError("Repricing worker lease was superseded")
        return payload
    except Exception:
        db.rollback()
        if job_id and attempt is not None:
            crud_repricing_job.finish(
                db,
                job_id=job_id,
                account_id=account_id,
                attempt=attempt,
                error="Repricing failed. Some usage may already have been repriced. Retry repricing.",
            )
        logger.error("Error repricing usage for account %s", account_id)
        raise
    finally:
        db.close()
        db_generator.close()


@tracked_plugin_task
def ingest_provider_billing(account_id: str | None = None) -> object | None:
    """Fetch provider billing/usage actuals for reconciliation.

    The implementation lives in the Enterprise billing plugin; this OSS shim
    resolves it through the plugin service registry and no-ops (with a warning
    and a health counter) when the plugin is not installed.
    """
    from preloop.plugins.base import get_plugin_manager

    service = get_plugin_manager().get_service("provider_billing_ingestion")
    if service is None:
        missing_service("ingest_provider_billing", "provider_billing_ingestion")
        return None
    db = next(get_db_session())
    try:
        return service.ingest(db, account_id=account_id)
    except Exception as e:
        logger.error("Provider billing ingestion failed: %s", type(e).__name__)
        return None
    finally:
        db.close()


async def ingest_copilot_usage(account_id: str | None = None) -> object | None:
    """Import GitHub Copilot seats, premium-request spend and usage metrics.

    Runs daily for every active Copilot connection (or one account when
    ``account_id`` is given, as the Cost page's "Sync now" does). Imported
    rows are never gateway usage. Failures are recorded on the connection and
    shown on the Cost page, so this only logs unexpected errors. The GitHub
    calls and database work run on a worker thread so a slow GitHub response
    never blocks the task loop.

    Args:
        account_id: Restrict the import to one account.

    Returns:
        Per-account sync summaries, or None on an unexpected failure.
    """
    from preloop.config import settings
    from preloop.services.copilot_usage_import import (
        ingest_copilot_usage as run_copilot_import,
    )

    if account_id is None and not settings.copilot_usage_sync_enabled:
        # A scheduled run queued before the setting was turned off. A manual
        # "Sync now" (with an account id) still runs.
        return None

    def run() -> object:
        db = next(get_db_session())
        try:
            return run_copilot_import(db, account_id=account_id)
        finally:
            db.close()

    try:
        return await run_db_off_loop(run)
    except Exception as e:
        logger.error("Copilot usage import failed: %s", type(e).__name__)
        return None


async def ingest_anthropic_usage(account_id: str | None = None) -> object | None:
    """Import Claude Code Analytics from the Anthropic Admin API (#1413).

    Runs daily for every active Anthropic connection (or one account when
    ``account_id`` is given, as the Cost page's "Sync now" does) and no-ops
    without a connection. Imported rows are never gateway usage. Failures
    are recorded on the connection, so this only logs unexpected errors.

    Args:
        account_id: Restrict the import to one account.

    Returns:
        Per-account sync summaries, or None on an unexpected failure.
    """
    from preloop.config import settings
    from preloop.services.anthropic_usage_import import (
        ingest_anthropic_usage as run_anthropic_import,
    )

    if account_id is None and not settings.anthropic_usage_sync_enabled:
        return None

    def run() -> object:
        db = next(get_db_session())
        try:
            return run_anthropic_import(db, account_id=account_id)
        finally:
            db.close()

    try:
        return await run_db_off_loop(run)
    except Exception as e:
        logger.error("Anthropic usage import failed: %s", type(e).__name__)
        return None


async def refresh_public_issues() -> int | None:
    """Refresh the local copy of the public issue titles, where it is kept.

    The switch is checked again here, so a queued task after it was turned
    off makes no request.
    """
    from preloop.services.public_issues import refresh

    return await refresh()


async def sync_model_catalog(account_id: str | None = None) -> dict[str, int] | None:
    """Scheduled model-catalog sync: pull newly released provider models.

    Runs the same sync logic as POST /api/v1/ai-models/sync for every account
    (or one account when ``account_id`` is given), attributed to the
    ``model-catalog-sync`` system actor. Principal-bound subscription-OAuth
    credentials are hard-excluded, identically to the manual sync.

    Guarded by ``model_catalog_sync_scheduled_enabled`` (default off) on the
    worker side too, so a stale queued task after the setting is turned off
    still no-ops.
    """
    from preloop.config import settings
    from preloop.services.ai_model_catalog_sync import (
        CatalogSyncActor,
        sync_account_model_catalog,
        sync_all_account_model_catalogs,
    )

    if not getattr(settings, "model_catalog_sync_scheduled_enabled", False):
        logger.debug("Scheduled model catalog sync is disabled; skipping")
        return None
    db = next(get_db_session())
    try:
        if account_id:
            summary = await sync_account_model_catalog(
                db, actor=CatalogSyncActor.system(account_id)
            )
            total = sum(len(result.added) for result in summary.providers)
            return {account_id: total} if total else {}
        return await sync_all_account_model_catalogs(db)
    except Exception as e:
        logger.error("Scheduled model catalog sync failed: %s", type(e).__name__)
        return None
    finally:
        db.close()


async def cleanup_flow_workspaces() -> dict[str, int] | None:
    """Retention pass over workspace snapshots.

    Deletes snapshots older than ``WORKSPACE_SNAPSHOT_TTL_HOURS``. Scheduled
    hourly; safe to run anywhere. The matching Docker volumes are removed by the
    worker that has the Docker socket, see ``sweep_docker_agents``.
    """
    from preloop.services.workspace_snapshot_cleanup import (
        cleanup_workspace_artifacts,
    )

    db = next(get_db_session())
    try:
        return await cleanup_workspace_artifacts(db)
    except Exception as e:
        logger.error("Workspace retention pass failed: %s", type(e).__name__)
        return None
    finally:
        db.close()


async def maintain_gateway_activity() -> dict[str, Any] | None:
    """Hourly bounded pass over stored model gateway call rows.

    Compacts rows stored before slim storage and, when
    ``GATEWAY_ACTIVITY_BODY_RETENTION_ENABLED`` is set, strips message content
    older than each account's plan history window. Batched and resumable; a
    backlog drains across passes.
    """
    from preloop.services.gateway_activity_maintenance import (
        run_gateway_activity_maintenance,
    )

    db = next(get_db_session())
    try:
        # Batches commit and wait on Postgres; keep them off the worker loop
        # so acks and other tasks are not held up for the whole pass.
        return await run_db_off_loop(lambda: run_gateway_activity_maintenance(db))
    except Exception as e:
        logger.error("Gateway activity maintenance failed: %s", type(e).__name__)
        return None
    finally:
        db.close()


@tracked_plugin_task
def send_optimization_digest(account_id: str | None = None) -> object | None:
    """Build and email the weekly cost optimization & savings digest.

    The implementation lives in the Enterprise billing plugin; this OSS shim
    resolves it through the plugin service registry and no-ops (with a warning
    and a health counter) when the plugin is not installed.
    """
    from preloop.plugins.base import get_plugin_manager

    service = get_plugin_manager().get_service("optimization_digest")
    if service is None:
        missing_service("send_optimization_digest", "optimization_digest")
        return None
    db = next(get_db_session())
    try:
        return service(db, account_id=account_id)
    except Exception as e:
        logger.error("Optimization digest failed: %s", type(e).__name__)
        return None
    finally:
        db.close()


@tracked_plugin_task
def reconcile_stripe_subscriptions(account_id: str | None = None) -> object | None:
    """Refresh Stripe-linked subscriptions so a missed webhook self-heals.

    The implementation lives in the Enterprise billing plugin; this OSS shim
    resolves it through the plugin service registry and no-ops (with a warning
    and a health counter) when the plugin is not installed. The plugin side additionally
    no-ops when no Stripe key is configured, which is the normal self-hosted
    case. Provider access is read-only.
    """
    from preloop.plugins.base import get_plugin_manager

    service = get_plugin_manager().get_service("subscription_sync")
    if service is None:
        missing_service("reconcile_stripe_subscriptions", "subscription_sync")
        return None
    db = next(get_db_session())
    try:
        return service(db, account_id=account_id)
    except Exception as e:
        logger.error("Subscription reconciliation failed: %s", type(e).__name__)
        return None
    finally:
        db.close()


def evaluate_spend_outliers() -> dict[str, int] | None:
    """Daily spend outlier pass (#960): yesterday's spend and model mix.

    Runs once a day after the UTC day closes, ahead of the Monday digest, and
    also re-checks sessions active in the last day. Findings are recorded once
    per fingerprint, so a repeated run on the same day adds nothing.

    The mapped Copilot premium-request source (#1061) is registered here,
    before the pass, so a fresh worker evaluates imported spend without any
    HTTP router being imported or a manual sync having run. Registration is
    idempotent, so repeating it on every run is harmless. With it registered
    the pass also replays the recent days of accounts with an active Copilot
    import, which is how a day imported three days late still gets judged.
    """
    from preloop.services.copilot_spend_source import register_copilot_spend_source
    from preloop.services.spend_outliers import run_daily_pass

    register_copilot_spend_source()
    db = next(get_db_session())
    try:
        return run_daily_pass(db)
    except Exception as e:
        logger.error("Spend outlier daily pass failed: %s", type(e).__name__)
        return None
    finally:
        db.close()


def _run_governance_handler(service_name: str) -> object | None:
    """Call a registered governance handler, or no-op when none is installed."""
    from preloop.plugins.base import get_plugin_manager

    service = get_plugin_manager().get_service(service_name)
    if service is None:
        missing_service(service_name, service_name)
        return None
    db = next(get_db_session())
    try:
        result: object | None = service(db)
        return result
    except Exception as e:
        logger.error("%s failed: %s", service_name, type(e).__name__)
        return None
    finally:
        db.close()


@tracked_plugin_task
def governance_session_digest_sweep() -> object | None:
    """Hourly sweep that summarises closed or idle session segments.

    The implementation lives in the Enterprise plugin. This shim calls the
    ``governance_session_digest_sweep`` service and no-ops when that handler
    is not registered.
    """
    return _run_governance_handler("governance_session_digest_sweep")


@tracked_plugin_task
def governance_weekly_review() -> object | None:
    """Monday review of the week's session segments against account policy.

    The implementation lives in the Enterprise plugin. This shim calls the
    ``governance_weekly_review`` service and no-ops when that handler is not
    registered.
    """
    return _run_governance_handler("governance_weekly_review")


def evaluate_spend_outlier_sessions() -> dict[str, int] | None:
    """Periodic session cost check (#960) for accounts with a threshold set.

    Only sessions with gateway activity in the last two hours are summed, so
    the check does not run on every request and does not rescan history.
    """
    from preloop.services.spend_outliers import run_session_pass

    db = next(get_db_session())
    try:
        return run_session_pass(db)
    except Exception as e:
        logger.error("Spend outlier session check failed: %s", type(e).__name__)
        return None
    finally:
        db.close()


def _record_webhooks_left(
    db: Session, tracker: models.Tracker, left: list[models.Webhook]
) -> None:
    """Say in the audit log which provider webhooks a person has to delete.

    Args:
        db: Database session.
        tracker: The disconnected tracker.
        left: Webhooks that Preloop could not remove at the provider.
    """
    crud_audit_log.log_action(
        db,
        account_id=tracker.account_id,
        action="configuration_change",
        resource_type="configuration",
        resource_id="tracker",
        status="failure",
        details={
            "config_type": "tracker",
            "action": "webhooks_left_at_provider",
            "new_value": {
                "id": str(tracker.id),
                "name": tracker.name,
                "tracker_type": tracker.tracker_type,
                "webhooks": [
                    {
                        "id": webhook.external_id,
                        "project": webhook.project.name if webhook.project else None,
                    }
                    for webhook in left
                ],
            },
        },
    )


async def _delete_provider_webhooks(
    db: Session, tracker: models.Tracker, webhooks: list[models.Webhook]
) -> list[models.Webhook]:
    """Delete a disconnected tracker's webhooks at its provider.

    Args:
        db: Database session.
        tracker: The disconnected tracker.
        webhooks: Stored webhooks owned by it alone.

    Returns:
        The webhooks that are still registered there.
    """
    from preloop.services.managed_credentials import tracker_credential_source
    from preloop.sync.trackers import create_tracker_client

    managed_jira = (
        str(tracker.tracker_type).lower() == "jira"
        and str(tracker.auth_type or "").lower() == "managed_oauth"
    )
    try:
        client = await create_tracker_client(
            tracker_type=tracker.tracker_type,
            tracker_id=str(tracker.id),
            api_key=tracker.resolved_api_key,
            connection_details={
                "url": tracker.url,
                **(tracker.connection_details or {}),
                **(
                    {"auth_type": tracker.auth_type}
                    if tracker.tracker_type == "bitbucket" or managed_jira
                    else {}
                ),
            },
            credential_source=tracker_credential_source(tracker),
        )
    except Exception as e:
        logger.error(
            "Failed to create tracker client for webhook cleanup: %s",
            type(e).__name__,
        )
        return webhooks

    if managed_jira:
        try:
            await client.delete_dynamic_webhooks(
                sorted({w.external_id for w in webhooks if w.external_id})
            )
        except Exception as e:  # noqa: BLE001 - they expire in 30 days
            logger.warning(
                "Could not delete Jira dynamic webhooks for tracker %s "
                "(%s); they expire within 30 days without refresh.",
                tracker.id,
                type(e).__name__,
            )
            return webhooks
        return []

    left = []
    for webhook in webhooks:
        try:
            # The provider clients address a hook through its repository.
            removed = client.unregister_webhook(db=db, webhook=webhook)
            if inspect.isawaitable(removed):
                removed = await removed
        except Exception as e:
            logger.error(
                "Failed to delete a webhook of tracker %s: %s",
                tracker.id,
                type(e).__name__,
            )
            removed = False
        if not removed:
            left.append(webhook)
    return left


async def cleanup_tracker_webhooks(tracker_id: str) -> None:
    """Remove a disconnected tracker's webhooks, at the provider and here.

    A webhook that stays at the provider is recorded in the audit log, because
    only a person with access there can still delete it.

    Args:
        tracker_id: The ID of the deleted tracker
    """
    logger.info(f"Starting webhook cleanup for tracker {tracker_id}")

    db = next(get_db_session())
    try:
        # Get the deleted tracker (include deleted ones)
        tracker = crud_tracker.get_by_id(db, id=tracker_id)
        if not tracker:
            logger.error(f"Tracker {tracker_id} not found for webhook cleanup")
            return

        # The CRUD query handles organization-only, project-only and empty
        # scopes, and excludes associations owned by any other tracker.
        webhooks = crud_webhook.get_for_tracker(db, tracker_id=tracker_id)
        logger.info(
            "Cleaning up webhooks: tracker_id=%s type=%s count=%s",
            tracker.id,
            tracker.tracker_type,
            len(webhooks),
        )
        # Unregistering also deletes the record, so keep the ids.
        records = [webhook.id for webhook in webhooks]
        owned = [
            webhook
            for webhook in webhooks
            if webhook.external_id
            and not crud_webhook.is_shared(db, webhook=webhook, removing=records)
        ]
        left = await _delete_provider_webhooks(db, tracker, owned) if owned else []
        if left:
            _record_webhooks_left(db, tracker, left)

        for record_id in records:
            if crud_webhook.get(db, id=record_id) is None:
                continue
            if not crud_webhook.remove_for_tracker(
                db, id=str(record_id), tracker_id=tracker_id
            ):
                logger.warning(
                    "Webhook %s no longer belongs to tracker %s; left in place",
                    record_id,
                    tracker_id,
                )
        db.commit()
        logger.info(
            "Webhook cleanup completed for tracker %s: %s of %s left at the provider",
            tracker_id,
            len(left),
            len(owned),
        )

    except Exception as e:
        db.rollback()
        logger.error(
            f"Error during webhook cleanup for tracker {tracker_id}: {type(e).__name__}"
        )
    finally:
        db.close()


# Tasks that ack JetStream after a successful DB claim, then run for a long time.
ACK_AFTER_CLAIM_TASKS = frozenset({"execute_flow", "resume_flow_execution"})

# Tasks that receive an ``_ack`` callable and ack once their database writes
# are committed, instead of when the handler returns. Without this a webhook
# handler that is cancelled after committing an execution naks the message,
# and the redelivery repeats work that already happened.
ACK_AFTER_COMMIT_TASKS = frozenset({"process_webhook_event"})


async def execute_flow(
    execution_id: str,
    *,
    _ack: Any = None,
    _nak: Any = None,
) -> dict[str, Any] | None:
    """Claim and run a flow execution on a sync worker."""
    from preloop.services.flow_execution_runner import claim_and_run_execution

    logger.info("execute_flow task started for execution %s", execution_id)
    return await claim_and_run_execution(execution_id, resume=False, ack=_ack, nak=_nak)


async def resume_flow_execution(
    execution_id: str,
    *,
    _ack: Any = None,
    _nak: Any = None,
) -> dict[str, Any] | None:
    """Claim and resume monitoring for an orphaned/stale flow execution."""
    from preloop.services.flow_execution_runner import claim_and_run_execution

    logger.info("resume_flow_execution task started for execution %s", execution_id)
    return await claim_and_run_execution(execution_id, resume=True, ack=_ack, nak=_nak)


async def reconcile_flow_feedback() -> int:
    """Advance durable PR subscriptions without keeping runners idle."""
    from preloop.services.flow_feedback import run_feedback_tick

    db = next(get_db_session())
    try:
        return await run_feedback_tick(db)
    finally:
        db.close()


async def refresh_pull_request_records() -> dict[str, int]:
    """Match pushed branches, then refresh a bounded batch of pull requests."""
    from preloop.services.pull_request_refresh import refresh_pull_requests
    from preloop.services.pushed_branches import match_pushed_branches

    db = next(get_db_session())
    try:
        try:
            await match_pushed_branches(db)
        except Exception as error:  # noqa: BLE001 - the refresh still runs
            db.rollback()
            logger.warning("Matching pushed branches failed: %s", type(error).__name__)
        return await refresh_pull_requests(db)
    finally:
        db.close()


async def run_data_backfills() -> list[dict[str, object]]:
    """Advance pending post-deploy data backfills in bounded batches.

    Migrations register backfills instead of running them inside the
    pre-upgrade hook; this task does the work after the deploy. Each batch
    commits on its own, so an interrupted pass resumes where it stopped. The
    pass runs off the event loop and its time budget stays well inside the
    worker's three-minute ack wait.
    """
    from preloop.models.backfills import run_pending_backfills

    db = next(get_db_session())
    try:
        results = await run_db_off_loop(lambda: run_pending_backfills(db))
        failed = [result.name for result in results if result.errors]
        if failed:
            raise RuntimeError(f"Data backfills failed: {', '.join(failed)}")
        return [
            {
                "name": result.name,
                "batches": result.batches,
                "ready": result.ready,
                "errors": result.errors,
            }
            for result in results
        ]
    finally:
        db.close()


async def expire_stale_approvals() -> int:
    """Settle pending approval requests whose deadline has passed.

    The list can already present the default expiry without writing it.
    Requests that can approve on timeout use the approval decision service.
    Calls whose session ended are closed too: nobody can use a decision on them.

    Returns:
        The number of requests settled by this pass.
    """
    from preloop.models.crud import crud_approval_request

    def _sweep() -> int:
        """Run the synchronous sweep with its own session."""
        db = next(get_db_session())
        try:
            from datetime import UTC, datetime
            from time import time

            from preloop.models.crud import placeholders
            from preloop.services.policy_proposal_delivery import sweep

            expired = crud_approval_request.expire_stale_pending(db)
            placeholders.purge(db, now=time())
            try:
                sweep(db, datetime.now(UTC))
            except Exception as error:
                db.rollback()
                logger.error(
                    "Could not reconcile proposal notifications (%s)",
                    type(error).__name__,
                )
            return expired
        finally:
            db.close()

    # The sweep is blocking database work; keep it off the worker event loop.
    expired = await asyncio.to_thread(_sweep)
    from preloop.services.session_end_approvals import close_left_approvals

    return (
        expired + await resolve_due_timeout_approvals() + await close_left_approvals()
    )


async def resolve_due_timeout_approvals() -> int:
    """Settle overdue opt-in requests through the regular decision service."""
    from datetime import datetime

    from preloop.config import settings
    from preloop.models.crud import crud_approval_request
    from preloop.models.db.session import get_async_db_session
    from preloop.services.approval_service import ApprovalService

    async with get_async_db_session() as db:
        request_ids = await db.run_sync(
            lambda session: crud_approval_request.due_timeout_approvals(
                session, now=datetime.utcnow()
            )
        )
    resolved = 0
    for request_id in request_ids:
        async with get_async_db_session() as db:
            service = ApprovalService(db, settings.preloop_url)
            request = await service.get_approval_request_for_update(request_id)
            if request is not None and request.status == "pending":
                if await service.expire_if_overdue(request) is not None:
                    resolved += 1
    return resolved


async def deactivate_ended_run_keys() -> dict[str, Any]:
    """Hourly credential and account hygiene.

    Deactivates API keys of flow executions and runtime sessions that ended,
    then runs the unverified sign-up cleanup
    (``preloop.services.unverified_signup_cleanup``; dry run unless
    ``UNVERIFIED_SIGNUP_CLEANUP=apply``). A failure of the second pass is
    logged and does not undo the first.

    Returns:
        Counts from ``preloop.services.run_key_maintenance``, with the sign-up
        cleanup counts under ``unverified_signups``.
    """
    from preloop.services.run_key_maintenance import (
        deactivate_ended_run_keys as _deactivate,
    )
    from preloop.services.unverified_signup_cleanup import (
        cleanup_unverified_signups,
    )

    def _sweep() -> dict[str, Any]:
        """Run one bounded pass with its own session."""
        db = next(get_db_session())
        try:
            result = _deactivate(db, dry_run=False).as_dict()
            try:
                result["unverified_signups"] = cleanup_unverified_signups(db).as_dict()
            except Exception as error:
                db.rollback()
                logger.error(
                    "Unverified sign-up cleanup failed: %s", type(error).__name__
                )
            return result
        finally:
            db.close()

    return await asyncio.to_thread(_sweep)


async def recover_usage_receipts() -> int:
    """Finish recent gateway probes even if the API restarted after validation."""
    from preloop.models.db.session import get_session_factory

    def recover() -> int:
        with get_session_factory()() as db:
            return recover_usage_receipts_once(db)

    return await run_db_off_loop(recover)


def recover_usage_receipts_once(db: Session) -> int:
    """Recheck only accounting. The locked confirmation guards concurrent workers."""
    from preloop.api.endpoints.account import _emit_agent_onboarded
    from preloop.models.crud import crud_managed_agent_enrollment as enrollments

    confirmed = 0
    for batch in enrollments.pending_receipts(db):
        for row in batch:
            receipt = enrollments.receipt_fields(
                row.validation_result, "usage_receipt_marker"
            )
            if receipt is None or row.last_validated_at is None:
                continue
            marker, alias, principal = receipt
            matched = enrollments.confirm_pending_receipt(
                db,
                account_id=str(row.account_id),
                agent_id=str(row.managed_agent_id),
                enrollment_id=str(row.id),
                checked_at=row.last_validated_at,
                marker=marker,
                alias=alias,
                principal=principal,
            )
            if matched is not None:
                _emit_agent_onboarded(
                    db,
                    account_id=str(row.account_id),
                    enrollment=matched,
                    actor_user_id=None,
                )
                confirmed += 1
        db.commit()
    return confirmed


async def expire_pending_enrollments() -> int:
    """Expire manual-mode enrollments nobody resumed.

    An onboarding that could not write the local agent config leaves a
    ``pending_local_config`` enrollment. Past
    ``PRELOOP_PENDING_ENROLLMENT_TTL_HOURS`` it is marked ``expired`` and the
    credential, models and agent that onboarding created are removed
    (``preloop.services.managed_agent_onboarding_cleanup``).

    Returns:
        The number of enrollments expired by this pass.
    """
    from preloop.services import managed_agent_onboarding_cleanup

    def _sweep() -> int:
        """Run one bounded pass with its own session."""
        db = next(get_db_session())
        try:
            return managed_agent_onboarding_cleanup.run_pending_enrollment_expiry_once(
                db
            )
        finally:
            db.close()

    return await asyncio.to_thread(_sweep)


async def prune_api_traffic() -> dict[str, int]:
    """Delete REST traffic rows past their retention.

    Returns:
        Rows deleted per table.
    """
    from preloop.services.api_traffic_retention import prune_api_traffic as _prune

    def _sweep() -> dict[str, int]:
        """Run one bounded pass with its own session."""
        db = next(get_db_session())
        try:
            return _prune(db)
        finally:
            db.close()

    return await asyncio.to_thread(_sweep)


async def sweep_classifier_verdicts() -> dict[str, int]:
    """Delete expired classifier verdicts and per-session segment state.

    Daily. Cached verdicts live 7 days from their last use (#2760 section 3).

    Returns:
        Rows deleted per table.
    """
    from preloop.models.crud import (
        crud_classifier_segment_state,
        crud_classifier_verdict,
    )

    def _sweep() -> dict[str, int]:
        db = next(get_db_session())
        try:
            return {
                "classifier_verdict": crud_classifier_verdict.delete_expired(db),
                "classifier_segment_state": (
                    crud_classifier_segment_state.delete_expired(db)
                ),
            }
        finally:
            db.close()

    return await asyncio.to_thread(_sweep)


async def keep_classifier_models_warm() -> dict[str, int]:
    """Ping local classifier models so they stay loaded (#2779).

    Every ``CLASSIFIER_KEEP_WARM_INTERVAL_SECONDS``. One-token generation per
    model, at most one in flight per model; see
    :mod:`preloop.services.classifier_detector.keep_warm`.

    Returns:
        Counts of targets, pings and skips.
    """
    from preloop.services.classifier_detector.keep_warm import run_keep_warm

    def _run() -> dict[str, int]:
        db = next(get_db_session())
        try:
            return run_keep_warm(db).as_dict()
        finally:
            db.close()

    return await asyncio.to_thread(_run)


async def reconcile_security_maintenance() -> dict[str, object]:
    """Retry pending maintenance dispatch and approval expiry."""
    from preloop.services.security_maintenance_runtime import (
        sweep_security_maintenance,
    )

    db = next(get_db_session())
    try:
        return await sweep_security_maintenance(db)
    finally:
        db.close()


async def reconcile_azure_review_requests() -> int:
    """Discover explicit Azure requests and dispatch coalesced follow-ups."""
    from preloop.services.azure_review_requests import run_review_request_tick

    db = next(get_db_session())
    try:
        return await run_review_request_tick(db)
    finally:
        db.close()
