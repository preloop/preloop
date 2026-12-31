"""OpenCode CLI agent implementation."""

import base64
import json
from pathlib import Path
import logging
import os
import shlex
import re
from typing import Any, Dict


from preloop.agents.resources import docker_memory_bytes
from preloop.services import agent_source
from preloop.utils.execve_limits import (
    PROMPT_FILE_PATH,
    build_prompt_delivery_guard,
    build_prompt_materialization_shell,
    prompt_stdin_redirect,
    prompt_transport_env,
)
from preloop.services.mcp_config_service import MCPConfigService
from preloop.services.mcp_tool_timeout import resolve_mcp_tool_timeout
from preloop.services.model_context_limits import limits_for_execution
from preloop.services.model_runtime_resolver import gateway_url_for_api

from .completion_nudge import (
    AGENT_OUTPUT_LOG_PATH,
    NUDGE_PROMPT_PATH,
    build_completion_nudge_block,
    completion_nudge_enabled,
    completion_nudge_timeout_seconds,
)
from .cli_session import (
    AGENT_SESSION_MARKER,
    build_session_archive_decode_shell,
    build_session_pack_shell,
    build_session_restore_shell,
    resume_cli_session,
)
from .stream_recovery import (
    ATTEMPT_LOG_PATH,
    RECOVERY_PROMPT_PATH,
    build_stream_recovery_baseline_block,
    build_stream_recovery_block,
)
from .container import ContainerAgentExecutor
from .images import (
    DEFAULT_AGENT_IMAGES,
    OPENCODE_CONVERSATION_IMAGE,
    OPENCODE_CONVERSATION_VERSIONS,
    default_agent_image,
)
from .kubernetes import detect_kubernetes_environment
from .npm_install import NPM_RETRY_FUNCTION, retried_npm_install
from .opencode_conversation import SOURCE_ROOT

logger = logging.getLogger(__name__)

# Where the JSON log filter records the session id of the current run.
OPENCODE_SESSION_ID_PATH = "/tmp/preloop-cli-session-id"

# The hook that keeps the Preloop agent's file tools in the public source.
SOURCE_TOOLS_PATH = "/tmp/preloop-source-tools.mjs"

# Shell expression for OpenCode's session storage (not the full data dir,
# which also holds the pinned runtime under bin/ and LLM caches). Matches
# OpenCode's XDG resolution so packing and restoring land the storage
# exactly where the CLI looks for it.
OPENCODE_STORAGE_DIR_EXPR = '"${XDG_DATA_HOME:-$HOME/.local/share}/opencode/storage"'


def _opencode_llm_timeout_ms() -> int:
    """
    Whole-request LLM timeout injected into OpenCode's provider options.

    OpenCode aborts any in-flight LLM request once ``provider.<id>.options.
    timeout`` (milliseconds) elapses — the value is wrapped in an
    ``AbortSignal.timeout`` around every provider fetch
    (packages/opencode/src/provider/provider.ts, present in v1.2.6 baked into
    the sandbox image and in the ``opencode-ai@latest`` build the runtime
    script installs). The previous hardcoded 120_000 ms sat far below the rest
    of the stack — the gateway proxy readTimeout is 900 s and the MCP tool
    timeout is 600 s — so real-but-slow upstream calls (30k+ token prompts
    observed completing 20-35 s *after* OpenCode had already aborted at ~120 s)
    became fatal "The operation timed out." mid-review failures while the
    tokens were still billed upstream.

    Aligned with the MCP tool timeout (600 s) and kept under the gateway
    proxy's 900 s so gateway-side timeouts still surface as HTTP errors
    (retryable) rather than client aborts. Override via
    ``OPENCODE_LLM_TIMEOUT_SEC``. A malformed override falls back to the
    default rather than failing the whole run at config-build time.
    """
    raw = os.getenv("OPENCODE_LLM_TIMEOUT_SEC", "600")
    try:
        seconds = int(raw)
        if seconds <= 0:
            raise ValueError
    except ValueError:
        logging.getLogger(__name__).warning(
            "Invalid OPENCODE_LLM_TIMEOUT_SEC=%r; using default 600s", raw
        )
        seconds = 600
    return seconds * 1000


def _opencode_provider_local_model_id(model: str, provider: str) -> str:
    """
    Return the model id used inside OpenCode's provider.models map.

    Strips a single leading ``{provider}/`` prefix so registry keys stay
    provider-local (OpenCode resolves models against the suffix of the
    top-level ``model`` field, not a duplicated ``provider/provider/...`` path).
    """
    m = (model or "").strip()
    p = (provider or "").strip().lower()
    if not m or not p:
        return m
    prefix = f"{p}/"
    if m.lower().startswith(prefix):
        rest = m[len(prefix) :].strip()
        return rest if rest else m
    return m


def _source_permissions() -> Dict[str, Any]:
    """Allow the file tools on the public source and refuse every other path.

    The live server runs in that directory. OpenCode asks ``read`` for each
    path, relative to the file system's root outside a git checkout, and
    ``external_directory`` for every path outside the session's directory. A
    session saved by an earlier release has another one, so the source is
    named there as well.
    """
    root = SOURCE_ROOT.as_posix()
    inside = {root: "allow", f"{root}/*": "allow"}
    return {
        "read": {"*": "deny", **{path.lstrip("/"): "allow" for path in inside}},
        "grep": "allow",
        "glob": "allow",
        "external_directory": {"*": "deny", **inside},
    }


def _is_conversation(execution_context: Dict[str, Any]) -> bool:
    """Whether this container serves an interactive conversation."""
    event = execution_context.get("trigger_event_data") or {}
    return bool(event.get("_conversation_id"))


def _accepted_versions(execution_context: Dict[str, Any], pinned: str) -> list[str]:
    """List the OpenCode releases this run may use without an install.

    A saved session is only restored by the release that wrote it. A flow that
    pins a release keeps it. Any other conversation, including the built-in
    agent whose stored pin nobody chose, accepts every tested release.

    Args:
        execution_context: The run's context.
        pinned: The configured or default release.

    Returns:
        Acceptable releases. The first one is installed when none is present.
    """
    if not _is_conversation(execution_context):
        return [pinned]
    event = execution_context["trigger_event_data"]
    if resume := event.get("_resume"):
        saved = str((resume.get("cli_session") or {}).get("harness_version") or "")
        return [saved if saved in OPENCODE_CONVERSATION_VERSIONS else pinned]
    config = execution_context.get("agent_config") or {}
    if "opencode_cli_version" in config and not config.get("management_only"):
        return [pinned]
    return list(OPENCODE_CONVERSATION_VERSIONS)


