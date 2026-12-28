"""Transient private Docker launch specs built by the hosted agent adapters.

Launch contents are never persisted. Scripts and environment are rebuilt at
lease delivery so model, MCP and git credentials never enter pending_job JSONB.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from preloop.models.crud import crud_flow_execution
from preloop.services.mcp_config_service import MCPConfigService
from preloop.utils.execve_limits import (
    LaunchPayloadTooLargeError,
    check_launch_payload,
    prompt_transport_env,
)
from preloop.utils.repository_setup import (
    SETUP_CONTEXT_KEY,
    repository_count,
    setup_seed_env,
    setup_seed_shell,
)

LAUNCH_VERSION = 1
#: Harnesses a private Docker runner can start (see ``build_runner_launch``).
PRIVATE_DOCKER_HARNESSES = frozenset({"codex", "opencode", "pi", "deepseek"})
MAX_RESULT_BYTES = 256 * 1024
# The private runner CLI refuses a bootstrap script or any one environment
# value above this size (cli/internal/cmd/runner_launch.go). Checked here so
# the execution fails with a launch_error naming the item instead of the
# CLI's generic "invalid private runner bootstrap script".
MAX_RUNNER_LAUNCH_STRING_BYTES = 96 * 1024
logger = logging.getLogger(__name__)


class RunnerLaunchConfigurationChangedError(ValueError):
    """Leased configuration no longer matches the flow definition."""


class RunnerLaunchRejectedError(ValueError):
    """A launch the private runner CLI would refuse; the message names why."""


def check_runner_launch(script: str, env: dict[str, str]) -> None:
    """Apply the runner CLI's launch limits before the lease is delivered.

    Args:
        script: Bootstrap script for the private Docker container.
        env: Launch environment applied to that container.

    Raises:
        RunnerLaunchRejectedError: The script is empty, or the script or one
            environment value is larger than the CLI accepts.
    """
    limit = MAX_RUNNER_LAUNCH_STRING_BYTES
    count = env.get("PRELOOP_REPOSITORY_COUNT")
    # Only report launches carry a repository setup file and its count.
    scope = f" ({count} repositories)" if count else ""
    outcome = " The report could not start." if count else ""
    if not script.strip():
        raise RunnerLaunchRejectedError(
            "Private runner launch has an empty bootstrap script; the flow's "
            "harness produced no launch. Check the flow's agent type and model."
        )
    size = len(script.encode("utf-8"))
    if size > limit:
        raise RunnerLaunchRejectedError(
            f"Private runner bootstrap script is {size} bytes; the runner "
            f"accepts at most {limit} bytes{scope}. Reduce setup commands or "
            f"repositories in the flow.{outcome}"
        )
    oversized = sorted(
        (len(value.encode("utf-8")), key)
        for key, value in env.items()
        if len(value.encode("utf-8")) > limit
    )
    if oversized:
        size, key = oversized[-1]
        raise RunnerLaunchRejectedError(
            f"Private runner launch variable {key} is {size} bytes; the runner "
            f"accepts at most {limit} bytes per variable{scope}."
        )


def flow_launch_fingerprint(flow: Any) -> str | None:
    """Detect configuration edits between leasing and redelivery without secrets."""
    if flow is None:
        return None
    fields = (
        "agent_type",
        "agent_config",
        "ai_model_id",
        "git_clone_config",
        "custom_commands",
        "allowed_mcp_servers",
        "allowed_mcp_tools",
    )
    snapshot = {key: getattr(flow, key, None) for key in fields}
    model = getattr(flow, "ai_model", None)
    if model is not None:
        snapshot["model"] = {
            key: getattr(model, key, None)
            for key in (
                "id",
                "model_identifier",
                "provider_name",
                "api_endpoint",
                "meta_data",
            )
        }
    return hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, default=str).encode()
    ).hexdigest()


async def prepare_runner_delivery(
    db: Session, job: dict[str, Any], context: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Always deliver either a runnable launch or an explicit failing lease.

    Adapter/credential errors must not strand the already committed lease. Do
    not serialize exception text: upstream client errors can contain secrets.
    """
    from preloop.services.private_publication import public_publication_descriptor

    public_job = {key: value for key, value in job.items() if key != "_publication"}
    try:
        if job.get("completion_protocol") == "host_exec":
            from preloop.services.host_exec import (
                host_exec_profile_name,
                host_exec_harness,
            )

            if (
                not host_exec_harness(job.get("agent_type"))
                or not host_exec_profile_name(job)
                or "launch_version" in job
            ):
                raise ValueError("Invalid native host lease")
            from preloop.services.host_exec_delivery import (
                HostExecDeliveryError,
                hydrate_host_exec_job,
            )

            try:
                return await hydrate_host_exec_job(db, dict(job))
            except HostExecDeliveryError as exc:
                # Messages are authored here, never upstream text.
                return {**public_job, "launch_error": str(exc)[:512]}
        state = job.get("_publication")
        if state is not None:
            public_job["publication"] = public_publication_descriptor(state)
        if context is None:
            return await hydrate_runner_job(db, public_job)
        return {**public_job, "launch": await build_runner_launch(context)}
    except RunnerLaunchConfigurationChangedError:
        return {
            **public_job,
            "launch_error": "Flow configuration changed after leasing; retry the execution",
        }
    except (LaunchPayloadTooLargeError, RunnerLaunchRejectedError) as exc:
        return {
            **public_job,
            "launch_error": str(exc),
        }
    except Exception:
        logger.warning(
            "Could not prepare private runner launch for %s", job.get("execution_id")
        )
        return {
            **public_job,
            "launch_error": "Could not prepare private runner launch; verify the flow configuration and supported harness",
        }


