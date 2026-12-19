"""Controller-only launch facts used by the next execution monitor."""

from typing import Any

from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.services.trusted_publisher import PublicationError


def monitor_config(orchestrator: Any, *, hosted: bool) -> dict[str, Any]:
    """Capture monitor inputs only. Never copy a launch payload or credentials."""
    from preloop.services.private_publication import publication_policy_snapshot
    from preloop.services.runner_service import unwrap_agent_config

    flow = orchestrator.flow
    budget = orchestrator._execution_timeout_budget()
    config = unwrap_agent_config(flow.agent_config) or {}
    policy = getattr(orchestrator, "_isolated_publication_policy", None)
    git = orchestrator._effective_git_clone_config() or {}
    return {
        "version": 1,
        "execution_id": str(orchestrator.execution_log.id),
        "flow_id": str(flow.id),
        "account_id": str(flow.account_id),
        "revision": flow.config_revision,
        "agent_type": orchestrator.agent_type,
        "agent_config": {
            key: config[key]
            for key in (
                "host_exec_profile",
                "execution_path",
                "target_agent_id",
                "harness",
                "native_result",
            )
            if isinstance(config.get(key), (str, bool))
        },
        "runner_pool": "server" if hosted else flow.runner_pool,
        "timeout_seconds": budget.seconds,
        "timeout_source": budget.source,
        "consumed_seconds": budget.consumed_seconds,
        "result_schema": flow.result_schema,
        "validate_result": flow.validate_result,
        "publication_mode": git.get("publication_mode"),
        "admitted_commit": orchestrator._read_only_admitted_commit,
        "hosted_policy": (
            publication_policy_snapshot(flow, policy)
            if policy is not None and not policy.private
            else None
        ),
    }


def restore_monitor_config(orchestrator: Any, saved: dict[str, Any]) -> None:
    """Restore a monitor view without mutating the live authorization row."""
    from preloop.services.flow_orchestrator import TimeoutBudget

    execution = orchestrator.execution_log
    live = crud.crud_flow.get(orchestrator.db, id=execution.flow_id, refresh=True)
    if (
        live is None
        or saved.get("version") != 1
        or saved.get("execution_id") != str(execution.id)
        or saved.get("flow_id") != str(live.id)
        or saved.get("account_id") != str(live.account_id)
    ):
        raise PublicationError("Invalid execution monitor binding")
    # Use a transient model. The session expires its mapped rows at commit.
    flow = models.Flow(
        **{
            key: getattr(live, key)
            for key in (
                "id",
                "account_id",
                "builtin_agent",
                "name",
                "config_revision",
                "created_by_user_id",
                "trigger_event_source",
                "trigger_event_types",
                "trigger_project_ids",
                "trigger_organization_id",
                "is_enabled",
                "source_preset_id",
                "notifications",
            )
        }
    )
    for name in (
        "agent_type",
        "runner_pool",
        "validate_result",
        "result_schema",
        "timeout_seconds",
    ):
        setattr(flow, name, saved[name])
    unchanged = saved["revision"] == live.config_revision
    flow.agent_config = live.agent_config if unchanged else saved["agent_config"]
    flow.git_clone_config = (
        live.git_clone_config
        if unchanged
        else {"publication_mode": saved["publication_mode"]}
    )
    orchestrator.flow = flow
    orchestrator.agent_type = saved["agent_type"]
    orchestrator._read_only_admitted_commit = saved.get("admitted_commit")
    orchestrator._monitor_budget = TimeoutBudget(
        seconds=saved["timeout_seconds"],
        source=saved["timeout_source"],
        consumed_seconds=saved["consumed_seconds"],
    )


def authorized_hosted_flow(
    db: Session, execution: models.FlowExecution, saved: dict[str, Any]
) -> models.Flow:
    """Recheck the live account, flow, revision and launch policy before use."""
    from preloop.agents.runner_launch import flow_launch_fingerprint
    from preloop.services.isolated_publication import isolated_publication_enabled
    from preloop.services.kill_switch import flows_halted
    from preloop.services.multi_repo_publication import policy_targets
    from preloop.services.private_publication import restore_monitoring_policy

    policy = saved.get("hosted_policy")
    live = crud.crud_flow.get(db, id=execution.flow_id, refresh=True)
    if (
        live is None
        or not live.is_enabled
        or not isinstance(policy, dict)
        or not isolated_publication_enabled(live.git_clone_config)
        or saved.get("revision") != live.config_revision
        or policy.get("execution_id") != str(execution.id)
        or policy.get("flow_id") != str(live.id)
        or policy.get("account_id") != str(live.account_id)
        or policy.get("flow_fingerprint") != flow_launch_fingerprint(live)
        or flows_halted(db, live.account_id)
    ):
        raise PublicationError("Hosted publication authority changed after launch")
    for target in policy_targets(restore_monitoring_policy(policy, private=False)):
        tracker = crud.crud_tracker.get_by_id_and_account(
            db, id=target.tracker_id, account_id=str(live.account_id)
        )
        if not tracker or not tracker.is_active or tracker.is_deleted:
            raise PublicationError("Hosted publication tracker no longer authorized")
    return live
