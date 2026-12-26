"""AgentExecutor that leases work to a self-hosted CLI runner."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud import (
    crud_audit_log,
    crud_flow,
    crud_flow_execution,
    crud_flow_execution_log,
)
from preloop.models.crud.flow_runner import crud_flow_runner
from preloop.models.db.session import release_transaction
from preloop.utils.approval_closure import (
    DISMISSED,
    DISMISSED_RUN_MESSAGE,
    STOP_SOURCE_DISMISSED,
)
from preloop.services.runner_service import (
    DEFAULT_QUEUE_TIMEOUT,
    HOST_EXEC_LEASE_KEY,
    harness_entry_billing,
    lease_job,
    mark_queued_or_fail,
    runner_away_reason,
    runner_blocked_notice,
    runner_harness_entry,
    runner_wait_notice,
    unwrap_agent_config,
    workspace_owner_runner_id,
)

from preloop.services.host_exec import (
    BILLING_MODE_SEAT,
    HARNESS_FALLBACK_FAIL,
    HARNESS_GENERATED_PROFILES,
    HOST_EXEC_AGENT_TYPE,
    HOST_EXEC_NETWORK_LEASE_KEY,
    HOST_EXEC_WORKSPACE_KEY,
    ISOLATED_PUBLICATION_UNAVAILABLE,
    OFFLINE_POLICY_MILESTONE,
    OFFLINE_POLICY_REROUTE,
    ROUTING_RUNNER_ASLEEP,
    harness_fallback_mode,
    offline_policy_mode,
    harness_pinned_runner_id,
    harness_queue_timeout_seconds,
    host_exec_harness_selector,
    host_exec_profile_name,
    host_exec_model_identifier,
    host_exec_requires_network,
    host_exec_unavailable_reason,
    host_exec_workspace,
    is_host_exec_agent_type,
)
from preloop.services.host_exec_publication import (
    HOST_PUBLICATION_LEASE_KEY,
    host_publication_requested,
)

from .base import AgentExecutionResult, AgentExecutor, AgentStatus
from .images import agent_config_has_image, default_agent_image
from .runner_launch import (
    LAUNCH_VERSION,
    flow_launch_fingerprint,
    prepare_runner_delivery,
)

logger = logging.getLogger(__name__)

#: Statuses a run has when it was ended before its runner reported exit.
_STOPPED_STATUSES = frozenset(
    {"FAILED", "STOPPED", "TIMEOUT", "TIMED_OUT", "ABORTED", "CANCELLED", "CANCELED"}
)
#: How long finalization waits for the runner's report of a stopped run.
STOPPED_REPORT_POLL_SECONDS = 1.0
STOPPED_REPORT_WAIT_ATTEMPTS = 45


class OfflinePolicyError(ValueError):
    """``offline_policy`` failed the run: its pinned runner is away (#1508)."""


def _clone_mapping(git_clone_config: Any) -> Optional[Mapping[str, Any]]:
    if hasattr(git_clone_config, "model_dump"):
        git_clone_config = git_clone_config.model_dump()
    return git_clone_config if isinstance(git_clone_config, Mapping) else None


def _config_without_publication_mode(git_clone_config: Any) -> Any:
    """Return checkout config with publication mode removed.

    The host lease rejects isolated mode after the snapshot lookup so a
    missing snapshot keeps its existing error. Other host-exec checks still
    see ``create_pull_request`` and remote setup fields.
    """
    if isinstance(git_clone_config, Mapping):
        return {
            key: value
            for key, value in git_clone_config.items()
            if key != "publication_mode"
        }
    if hasattr(git_clone_config, "model_dump"):
        dumped = git_clone_config.model_dump()
        if isinstance(dumped, Mapping):
            return {
                key: value for key, value in dumped.items() if key != "publication_mode"
            }
    return git_clone_config


class RemoteRunnerExecutor(AgentExecutor):
    """Does not start a hosted container. Jobs wait for a matching runner."""

    # Runner WebSocket handlers already persist and publish log lines.
    streams_logs_externally = True
    #: The runner sends the agent's result when its process exits, so a run the
    #: controller stops must be marked first and read afterwards.
    reports_result_on_exit = True

    def __init__(
        self,
        agent_type: str,
        config: Dict[str, Any],
        *,
        db: Session,
        pool: str,
        account_id: UUID,
        flow: Any = None,
        execution: Any = None,
    ):
        super().__init__(agent_type, config)
        self.db = db
        self.pool = pool
        self.account_id = account_id
        self.flow = flow
        self.execution = execution

    async def _owner_consent_outcome(
        self, outcome: Dict[str, Any], execution_id: UUID
    ) -> None:
        """Notify the selected owner and stop work after a negative decision."""
        consent = outcome.get("owner_consent")
        if consent is not None and consent.created:
            from preloop.services.owner_consent import notify_owner_consent

            try:
                await asyncio.wait_for(
                    notify_owner_consent(consent.approval_id), timeout=25
                )
            except Exception:
                # The durable outbox retries delivery. A notification failure
                # cannot discard the queued execution or its approval request.
                logger.warning(
                    "Runner owner notification deferred for approval %s",
                    consent.approval_id,
                )
        status = outcome.get("consent_status")
        if status in {"declined", "expired", "cancelled", "consumed"}:
            raise ValueError(
                "The runner owner declined this run, or the approval request timed out."
            )
        if status == "pending":
            execution = crud_flow_execution.get(self.db, id=execution_id)
            if execution is not None:
                from preloop.models.schemas.flow_execution import FlowExecutionUpdate

                crud_flow_execution.update(
                    self.db,
                    db_obj=execution,
                    obj_in=FlowExecutionUpdate(
                        error_message="Waiting for runner owner"
                    ),
                )

    async def start(self, execution_context: Dict[str, Any]) -> str:
        execution_id = UUID(str(execution_context["execution_id"]))
        payload = self._lease_payload(
            execution_id=execution_id,
            flow_id=execution_context.get("flow_id"),
            prompt=execution_context.get("prompt"),
            execution_context=execution_context,
        )
        owner_id = workspace_owner_runner_id(self.db, payload=payload)
        outcome: Dict[str, Any] = {}
        runner = lease_job(
            self.db,
            account_id=self.account_id,
            pool=self.pool,
            execution_id=execution_id,
            payload=payload,
            selected_flow=self.flow,
            required_runner_id=owner_id or self._harness_pin(payload),
            outcome=outcome,
        )
        await self._owner_consent_outcome(outcome, execution_id)
        execution = crud_flow_execution.get(self.db, id=execution_id)
        if runner is None and execution is not None:
            # Fails at once (offline_policy fail) or leases elsewhere
            # (reroute) when the pinned runner is asleep or offline.
            runner = await self._apply_offline_policy(
                execution, payload, outcome, owner_id=owner_id
            )
        if runner:
            if execution:
                if payload.get("_publication"):
                    execution.error_message = None
                _record_lease_routing(execution, payload, outcome, leased=True)
                execution.runner_id = runner.id
                execution.agent_session_reference = f"runner:{runner.id}:{execution_id}"
                self.db.add(execution)
                self.db.commit()
            summary = payload_for_log(payload)
            logger.info(
                "Leased execution %s to runner %s (pool %s) agent_type=%s",
                execution_id,
                runner.id,
                self.pool,
                summary.get("agent_type"),
            )
            launch_context = dict(execution_context)
            launch_context.update(
                {key: payload[key] for key in ("agent_type", "agent_config")}
            )
            payload = await prepare_runner_delivery(self.db, payload, launch_context)
            await _push_job(runner.id, payload)
            return f"runner:{runner.id}:{execution_id}"

        if execution:
            from preloop.models.schemas.flow_execution import FlowExecutionUpdate

            _record_lease_routing(execution, payload, outcome, leased=False)
            if (
                payload.get(HOST_EXEC_LEASE_KEY)
                and outcome.get("consent_status") != "pending"
                and outcome.get("routing_reason")
                and harness_fallback_mode(self._flow_agent_config())
                == HARNESS_FALLBACK_FAIL
            ):
                # harness_fallback=fail: no wait, the named reason is the
                # failure.
                self.db.add(execution)
                self.db.commit()
                raise ValueError(
                    "No runner can take this run on harness "
                    f"{payload[HOST_EXEC_LEASE_KEY]['harness']}: "
                    f"{outcome['routing_reason']}"
                )
            if outcome.get("consent_status") == "pending":
                execution.error_message = "Waiting for runner owner"
            elif payload.get("_publication"):
                crud_flow_execution.update(
                    self.db,
                    db_obj=execution,
                    obj_in=FlowExecutionUpdate(
                        error_message="Waiting for a private Docker runner with publication protocol v1 and a configured ready helper image"
                    ),
                )
            elif owner_id is not None:
                # The wait has a named cause. Without it the console shows a
                # generic queue while the one machine that can finish this
                # work is offline.
                crud_flow_execution.update(
                    self.db,
                    db_obj=execution,
                    obj_in=FlowExecutionUpdate(
                        error_message=runner_wait_notice(
                            crud_flow_runner.get_fresh(self.db, runner_id=owner_id),
                            payload.get("resume_from") or execution_id,
                        )
                    ),
                )
            execution.agent_session_reference = (
                f"runner:queued:{self.pool}:{execution_id}"
            )
            self.db.add(execution)
            self.db.commit()
        logger.info(
            "No online runner for pool %s (owner=%s); queued execution %s",
            self.pool,
            owner_id,
            execution_id,
        )
        return f"runner:queued:{self.pool}:{execution_id}"

    async def get_status(self, session_reference: str) -> AgentStatus:
        execution_id = _execution_id_from_ref(session_reference)
        execution = crud_flow_execution.get(self.db, id=execution_id, refresh=True)
        stop_request = crud_flow_execution.get_stop_request(
            self.db, execution_id=execution_id
        )
        if stop_request:
            # Only completion from the owning runner (or pre-lease cancellation)
            # confirms termination; server-side status changes are not evidence.
            return (
                AgentStatus.STOPPED
                if stop_request["confirmed_at"]
                else AgentStatus.RUNNING
            )
        if execution and _map_status(execution.status) in (
            AgentStatus.SUCCEEDED,
            AgentStatus.FAILED,
            AgentStatus.STOPPED,
        ):
            return _map_status(execution.status)
        if session_reference.startswith("runner:queued:"):
            execution = execution or self.execution
            assigned_reference = getattr(execution, "agent_session_reference", None)
            if (
                isinstance(assigned_reference, str)
                and assigned_reference.startswith("runner:")
                and not assigned_reference.startswith("runner:queued:")
                and _execution_id_from_ref(assigned_reference) == execution_id
            ):
                return await self.get_status(assigned_reference)
            # Decisions belong to the durable request, including when its
            # runner has disconnected. Candidate discovery only sees online
            # runners and cannot expire an offline owner's request.
            from preloop.models.crud.owner_consent import poll_runner_execution

            consent_status = poll_runner_execution(
                self.db, account_id=self.account_id, execution_id=execution_id
            )
            if consent_status == DISMISSED:
                # The dismissal ends the run itself; this closes what it missed.
                crud_flow_execution.mark_stopped(
                    self.db,
                    execution_id=execution_id,
                    error_message=DISMISSED_RUN_MESSAGE,
                    stop_reason=DISMISSED_RUN_MESSAGE,
                    stop_source=STOP_SOURCE_DISMISSED,
                    confirmed=True,
                )
                return AgentStatus.STOPPED
            if consent_status in {"declined", "expired", "cancelled", "consumed"}:
                if execution is not None:
                    self._fail_owner_consent(execution)
                return AgentStatus.FAILED
            if consent_status == "pending":
                if execution is not None:
                    from preloop.models.schemas.flow_execution import (
                        FlowExecutionUpdate,
                    )

                    crud_flow_execution.update(
                        self.db,
                        db_obj=execution,
                        obj_in=FlowExecutionUpdate(
                            error_message="Waiting for runner owner"
                        ),
                    )
                return AgentStatus.PENDING
            if (
                execution is not None
                and execution.error_message == "Waiting for runner owner"
            ):
                # A decision or removed request must not disable the ordinary
                # runner queue deadline forever.
                from preloop.models.schemas.flow_execution import FlowExecutionUpdate

                crud_flow_execution.update(
                    self.db,
                    db_obj=execution,
                    obj_in=FlowExecutionUpdate(error_message=None),
                )
            started = (
                execution.start_time
                if execution and execution.start_time
                else datetime.now(timezone.utc)
            )
            if started.tzinfo is None:
                # flow_execution.start_time is a naive UTC column.
                started = started.replace(tzinfo=timezone.utc)
            harness_routed = (
                host_exec_harness_selector(self.agent_type, self._flow_agent_config())
                is not None
            )
            queue_timeout = (
                timedelta(
                    seconds=harness_queue_timeout_seconds(self._flow_agent_config())
                )
                if harness_routed
                else DEFAULT_QUEUE_TIMEOUT
            )
            queued = mark_queued_or_fail(queued_since=started, timeout=queue_timeout)
            owner_id, owner_resolved = (
                self._owner_runner_id(execution) if execution else (None, True)
            )
            if queued == "FAILED":
                waited = int((datetime.now(timezone.utc) - started).total_seconds())
                detail = None
                if execution is not None:
                    if owner_id is not None:
                        detail = runner_blocked_notice(
                            crud_flow_runner.get_fresh(self.db, runner_id=owner_id),
                            _resume_from_execution_id({}, execution) or execution.id,
                        )
                    elif (execution.result or {}).get("_private_publication"):
                        detail = (
                            "Isolated publication requires protocol v1 and a "
                            "configured ready helper image."
                        )
                    elif harness_routed and execution.routing_reason:
                        detail = f"Last routing reason: {execution.routing_reason}."
                if self.fail_if_unleased(
                    session_reference, max(0, waited), detail=detail
                ):
                    return AgentStatus.FAILED
                # A lease or stop landed first; refresh on the next monitor poll.
                return AgentStatus.STARTING
            # A runner may have come online; try to lease now.
            if execution and owner_resolved:
                flow = self._flow_for_execution(execution)
                payload = self._lease_payload(
                    execution_id=execution.id,
                    flow_id=execution.flow_id,
                    prompt=execution.resolved_input_prompt,
                    flow=flow,
                )
                if owner_id is None:
                    # The payload is the shape the runner actually receives,
                    # so it is the authority on whether this job is host
                    # bound. Resolving from the row alone can miss a config
                    # the payload builder normalizes.
                    owner_id = workspace_owner_runner_id(self.db, payload=payload)
                outcome: Dict[str, Any] = {}
                runner = lease_job(
                    self.db,
                    account_id=self.account_id,
                    pool=self.pool,
                    execution_id=execution.id,
                    payload=payload,
                    selected_flow=flow,
                    required_runner_id=owner_id or self._harness_pin(payload),
                    outcome=outcome,
                )
                try:
                    await self._owner_consent_outcome(outcome, execution.id)
                except ValueError:
                    self._fail_owner_consent(execution)
                    return AgentStatus.FAILED
                if runner is None:
                    try:
                        runner = await self._apply_offline_policy(
                            execution, payload, outcome, owner_id=owner_id
                        )
                    except OfflinePolicyError as exc:
                        execution.status = "FAILED"
                        execution.error_message = str(exc)
                        execution.end_time = datetime.now(timezone.utc)
                        self.db.add(execution)
                        self.db.commit()
                        return AgentStatus.FAILED
                    except ValueError:
                        self._fail_owner_consent(execution)
                        return AgentStatus.FAILED
                if runner or (
                    payload.get(HOST_EXEC_LEASE_KEY)
                    and outcome.get("routing_reason") != execution.routing_reason
                ):
                    _record_lease_routing(
                        execution, payload, outcome, leased=runner is not None
                    )
                    self.db.add(execution)
                    self.db.commit()
                if runner:
                    payload = await prepare_runner_delivery(self.db, payload)
                    if (execution.result or {}).get("_private_publication"):
                        execution.error_message = None
                    execution.error_message = None
                    execution.runner_id = runner.id
                    execution.agent_session_reference = (
                        f"runner:{runner.id}:{execution.id}"
                    )
                    self.db.add(execution)
                    self.db.commit()
                    await _push_job(runner.id, payload)
                    return AgentStatus.STARTING
            return AgentStatus.PENDING

        runner_id = _runner_id_from_ref(session_reference)
        if runner_id and execution is not None:
            assignment = crud_flow_runner.get_assignment(
                self.db, runner_id=runner_id, execution_id=execution.id
            )
            if assignment is not None and assignment.reported_status:
                return _map_status(assignment.reported_status)
        if execution:
            return _map_status(execution.status)
        return AgentStatus.PENDING

    def _fail_owner_consent(self, execution: Any) -> None:
        """Persist the terminal decision so polling cannot retry its lease."""
        from preloop.models.schemas.flow_execution import FlowExecutionUpdate

        if execution.status == "FAILED":
            return
        crud_audit_log.log_action(
            self.db,
            account_id=self.account_id,
            action="runner_flow_consent",
            resource_type="flow_execution",
            resource_id=str(execution.id),
            status="denied",
            details={"decision": "not_authorized"},
            commit=False,
        )
        crud_flow_execution.update(
            self.db,
            db_obj=execution,
            obj_in=FlowExecutionUpdate(
                status="FAILED",
                end_time=datetime.now(timezone.utc),
                error_message="The runner owner declined this run, or the approval request timed out.",
            ),
        )

    async def get_result(self, session_reference: str) -> AgentExecutionResult:
        status = await self.get_status(session_reference)
        execution_id = _execution_id_from_ref(session_reference)
        execution = crud_flow_execution.get(self.db, id=execution_id, refresh=True)
        return AgentExecutionResult(
            status=status,
            session_reference=session_reference,
            output_summary=execution.model_output_summary if execution else None,
            error_message=execution.error_message if execution else None,
            artifacts=execution.result if execution else None,
        )

    async def is_stopped(self, session_reference: str) -> bool:
        """Confirm only the owning runner's terminal acknowledgment."""
        request = crud_flow_execution.get_stop_request(
            self.db,
            execution_id=_execution_id_from_ref(session_reference),
        )
        return request is not None and request["confirmed_at"] is not None

    async def get_result_artifact(
        self, session_reference: str
    ) -> Optional[Dict[str, Any]]:
        """Expose the runner's validated report to normal flow finalization.

        A stopped run is terminal before its process has exited, and the
        runner reports the agent's document only then. Wait a bounded time for
        that report instead of finalizing without it.
        """
        execution_id = _execution_id_from_ref(session_reference)
        execution = crud_flow_execution.get(self.db, id=execution_id, refresh=True)
        for _ in range(STOPPED_REPORT_WAIT_ATTEMPTS):
            if (
                execution is None
                or execution.status not in _STOPPED_STATUSES
                or not self._runner_still_reporting(execution_id)
            ):
                break
            release_transaction(self.db)
            await asyncio.sleep(STOPPED_REPORT_POLL_SECONDS)
            execution = crud_flow_execution.get(self.db, id=execution_id, refresh=True)
        return execution.result if execution else None

    def _runner_still_reporting(self, execution_id: Any) -> bool:
        """Whether a connected runner still holds this execution."""
        assignment = crud_flow_runner.get_assignment_by_execution(
            self.db, execution_id=execution_id
        )
        if assignment is None:
            return False
        runner = crud_flow_runner.get_fresh(self.db, runner_id=assignment.runner_id)
        return runner is not None and runner.status != "offline"

    def fail_if_unleased(
        self, session_reference: str, wait_seconds: int, *, detail: str | None = None
    ) -> bool:
        """End a queue wait only while no runner assignment exists."""
        return crud_flow_execution.fail_unleased_runner_execution(
            self.db,
            execution_id=_execution_id_from_ref(session_reference),
            pool=self.pool,
            wait_seconds=wait_seconds,
            detail=detail,
        )

    async def stop(self, session_reference: str) -> None:
        execution_id = _execution_id_from_ref(session_reference)
        if execution_id:
            crud_flow_execution.request_runner_stop(self.db, execution_id=execution_id)

    async def cleanup(self) -> None:
        return None

    def _lease_payload(
        self,
        *,
        execution_id: UUID,
        flow_id: Any,
        prompt: Any,
        execution_context: Optional[Dict[str, Any]] = None,
        flow: Any = None,
    ) -> Dict[str, Any]:
        """Build one complete payload for initial and delayed runner leases."""
        from preloop.services.read_only_review import (
            without_review_deadline_placeholder,
        )

        context = execution_context or {}
        flow = flow or self.flow
        try:
            ai_model = getattr(flow, "ai_model", None)
        except Exception:
            ai_model = None

        agent_config = context.get("agent_config")
        if agent_config is None and flow is not None:
            agent_config = getattr(flow, "agent_config", None)
        if agent_config is None:
            agent_config = self.config
        agent_config = unwrap_agent_config(agent_config)
        if isinstance(agent_config, dict):
            agent_config = dict(agent_config)
        else:
            agent_config = {}

        agent_type = (
            context.get("agent_type")
            or self.agent_type
            or (getattr(flow, "agent_type", None) if flow is not None else None)
        )
        from preloop.services.flow_environment import resolve_profile

        resolve_profile(
            agent_config, agent_type=str(agent_type or ""), runner="private"
        )
        profile = host_exec_profile_name(agent_config, context)
        kind = str(agent_type or "").strip().lower() if agent_type else ""
        # Contract B: route by harness inventory when the flow names a
        # harness and pins no profile. The lease names the reserved profile
        # the runner generates for that harness.
        harness = host_exec_harness_selector(kind, self._flow_agent_config(flow))
        if harness and not profile:
            profile = HARNESS_GENERATED_PROFILES[harness]
        if is_host_exec_agent_type(kind) and not profile:
            raise ValueError(
                f"agent type {kind} requires agent_config.host_exec_profile "
                "on a private runner"
            )
        if not profile and not agent_config_has_image(agent_config):
            image = default_agent_image(str(agent_type or ""))
            if image:
                agent_config["image"] = image

        def context_or_flow(key: str, default: Any = None) -> Any:
            value = context.get(key)
            if value is not None:
                return value
            return getattr(flow, key, default) if flow is not None else default

        git_clone_config = context_or_flow("git_clone_config")
        resume_from = _resume_from_execution_id(context, self.execution)
        host_resume = context.get("host_exec_resume") if profile else None
        if (
            profile
            and resume_from
            and not isinstance(host_resume, dict)
            and flow is not None
            and host_publication_requested(git_clone_config)
        ):
            # Delayed lease: no orchestrator context, so validate the
            # continuation again from the rows (#1069).
            host_resume = _host_continuation_from_rows(
                self.db, flow, self.execution, profile, kind
            )
        if isinstance(host_resume, dict) and (
            host_resume.get("execution_id") == resume_from or resume_from is None
        ):
            # The orchestrator validated this continuation and owns the
            # resume argument; it is not a generic native resume.
            resume_from = None
        else:
            host_resume = None
        if profile:
            # Isolated mode is decided after the snapshot lookup below so a
            # missing snapshot keeps its existing error. Passing the mode
            # here would replace that error.
            blocked = host_exec_unavailable_reason(
                git_clone_config=_config_without_publication_mode(git_clone_config),
                resume_from=resume_from,
                session_id=context.get("session_id"),
                custom_commands=context_or_flow("custom_commands"),
                agent_type=kind,
            )
            if blocked:
                raise ValueError(blocked)
            agent_config.pop("image", None)
            agent_type = agent_type or HOST_EXEC_AGENT_TYPE

        payload: Dict[str, Any] = {
            "launch_version": LAUNCH_VERSION,
            "flow_launch_fingerprint": flow_launch_fingerprint(flow),
            "execution_id": str(execution_id),
            "flow_id": str(flow_id),
            "agent_type": agent_type,
            "agent_config": agent_config,
            "prompt": without_review_deadline_placeholder(prompt),
            "model_identifier": context.get("model_identifier")
            or getattr(ai_model, "model_identifier", None)
            or self.config.get("model_identifier"),
            "model_provider": context.get("model_provider")
            or getattr(ai_model, "provider_name", None)
            or self.config.get("model_provider"),
            "account_api_token": context.get("account_api_token"),
            "allowed_mcp_servers": context_or_flow("allowed_mcp_servers", []) or [],
            "allowed_mcp_tools": context_or_flow("allowed_mcp_tools", []) or [],
            "git_clone_config": git_clone_config,
            "custom_commands": context_or_flow("custom_commands"),
        }
        if (payload.get("git_clone_config") or {}).get(
            "publication_mode"
        ) == "isolated":
            execution = crud_flow_execution.get(
                self.db, id=execution_id, account_id=str(self.account_id), refresh=True
            )
            state = (
                (execution.result or {}).get("_private_publication")
                if execution
                else None
            )
            if not isinstance(state, dict):
                raise ValueError(
                    "Private publication requires a trusted policy snapshot"
                )
            if profile:
                raise ValueError(ISOLATED_PUBLICATION_UNAVAILABLE)
            payload["_publication"] = state
        if profile:
            if "_publication" in payload:
                raise ValueError(ISOLATED_PUBLICATION_UNAVAILABLE)
            payload["host_exec_profile"] = profile
            timeout_seconds = context.get("timeout_seconds")
            if timeout_seconds is None and flow is not None:
                timeout_seconds = getattr(flow, "timeout_seconds", None)
            if timeout_seconds:
                payload["timeout_seconds"] = timeout_seconds
            # Host profiles consume only data and local credentials. Never
            # deliver Docker scripts, model/MCP tokens or remote setup commands.
            allowed = {
                "execution_id",
                "flow_id",
                "agent_type",
                "prompt",
                "model_identifier",
                "host_exec_profile",
                "timeout_seconds",
            }
            payload = {key: value for key, value in payload.items() if key in allowed}
            if not context.get("model_identifier"):
                # A lease built without orchestrator context (delayed
                # lease) uses the same precedence as the host context:
                # the copilot_model / cursor_model alias, then the catalog
                # model. Continuation admission compares this value.
                alias = host_exec_model_identifier(kind, agent_config)
                if alias:
                    payload["model_identifier"] = alias
            payload["agent_config"] = {"host_exec_profile": profile}
            payload["completion_protocol"] = "host_exec"
            if harness:
                # Names only: the runner resolves the profile locally. No
                # executable, argv or environment ever comes from the server.
                payload[HOST_EXEC_LEASE_KEY] = {
                    "harness": harness,
                    "profile": profile,
                    "model": payload.get("model_identifier"),
                }
            flow_agent_config = self._flow_agent_config(flow)
            if host_exec_requires_network(flow_agent_config):
                # Data only: assignment requires a host_network profile and
                # the runner refuses the lease on a profile without network.
                payload[HOST_EXEC_NETWORK_LEASE_KEY] = True
            workspace = host_exec_workspace(flow_agent_config)
            if workspace is not None:
                # Names an authorized directory only. The runner resolves
                # the id against its own list and re-applies the root, home,
                # read-only, harness and dirty-tree refusals.
                payload[HOST_EXEC_WORKSPACE_KEY] = workspace
            from preloop.services.read_only_review import (
                HOST_READ_ONLY_LEASE_KEY,
                read_only_review,
            )

            if read_only_review(_clone_mapping(git_clone_config)):
                # Data only: assignment requires a runner that advertises the
                # read-only review capability; delivery adds the lease-backed
                # exact-revision checkout plan.
                if host_resume is not None or workspace is not None:
                    raise ValueError(
                        "Read-only review does not resume sessions or run in "
                        "an authorized host directory"
                    )
                payload[HOST_READ_ONLY_LEASE_KEY] = {
                    "mode": "read_only",
                    "commit": self._admitted_review_commit(execution_id),
                }
            if host_publication_requested(git_clone_config):
                # Data only: assignment requires a host_publication runner
                # and delivery replaces it with the transient runner plan.
                payload[HOST_PUBLICATION_LEASE_KEY] = {"mode": "legacy"}
                if host_resume is not None:
                    payload["host_exec_resume"] = {
                        "session_id": str(host_resume["session_id"]),
                        "execution_id": str(host_resume["execution_id"]),
                    }
        else:
            # Docker launch already carries the prompt as chunked launch env.
            # Leaving it on the lease makes the runner CLI copy it into
            # AGENT_PROMPT for `docker -e`, which can still hit MAX_ARG_STRLEN.
            # hydrate_runner_job falls back to execution.resolved_input_prompt.
            payload.pop("prompt", None)
            if resume_from:
                payload["resume_from"] = resume_from
        return payload

    def _admitted_review_commit(self, execution_id: UUID) -> str:
        """The restricted CI binding's admitted head SHA (not a secret).

        Raises:
            ValueError: When the execution has no restricted CI binding.
        """
        execution = self.execution
        if execution is None or str(getattr(execution, "id", "")) != str(execution_id):
            execution = crud_flow_execution.get(
                self.db, id=execution_id, account_id=str(self.account_id)
            )
        binding = getattr(execution, "ci_review_binding", None)
        commit = binding.get("head_sha") if isinstance(binding, Mapping) else None
        if not isinstance(commit, str) or not commit:
            raise ValueError("Read-only review requires a restricted CI execution")
        return commit

    def _flow_agent_config(self, flow: Any = None) -> Dict[str, Any]:
        """The flow's own agent_config (not the lease-shaped context copy)."""
        flow = flow or self.flow
        config = getattr(flow, "agent_config", None) if flow is not None else None
        if config is None:
            config = self.config
        config = unwrap_agent_config(config)
        return config if isinstance(config, dict) else {}

    def _harness_pin(self, payload: Mapping[str, Any]) -> Optional[UUID]:
        """``agent_config.runner_id`` for a harness-routed lease, else None."""
        if not payload.get(HOST_EXEC_LEASE_KEY):
            return None
        return harness_pinned_runner_id(self._flow_agent_config())

    async def _apply_offline_policy(
        self,
        execution: Any,
        payload: Dict[str, Any],
        outcome: Dict[str, Any],
        *,
        owner_id: Optional[UUID],
    ) -> Any:
        """Apply ``agent_config.offline_policy`` to an unleased pinned run.

        Fires only for a harness run pinned with ``agent_config.runner_id``
        whose runner is ``asleep`` or ``offline`` by presence (#1506), and
        not for a host-bound continuation (its local state lives on that
        one machine) or a run waiting on an owner decision.

        ``fail`` (the default) fails the run in this routing cycle with
        ``runner_asleep`` or ``runner_offline``. ``reroute`` leases the run
        to another runner the flow's author may use, with the same harness,
        model and billing path; it never falls back to hosted compute. When
        no such runner can take it now, the run fails with the same reason.
        Either way a ``milestone`` entry on the execution timeline names
        the policy that fired.

        Args:
            execution: The unleased execution.
            payload: Lease payload of this attempt.
            outcome: Lease outcome; replaced by the reroute lease outcome.
            owner_id: Runner a persisted-workspace continuation is bound to.

        Returns:
            The runner a reroute leased the run to, or None when the policy
            does not apply or a reroute waits on that runner's owner.

        Raises:
            OfflinePolicyError: The policy failed the run.
            ValueError: The reroute runner's owner declined the run.
        """
        pin = self._harness_pin(payload)
        if (
            pin is None
            or owner_id is not None
            or outcome.get("consent_status") == "pending"
        ):
            return None
        pinned = crud_flow_runner.get_fresh(self.db, runner_id=pin)
        reason = runner_away_reason(pinned)
        if reason is None:
            return None
        policy = offline_policy_mode(self._flow_agent_config())
        harness = str(payload[HOST_EXEC_LEASE_KEY].get("harness") or "")
        name = getattr(pinned, "name", None) or str(pin)
        away = "asleep" if reason == ROUTING_RUNNER_ASLEEP else "offline"
        detail = ""
        if policy == OFFLINE_POLICY_REROUTE:
            rerouted: Dict[str, Any] = {}
            runner = lease_job(
                self.db,
                account_id=self.account_id,
                pool=self.pool,
                execution_id=execution.id,
                payload=payload,
                selected_flow=self.flow,
                outcome=rerouted,
                reroute_from=pin,
                required_billing=harness_entry_billing(
                    runner_harness_entry(pinned, harness)
                ),
            )
            await self._owner_consent_outcome(rerouted, execution.id)
            outcome.clear()
            outcome.update(rerouted)
            if runner is not None:
                self._log_offline_policy(
                    execution,
                    policy=policy,
                    reason=reason,
                    message=(
                        f"Runner {name} is {away}; offline policy reroute moved "
                        f"the run to {getattr(runner, 'name', None) or runner.id}"
                    ),
                    from_runner_id=pin,
                    to_runner_id=runner.id,
                )
                self.db.commit()
                return runner
            if rerouted.get("consent_status") == "pending":
                return None
            detail = (
                "; no other runner you may use can take it with harness "
                f"{harness} ({rerouted.get('routing_reason') or 'no free slot'})"
            )
        message = (
            f"Runner {name} is {away} ({reason}); offline policy {policy} "
            f"failed the run{detail}"
        )
        execution.routing_reason = reason
        execution.error_message = message
        self.db.add(execution)
        self._log_offline_policy(
            execution,
            policy=policy,
            reason=reason,
            message=message,
            from_runner_id=pin,
        )
        self.db.commit()
        raise OfflinePolicyError(message)

    def _log_offline_policy(
        self,
        execution: Any,
        *,
        policy: str,
        reason: str,
        message: str,
        from_runner_id: UUID,
        to_runner_id: Optional[UUID] = None,
    ) -> None:
        """Write the timeline entry naming the offline policy that fired.

        Args:
            execution: The execution the policy applied to.
            policy: ``fail`` or ``reroute``.
            reason: ``runner_asleep`` or ``runner_offline``.
            message: Human-readable line for the timeline.
            from_runner_id: The pinned runner that is away.
            to_runner_id: Where a reroute leased the run, if it did.
        """
        crud_flow_execution.append_log(
            self.db,
            execution_id=str(execution.id),
            log_data={
                "type": "milestone",
                "message": message,
                "metadata": {
                    "milestone": OFFLINE_POLICY_MILESTONE,
                    "offline_policy": policy,
                    "reason": reason,
                    "from_runner_id": str(from_runner_id),
                    "to_runner_id": str(to_runner_id) if to_runner_id else None,
                },
            },
            commit=False,
        )

    def _owner_runner_id(self, execution: Any) -> Tuple[Optional[UUID], bool]:
        """Runner pinned by a persisted-workspace continuation, if any.

        Resolved from the row rather than the lease payload so a queued job
        can name its owner before the payload (which may refuse to build) is
        needed.

        Args:
            execution: The queued flow execution.

        Returns:
            ``(owner_id, resolved)``. ``owner_id`` is None when the job may
            run anywhere. ``resolved`` is False when the lookup itself failed,
            which is not the same answer: leasing such a job unpinned would
            hand a host-bound continuation to a peer that cannot serve it.
        """
        resume_from = _resume_from_execution_id({}, execution)
        if not resume_from:
            return None, True
        flow = self._flow_for_execution(execution)
        agent_config = (
            getattr(flow, "agent_config", None) if flow is not None else None
        ) or self.config
        try:
            owner = workspace_owner_runner_id(
                self.db,
                payload={"resume_from": resume_from, "agent_config": agent_config},
            )
        except Exception:  # pragma: no cover - a lookup must not fail a poll
            logger.warning(
                "Could not resolve the owning runner for execution %s",
                getattr(execution, "id", None),
            )
            return None, False
        return owner, True

    def _flow_for_execution(self, execution: Any) -> Any:
        """Resolve the flow without depending on a loaded ORM relationship."""
        if self.flow is not None:
            return self.flow
        try:
            flow = getattr(execution, "flow", None)
        except Exception:
            flow = None
        if flow is None:
            flow_id = getattr(execution, "flow_id", None)
            if flow_id is not None:
                flow = crud_flow.get(self.db, id=flow_id)
        self.flow = flow
        return flow

    async def get_logs(
        self, session_reference: str, tail: int | None = None
    ) -> list[str]:
        execution_id = _execution_id_from_ref(session_reference)
        if not execution_id:
            return []
        rows = crud_flow_execution_log.get_by_execution_id(
            self.db, execution_id, tail=tail or 500, desc=False
        )
        lines: list[str] = []
        for row in rows:
            if row.message:
                lines.append(row.message)
        return lines


def _record_lease_routing(
    execution: Any,
    payload: Mapping[str, Any],
    outcome: Mapping[str, Any],
    *,
    leased: bool,
) -> None:
    """Store the routing reason and billing mode of one lease attempt.

    Host profiles run on the runner user's own seat, so a host lease without
    an inventory entry (a #956 profile pin) is billed as ``seat`` too.
    """
    agent_type = payload.get("agent_type")
    if leased and isinstance(agent_type, str):
        from preloop.models.models.flow_execution import (
            resolve_execution_agent_selection,
        )

        _, model_id = resolve_execution_agent_selection(
            getattr(execution, "trigger_event_details", None)
        )
        crud_flow_execution.record_runtime_selection(
            execution,
            agent_type=agent_type,
            model_identifier=payload.get("model_identifier"),
            ai_model_id=model_id,
        )
    if payload.get("completion_protocol") != "host_exec":
        return
    if not leased:
        if payload.get(HOST_EXEC_LEASE_KEY):
            execution.routing_reason = outcome.get("routing_reason")
        return
    execution.billing_mode = outcome.get("billing_mode") or BILLING_MODE_SEAT
    execution.routing_reason = None


async def _push_job(runner_id: UUID, payload: Dict[str, Any]) -> None:
    """Push a leased job to a live WS if this process holds the socket."""
    try:
        from preloop.api.endpoints.runners import push_job_to_runner

        await push_job_to_runner(runner_id, payload)
    except Exception as exc:
        logger.debug("live job push skipped: %s", exc)


def _host_continuation_from_rows(
    db: Any, flow: Any, execution: Any, profile: str, kind: str
) -> Dict[str, str]:
    """Re-validate a Copilot continuation for a lease built without context.

    Raises:
        HostContinuationError: ``resume_unavailable`` when it cannot run.
    """
    from preloop.services.host_exec import host_exec_model_identifier
    from preloop.services.host_exec_continuation import resolve_host_continuation

    trigger = getattr(execution, "trigger_event_details", None) or {}
    try:
        ai_model = getattr(flow, "ai_model", None)
    except Exception:
        ai_model = None
    # Same precedence as the orchestrator's host context: alias, then the
    # catalog model.
    model = host_exec_model_identifier(
        kind, getattr(flow, "agent_config", None)
    ) or getattr(ai_model, "model_identifier", None)
    resolved = resolve_host_continuation(
        db,
        flow=flow,
        resume=trigger.get("_resume") if isinstance(trigger, dict) else None,
        profile=profile,
        model_identifier=model,
    )
    return {
        "session_id": resolved["session_id"],
        "execution_id": resolved["execution_id"],
    }


def _resume_from_execution_id(
    context: Dict[str, Any], execution: Any = None
) -> Optional[str]:
    """Prior execution id when this run resumes a PR-comment follow-up.

    Args:
        context: Execution context or empty dict.
        execution: Optional flow execution with trigger_event_details.

    Returns:
        Prior execution id string, or None when this is not a resume.
    """
    direct = context.get("resume_from")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    trigger = context.get("trigger_event_data")
    if not isinstance(trigger, dict) and execution is not None:
        trigger = getattr(execution, "trigger_event_details", None)
    if not isinstance(trigger, dict):
        return None
    resume = trigger.get("_resume") or {}
    if isinstance(resume, str) and resume.strip():
        return resume.strip()
    if isinstance(resume, dict):
        prior = resume.get("execution_id")
        if prior:
            return str(prior)
    return None


def payload_for_log(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Identifiers only — never tokens, prompt, git config, or agent_config."""

    agent_config = payload.get("agent_config")
    from .images import effective_agent_image

    image = (
        effective_agent_image(agent_config) if isinstance(agent_config, dict) else None
    )
    return {
        "execution_id": payload.get("execution_id"),
        "agent_type": payload.get("agent_type"),
        "image": image,
        "host_exec_profile": host_exec_profile_name(agent_config, payload),
    }


def _execution_id_from_ref(session_reference: str) -> Optional[UUID]:
    parts = (session_reference or "").split(":")
    if not parts:
        return None
    try:
        return UUID(parts[-1])
    except ValueError:
        return None


def _runner_id_from_ref(session_reference: str) -> Optional[UUID]:
    parts = (session_reference or "").split(":")
    if len(parts) >= 3 and parts[0] == "runner" and parts[1] != "queued":
        try:
            return UUID(parts[1])
        except ValueError:
            return None
    return None


def _map_status(raw: Optional[str]) -> AgentStatus:
    value = (raw or "PENDING").upper()
    mapping = {
        "PENDING": AgentStatus.PENDING,
        "STARTING": AgentStatus.STARTING,
        "INITIALIZING": AgentStatus.STARTING,
        "RUNNING": AgentStatus.RUNNING,
        "SUCCEEDED": AgentStatus.SUCCEEDED,
        "FAILED": AgentStatus.FAILED,
        "STOPPED": AgentStatus.STOPPED,
        "TIMEOUT": AgentStatus.FAILED,
        "CANCELLED": AgentStatus.STOPPED,
    }
    return mapping.get(value, AgentStatus.PENDING)