async def build_runner_launch(context: dict[str, Any]) -> dict[str, Any]:
    """Build the same bootstrap and credentials as a hosted Codex/OpenCode run.

    This internal bridge deliberately uses the hosted adapter builders rather
    than maintaining a second script implementation. Both adapters are exercised
    by launch contract tests for model routing, prompt/MCP configuration and
    credentials; changes to their internal signatures must update this bridge.
    """
    from .codex import CodexAgent
    from .opencode import OpenCodeAgent
    from .harness import PiAgent, DeepSeekAgent

    context = dict(context)
    agent_type = context.get("agent_type")
    config = context.get("agent_config") or {}
    model = (
        (
            context.get("model_gateway_model_alias")
            if context.get("model_gateway_enabled")
            else None
        )
        or context.get("model_identifier")
        or config.get("model")
    )
    if agent_type == "codex":
        agent = CodexAgent(config)
        context["codex_model"] = model or "gpt-5.4"
        build_script = agent._build_codex_script
    elif agent_type == "opencode":
        agent = OpenCodeAgent(config)
        context["opencode_model"] = model
        build_script = agent._build_opencode_script
    elif agent_type in {"pi", "deepseek"}:
        agent = PiAgent(config) if agent_type == "pi" else DeepSeekAgent(config)
        build_script = agent._build_harness_script
    else:
        raise ValueError("Unsupported private Docker harness")

    from .images import effective_agent_image

    # The hosted constructor knows only the default; render for the image the
    # private runner will execute, including the legacy configuration alias.
    agent.image = effective_agent_image(config) or agent.image

    context["prompt"] = (context.get("prompt") or "") + (
        "\nBefore exiting, write /workspace/result.json with a recognized completion "
        'status (for example {"status":"success"}) or the verdict required by the '
        "task. Preserve all richer report fields. An exit code alone is insufficient."
    )
    if context.get("model_gateway_enabled"):
        # Private containers cannot resolve the hosted service DNS name. The
        # runner supplies its authenticated control-plane origin at execution.
        context["model_gateway_url"] = "${PRELOOP_URL}/openai/v1"
    env = await agent._prepare_environment(context)
    env["PRELOOP_API_TOKEN"] = context.get("account_api_token") or ""
    env["MCP_TOOL_TIMEOUT_SEC"] = str(context.get("_mcp_tool_timeout", 600))
    servers = context.get("allowed_mcp_servers") or []
    tools = context.get("allowed_mcp_tools") or []
    env.update(MCPConfigService.generate_mcp_environment_vars(servers, tools))
    mcp_config = MCPConfigService.generate_mcp_config(servers, tools)
    # Do not pass credentials to the config generator: it logs its output.
    server = mcp_config["mcpServers"].get("preloop-mcp")
    if server is not None:
        server["headers"] = {"Authorization": "Bearer " + env["PRELOOP_API_TOKEN"]}
    env["MCP_CONFIG_JSON"] = json.dumps(mcp_config)
    # The script builder resolves repository credentials into transient env refs.
    script = build_script(context)
    if encoded_setup := context.get(SETUP_CONTEXT_KEY):
        env.update(setup_seed_env(encoded_setup))
        script = setup_seed_shell() + script
    # The script reads the prompt from a file it materializes out of these
    # chunks (preloop.utils.execve_limits). The runner applies `env` to the
    # container it starts, so the chunks must be part of the launch or the
    # script aborts with PRELOOP_LAUNCH_PAYLOAD_MISSING.
    from preloop.services.read_only_review import (
        without_review_deadline_placeholder,
    )

    env.update(
        prompt_transport_env(without_review_deadline_placeholder(context["prompt"]))
    )
    agent._apply_git_credential_env(env, context)
    from preloop.agents.credential_bootstrap import bootstrap_source

    env["PRELOOP_OUTPUT_BOOTSTRAP"] = bootstrap_source()
    check_launch_payload(
        env={**env, "PRELOOP_RUNNER_SCRIPT": script},
        what=(
            f"private runner launch ({repository_count(context)} repositories)"
            if encoded_setup
            else "private runner launch"
        ),
    )
    check_runner_launch(script, env)
    return {"version": LAUNCH_VERSION, "script": script, "env": env}