class OpenCodeAgent(ContainerAgentExecutor):
    """
    OpenCode CLI agent executor.

    Runs the OpenCode CLI tool (https://github.com/anomalyco/opencode) in a Docker
    container for autonomous coding tasks.  OpenCode is provider-agnostic and
    supports any LLM configured by the user.
    """

    # OpenCode sessions are one-shot containers, so "resume" is a fresh
    # invocation with prior context — validated for the orchestrator's
    # completion-confirmation round (see AgentExecutor for semantics).
    supports_confirmation_nudge = True

    # `opencode run --continue` re-enters the last session of the current
    # project directory, so the completion reminder happens in the container
    # that just ran, with the workspace and the conversation still in place.
    supports_inplace_completion_nudge = True

    def __init__(self, config: Dict[str, Any]):
        """
        Initialize OpenCode agent.

        Args:
            config: Agent configuration including:
                - model: Model identifier to use (required, no default)
                - custom settings for OpenCode CLI
        """
        image = default_agent_image("opencode") or "docker/sandbox-templates:opencode"

        # Auto-detect Kubernetes environment or use explicit env var
        use_k8s = self._detect_kubernetes_environment()

        super().__init__(
            agent_type="opencode",
            config=config,
            image=image,
            use_kubernetes=use_k8s,
        )

    def _detect_kubernetes_environment(self) -> bool:
        """Auto-detect Kubernetes vs Docker. See detect_kubernetes_environment."""
        return detect_kubernetes_environment()

    async def start(self, execution_context: Dict[str, Any]) -> str:
        """
        Start OpenCode agent with specialized configuration.

        Args:
            execution_context: Execution context

        Returns:
            Container ID or pod name
        """
        # Enhance execution context with OpenCode-specific settings
        opencode_context = execution_context.copy()

        # Extract OpenCode config
        agent_config = execution_context.get("agent_config", {})

        # Set model - prefer model_identifier from AIModel, fall back to agent_config
        model_identifier = execution_context.get("model_identifier")
        agent_model = agent_config.get("model")

        self.logger.info(
            f"OpenCode model resolution: model_identifier={model_identifier}, "
            f"agent_config.model={agent_model}"
        )

        model = (
            (
                execution_context.get("model_gateway_model_alias")
                if execution_context.get("model_gateway_enabled")
                else None
            )
            or model_identifier
            or agent_model
        )
        if not model:
            raise ValueError(
                "No model specified for OpenCode agent. "
                "Set model_identifier or agent_config.model."
            )
        opencode_context["opencode_model"] = model

        # An operator's own image or environment profile is never replaced.
        if (
            _is_conversation(execution_context)
            and self.environment_profile is None
            and self.image == DEFAULT_AGENT_IMAGES["opencode"]
        ):
            self.image = OPENCODE_CONVERSATION_IMAGE

        self.logger.info(f"Starting OpenCode CLI with model={model}")

        # Start the container with enhanced context
        return await super().start(opencode_context)

    async def _start_docker_container(self, execution_context: Dict[str, Any]) -> str:
        """
        Start OpenCode CLI in a Docker container.

        Args:
            execution_context: Execution context

        Returns:
            Container ID
        """
        execution_id = execution_context["execution_id"]

        # Log execution context for debugging
        self.logger.info(
            f"_start_docker_container called with opencode_model={execution_context.get('opencode_model')}, "
            f"model_identifier={execution_context.get('model_identifier')}, "
            f"has_model_api_key={('model_api_key' in execution_context)}"
        )

        # Prepare OpenCode-specific environment variables
        env = await self._prepare_environment(execution_context)

        # Add account API token for Preloop MCP authentication
        account_api_token = execution_context.get("account_api_token")
        if account_api_token:
            env["PRELOOP_API_TOKEN"] = account_api_token
        else:
            self.logger.warning("No account API token provided for Preloop MCP access")

        # Set Preloop MCP URL (defaults to host.docker.internal for container access)
        env["PRELOOP_MCP_URL"] = os.getenv(
            "PRELOOP_MCP_URL", "http://host.docker.internal:8000/mcp/v1"
        )

        # Add MCP_TOOL_TIMEOUT_SEC for config substitution
        mcp_timeout = execution_context.get("_mcp_tool_timeout", 600)
        env["MCP_TOOL_TIMEOUT_SEC"] = str(mcp_timeout)
        self.logger.info(f"Set MCP_TOOL_TIMEOUT_SEC={mcp_timeout} for OpenCode config")

        # Add MCP configuration using MCP config service
        allowed_mcp_servers = execution_context.get("allowed_mcp_servers", [])
        allowed_mcp_tools = execution_context.get("allowed_mcp_tools", [])

        if allowed_mcp_servers or allowed_mcp_tools:
            # Generate MCP environment variables
            mcp_env = MCPConfigService.generate_mcp_environment_vars(
                allowed_mcp_servers, allowed_mcp_tools
            )
            env.update(mcp_env)

            # Generate MCP config file
            mcp_config = MCPConfigService.generate_mcp_config(
                allowed_mcp_servers,
                allowed_mcp_tools,
                account_api_token=account_api_token,
            )
            env["MCP_CONFIG_JSON"] = json.dumps(mcp_config)

        # The rendered prompt travels as base64 chunks in the environment and
        # is reassembled inside the container. It is never a single variable
        # nor an argv element, either of which the kernel caps at
        # MAX_ARG_STRLEN (preloop.utils.execve_limits).
        env.update(prompt_transport_env(execution_context["prompt"]))

        # Build the OpenCode script using shared method
        script = self._build_opencode_script(execution_context)

        # Determine working directory based on git clone configuration
        working_dir = "/workspace"
        git_clone_config = execution_context.get("git_clone_config")
        if git_clone_config:
            repositories = git_clone_config.get("repositories", [])
            if repositories:
                # Use the first repository's clone path as working directory
                clone_path = repositories[0].get("clone_path", "/workspace")
                if clone_path.startswith("/"):
                    working_dir = clone_path
                else:
                    working_dir = f"/workspace/{clone_path}"
                self.logger.info(
                    f"Setting OpenCode working directory to git repository: {working_dir}"
                )

        # Extract model for logging
        model = (
            execution_context.get("opencode_model")
            or execution_context.get("model_identifier")
            or "unknown"
        )

        self.logger.info(
            f"Container config: model={model}, env_vars={list(env.keys())}"
        )

        # Container configuration
        container_config = {
            "Image": self.image,
            "Env": [
                f"{k}={v}"
                for k, v in self._apply_git_credential_env(
                    env, execution_context
                ).items()
            ],
            "Cmd": ["/bin/bash", "-c", script],
            "WorkingDir": working_dir,
            "Labels": {
                "preloop.flow_id": execution_context["flow_id"],
                "preloop.execution_id": execution_id,
                "preloop.agent_type": self.agent_type,
            },
            "HostConfig": {
                "AutoRemove": False,  # Keep container for log retrieval
                "NetworkMode": execution_context.get("environment_network")
                or os.getenv("AGENT_NETWORK_MODE", "bridge"),
                # Resource limits
                "Memory": docker_memory_bytes(os.getenv("AGENT_MEMORY_LIMIT", "4g")),
                "CpuQuota": int(os.getenv("AGENT_CPU_QUOTA", "100000")),
            },
        }

        return await self._launch_docker_container(container_config, execution_context)

    def _build_cli_session_blocks(
        self, execution_context: Dict[str, Any]
    ) -> Dict[str, str]:
        """Shell blocks for native CLI session persistence.

        Returns ``decode`` (unpack an embedded session pack on runners that
        cannot seed the filesystem pre-start), ``restore`` (relocate the
        packed storage into OpenCode's session storage), ``args`` (the resume flag
        for the recorded session id), ``marker`` (report THIS run's session
        id to the orchestrator) and ``pack`` (copy the storage into
        /workspace so the workspace snapshot carries it). Everything except
        ``marker``/``pack`` is empty on a cold start, so non-resume scripts
        behave exactly as before. The confirmation nudge runs in its own
        container and must be its own session, so it never restores.
        """
        blocks: Dict[str, str] = {
            "decode": "",
            "restore": "",
            "args": "",
            "marker": "",
            "pack": "",
        }
        blocks["marker"] = f"""
if [ -s {OPENCODE_SESSION_ID_PATH} ]; then
    _pl_sid=$(head -n 1 {OPENCODE_SESSION_ID_PATH} | tr -d '[:space:]')
    if [ -n "$_pl_sid" ]; then
        echo "{AGENT_SESSION_MARKER} opencode $_pl_sid"
    fi
fi
"""
        blocks["pack"] = build_session_pack_shell(
            "opencode",
            OPENCODE_STORAGE_DIR_EXPR,
            excludes=("auth.json", "log", "logs"),
        )
        if execution_context.get("confirmation_nudge"):
            return blocks

        cli_session_archive = execution_context.get("cli_session_restore_archive")
        if isinstance(cli_session_archive, (bytes, bytearray)) and cli_session_archive:
            blocks["decode"] = build_session_archive_decode_shell(
                bytes(cli_session_archive)
            )
        blocks["restore"] = build_session_restore_shell(
            "opencode", OPENCODE_STORAGE_DIR_EXPR
        )
        session_id = resume_cli_session(execution_context, "opencode")
        # Single quotes are safe: the id passed strict validation and cannot
        # contain quote characters.
        session_id_literal = f"'{session_id}'" if session_id else "''"
        blocks["args"] = f"""
PRELOOP_CLI_SESSION_ID={session_id_literal}
OPENCODE_RESUME_ARGS=""
if [ "$PRELOOP_CLI_SESSION_RESTORED" -eq 1 ] && [ -n "$PRELOOP_CLI_SESSION_ID" ]; then
    if opencode run --help 2>&1 | grep -q -- '--session'; then
        OPENCODE_RESUME_ARGS="--session $PRELOOP_CLI_SESSION_ID"
    else
        echo "PRELOOP_NATIVE_RESUME resume_failed: explicit OpenCode resume unavailable"
        exit 1
    fi
elif [ "$PRELOOP_CLI_SESSION_RESTORED" -eq 1 ]; then
    echo "PRELOOP_NATIVE_RESUME resume_failed: missing explicit session id"
    exit 1
fi
"""
        from .session_runtime import native_session_blocks

        native = native_session_blocks(
            execution_context,
            "opencode",
            '"${XDG_DATA_HOME:-$HOME/.local/share}/opencode"',
            '"$_pl_sid"',
        )
        if native:
            blocks.update(native)
            # The image may already export the checkpoint XDG_DATA_HOME.
            # Isolate both setup probes until restore exports the session home.
            blocks["probe_home"] = (
                "XDG_DATA_HOME=$(mktemp -d /tmp/preloop-probe.XXXXXXXX)\n"
                "export XDG_DATA_HOME"
            )
        return blocks

    def _build_opencode_script(self, execution_context: Dict[str, Any]) -> str:
        """
        Build the OpenCode initialization and execution script.

        This script is used by both Docker and Kubernetes modes.

        Args:
            execution_context: Execution context

        Returns:
            Shell script to execute
        """
        cli_version = str(
            (execution_context.get("agent_config") or {}).get(
                "opencode_cli_version", "1.18.29"
            )
        )
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", cli_version):
            raise ValueError("opencode_cli_version must be an exact release version")
        accepted = _accepted_versions(execution_context, cli_version)
        prompt = execution_context["prompt"]
        native_resume_guard = (
            '"0"'
            if execution_context.get("confirmation_nudge")
            else '"${PRELOOP_CLI_SESSION_RESTORED:-0}"'
        )
        model = execution_context.get("opencode_model") or execution_context.get(
            "model_identifier"
        )
        if not model:
            raise ValueError("No model specified for OpenCode agent.")

        model_provider = execution_context.get("model_provider", "anthropic").lower()

        # Prepare initialization commands (git clone, custom commands)
        cli_install_command = (
            (
                "command -v opencode >/dev/null || exit 78; "
                f'test "$(opencode --version)" = "{cli_version}" || '
                "{ echo PRELOOP_SETUP_FAILED environment_harness_version_mismatch; exit 78; }"
            )
            if self.environment_profile
            else (
                f"{NPM_RETRY_FUNCTION}\n"
                f'case "$(opencode --version 2>/dev/null)" in {"|".join(accepted)}) ;; '
                f"*) {retried_npm_install(f'-g opencode-ai@{accepted[0]}')} ;; esac"
            )
        )
        init_commands = self._prepare_init_commands(execution_context)
        git_config = execution_context.get("git_clone_config") or {}
        enter_workspace = (
            "cd "
            + shlex.quote(self._primary_workspace_path(execution_context, git_config))
            if git_config.get("repositories")
            or (
                git_config.get("enabled")
                and execution_context.get("trigger_project_id")
            )
            else ""
        )

        # Prepare post-execution commands (push, PR/MR creation)
        post_exec_commands = self._prepare_git_post_execution_commands(
            execution_context
        )

        # Build post-execution block if there are commands
        post_exec_block = ""
        if post_exec_commands:
            post_exec_block = f"""
# Run post-execution commands (push, PR/MR) if opencode succeeded
if [ "$OPENCODE_EXIT_CODE" -eq "0" ]; then
    echo "========================================="
    echo "Running post-execution git operations..."
    echo "========================================="
    {post_exec_commands}
fi
"""

        # Get execution details for logging
        execution_id = execution_context.get("execution_id", "unknown")
        flow_name = execution_context.get("flow_name", "unknown")

        # Convert timeout from seconds to milliseconds for OpenCode config
        mcp_timeout_ms = execution_context.get("_mcp_tool_timeout", 600) * 1000

        # Build the OpenCode config JSON for MCP server
        opencode_config = self._build_opencode_config(
            model, model_provider, execution_context, mcp_timeout_ms
        )
        opencode_model_arg = shlex.quote(str(opencode_config["model"]))
        opencode_config_json = json.dumps(opencode_config, indent=2)
        file_auth_env = {"PRELOOP_API_TOKEN", "PRELOOP_API_KEY", "MCP_CONFIG_JSON"}
        for provider in opencode_config.get("provider", {}).values():
            api_key = provider.get("options", {}).get("apiKey", "")
            if isinstance(api_key, str) and api_key.startswith("$"):
                file_auth_env.add(api_key[1:])
                if execution_context.get("model_gateway_enabled"):
                    file_auth_env.update(
                        ("PRELOOP_MODEL_GATEWAY_TOKEN", "PRELOOP_MODEL_TOKEN")
                    )
                    provider_name = execution_context.get(
                        "model_gateway_provider"
                    ) or execution_context.get("model_provider")
                    if provider_name:
                        file_auth_env.add(
                            str(provider_name).upper().replace("-", "_") + "_API_KEY"
                        )
        file_auth_unset = "unset " + " ".join(
            shlex.quote(name) for name in sorted(file_auth_env)
        )
        # For the unquoted heredoc, escape "$schema" so the shell doesn't
        # try to expand it as a variable.  All other $-prefixed strings
        # ($PRELOOP_MCP_URL, $PRELOOP_API_TOKEN) are intentionally left
        # unescaped so the shell expands them to their env-var values.
        opencode_config_shell = opencode_config_json.replace('"$schema"', '"\\$schema"')

        # The prompt is NOT embedded in this script. It arrives as base64
        # chunks in the environment and is reassembled into PROMPT_FILE_PATH
        # by the block below. Embedding it base64-encoded was safe against
        # heredoc injection but not against MAX_ARG_STRLEN: base64 is a 4/3
        # expansion, so a 83 KiB prompt made a 133 KiB script, past the
        # 128 KiB the kernel allows for one execve string
        # (preloop.utils.execve_limits).
        prompt_block = build_prompt_materialization_shell(prompt)

        # `opencode run` reads its message from stdin when no positional
        # message is given, so the prompt is redirected from the file and the
        # command line carries none of it. The guard runs first: with an empty
        # stdin and no positional argument the CLI refuses with wording of its
        # own, which says nothing about why the prompt was missing.
        prompt_redirect = prompt_stdin_redirect(PROMPT_FILE_PATH)
        prompt_guard = build_prompt_delivery_guard(PROMPT_FILE_PATH)

        # Native CLI session persistence blocks (all empty on a cold start).
        session_blocks = self._build_cli_session_blocks(execution_context)

        # In-place completion nudge, emitted BEFORE the post-execution git
        # block so it can never re-run a push. `opencode run --continue`
        # re-enters the session that just ran, in this container and this
        # workspace, so the reminder costs one short exchange instead of a
        # second container, a second clone and a second Job name.
        completion_nudge_block = ""
        if completion_nudge_enabled(execution_context):
            completion_nudge_block = build_completion_nudge_block(
                agent_label="opencode",
                exit_code_var="OPENCODE_EXIT_CODE",
                resume_probe="opencode run --help 2>&1 | grep -q -- '--session'",
                resume_command=(
                    '$PRELOOP_NUDGE_TIMEOUT opencode run --session "$_pl_sid" '
                    "--format json --print-logs --log-level WARN "
                    f"--model {opencode_model_arg} "
                    f"{prompt_stdin_redirect(NUDGE_PROMPT_PATH)} 2>&1 "
                    "| node /tmp/opencode-json-log-filter.js "
                    f'| tee -a "{AGENT_OUTPUT_LOG_PATH}"'
                ),
                timeout_seconds=completion_nudge_timeout_seconds(),
            )

        # Create the full script
        turn_status_check = f"""if [ "$OPENCODE_EXIT_CODE" -eq 1 ] && [ "$(cat /tmp/preloop-opencode-turn-status 2>/dev/null)" = "success" ]; then
    OPENCODE_EXIT_CODE=0
elif [ "$OPENCODE_EXIT_CODE" -eq 0 ] && [ "$(cat /tmp/preloop-opencode-turn-status 2>/dev/null)" != "success" ]; then
    echo "stream disconnected before completion" | tee -a "{AGENT_OUTPUT_LOG_PATH}" "{ATTEMPT_LOG_PATH}"
    OPENCODE_EXIT_CODE=1
fi
"""
        stream_recovery_block = build_stream_recovery_block(
            agent_label="opencode",
            exit_code_var="OPENCODE_EXIT_CODE",
            session_id_expr='"${_pl_sid:-}"',
            resume_probe="opencode run --help 2>&1 | grep -q -- '--session'",
            resume_command=(
                '$PRELOOP_RECOVERY_TIMEOUT opencode run --session "$_pl_recovery_sid" '
                f"--format json --print-logs --log-level WARN --model {opencode_model_arg} "
                f"{prompt_stdin_redirect(RECOVERY_PROMPT_PATH)} 2>&1 "
                "| node /tmp/opencode-json-log-filter.js "
                f'| tee -a "{AGENT_OUTPUT_LOG_PATH}" "{ATTEMPT_LOG_PATH}"\n'
                '    _pl_recovery_codes=("${PIPESTATUS[@]}")\n'
                "    OPENCODE_EXIT_CODE=${_pl_recovery_codes[0]:-1}\n"
                '    if [ "$OPENCODE_EXIT_CODE" -eq 0 ] && [ "${_pl_recovery_codes[1]:-0}" -ne 0 ]; then\n'
                "        OPENCODE_EXIT_CODE=${_pl_recovery_codes[1]}\n"
                "    fi\n" + turn_status_check
            ),
        )
        script = f"""
set -e

# Keep the container alive after execution for debugging.
# Controlled by AGENT_POST_EXEC_SLEEP (seconds, default 0 = disabled).
# Set to e.g. 600 to keep containers alive for 10 minutes.
_post_exec_sleep() {{
    _sleep=${{AGENT_POST_EXEC_SLEEP:-0}}
    if [ "$_sleep" -gt 0 ] 2>/dev/null; then
        echo ""
        echo "========================================="
        echo "Post-execution debug sleep: ${{_sleep}}s"
        echo "Container stays alive for inspection."
        echo "========================================="
        sleep "$_sleep"
    fi
}}
trap _post_exec_sleep EXIT

# ============================================================
# Flow Execution Information
# ============================================================
echo "=================================================="
echo "Flow Execution Started"
echo "=================================================="
echo "Execution ID: {execution_id}"
echo "Flow Name: {flow_name}"
echo "Agent Type: OpenCode"
echo "Model: {model}"
echo "Provider: {model_provider}"
echo "Start Time: $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
echo "=================================================="
echo ""

# Run initialization commands (git clone, custom commands) if any
{init_commands}
{enter_workspace}

# Restore a prior CLI session (correlated PR-comment resume), if the
# workspace snapshot carried one.
# Configure git to trust all directories (needed for cloned repos)
git config --global --add safe.directory '*'

# Install OpenCode CLI
{session_blocks.get("probe_home", "")}
{cli_install_command}
echo "PRELOOP_HARNESS_VERSION opencode $(opencode --version)"
echo "Agent working directory: $(pwd)"
printf '%s\n' {shlex.quote("Agent image reference: " + self.image)}
{session_blocks["decode"]}
{session_blocks["restore"]}

# Write OpenCode configuration outside the workspace after all clones.
# Ignore TMPDIR and inherited config paths, which can point into a checkout.
_pl_config_dir=$(mktemp -d /tmp/preloop-opencode.XXXXXXXXXX) || exit 1
OPENCODE_CONFIG="$_pl_config_dir/opencode.json"
(
umask 077
# Absolute clone paths are allowed. Fail closed even if /tmp itself is
# inside a worktree (including linked worktrees with a .git file).
_parent=$(cd -P "$_pl_config_dir" && pwd -P) || exit 1
while :; do
    if [ -e "$_parent/.git" ]; then
        echo "Cannot store OpenCode credentials inside a checkout" >&2
        exit 1
    fi
    [ -n "$_parent" ] || break
    _parent=${{_parent%/*}}
done
cat > "$OPENCODE_CONFIG" << OPENCODE_CONFIG_EOF
{opencode_config_shell}
OPENCODE_CONFIG_EOF
) || exit 1
{file_auth_unset}
# Normal, resumed, recovery and conversation invocations share this file.
export OPENCODE_CONFIG
# Project config otherwise merges later and can redirect authenticated requests
# or widen tool permissions. Leave project files intact and skip their discovery.
export OPENCODE_DISABLE_PROJECT_CONFIG=true
# On a fresh config directory OpenCode installs its plugin package with npm in
# the background, and npm then audits it. That package has thousands of
# versions, so the audit keeps OpenCode's only thread busy for a minute or two
# and can use all the memory of the run. An explicit `npm audit` still works.
export npm_config_audit="${{npm_config_audit:-false}}"

cat > /tmp/opencode-json-log-filter.js <<'JS'
const readline = require("node:readline");
const fs = require("node:fs");

const SENTINEL = "FLOW_EXECUTION_SUCCESS";

// The orchestrator persists this id on the execution (PRELOOP_AGENT_SESSION
// marker) so a later PR-comment resume can re-enter the same session.
const SESSION_FILE = "/tmp/preloop-cli-session-id";
const TURN_STATUS_FILE = "/tmp/preloop-opencode-turn-status";
fs.writeFileSync(TURN_STATUS_FILE, "incomplete");
let sessionSaved = false;

function eventName(event) {{
  return String(event.type || event.event || "").toLowerCase();
}}

// Persist the parent session only. OpenCode's JSON stream also carries
// nested subagent ids (task tool, child sessions); a recursive scan would
// first-win those and a later `--session` resume would re-enter the wrong
// context. Match the Python OPENCODE_SESSION_ID_RE length floor ({{4,}}).
function isSessionId(value) {{
  return typeof value === "string" && /^ses_[A-Za-z0-9]{{4,}}$/.test(value);
}}

function parentSessionId(event) {{
  if (!event || typeof event !== "object") {{
    return null;
  }}
  const name = eventName(event);
  // Pinned CLI run --format json emits these parent-only envelopes.
  if (["step_start", "step_finish", "text", "reasoning", "tool_use", "error"].includes(name)
      && isSessionId(event.sessionID)) {{
    return event.sessionID;
  }}
  if (name !== "session.idle" && name !== "session.created") {{
    return null;
  }}
  const info = event.properties && event.properties.info;
  if (!info || typeof info !== "object") {{
    return null;
  }}
  return isSessionId(info.id) ? info.id : null;
}}

function collectTextValues(value, name, output) {{
  if (Array.isArray(value)) {{
    for (const item of value) {{
      collectTextValues(item, name, output);
    }}
    return;
  }}

  if (!value || typeof value !== "object") {{
    return;
  }}

  const valueType = String(value.type || "").toLowerCase();
  for (const key of ["text", "content", "message"]) {{
    const text = value[key];
    if (
      typeof text === "string" &&
      (name.includes("error") ||
        name.includes("message") ||
        name.includes("part") ||
        name.includes("text") ||
        valueType === "text" ||
        valueType === "assistant" ||
        text.includes(SENTINEL))
    ) {{
      output.push(text);
    }}
  }}

  for (const nested of Object.values(value)) {{
    collectTextValues(nested, name, output);
  }}
}}

const rl = readline.createInterface({{ input: process.stdin }});

rl.on("line", (line) => {{
  if (!line) {{
    return;
  }}

  let event;
  try {{
    event = JSON.parse(line);
  }} catch {{
    console.log(line);
    return;
  }}

  if (!sessionSaved) {{
    const sessionId = parentSessionId(event);
    if (sessionId) {{
      try {{
        fs.writeFileSync(SESSION_FILE, sessionId + "\\n");
        sessionSaved = true;
      }} catch {{}}
    }}
  }}

  if (eventName(event) === "error") {{
    // OpenCode can emit a terminal error event and still exit zero.
    process.exitCode = 1;
    fs.writeFileSync(TURN_STATUS_FILE, "error");
  }} else if (eventName(event) === "step_finish" && event.part?.reason === "stop") {{
    // A later successful terminal step supersedes an earlier recovered error.
    process.exitCode = 0;
    fs.writeFileSync(TURN_STATUS_FILE, "success");
  }}
  const seen = new Set();
  const values = [];
  collectTextValues(event, eventName(event), values);
  for (const text of values) {{
    if (!text || seen.has(text)) {{
      continue;
    }}
    seen.add(text);
    for (const outputLine of text.split(/\\r?\\n/)) {{
      console.log(outputLine);
    }}
  }}
}});
JS

# Debug: Show config (with keys masked)
echo "=== OpenCode Configuration ==="
echo "Model: {model}"
echo "Provider: {model_provider}"
echo "MCP Server: $PRELOOP_MCP_URL"
echo "MCP Timeout: {mcp_timeout_ms}ms"
echo "Working Directory: $(pwd)"
echo "=============================="

# Reassemble the rendered prompt from its chunked environment transport.
# The prompt may originate from external events (webhooks, triggers) and
# could contain arbitrary text including shell metacharacters, so it never
# appears in this script: it travels as base64 in the environment and is
# decoded into a file here.
{prompt_block}

# Resume the prior CLI session when a correlated restart restored one;
# expands to nothing on a cold start.
{session_blocks["args"]}

# Signal to the orchestrator that the agent is about to start.
# Sentinel detection is suppressed until this marker is seen in logs.
echo "PRELOOP_AGENT_EXEC_START"
{build_stream_recovery_baseline_block()}

# Run OpenCode with the prompt.
# opencode run takes its message on stdin when no positional message is given,
# and runs non-interactively either way. The prompt is redirected from the
# materialized file rather than interpolated as `-- "$(cat ...)"`: that put the
# whole prompt into one execve string, which the kernel caps at
# MAX_ARG_STRLEN (128 KiB) and rejects with "argument list too long" from
# inside the container (issue #609). Nothing is passed positionally now, so
# the '--' guard against a leading hyphen is no longer needed.
# Auto-approve all permission requests to avoid hangs.
# --print-logs/--log-level WARN: surface opencode's internal logs on stderr —
# without this, fatal errors only land in log files inside the container and
# failures are undiagnosable from the captured log stream (issue #212).
# 2>&1 merges stderr into the filter pipe; the filter passes non-JSON lines
# through verbatim, so stderr text reaches the execution log in order.
{prompt_guard}
set +e
: > "{AGENT_OUTPUT_LOG_PATH}"
: > "{ATTEMPT_LOG_PATH}"
opencode run $OPENCODE_RESUME_ARGS --format json --print-logs --log-level WARN --model {opencode_model_arg} {prompt_redirect} 2>&1 | node /tmp/opencode-json-log-filter.js | tee -a "{AGENT_OUTPUT_LOG_PATH}" "{ATTEMPT_LOG_PATH}"
PIPE_CODES=("${{PIPESTATUS[@]}}")
OPENCODE_EXIT_CODE=${{PIPE_CODES[0]}}
FILTER_EXIT_CODE=${{PIPE_CODES[1]:-0}}
set -e
if [ "$FILTER_EXIT_CODE" -ne "0" ]; then
    echo "OpenCode JSON log filter exited with code: $FILTER_EXIT_CODE"
    if [ "$OPENCODE_EXIT_CODE" -eq 0 ]; then OPENCODE_EXIT_CODE=$FILTER_EXIT_CODE; fi
fi
{turn_status_check}
if [ "$OPENCODE_EXIT_CODE" -ne "0" ]; then
    echo "OpenCode command failed; see CLI output above."
fi

# Report this run's CLI session id so the orchestrator persists it for a
# later PR-comment resume.
{session_blocks["marker"]}
{stream_recovery_block}
echo ""
echo "=================================================="
echo "OpenCode CLI exited with code: $OPENCODE_EXIT_CODE"
echo "=================================================="
if [ {native_resume_guard} -eq 1 ] && [ "$OPENCODE_EXIT_CODE" -ne 0 ]; then
    echo 'PRELOOP_NATIVE_RESUME {{"mode":"resume_failed","reason":"native_cli_exit"}}'
    {session_blocks["pack"]}
    exit "$OPENCODE_EXIT_CODE"
fi
{completion_nudge_block}{session_blocks["pack"]}{post_exec_block}
# Exit with opencode's exit code
exit $OPENCODE_EXIT_CODE
"""
        if (execution_context.get("trigger_event_data") or {}).get("_conversation_id"):
            shared_driver = base64.b64encode(
                Path(__file__).with_name("conversation_runtime.py").read_bytes()
            ).decode()
            driver = base64.b64encode(
                Path(__file__).with_name("opencode_conversation.py").read_bytes()
            ).decode()
            script = script.split(
                "# Signal to the orchestrator that the agent is about to start."
            )[0]
            if opencode_config.get("plugin"):
                source_tools = base64.b64encode(
                    Path(__file__).with_name("opencode_source_tools.mjs").read_bytes()
                ).decode()
                script += f"""
printf '%s' '{source_tools}' | base64 -d > {SOURCE_TOOLS_PATH}"""
            script += f"""
printf '%s' '{driver}' | base64 -d > /tmp/preloop-opencode-conversation.py
printf '%s' '{shared_driver}' | base64 -d > /tmp/conversation_runtime.py
chmod 700 /tmp/preloop-opencode-conversation.py
echo PRELOOP_AGENT_EXEC_START
set +e
python3 /tmp/preloop-opencode-conversation.py {opencode_model_arg} {PROMPT_FILE_PATH} "${{PRELOOP_CLI_SESSION_ID:-}}" 2>&1 | tee -a "{AGENT_OUTPUT_LOG_PATH}"
OPENCODE_EXIT_CODE=${{PIPESTATUS[0]}}
set -e
{session_blocks["marker"]}
{session_blocks["pack"]}
{post_exec_block}
exit "$OPENCODE_EXIT_CODE"
"""
        return script

    def _build_provider_models_map(
        self,
        primary_local_id: str,
        primary_model: str,
        effective_provider: str,
        execution_context: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Build the provider ``models`` map for opencode.json.

        When the execution context carries ``authorized_gateway_models``
        (populated by the flow orchestrator from the account's full
        gateway-enabled inventory), every authorized model is registered so
        OpenCode's ``/models`` picker shows them all.  The primary model is
        always included even if the list is absent or empty.

        Args:
            primary_local_id: Provider-local id of the primary model.
            primary_model: Original (possibly qualified) primary model name.
            effective_provider: The provider id used in the config.
            execution_context: Execution context (may carry
                ``authorized_gateway_models``).

        Returns:
            Model names keyed by local id, with per-model SDK overrides when
            the gateway requires Responses.
        """
        models: Dict[str, Any] = {primary_local_id: {"name": primary_model}}

        if execution_context.get("model_api_protocol") == "responses":
            models[primary_local_id]["provider"] = {"npm": "@ai-sdk/openai"}

        # A model registered by hand is a model OpenCode's own registry knows
        # nothing about, so it has no context window for it either and falls
        # back to a conservative default (#851). Preloop knows the real one
        # from the model row or the vendored price catalog; anything it does
        # not know is left out rather than guessed.
        limits = limits_for_execution(execution_context)
        limit: Dict[str, int] = {}
        if limits.context_window is not None:
            limit["context"] = limits.context_window
        if limits.max_output_tokens is not None:
            limit["output"] = limits.max_output_tokens
        if limit:
            models[primary_local_id]["limit"] = limit
        else:
            logger.info(
                "No context window or output ceiling known for model %s "
                "(neither the model row nor the vendored price catalog has "
                "one); opencode keeps its own defaults",
                primary_model,
            )

        authorized: list[dict] = execution_context.get("authorized_gateway_models", [])
        for entry in authorized:
            alias = entry.get("alias", "")
            if not alias:
                continue
            local_id = _opencode_provider_local_model_id(alias, effective_provider)
            if not local_id:
                continue
            models.setdefault(local_id, {"name": entry.get("display_name") or alias})
            # Model-level npm wins over provider.npm in OpenCode. The native
            # OpenAI SDK's languageModel() uses Responses; the compatible SDK
            # continues to use chat for every other model in the same picker.
            if entry.get("api_protocol") == "responses":
                models[local_id]["provider"] = {"npm": "@ai-sdk/openai"}

        return models

    def _build_opencode_config(
        self,
        model: str,
        model_provider: str,
        execution_context: Dict[str, Any],
        mcp_timeout_ms: int,
    ) -> Dict[str, Any]:
        """
        Build the opencode.json configuration object.

        Configures the model provider and the Preloop MCP server connection.

        OpenCode expects:
        - model in "provider/model" format (e.g., "custom/glm-5")
        - provider section with api.name (adapter like "openai"), api.baseURL,
          and a models registry for custom endpoints

        Args:
            model: Model identifier (e.g., "glm-5", "claude-sonnet-4-20250514")
            model_provider: Provider name (e.g., "anthropic", "openai", "custom")
            execution_context: Execution context
            mcp_timeout_ms: MCP tool timeout in milliseconds

        Returns:
            Configuration dict to be serialized as opencode.json
        """
        gateway_enabled = bool(execution_context.get("model_gateway_enabled"))
        effective_model_provider = (
            execution_context.get("model_gateway_provider")
            if gateway_enabled
            else model_provider or execution_context.get("model_provider")
        ) or "anthropic"
        effective_model_provider = str(effective_model_provider).strip().lower()

        if gateway_enabled:
            model_endpoint = (
                gateway_url_for_api(
                    execution_context.get("model_gateway_url"), "openai"
                )
                or ""
            )
        else:
            model_endpoint = execution_context.get("model_endpoint") or ""

        # Fallback: resolve endpoint from environment if not set in the AI model.
        if (
            not model_endpoint
            and effective_model_provider
            and effective_model_provider != "openai"
        ):
            env_key = f"{effective_model_provider.upper().replace('-', '_')}_API_BASE"
            model_endpoint = os.getenv(env_key) or os.getenv("CUSTOM_API_BASE", "")

        # Local model id for provider registry lookup (must match the suffix of
        # ``model_qualified``, never a duplicated ``{provider}/{provider}/...``).
        model_local_id = _opencode_provider_local_model_id(
            model, effective_model_provider
        )
        # OpenCode splits the model field on "/" to get providerID/modelID.
        # Without the slash, it treats the entire string as the provider.
        model_qualified = f"{effective_model_provider}/{model_local_id}"

        mcp: Dict[str, Any] = {
            "preloop": {
                "type": "remote",
                "url": "$PRELOOP_MCP_URL",
                "headers": {
                    "Authorization": "Bearer $PRELOOP_API_TOKEN",
                },
                "timeout": mcp_timeout_ms,
                "enabled": True,
            }
        }

        management_only = bool(
            (execution_context.get("agent_config") or {}).get("management_only")
        )
        source = management_only and agent_source.available()
        config: Dict[str, Any] = {
            "$schema": "https://opencode.ai/config.json",
            "model": model_qualified,
            "small_model": model_qualified,
            "autoupdate": False,
            "share": "disabled",
            "enabled_providers": [effective_model_provider],
            "permission": {
                "*": "deny",
                **(_source_permissions() if source else {}),
                "preloop_preloop_call": "allow",
                "preloop_preloop_code_mode": "allow",
                "preloop_preloop_find_operations": "allow",
                "preloop_preloop_lookup": "allow",
                "preloop_preloop_assess": "allow",
                "preloop_preloop_guide": "allow",
                "preloop_preloop_propose_contribution": "allow",
            }
            if management_only
            else "allow",
            "mcp": mcp,
        }
        if source:
            config["plugin"] = [SOURCE_TOOLS_PATH]
            # A read would otherwise start, and download, a language server.
            config["lsp"] = False

        # Build the full provider models map.  When authorized_gateway_models
        # is present in the execution context all authorized models are
        # registered so OpenCode's model picker shows them.  The primary
        # model is always included regardless.
        provider_models = self._build_provider_models_map(
            model_local_id, model, effective_model_provider, execution_context
        )

        # Add provider configuration for custom/non-builtin endpoints.
        # OpenCode schema requires:
        #   npm   -- AI SDK adapter package (e.g. "@ai-sdk/openai-compatible")
        #   options.baseURL -- API endpoint
        #   models -- map of model-id -> {name}
        # ``timeout`` is OpenCode's whole-request LLM abort (see
        # _opencode_llm_timeout_ms); ``chunkTimeout`` is the SSE inter-chunk
        # inactivity abort in opencode >= 1.18 (ignored by older builds) and
        # gets the same budget so a long silent reasoning phase between
        # chunks is not treated as a dead stream.
        llm_timeout_ms = _opencode_llm_timeout_ms()
        if model_endpoint:
            if gateway_enabled and model_provider in ("google", "gemini"):
                config["provider"] = {
                    effective_model_provider: {
                        "npm": "@ai-sdk/openai-compatible",
                        "options": {
                            "baseURL": model_endpoint,
                            "apiKey": "$OPENAI_API_KEY",
                            "timeout": llm_timeout_ms,
                            "chunkTimeout": llm_timeout_ms,
                        },
                        "models": provider_models,
                    }
                }
            elif not gateway_enabled and model_provider in ("google", "gemini"):
                config["provider"] = {
                    effective_model_provider: {
                        "npm": "@ai-sdk/google",
                        "options": {
                            "baseURL": model_endpoint,
                            "apiKey": "$GOOGLE_API_KEY",
                            "timeout": llm_timeout_ms,
                            "chunkTimeout": llm_timeout_ms,
                        },
                        "models": provider_models,
                    }
                }
            else:
                config["provider"] = {
                    effective_model_provider: {
                        "npm": "@ai-sdk/openai-compatible",
                        "options": {
                            "baseURL": model_endpoint,
                            "apiKey": "$OPENAI_API_KEY",
                            "timeout": llm_timeout_ms,
                            "chunkTimeout": llm_timeout_ms,
                        },
                        "models": provider_models,
                    }
                }

        return config

    async def _start_kubernetes_pod(self, execution_context: Dict[str, Any]) -> str:
        """
        Override to add OpenCode-specific command to Kubernetes pod.

        Similar to Codex, we only set args (not command) to preserve the
        image's entrypoint that sets up the environment.
        """
        # Get the script to execute
        script = self._build_opencode_script(execution_context)

        # Store script in execution context
        execution_context["_opencode_script"] = script

        # Set command and args for Kubernetes.
        # Unlike codex-universal (whose ENTRYPOINT runs `exec bash "$@"`),
        # the OpenCode image has no shell-forwarding entrypoint, so we must
        # explicitly set the command to /bin/bash.
        execution_context["_container_command"] = ["/bin/bash"]
        execution_context["_container_args"] = ["-c", script]

        # Prepare OpenCode-specific environment variables
        opencode_env = await self._prepare_environment(execution_context)

        # Add account API token for Preloop MCP authentication
        account_api_token = execution_context.get("account_api_token")
        if account_api_token:
            opencode_env["PRELOOP_API_TOKEN"] = account_api_token
        else:
            self.logger.warning("No account API token provided for Preloop MCP access")

        # Set Preloop MCP URL (for Kubernetes)
        opencode_env["PRELOOP_MCP_URL"] = (
            os.getenv("PRELOOP_EXECUTION_API_URL", "").rstrip("/") + "/mcp/v1"
            if os.getenv("PRELOOP_EXECUTION_API_URL")
            else os.getenv(
                "PRELOOP_MCP_URL_K8S",
                os.getenv("PRELOOP_MCP_URL", "http://preloop-api:8000/mcp/v1"),
            )
        )

        # Add MCP_TOOL_TIMEOUT_SEC
        mcp_timeout = execution_context.get("_mcp_tool_timeout", 600)
        opencode_env["MCP_TOOL_TIMEOUT_SEC"] = str(mcp_timeout)
        self.logger.info(
            f"Set MCP_TOOL_TIMEOUT_SEC={mcp_timeout} for OpenCode (Kubernetes)"
        )

        # Add MCP configuration
        allowed_mcp_servers = execution_context.get("allowed_mcp_servers", [])
        allowed_mcp_tools = execution_context.get("allowed_mcp_tools", [])

        if allowed_mcp_servers or allowed_mcp_tools:
            mcp_env = MCPConfigService.generate_mcp_environment_vars(
                allowed_mcp_servers, allowed_mcp_tools
            )
            mcp_env.pop("PRELOOP_MCP_URL", None)
            opencode_env.update(mcp_env)

            mcp_config = MCPConfigService.generate_mcp_config(
                allowed_mcp_servers,
                allowed_mcp_tools,
                account_api_token=account_api_token,
                preloop_url=opencode_env["PRELOOP_MCP_URL"].removesuffix("/mcp/v1"),
            )
            opencode_env["MCP_CONFIG_JSON"] = json.dumps(mcp_config)

        execution_context["_agent_env"] = opencode_env

        # Call parent implementation
        return await super()._start_kubernetes_pod(execution_context)

    async def _prepare_environment(
        self, execution_context: Dict[str, Any]
    ) -> Dict[str, str]:
        """
        Prepare OpenCode-specific environment variables.

        OpenCode is provider-agnostic — set the API key env var that matches
        the configured provider (e.g. ANTHROPIC_API_KEY, OPENAI_API_KEY).

        Args:
            execution_context: Execution context

        Returns:
            Environment variables dict
        """
        env = {}

        # Add API key for the configured provider
        model_provider = execution_context.get("model_provider", "anthropic").lower()
        if execution_context.get("model_gateway_enabled"):
            gateway_provider = (
                execution_context.get("model_gateway_provider") or "preloop"
            ).lower()
            gateway_token = execution_context.get("model_gateway_token")
            if gateway_token:
                provider_env_key = (
                    f"{gateway_provider.upper().replace('-', '_')}_API_KEY"
                )
                env[provider_env_key] = gateway_token
                env["OPENAI_API_KEY"] = gateway_token
                env["PRELOOP_MODEL_GATEWAY_TOKEN"] = gateway_token
        elif "model_api_key" in execution_context:
            # Set the provider-specific env var
            provider_env_key = f"{model_provider.upper().replace('-', '_')}_API_KEY"
            env[provider_env_key] = execution_context["model_api_key"]

            # Also set OPENAI_API_KEY as fallback for OpenAI-compatible providers
            if model_provider != "openai":
                env["OPENAI_API_KEY"] = execution_context["model_api_key"]

        # HOME is set by the container setup (container.py) based on the
        # configured UID. Don't hardcode it here.

        # A held tool call must outlast the approval route it waits on.
        mcp_timeout = await resolve_mcp_tool_timeout(execution_context)
        env["MCP_TOOL_TIMEOUT"] = str(mcp_timeout)
        # Store timeout in context for use in config generation
        execution_context["_mcp_tool_timeout"] = mcp_timeout
        self.logger.info(f"MCP_TOOL_TIMEOUT set to {mcp_timeout}s")

        return env