async def hydrate_runner_job(db: Session, job: dict[str, Any]) -> dict[str, Any]:
    """Regenerate a persisted lease, including fresh credentials and trigger data."""
    from preloop.services.flow_orchestrator import FlowExecutionOrchestrator

    if job.get("launch_version") != LAUNCH_VERSION:
        return job
    execution = crud_flow_execution.get(db, id=UUID(job["execution_id"]))
    if execution is None:
        raise ValueError("Runner execution no longer exists")
    orchestrator = FlowExecutionOrchestrator(
        db, execution.flow_id, execution.trigger_event_details or {}, None
    )
    orchestrator.execution_log = execution
    orchestrator._get_flow_details(refresh=True)
    expected = job.get("flow_launch_fingerprint")
    if expected and expected != flow_launch_fingerprint(orchestrator.flow):
        raise RunnerLaunchConfigurationChangedError()
    context = await orchestrator._prepare_execution_context(
        resolved_prompt=job.get("prompt") or execution.resolved_input_prompt or ""
    )
    # Keep the leased harness/configuration stable across reconnects.
    for key in (
        "agent_type",
        "agent_config",
        "git_clone_config",
        "custom_commands",
        "allowed_mcp_servers",
        "allowed_mcp_tools",
    ):
        if key in job:
            # Private restore rebuilt the trusted, pinned branch/repository.
            # A queued job's original flow config must not overwrite that pin.
            if key == "git_clone_config" and job.get("publication"):
                continue
            context[key] = job[key]
    hydrated = dict(job)
    hydrated["account_api_token"] = context.get("account_api_token")
    hydrated["launch"] = await build_runner_launch(context)
    crud_flow_execution.record_configuration(
        db, execution.id, orchestrator.flow, "runner_delivery"
    )
    db.commit()
    return hydrated


def validate_runner_completion(
    message: dict[str, Any], *, leased_job: dict[str, Any]
) -> tuple[str, str | None, dict[str, Any] | None]:
    """Exit zero and an explicit structured verdict are both required for success."""
    from preloop.services.flow_orchestrator import _result_artifact_confirmation
    from preloop.services.flow_artifacts import sanitize_captured_result
    from preloop.services.flow_execution_outcome import result_failure_signal
    from preloop.services.flow_failure_messages import (
        AGENT_REPORTED_FAILURE,
        PRIVATE_RUNNER_KILLED,
    )

    status = str(message.get("status") or "FAILED").upper()
    error = str(message["error"]) if message.get("error") else None
    result = message.get("result")
    if (
        not isinstance(result, dict)
        or len(json.dumps(result).encode()) > MAX_RESULT_BYTES
    ):
        result = None
    elif result is not None:
        result = sanitize_captured_result(result)
    if status not in {"SUCCEEDED", "FAILED", "STOPPED"}:
        return "FAILED", "Invalid runner completion status", result
    signal = result_failure_signal(result)
    if signal is not None and (
        status == "SUCCEEDED" or (status == "FAILED" and not error)
    ):
        field, value = signal
        return "FAILED", AGENT_REPORTED_FAILURE.format(field=field, value=value), result
    # All the runner says about a killed container is Go's text for its exit
    # code. Any other error is the runner's own, more specific reason.
    if (
        status == "FAILED"
        and message.get("exit_code") == 137
        and error == "exit status 137"
    ):
        return "FAILED", PRIVATE_RUNNER_KILLED, result
    if status == "SUCCEEDED" and (
        leased_job.get("launch_version") != LAUNCH_VERSION
        or leased_job.get("agent_type") not in PRIVATE_DOCKER_HARNESSES
        or message.get("completion_protocol") != "docker_v1"
        or message.get("launch_version") != LAUNCH_VERSION
        or type(message.get("exit_code")) is not int
        or message["exit_code"] != 0
        or _result_artifact_confirmation(result) != "success"
    ):
        return (
            "FAILED",
            "Runner exited without a valid structured completion result",
            result,
        )
    return status, error, result
