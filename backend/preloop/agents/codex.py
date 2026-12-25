"""OpenAI Codex CLI agent implementation."""

import inspect
import json
import logging
import os
import shlex
from typing import Any, Dict, Optional


from preloop.agents.resources import docker_memory_bytes
from preloop.services.codex_tool_profiles import (
    codex_tools_config,
    validate_codex_tools_config,
)
from preloop.utils.execve_limits import (
    PROMPT_FILE_PATH,
    build_prompt_materialization_shell,
    prompt_transport_env,
)
from preloop.services.flow_failure_category import FAILURE_CATEGORY_MODEL_CONFIG
from preloop.services.mcp_config_service import MCPConfigService
from preloop.services.model_api_protocol import CODEX_RESPONSES_REQUIRED
from preloop.services.model_context_limits import (
    ModelContextLimits,
    limits_for_execution,
)
from preloop.services.model_runtime_resolver import gateway_url_for_api
from preloop.services.stream_stall import (
    STREAM_IDLE_TIMEOUT_DEFAULT_SECONDS,
    STREAM_IDLE_TIMEOUT_LOG_PREFIX,
    resolve_stream_idle_timeout_seconds,
)

from .cli_session import (
    AGENT_SESSION_MARKER,
    build_session_archive_decode_shell,
    build_session_pack_shell,
    build_session_restore_shell,
    resume_cli_session,
)
from .codex_events import codex_event_filter_command
from .codex_model_catalog import (
    CODEX_CATALOG_VERSION,
    catalog_materialization_shell,
    custom_model_catalog,
)
from .errors import AgentStartError
from .completion_nudge import (
    AGENT_OUTPUT_LOG_PATH,
    NUDGE_PROMPT_PATH,
    build_completion_nudge_block,
    completion_nudge_enabled,
    completion_nudge_timeout_seconds,
)
from .stream_recovery import (
    ATTEMPT_LOG_PATH,
    RECOVERY_PROMPT_PATH,
    build_stream_recovery_baseline_block,
    build_stream_recovery_block,
)
from .container import (
    LIVE_NUDGE_LOG_PATH,
    LIVE_NUDGE_PROMPT_PATH,
    RUN_DEADLINE_EPOCH_CONTEXT_KEY,
    ContainerAgentExecutor,
)
from .images import DEFAULT_AGENT_IMAGES, default_agent_image
from .kubernetes import detect_kubernetes_environment

logger = logging.getLogger(__name__)

#: Efforts the Codex CLI accepts in ``model_reasoning_effort``. Anything else
#: is dropped rather than written, so a routing preference can never make
#: config.toml unparseable.
CODEX_REASONING_EFFORTS = ("minimal", "low", "medium", "high")
CODEX_MCP_STARTUP_TIMEOUT_SECONDS = 60

#: Extra sessions a native-result read-only review gets when a session ends
#: without reading the bound change. One covers a sporadic early stop; a
#: second tells a sporadic stop from a model that will not use its tools on
#: this route. More would only spend the flow's timeout on the same answer.
#: This is a behaviour, not a budget: every session runs inside the flow's
#: existing timeout and model budget.
REVIEW_INSPECTION_CONTINUATIONS = 2

#: Written to the agent log before each continuation session.
REVIEW_CONTINUATION_MARKER = "PRELOOP_REVIEW_CONTINUATION"

#: Continuation prompts are written by root, which also runs the checks, while
#: the Codex session runs as the unprivileged agent user. They live in a
#: private directory created by ``mktemp -d`` (owned by root, mode 0700) so
#: the agent cannot plant a link at a predictable path for root to follow.
CONTINUATION_DIR_SETUP = (
    '_pl_cont_dir="${_pl_cont_dir:-$(mktemp -d /tmp/preloop-continuation.XXXXXX)}"'
)
REVIEW_CONTINUATION_PATH = "$_pl_cont_dir/review-continuation.txt"

#: Extra sessions a native-result run gets when its final answer does not
#: match the result schema (a missing required field, a value outside an
#: enum, a wrong type, or no JSON). Upstreams that only offer JSON mode do
#: not enforce the schema, so a substantive review can still omit a field.
#: Like the inspection continuations, every session runs inside the flow's
#: existing timeout and model budget.
NATIVE_RESULT_REPAIR_CONTINUATIONS = 2

#: A repair session is not started with less of the run's budget left than
#: this, and each one is stopped this many seconds before the budget ends so
#: the controller can still capture what the previous session wrote.
NATIVE_RESULT_REPAIR_MIN_SECONDS = 30
NATIVE_RESULT_REPAIR_MARGIN_SECONDS = 10

NATIVE_RESULT_REPAIR_PATH = "$_pl_cont_dir/result-repair.txt"

#: One more session a native-result review gets when the inspection
#: continuations are used up, the latest session still did not read the bound
#: change, and its answer is missing, not JSON or does not match the schema
#: (typically a progress note). The session is told both things and must do
#: both. It is not a third inspection continuation: a session that did not
#: inspect but answered in the schema's shape gets none.
UNINSPECTED_REPAIR_CONTINUATIONS = 1
UNINSPECTED_REPAIR_REASON = "uninspected_invalid_result"

#: Most sessions a run can start after its first one.
MAX_EXTRA_SESSIONS = (
    REVIEW_INSPECTION_CONTINUATIONS
    + UNINSPECTED_REPAIR_CONTINUATIONS
    + NATIVE_RESULT_REPAIR_CONTINUATIONS
)

#: Which command forms the inspection check accepts, in words a model can act
#: on. Without it a model continued after ``git diff --stat`` runs it again.
INSPECTION_FORMS = (
    "Run `git diff {base}...{head}` as its own command (or last in a `&&` "
    "chain) and read the patch it prints. Write both SHAs out; `HEAD` does not "
    "count. These do not count: `--stat`, `--name-only`, `--name-status`, "
    "`--numstat` or `--quiet` (a summary, not the patch), piping the diff into "
    "another command, redirecting its output, or a diff followed by `;` and "
    "more commands. Reading the changed files with `cat <path>` also counts."
)

#: What the inspection check requires, as the combined continuation says it.
INSPECTION_REQUIREMENT = (
    "The check needs at least one successful command in this session that "
    "reads the bound change. "
    + INSPECTION_FORMS
    + " Bound head_sha: {head}; bound base_sha: {base}; base ref: "
    "{base_ref}. {result_bindings}Directory listings and revision queries do "
    "not count."
)

REVIEW_CONTINUATION_PROMPT = (
    """

---
Your previous attempt did not read the bound change. Before answering, read \
it. """
    + INSPECTION_FORMS
    + """ Bound head_sha: {head}; \
bound base_sha: {base}; base ref: {base_ref}. {result_bindings}Return a \
substantive review: actionable findings with evidence and fixes, or a clear \
no-issues conclusion. Directory listings and revision queries are not a review.
"""
)


def codex_flow_write_approvals(server: str) -> str:
    """Render per-tool approvals for a flow's own writes under read-only.

    The read-only sandbox runs Codex with ``approval_policy = "never"``.
    Codex then refuses any MCP tool whose annotations call for approval
    (``destructiveHint: true``, or neither read-only nor closed-world)
    before the call reaches Preloop. ``approval_mode = "approve"`` on a
    ``[mcp_servers.<server>.tools.<tool>]`` table skips that client-side
    prompt for one tool, so a flow can still save its own state and file a
    proposal. Every other tool keeps Codex's default (``auto``) and the
    shell stays disabled. Preloop's server-side approval policy still
    applies to these calls.

    Args:
        server: Name of the Preloop MCP server in the Codex config.

    Returns:
        TOML tables to append after the server's own table.
    """
    from preloop.tools.builtin_defs import READ_ONLY_SANDBOX_FLOW_WRITES

    return "".join(
        f'[mcp_servers.{server}.tools.{tool}]\napproval_mode = "approve"\n'
        for tool in READ_ONLY_SANDBOX_FLOW_WRITES
    )


class CodexAgent(ContainerAgentExecutor):
    """
    OpenAI Codex CLI agent executor.

    Runs OpenAI's Codex CLI tool (https://github.com/openai/codex) in a Docker
    container for autonomous coding tasks.
    """

    # Codex sessions are one-shot containers, so "resume" is a fresh
    # invocation with prior context — validated for the orchestrator's
    # completion-confirmation round (see AgentExecutor for semantics).
    supports_confirmation_nudge = True

    # `codex exec resume --last` re-enters the rollout the container just
    # recorded, so the completion reminder happens in the same container and
    # workspace instead of starting a second session.
    supports_inplace_completion_nudge = True

    # How the no-progress guard reminds a run that is STILL going (#851).
    # The same resume entry point, started detached from the control plane
    # while the first `codex exec` is still working. It reads the rollout the
    # running session has recorded so far, so the reminder starts from that
    # context rather than from nothing; whether the CLI continues that
    # session or forks a second one from its recorded state is the CLI's
    # business and this code does not depend on the answer. The model and
    # provider come from ~/.codex/config.toml, which this container already
    # wrote, so the command carries no configuration of its own. The
    # reminder is only ever sent to a run that has changed nothing, its
    # output goes to a log of its own so it cannot write the completion
    # sentinel into the transcript the original session is judged on, and
    # the guard stops the run anyway if nothing changes, so the worst case
    # of two codex processes in one workspace is bounded by the grace
    # period.
    # Set in ``_build_codex_script`` for the execution that is about to
    # start. No class-level command: a nudge delivered before that
    # assignment must not resume a locked run under ``--yolo``.
    live_nudge_command: Optional[str] = None

    def __init__(self, config: Dict[str, Any]):
        """
        Initialize Codex agent.

        Args:
            config: Agent configuration including:
                - model: OpenAI model to use (default: gpt-5.4)
                - custom settings for Codex CLI
        """
        image = default_agent_image("codex") or DEFAULT_AGENT_IMAGES["codex"]

        # Auto-detect Kubernetes environment or use explicit env var
        use_k8s = self._detect_kubernetes_environment()

        super().__init__(
            agent_type="codex",
            config=config,
            image=image,
            use_kubernetes=use_k8s,
        )

    def _detect_kubernetes_environment(self) -> bool:
        """Auto-detect Kubernetes vs Docker. See detect_kubernetes_environment."""
        return detect_kubernetes_environment()

    async def start(self, execution_context: Dict[str, Any]) -> str:
        """
        Start Codex agent with specialized configuration.

        Args:
            execution_context: Execution context

        Returns:
            Container ID or pod name
        """
        # Enhance execution context with Codex-specific settings
        codex_context = execution_context.copy()

        # Extract Codex config
        agent_config = execution_context.get("agent_config", {})

        # Set Codex model - prefer model_identifier from AIModel, fall back to agent_config
        model_identifier = execution_context.get("model_identifier")
        agent_model = agent_config.get("model")

        self.logger.info(
            f"Codex model resolution: model_identifier={model_identifier}, "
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
            or "gpt-5.4"
        )
        codex_context["codex_model"] = model

        self.logger.info(f"Starting Codex CLI with model={model}")

        # Start the container with enhanced context
        return await super().start(codex_context)

    async def _start_docker_container(self, execution_context: Dict[str, Any]) -> str:
        """
        Start Codex CLI in a Docker container.

        Args:
            execution_context: Execution context

        Returns:
            Container ID
        """
        execution_id = execution_context["execution_id"]

        # Log execution context for debugging
        self.logger.info(
            f"_start_docker_container called with codex_model={execution_context.get('codex_model')}, "
            f"model_identifier={execution_context.get('model_identifier')}, "
            f"has_model_api_key={('model_api_key' in execution_context)}"
        )

        # Prepare Codex-specific environment variables
        env = await self._prepare_environment(execution_context)

        # Add account API token for Preloop MCP authentication (always for Codex)
        account_api_token = execution_context.get("account_api_token")
        if account_api_token:
            env["PRELOOP_API_TOKEN"] = account_api_token
        else:
            self.logger.warning("No account API token provided for Preloop MCP access")

        # Set Preloop MCP URL (defaults to host.docker.internal for container access)
        env["PRELOOP_MCP_URL"] = os.getenv(
            "PRELOOP_MCP_URL", "http://host.docker.internal:8000/mcp/v1"
        )

        # Add MCP_TOOL_TIMEOUT_SEC for config.toml substitution
        # This is retrieved from the execution context (set by _prepare_environment)
        mcp_timeout = execution_context.get("_mcp_tool_timeout", 600)
        env["MCP_TOOL_TIMEOUT_SEC"] = str(mcp_timeout)
        self.logger.info(f"Set MCP_TOOL_TIMEOUT_SEC={mcp_timeout} for config.toml")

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

        # Build the Codex script using shared method
        script = self._build_codex_script(execution_context)

        # Determine working directory based on git clone configuration
        working_dir = "/workspace"
        git_clone_config = execution_context.get("git_clone_config")
        if git_clone_config:
            repositories = git_clone_config.get("repositories", [])
            if repositories:
                # Use the first repository's clone path as working directory
                clone_path = repositories[0].get("clone_path", "/workspace")
                if clone_path.startswith("/"):
                    # Absolute path
                    working_dir = clone_path
                else:
                    # Relative path - prepend /workspace/
                    working_dir = f"/workspace/{clone_path}"
                self.logger.info(
                    f"Setting Codex working directory to git repository: {working_dir}"
                )

        # Extract model for logging
        model = (
            execution_context.get("codex_model")
            or execution_context.get("model_identifier")
            or "gpt-5.4"
        )

        self.logger.info(
            f"Container config: model={model}, "
            f"has_api_key={'OPENAI_API_KEY' in env}, "
            f"env_vars={list(env.keys())}"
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
            # Don't override entrypoint - let codex-universal image configure environment
            # The entrypoint drops into bash, so pass -c and script as arguments to bash
            "Cmd": ["-c", script],
            "WorkingDir": working_dir,  # Set to git repo if configured, otherwise /workspace
            "Labels": {
                "preloop.flow_id": execution_context["flow_id"],
                "preloop.execution_id": execution_id,
                "preloop.agent_type": self.agent_type,
            },
            "HostConfig": {
                "AutoRemove": False,  # Keep container for log retrieval
                "NetworkMode": execution_context.get("environment_network")
                or os.getenv("AGENT_NETWORK_MODE", "bridge"),  # Use bridge by default
                # Resource limits
                "Memory": docker_memory_bytes(os.getenv("AGENT_MEMORY_LIMIT", "4g")),
                "CpuQuota": int(os.getenv("AGENT_CPU_QUOTA", "100000")),
            },
        }

        from preloop.agents.credential_bootstrap import bootstrap_source

        container_config["Entrypoint"] = [
            "python3",
            "-c",
            bootstrap_source(),
            "/opt/entrypoint.sh",
        ]
        return await self._launch_docker_container(container_config, execution_context)

    def _build_cli_session_blocks(
        self, execution_context: Dict[str, Any]
    ) -> Dict[str, str]:
        """Shell blocks for native CLI session persistence (Codex flavor).

        See OpenCodeAgent._build_cli_session_blocks for the shared design.
        Codex differences: the session id is the verified root execution
        under ``$CODEX_HOME/sessions`` (``capture_codex_session_id``), never
        a newer child rollout, and the resume flag is ``codex exec resume``.
        """
        blocks: Dict[str, str] = {
            "decode": "",
            "restore": "",
            "args": "",
            "capture": "",
            "pack": "",
        }
        restore_guard = ""
        if not execution_context.get("confirmation_nudge"):
            restore_guard = (
                'if [ "${PRELOOP_CLI_SESSION_RESTORED:-0}" -eq 1 ]; then\n'
                '    _pl_codex_sid="${PRELOOP_CLI_SESSION_ID:-}"\n'
                "fi\n"
            )
        import inspect

        from .session_manifest import capture_codex_session_id

        capture_source = inspect.getsource(capture_codex_session_id)
        blocks["capture"] = f"""
# Capture one explicit parent CLI conversation, never a newer child rollout.
_pl_codex_sid=""
{restore_guard}_pl_codex_sid=$(python3 - "$CODEX_HOME/sessions" "$_pl_codex_sid" <<'PRELOOP_CODEX_CAPTURE_PY' || true
import json
import re
import sys
from pathlib import Path
class SessionRestoreError(ValueError):
    pass
{capture_source}
try:
    sid = capture_codex_session_id(Path(sys.argv[1]), sys.argv[2] or None)
    if re.fullmatch(r"[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}", sid):
        print(sid)
except Exception:
    pass
PRELOOP_CODEX_CAPTURE_PY
)
if [ -n "$_pl_codex_sid" ]; then
    echo "{AGENT_SESSION_MARKER} codex $_pl_codex_sid"
fi
"""
        blocks["pack"] = build_session_pack_shell(
            "codex", '"$CODEX_HOME/sessions"', excludes=("auth.json",)
        )
        if execution_context.get("confirmation_nudge"):
            return blocks

        cli_session_archive = execution_context.get("cli_session_restore_archive")
        if isinstance(cli_session_archive, (bytes, bytearray)) and cli_session_archive:
            blocks["decode"] = build_session_archive_decode_shell(
                bytes(cli_session_archive)
            )
        blocks["restore"] = build_session_restore_shell(
            "codex", '"$CODEX_HOME/sessions"'
        )
        session_id = resume_cli_session(execution_context, "codex")
        # Single quotes are safe: the id passed strict validation and cannot
        # contain quote characters.
        session_id_literal = f"'{session_id}'" if session_id else "''"
        blocks["args"] = f"""
PRELOOP_CLI_SESSION_ID={session_id_literal}
CODEX_RESUME_ARGS=""
if [ "$PRELOOP_CLI_SESSION_RESTORED" -eq 1 ] && [ -n "$PRELOOP_CLI_SESSION_ID" ] \\
    && codex exec --help 2>&1 | grep -qw resume; then
    CODEX_RESUME_ARGS="resume $PRELOOP_CLI_SESSION_ID"
elif [ "$PRELOOP_CLI_SESSION_RESTORED" -eq 1 ]; then
    echo "PRELOOP_NATIVE_RESUME resume_failed: explicit Codex resume unavailable"
    exit 1
fi
"""
        from .session_runtime import native_session_blocks

        native = native_session_blocks(
            execution_context, "codex", '"$CODEX_HOME/sessions"', '"$_pl_codex_sid"'
        )
        if native:
            # Keep the fail-closed parent selector. Native checkpoint
            # capture raises on ambiguity and would abort the script.
            capture = blocks["capture"]
            blocks.update(native)
            blocks["capture"] = capture
        return blocks

    def _build_codex_script(self, execution_context: Dict[str, Any]) -> str:
        """
        Build the Codex initialization and execution script.

        This script is used by both Docker and Kubernetes modes.

        Args:
            execution_context: Execution context

        Returns:
            Shell script to execute
        """
        from preloop.services.native_result import (
            COLD_START_MESSAGE,
            cold_start_context,
        )

        # Native-result rounds always start cold: resume has no schema flag.
        execution_context, stripped = cold_start_context(execution_context)
        if stripped:
            logger.warning(
                "%s (execution %s)",
                COLD_START_MESSAGE,
                execution_context.get("execution_id"),
            )
        # Pin the CLI independently of the universal toolchain image. A version
        # upgrade is explicit; manifests reject incompatible restored state.
        cli_version = str(
            (execution_context.get("agent_config") or {}).get(
                "codex_cli_version", CODEX_CATALOG_VERSION
            )
        )
        import re

        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", cli_version):
            raise ValueError("codex_cli_version must be an exact release version")
        shell_locked = self._shell_locked(execution_context)
        tool_profile = validate_codex_tools_config(
            execution_context.get("agent_config") or {}
        )
        sandbox_flags = self._codex_sandbox_flags(shell_locked)
        attach_mcp = self._attach_preloop_mcp(execution_context)
        stream_idle_timeout_seconds = resolve_stream_idle_timeout_seconds(
            execution_context.get("agent_config"),
            execution_context.get("flow_timeout_seconds"),
        )
        # The live reminder is delivered later on this same executor. A
        # read-only run must not resume under --yolo.
        from .codex_native_hook import AGENT_LAUNCHER_PATH

        self.live_nudge_command = "bash -c " + shlex.quote(
            "set -o pipefail; _pl_as_agent=; "
            f"if [ -x {AGENT_LAUNCHER_PATH} ]; then _pl_as_agent={AGENT_LAUNCHER_PATH}; fi; "
            "$_pl_as_agent codex exec resume --last --json --skip-git-repo-check "
            f"{sandbox_flags} "
            f'"$(cat {LIVE_NUDGE_PROMPT_PATH})" 2>&1 | '
            f"{codex_event_filter_command()} >> {LIVE_NUDGE_LOG_PATH}"
        )
        event_filter = codex_event_filter_command()
        native_result_setup, native_result_args = self._native_result_output(
            execution_context
        )
        prompt = execution_context["prompt"]
        native_resume_guard = (
            '"0"'
            if execution_context.get("confirmation_nudge")
            else '"${PRELOOP_CLI_SESSION_RESTORED:-0}"'
        )
        model = (
            execution_context.get("model_gateway_model_alias")
            if execution_context.get("model_gateway_enabled")
            else None
        ) or (
            execution_context.get("codex_model")
            or execution_context.get("model_identifier")
            or "gpt-5.4"
        )
        model_provider = (
            execution_context.get("model_gateway_provider")
            if execution_context.get("model_gateway_enabled")
            else execution_context.get("model_provider", "openai")
        )
        model_provider = (model_provider or "openai").lower()
        if (
            not execution_context.get("model_gateway_enabled")
            and model_provider != "openai"
            and execution_context.get("model_api_protocol") != "responses"
        ):
            raise AgentStartError(
                CODEX_RESPONSES_REQUIRED, category=FAILURE_CATEGORY_MODEL_CONFIG
            )
        model_endpoint = (
            gateway_url_for_api(execution_context.get("model_gateway_url"), "openai")
            if execution_context.get("model_gateway_enabled")
            else execution_context.get("model_endpoint")
        ) or ""

        # Fallback: resolve endpoint from environment if not set in the AI model.
        # Checks {PROVIDER}_API_BASE (e.g. ZAI_API_BASE) then CUSTOM_API_BASE.
        if not model_endpoint and model_provider and model_provider != "openai":
            env_key = f"{model_provider.upper().replace('-', '_')}_API_BASE"
            model_endpoint = os.getenv(env_key) or os.getenv("CUSTOM_API_BASE", "")

        # The prompt is NOT interpolated into this script. It arrives as
        # base64 chunks in the environment and is reassembled into
        # PROMPT_FILE_PATH by the block below, then piped into `codex exec`
        # from that file. Escaping it into the script text was both a
        # correctness hazard (every quote, backtick and dollar sign in a
        # webhook-supplied PR body had to be escaped exactly right) and the
        # reason the script could cross MAX_ARG_STRLEN: see
        # preloop.utils.execve_limits.
        prompt_block = build_prompt_materialization_shell(prompt)

        # Prepare initialization commands (git clone, custom commands)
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
# Run post-execution commands (push, PR/MR) if codex succeeded
if [ "$CODEX_EXIT_CODE" -eq "0" ]; then
    echo "========================================="
    echo "Running post-execution git operations..."
    echo "========================================="
    {post_exec_commands}
fi
"""

        # In-place completion nudge, emitted BEFORE the post-execution git
        # block so it can never re-run a push. `codex exec resume --last`
        # re-enters the rollout this container just wrote, so the reminder
        # is one short exchange in the same workspace rather than a second
        # session with a second clone.
        completion_nudge_block = ""
        if completion_nudge_enabled(execution_context):
            completion_nudge_block = build_completion_nudge_block(
                agent_label="codex",
                exit_code_var="CODEX_EXIT_CODE",
                resume_probe="codex exec --help 2>&1 | grep -qw resume",
                resume_command=(
                    '$PRELOOP_NUDGE_TIMEOUT $PRELOOP_AS_AGENT codex exec resume "$_pl_codex_sid" '
                    "--json --skip-git-repo-check "
                    f'--model "{model}" {sandbox_flags} '
                    f'"$(cat {NUDGE_PROMPT_PATH})" 2>&1 '
                    f'| {event_filter} | tee -a "{AGENT_OUTPUT_LOG_PATH}"\n'
                    '        _pl_nudge_codes=("${PIPESTATUS[@]}")\n'
                    '        ( if [ "${_pl_nudge_codes[0]:-1}" -ne 0 ]; then '
                    'exit "${_pl_nudge_codes[0]:-1}"; '
                    'else exit "${_pl_nudge_codes[1]:-1}"; fi )'
                ),
                timeout_seconds=completion_nudge_timeout_seconds(),
            )

        cli_install_command = (
            (
                "command -v codex >/dev/null || exit 78; "
                f'test "$(codex --version)" = "codex-cli {cli_version}" || '
                "{ echo PRELOOP_SETUP_FAILED environment_harness_version_mismatch; exit 78; }"
            )
            if self.environment_profile
            # Checkpoint setup leaves umask 077. Keep credentials private,
            # but make the public CLI package executable by the agent.
            else f"(umask 022; npm install -g @openai/codex@{cli_version})"
        )

        # Get execution details for logging
        execution_id = execution_context.get("execution_id", "unknown")
        flow_name = execution_context.get("flow_name", "unknown")

        auth_block = self._build_codex_auth_config(
            model,
            model_provider,
            model_endpoint,
            limits_for_execution(execution_context),
            (execution_context.get("model_parameters") or {}).get("reasoning_effort"),
            attach_mcp=attach_mcp,
            shell_locked=shell_locked,
            stream_idle_timeout_seconds=stream_idle_timeout_seconds,
            cli_version=cli_version,
            codex_tools=tool_profile,
        )
        # Native OpenAI writes no provider block, so the bound is not ours
        # to report there.
        idle_bound_line = (
            f'echo "{STREAM_IDLE_TIMEOUT_LOG_PREFIX}{stream_idle_timeout_seconds}"'
            if model_provider != "openai"
            else ""
        )
        if attach_mcp:
            mcp_status_line = 'echo "MCP Server: $PRELOOP_MCP_URL"'
        else:
            mcp_status_line = 'echo "MCP Server: not attached"'

        # Native CLI session persistence blocks (mostly empty on cold start).
        session_blocks = self._build_cli_session_blocks(execution_context)

        # Native shell commands go through the Preloop PreToolUse hook, as on
        # a private-runner host profile. ``sandbox_type: read-only`` has no
        # shell tool, so it gets no hook; read-only publication does not.
        from .codex_native_hook import (
            codex_agent_user_block,
            codex_native_hook_block,
            codex_reclaim_workspace_block,
        )

        reclaim_block = codex_reclaim_workspace_block()

        native_hook_block = (
            ""
            if shell_locked
            else codex_native_hook_block(
                required=bool(execution_context.get("native_hook_required")),
                inspection=self._inspection_target(execution_context),
            )
        )

        # Create the full script
        stream_recovery_block = build_stream_recovery_block(
            agent_label="codex",
            exit_code_var="CODEX_EXIT_CODE",
            session_id_expr='"${_pl_codex_sid:-}"',
            resume_probe="codex exec --help 2>&1 | grep -qw resume",
            resume_command=(
                '$PRELOOP_RECOVERY_TIMEOUT $PRELOOP_AS_AGENT codex exec resume "$_pl_recovery_sid" '
                f'--json --skip-git-repo-check --model "{model}" {sandbox_flags} '
                f'"$(cat {RECOVERY_PROMPT_PATH})" 2>&1 '
                f'| {event_filter} | tee -a "{AGENT_OUTPUT_LOG_PATH}" "{ATTEMPT_LOG_PATH}"\n'
                '    _pl_recovery_codes=("${PIPESTATUS[@]}")\n'
                "    CODEX_EXIT_CODE=${_pl_recovery_codes[0]:-1}\n"
                '    if [ "$CODEX_EXIT_CODE" -eq 0 ]; then\n'
                "        CODEX_EXIT_CODE=${_pl_recovery_codes[1]:-1}\n"
                "    fi"
            ),
        )
        self.supports_confirmation_nudge = not bool(native_result_args)
        if native_result_args:
            self.live_nudge_command = ""
            # Resume does not accept --output-schema in the pinned CLI. Do not
            # turn a failed native-result request into an unconstrained round.
            stream_recovery_block = ""
            completion_nudge_block = ""
        inspection_continuation_block = self._review_inspection_continuation_block(
            execution_context,
            event_filter=event_filter,
            model=model,
            sandbox_flags=sandbox_flags,
        )
        result_repair_block = self._native_result_repair_block(
            execution_context,
            event_filter=event_filter,
            model=model,
            sandbox_flags=sandbox_flags,
        )

        script = f"""
set -e

# Materialize the rendered prompt from its chunked environment transport.
# Runs before anything else so a dropped chunk fails the run immediately,
# rather than after a clone and a model call.
{prompt_block}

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
echo "Agent Type: Codex"
echo "Model: {model}"
echo "Start Time: $(date -u '+%Y-%m-%d %H:%M:%S UTC')"
echo "=================================================="
echo ""

# Run initialization commands (git clone, custom commands) if any
{init_commands}
{enter_workspace}

# Restore a prior CLI session (correlated PR-comment resume), if the
# workspace snapshot carried one.
export CODEX_HOME="${{CODEX_HOME:-$HOME/.codex}}"

# Configure git to trust all directories (needed for cloned repos)
git config --global --add safe.directory '*'

# Configure Codex CLI in the universal image
{cli_install_command}
echo "PRELOOP_HARNESS_VERSION codex $(codex --version)"
echo "Agent working directory: $(pwd)"
printf '%s\n' {shlex.quote("Agent image reference: " + self.image)}
{session_blocks["decode"]}
{session_blocks["restore"]}

# Verify API key is set
if [ -z "$OPENAI_API_KEY" ]; then
    echo "ERROR: OPENAI_API_KEY is not set"
    exit 1
fi

# Configure Codex CLI authentication
mkdir -p ~/.codex

"""
        script = (
            script
            + auth_block
            + """
# Setup writes this fragment before this script replaces config.toml.
# Re-attach it so the browser MCP entry survives that replacement.
if [ -f "${HOME}/.codex/preloop-browser-mcp.toml" ]; then
  printf '\\n' >> ~/.codex/config.toml
  cat "${HOME}/.codex/preloop-browser-mcp.toml" >> ~/.codex/config.toml
fi
"""
            + native_hook_block
            # Root wrote the configuration and trusted the hook; Codex itself
            # runs as the unprivileged agent user (#2142).
            + codex_agent_user_block()
            + f"""
# Debug: Show config files (with API key masked)
echo "=== Codex Configuration ==="
echo "Model: {model}"
echo "Provider: {model_provider}"
{mcp_status_line}
echo "=========================="
{idle_bound_line}
# Name the reason on each reconnect. Without this target at warn, Codex's
# "Reconnecting... n/m" lines do not say why, and the idle reason is only
# printed after every retry is spent. The orchestrator reads it to say a
# timed-out run was waiting on a silent stream (issue #872).
export RUST_LOG="${{RUST_LOG:-error}},codex_core::responses_retry=warn"

# Resume the prior CLI session when a correlated restart restored one;
# expands to nothing on a cold start.
{session_blocks["args"]}

# Signal to the orchestrator that the agent is about to start.
# Sentinel detection is suppressed until this marker is seen in logs.
echo "PRELOOP_AGENT_EXEC_START"
{build_stream_recovery_baseline_block()}

# Run codex in non-interactive mode with the prompt.
# The output is tee'd so the in-place completion nudge can check for the
# success sentinel on a line of its own, exactly as the orchestrator does.
# PIPESTATUS[1] is codex's own exit code (cat | codex | filter | tee).
set +e
: > "{AGENT_OUTPUT_LOG_PATH}"
: > "{ATTEMPT_LOG_PATH}"
{native_result_setup}
cat "{PROMPT_FILE_PATH}" | $PRELOOP_AS_AGENT codex exec $CODEX_RESUME_ARGS {native_result_args + " " if native_result_args else ""}--json --skip-git-repo-check --model "{model}" {sandbox_flags} 2>&1 | {event_filter} | tee -a "{AGENT_OUTPUT_LOG_PATH}" "{ATTEMPT_LOG_PATH}"
CODEX_PIPE_CODES=("${{PIPESTATUS[@]}}")
CODEX_EXIT_CODE=${{CODEX_PIPE_CODES[1]:-1}}
if [ "$CODEX_EXIT_CODE" -eq 0 ]; then
    CODEX_EXIT_CODE=${{CODEX_PIPE_CODES[2]:-1}}
fi
set -e
{session_blocks["capture"]}
{stream_recovery_block}
if [ {native_resume_guard} -eq 1 ] && [ "$CODEX_EXIT_CODE" -ne 0 ]; then
    echo 'PRELOOP_NATIVE_RESUME {{"mode":"resume_failed","reason":"native_cli_exit"}}'
    {reclaim_block}
    {session_blocks["pack"]}
    exit "$CODEX_EXIT_CODE"
fi
{inspection_continuation_block}{result_repair_block}{completion_nudge_block}{reclaim_block}{self._native_result_capture_block(execution_context)}{session_blocks["pack"]}{post_exec_block}
# Exit with codex's exit code
exit $CODEX_EXIT_CODE
"""
        )
        return script

    async def _start_kubernetes_pod(self, execution_context: Dict[str, Any]) -> str:
        """
        Override to add Codex-specific command to Kubernetes pod.

        The base class creates the pod but doesn't set command/args, which causes
        codex-universal to drop into a bash shell. We need to override this to
        provide the script as command arguments.

        IMPORTANT: We only set args, NOT command. Setting command would override
        the image's ENTRYPOINT, which sets up PATH and other environment variables.
        By only setting args, the entrypoint runs first (sets up environment), then
        passes our args to bash for execution.
        """
        # Get the script to execute
        script = self._build_codex_script(execution_context)

        # Store script in execution context so base class can access it if needed
        execution_context["_codex_script"] = script

        # Set args for Kubernetes - these will be passed to the image's entrypoint
        # The entrypoint sets up the environment and then executes: bash "$@"
        # So our args become: bash -c "script"
        execution_context["_container_args"] = ["-c", script]
        execution_context["_credential_bootstrap_entrypoint"] = "/opt/entrypoint.sh"
        # Don't set _container_command - let the image's entrypoint run

        # Prepare Codex-specific environment variables and store in context
        # The base class will merge these with its default env vars
        codex_env = await self._prepare_environment(execution_context)

        # Add account API token for Preloop MCP authentication (always for Codex)
        account_api_token = execution_context.get("account_api_token")
        if account_api_token:
            codex_env["PRELOOP_API_TOKEN"] = account_api_token
        else:
            self.logger.warning("No account API token provided for Preloop MCP access")

        # Set Preloop MCP URL (for Kubernetes, use the service DNS name or external URL)
        codex_env["PRELOOP_MCP_URL"] = (
            os.getenv("PRELOOP_EXECUTION_API_URL", "").rstrip("/") + "/mcp/v1"
            if os.getenv("PRELOOP_EXECUTION_API_URL")
            else os.getenv(
                "PRELOOP_MCP_URL_K8S",
                os.getenv("PRELOOP_MCP_URL", "http://preloop-api:8000/mcp/v1"),
            )
        )

        # Add MCP_TOOL_TIMEOUT_SEC for config.toml substitution
        # This is retrieved from the execution context (set by _prepare_environment)
        mcp_timeout = execution_context.get("_mcp_tool_timeout", 600)
        codex_env["MCP_TOOL_TIMEOUT_SEC"] = str(mcp_timeout)
        self.logger.info(
            f"Set MCP_TOOL_TIMEOUT_SEC={mcp_timeout} for config.toml (Kubernetes)"
        )

        # Add MCP configuration using MCP config service
        allowed_mcp_servers = execution_context.get("allowed_mcp_servers", [])
        allowed_mcp_tools = execution_context.get("allowed_mcp_tools", [])

        if allowed_mcp_servers or allowed_mcp_tools:
            # Generate MCP environment variables
            mcp_env = MCPConfigService.generate_mcp_environment_vars(
                allowed_mcp_servers, allowed_mcp_tools
            )
            mcp_env.pop("PRELOOP_MCP_URL", None)
            codex_env.update(mcp_env)

            # Generate MCP config file
            mcp_config = MCPConfigService.generate_mcp_config(
                allowed_mcp_servers,
                allowed_mcp_tools,
                account_api_token=account_api_token,
                preloop_url=codex_env["PRELOOP_MCP_URL"].removesuffix("/mcp/v1"),
            )
            codex_env["MCP_CONFIG_JSON"] = json.dumps(mcp_config)

        execution_context["_codex_env"] = codex_env

        # Call parent implementation which will use the args and env
        return await super()._start_kubernetes_pod(execution_context)

    def _build_codex_effort_line(
        self, model: str, reasoning_effort: Optional[str]
    ) -> str:
        """The ``model_reasoning_effort`` line, when routing asked for one.

        A label rule can say "this issue is the hard kind, think harder"
        without changing the model (#851). Codex reads the effort from
        ``config.toml``, so this is the only place a flow-level choice can
        reach it. An effort Codex does not accept is dropped rather than
        written: a config file Codex refuses to parse would fail the whole
        run over a routing preference.

        Args:
            model: The model identifier, for the log line.
            reasoning_effort: Requested effort, or None.

        Returns:
            One newline-terminated TOML line, or an empty string.
        """
        if not isinstance(reasoning_effort, str):
            return ""
        effort = reasoning_effort.strip().lower()
        if effort not in CODEX_REASONING_EFFORTS:
            if effort:
                logger.info(
                    "Ignoring reasoning effort %r for model %s: codex accepts %s",
                    reasoning_effort,
                    model,
                    ", ".join(CODEX_REASONING_EFFORTS),
                )
            return ""
        logger.info("Codex reasoning effort for %s: %s", model, effort)
        return f'model_reasoning_effort = "{effort}"\n'

    def _build_codex_limit_lines(
        self, model: str, limits: Optional[ModelContextLimits]
    ) -> str:
        """The supported ``model_context_window`` scalar override.

        Codex falls back to a conservative window when ``config.toml`` says
        nothing, so a model with a large window compacts far too early and
        re-reads what it just dropped (#851). Preloop knows the real numbers
        from the model row or the vendored price catalog, and passes on only
        what it actually knows: an unknown limit is omitted so the harness
        keeps its own default rather than trusting a number Preloop guessed.

        Args:
            model: The model identifier, for the log line.
            limits: Resolved limits, or None when nothing was resolved.

        Returns:
            One TOML line, or empty when the context window is unknown.
        """
        limits = limits or ModelContextLimits()
        lines = []
        if limits.context_window is not None:
            lines.append(f"model_context_window = {limits.context_window}")
        # Codex 0.153.4 does not recognize model_max_output_tokens. The
        # model gateway applies the registered output allowance upstream.
        if not lines:
            logger.info(
                "No context window known for model %s "
                "(neither the model row nor the vendored price catalog has "
                "one); Codex keeps its own fallback window. "
                "Output allowance is separate: gateway when enabled, otherwise provider defaults",
                model,
            )
            return ""
        logger.info(
            "Codex context limits for %s: window=%s (%s) output=%s (%s)",
            model,
            limits.context_window,
            limits.context_window_source or "unknown",
            limits.max_output_tokens,
            limits.max_output_tokens_source or "unknown",
        )
        return "\n".join(lines) + "\n"

    def _attach_preloop_mcp(self, execution_context: Dict[str, Any]) -> bool:
        """Return whether this run should open a Preloop MCP session.

        An empty allowlist used to still attach the client. The server then
        advertised no tools, and a failing HTTP transport retried until the
        flow's wall clock expired. No tools means no session.

        Args:
            execution_context: Execution context.

        Returns:
            True when the flow named at least one server or tool.
        """
        servers = execution_context.get("allowed_mcp_servers") or []
        tools = execution_context.get("allowed_mcp_tools") or []
        return bool(servers or tools)

    def _shell_locked(self, execution_context: Dict[str, Any]) -> bool:
        """Return whether this run must not receive a shell.

        ``agent_config.sandbox_type`` of ``read-only`` is the only lock.
        A missing key, a non-dict config, and the preset default ``exec``
        stay unlocked so existing flows that run commands are unchanged.

        Args:
            execution_context: Execution context.

        Returns:
            True when the flow asked for the read-only sandbox.
        """
        config = execution_context.get("agent_config") or {}
        if not isinstance(config, dict):
            return False
        return config.get("sandbox_type") == "read-only"

    @staticmethod
    def _native_result_output(context: Dict[str, Any]) -> tuple[str, str]:
        """Opt in to the CLI's schema-constrained final answer capture.

        A schema does not guarantee provider support or timely completion.
        Capture/finalization still validate the document and terminal outcome.
        Exec resume has no output-schema flag in the pinned CLI, so a session
        restored at runtime (for example from a Docker volume) is not resumed:
        the round starts cold and says so in the agent log.
        """
        import base64
        from preloop.agents.codex_native_hook import AGENT_USER
        from preloop.services.read_only_review import read_only_review
        from preloop.services.flow_result_schema import check_result_schema
        from preloop.services.native_result import (
            COLD_START_MESSAGE,
            NATIVE_RESULT_BUNDLE_PATH,
            NATIVE_RESULT_PATH,
        )

        if (context.get("agent_config") or {}).get("native_result") is not True:
            return "", ""
        if context.get("validate_result") is False or not context.get("result_schema"):
            from preloop.services.flow_failure_messages import (
                NATIVE_RESULT_SCHEMA_REQUIRED,
            )

            raise ValueError(NATIVE_RESULT_SCHEMA_REQUIRED)
        output_path = (
            NATIVE_RESULT_PATH
            if read_only_review(context.get("git_clone_config"))
            else "/workspace/result.json"
        )
        schema = check_result_schema(context["result_schema"])
        encoded = base64.b64encode(json.dumps(schema).encode()).decode("ascii")
        path = "/tmp/preloop-native-result-schema.json"
        setup = (
            'if [ -n "$CODEX_RESUME_ARGS" ]; then '
            f"echo {shlex.quote(COLD_START_MESSAGE)} "
            f'| tee -a "{AGENT_OUTPUT_LOG_PATH}" >&2; '
            'CODEX_RESUME_ARGS=""; PRELOOP_CLI_SESSION_RESTORED=0; fi\n'
            f"printf %s {shlex.quote(encoded)} | base64 -d > {path}\n"
            'if [ -n "${PRELOOP_AS_AGENT:-}" ]; then '
            f"chgrp {AGENT_USER} {path} && chmod 0640 {path} || exit 78; fi\n"
            f"rm -f -- /workspace/result.json {NATIVE_RESULT_PATH} "
            f"{NATIVE_RESULT_BUNDLE_PATH}\n"
        )
        return (
            setup,
            f"--output-schema {path} --output-last-message {output_path}",
        )

    @staticmethod
    def _native_result_capture_block(context: Dict[str, Any]) -> str:
        """Preserve final-answer and file candidates for controller validation."""
        from preloop.services.native_result import native_result_capture_script
        from preloop.services.read_only_review import read_only_review

        if (context.get("agent_config") or {}).get(
            "native_result"
        ) is not True or not read_only_review(context.get("git_clone_config")):
            return ""
        return "python3 -c " + shlex.quote(native_result_capture_script()) + "\n"

    def _review_inspection_continuation_block(
        self,
        execution_context: Dict[str, Any],
        *,
        event_filter: str,
        model: str,
        sandbox_flags: str,
    ) -> str:
        """Continue a native-result review whose session read nothing.

        Codex ends a session when the model answers without a tool call. On a
        native-result run that answer is the result document, so a model
        that replies "starting by locating the checkout" on its first turn
        ends the review with a schema-shaped answer that never looked at the
        repository. The controller already rejects that as
        ``review_not_inspected``; this block gives the model a bounded number
        of further sessions (:data:`REVIEW_INSPECTION_CONTINUATIONS`) to do
        the review first.

        Each continuation is a fresh ``codex exec`` with the same output
        schema, because the pinned CLI's ``exec resume`` cannot keep it; the
        abandoned session established no qualifying inspection.
        Nothing here writes a result: if no session inspects, the last
        answer stays as the model wrote it and the controller fails the run.

        Applies only to read-only reviews (``publication_mode: read_only``)
        with native results, a shell, and the inspection floor on.

        Args:
            execution_context: Execution context.
            event_filter: The Codex event filter command.
            model: The model the main session used.
            sandbox_flags: The main session's sandbox flags.

        Returns:
            The shell block, or an empty string when it does not apply.
        """
        check = self._review_inspection_check(execution_context)
        if not check:
            return ""
        _, native_args = self._native_result_output(execution_context)
        prompt = shlex.quote(
            REVIEW_CONTINUATION_PROMPT.format(
                **self._review_binding_facts(execution_context)
            )
        )
        note = self._review_time_left_note(execution_context)
        note_call = (
            f'    _pl_time_left_note "{REVIEW_CONTINUATION_PATH}"\n' if note else ""
        )
        return f"""
# A native-result review without a qualifying command did not read the
# change. Start a bounded number of fresh sessions that must inspect first.
{CONTINUATION_DIR_SETUP}
{note}_pl_review_continuation=0
while [ "$CODEX_EXIT_CODE" -eq 0 ] \
    && [ "$_pl_review_continuation" -lt {REVIEW_INSPECTION_CONTINUATIONS} ] \
    && ! {check}; do
    _pl_review_continuation=$((_pl_review_continuation + 1))
    echo '{REVIEW_CONTINUATION_MARKER} {{"attempt":'"$_pl_review_continuation"',"reason":"no_repository_inspection"}}' \
        | tee -a "{AGENT_OUTPUT_LOG_PATH}"
    {{ cat "{PROMPT_FILE_PATH}"; printf %s {prompt}; }} > "{REVIEW_CONTINUATION_PATH}"
{note_call}    rm -f -- /workspace/result.json /workspace/.preloop-native-result.json
    : > "{ATTEMPT_LOG_PATH}"
    set +e
    $PRELOOP_AS_AGENT codex exec {native_args} --json --skip-git-repo-check \
        --model "{model}" {sandbox_flags} < "{REVIEW_CONTINUATION_PATH}" 2>&1 \
        | {event_filter} | tee -a "{AGENT_OUTPUT_LOG_PATH}" "{ATTEMPT_LOG_PATH}"
    _pl_review_codes=("${{PIPESTATUS[@]}}")
    set -e
    CODEX_EXIT_CODE=${{_pl_review_codes[0]:-1}}
    if [ "$CODEX_EXIT_CODE" -eq 0 ]; then
        CODEX_EXIT_CODE=${{_pl_review_codes[1]:-1}}
    fi
done
"""

    @staticmethod
    def _review_time_left_note(execution_context: Dict[str, Any]) -> str:
        """Shell that appends the time left to a continuation prompt file.

        A bound review's continuation and repair sessions get prompts of
        their own; they are told the time remaining at the moment each one
        starts, not the original budget. The function takes the prompt file
        as its only argument.

        Args:
            execution_context: Execution context.

        Returns:
            A shell function definition named ``_pl_time_left_note``, or an
            empty string on runs that are not bound read-only reviews or that
            carry no deadline.
        """
        from preloop.services.read_only_review import read_only_review

        deadline = execution_context.get(RUN_DEADLINE_EPOCH_CONTEXT_KEY)
        if (
            not read_only_review(execution_context.get("git_clone_config"))
            or not isinstance(deadline, (int, float))
            or isinstance(deadline, bool)
        ):
            return ""
        epoch = int(deadline)
        return (
            "_pl_time_left_note() {\n"
            f"    _pl_left=$(( {epoch} - $(date +%s) ))\n"
            '    [ "$_pl_left" -lt 0 ] && _pl_left=0\n'
            "    printf '\\nTime left: %s seconds; this run is stopped at %s "
            "(UTC). Run `date -u` to see the current time. Write your answer "
            "before then. If you cannot finish, say so: do not report a pass "
            "or no issues, use the failure or incomplete form the result "
            "format defines, list what you verified and name what you did not "
            'review.\\n\' "$_pl_left" '
            f'"$(date -u -d @{epoch} +%Y-%m-%dT%H:%M:%SZ 2>/dev/null '
            f'|| date -u -r {epoch} +%Y-%m-%dT%H:%M:%SZ)" >> "$1"\n'
            "}\n"
        )

    @staticmethod
    def _review_binding_facts(execution_context: Dict[str, Any]) -> Dict[str, str]:
        """The bound revisions a continuation prompt names.

        Args:
            execution_context: Execution context.

        Returns:
            ``base``, ``head``, ``base_ref`` and ``result_bindings`` for
            :data:`REVIEW_CONTINUATION_PROMPT` and
            :data:`INSPECTION_REQUIREMENT`.
        """
        from types import SimpleNamespace

        from preloop.services.review_integrity import result_binding_instruction

        base = execution_context.get("read_only_base_sha") or ""
        head = execution_context.get("read_only_head_sha") or ""
        return {
            "base": base,
            "head": head,
            "base_ref": execution_context.get("read_only_base_ref") or "unavailable",
            "result_bindings": result_binding_instruction(
                SimpleNamespace(
                    git_clone_config=execution_context.get("git_clone_config"),
                    result_schema=execution_context.get("result_schema"),
                ),
                {"base_sha": base, "head_sha": head},
            ),
        }

    def _native_result_repair_block(
        self,
        execution_context: Dict[str, Any],
        *,
        event_filter: str,
        model: str,
        sandbox_flags: str,
    ) -> str:
        """Ask again when a native final answer does not match the schema.

        Upstreams that get JSON mode with the schema in the instructions do
        not enforce it, so a substantive review can leave out a required
        field and the controller would fail the run with
        ``result_schema_invalid``. This block checks the answer in the
        container (:mod:`preloop.services.native_result_repair`) and, at most
        :data:`NATIVE_RESULT_REPAIR_CONTINUATIONS` times, starts a fresh
        session with the same output schema that names the exact errors and
        quotes the previous answer back, asking for the same review as one
        complete object.

        It runs after the inspection continuations and only while the latest
        inspecting session still qualifies, so a repair never stands in for
        reading the change; the controller's inspection evidence covers the
        whole execution, so a repair session need not inspect again. No
        session starts with less than
        :data:`NATIVE_RESULT_REPAIR_MIN_SECONDS` of the run's budget left,
        and each one stops before the budget ends. The controller still
        validates the captured answer and applies every review check; if the
        answer stays invalid the run fails as before.

        Before the repairs, one combined continuation
        (:data:`UNINSPECTED_REPAIR_REASON`) covers the run the repairs skip:
        the inspection continuations are used up, the latest session still
        did not read the change, and its answer is not usable either (a
        progress note, for example). That session gets the original prompt,
        what the inspection check requires, the errors and the previous
        answer, under the same deadline rules. Afterwards the normal order
        applies: the repairs run only if that session inspected. A run starts
        at most :data:`MAX_EXTRA_SESSIONS` sessions after its first.

        Args:
            execution_context: Execution context.
            event_filter: The Codex event filter command.
            model: The model the main session used.
            sandbox_flags: The main session's sandbox flags.

        Returns:
            The shell block, or an empty string for runs without native results.
        """
        from preloop.services import native_answer, native_result_repair

        config = execution_context.get("agent_config") or {}
        if not isinstance(config, dict) or config.get("native_result") is not True:
            return ""
        _, native_args = self._native_result_output(execution_context)
        output_path = native_args.rsplit("--output-last-message ", 1)[-1].strip()
        schema_path = "/tmp/preloop-native-result-schema.json"
        inspection_check = self._review_inspection_check(execution_context)
        # Embed the standalone checker once for both repair paths. The launch
        # script must fit Linux's single-argument limit.
        inspected = "_pl_repair_inspected" if inspection_check else "true"
        checker = (
            inspect.getsource(native_answer)
            + inspect.getsource(native_result_repair)
            + """
import sys
answer_path, schema_path, prompt_path, out_path = sys.argv[1:5]
inspection = sys.argv[5] if len(sys.argv) > 5 else ""
class ValidationUnavailable(Exception):
    pass
try:
    import os, stat
    def read(path: str, limit: int) -> str:
        # Root reads files the agent may have replaced: never follow a link,
        # never block on a FIFO, accept only a bounded regular file.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ValueError("not a regular file")
            data = handle.read(limit + 1)
        if len(data) > limit:
            raise ValueError("too large")
        return data.decode("utf-8", "replace")
    schema = json.loads(read(schema_path, 64 * 1024))
    prompt = read(prompt_path, 4 * 1024 * 1024)
    try:
        raw = read(answer_path, 256 * 1024)
    except FileNotFoundError:
        raw = None
    # One controller verdict per check, shared by the prompt and marker.
    verdicts: dict[str, Any] = {}
    def validate(document: Any, schema: Any) -> dict[str, Any]:
        if not verdicts:
            try:
                verdicts.update(controller_validation(document, schema))
            except (OSError, ValueError, KeyError) as exc:
                raise ValidationUnavailable(type(exc).__name__) from exc
        return verdicts
    text = repair_prompt(raw, schema, prompt, inspection, validator=validate)
    if not text:
        sys.exit(0)
    fd = os.open(
        out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
except SystemExit:
    raise
except ValidationUnavailable as exc:
    print("PRELOOP_RESULT_VALIDATION_UNAVAILABLE", str(exc), file=sys.stderr)
    sys.exit(0)
except Exception as exc:
    import traceback
    print("PRELOOP_RESULT_REPAIR_CHECK_FAILED", type(exc).__name__, file=sys.stderr)
    # Stack frames identify the failed operation without printing answer
    # contents, credentials, exception values, or local variables.
    traceback.print_tb(exc.__traceback__, file=sys.stderr)
    sys.exit(0)
print(json.dumps(repair_paths(raw, schema, validator=validate)))
sys.exit(1)
"""
        )
        check = (
            "python3 -c "
            + shlex.quote(checker)
            + " "
            + " ".join(
                shlex.quote(value)
                for value in (output_path, schema_path, PROMPT_FILE_PATH)
            )
            # Expanded by the shell: the private continuation directory.
            + f' "{NATIVE_RESULT_REPAIR_PATH}"'
        )
        deadline = execution_context.get(RUN_DEADLINE_EPOCH_CONTEXT_KEY)
        deadline = (
            str(int(deadline))
            if isinstance(deadline, (int, float)) and not isinstance(deadline, bool)
            else ""
        )
        note = self._review_time_left_note(execution_context)
        note_call = (
            f'    _pl_time_left_note "{NATIVE_RESULT_REPAIR_PATH}"\n' if note else ""
        )
        combined = ""
        if inspection_check:
            requirement = shlex.quote(
                INSPECTION_REQUIREMENT.format(
                    **self._review_binding_facts(execution_context)
                )
            )
            combined = f"""
_pl_repair_inspected() {{
    {inspection_check}
}}
# The inspection continuations are used up, the latest session still did not
# read the change and its answer is not usable: one session is asked for both.
if [ "$CODEX_EXIT_CODE" -eq 0 ] \
    && [ "$(_pl_repair_left)" -ge {NATIVE_RESULT_REPAIR_MIN_SECONDS - NATIVE_RESULT_REPAIR_MARGIN_SECONDS} ] \
    && ! {inspected} \
    && rm -f -- "{NATIVE_RESULT_REPAIR_PATH}" \
    && ! _pl_repair_paths=$(_pl_check_answer {requirement}) \
    && [ "$(_pl_repair_left)" -ge {NATIVE_RESULT_REPAIR_MIN_SECONDS - NATIVE_RESULT_REPAIR_MARGIN_SECONDS} ]; then
    echo '{REVIEW_CONTINUATION_MARKER} {{"attempt":1,"reason":"{UNINSPECTED_REPAIR_REASON}","paths":'"$_pl_repair_paths"'}}' \
        | tee -a "{AGENT_OUTPUT_LOG_PATH}"
{note_call}    _pl_repair_limit=""
    if [ -n "$_pl_run_deadline" ]; then
        _pl_repair_limit="timeout -k 5 $(_pl_repair_left)"
    fi
    : > "{ATTEMPT_LOG_PATH}"
    set +e
    $_pl_repair_limit $PRELOOP_AS_AGENT codex exec {native_args} --json \
        --skip-git-repo-check --model "{model}" {sandbox_flags} \
        < "{NATIVE_RESULT_REPAIR_PATH}" 2>&1 \
        | {event_filter} | tee -a "{AGENT_OUTPUT_LOG_PATH}" "{ATTEMPT_LOG_PATH}"
    _pl_repair_codes=("${{PIPESTATUS[@]}}")
    set -e
    CODEX_EXIT_CODE=${{_pl_repair_codes[0]:-1}}
    if [ "$CODEX_EXIT_CODE" -eq 0 ]; then
        CODEX_EXIT_CODE=${{_pl_repair_codes[1]:-1}}
    fi
fi
"""
        return f"""
# A native final answer that does not match the result schema is asked for
# again, naming the errors, a bounded number of times within the run budget.
{CONTINUATION_DIR_SETUP}
_pl_run_deadline={deadline}
_pl_check_answer() {{
    {check} "$@"
}}
{note}_pl_repair_left() {{
    if [ -z "$_pl_run_deadline" ]; then echo 999999; return; fi
    echo $(( _pl_run_deadline - $(date +%s) - {NATIVE_RESULT_REPAIR_MARGIN_SECONDS} ))
}}
{combined}
_pl_result_repair=0
while [ "$CODEX_EXIT_CODE" -eq 0 ] \
    && [ "$_pl_result_repair" -lt {NATIVE_RESULT_REPAIR_CONTINUATIONS} ] \
    && [ "$(_pl_repair_left)" -ge {NATIVE_RESULT_REPAIR_MIN_SECONDS - NATIVE_RESULT_REPAIR_MARGIN_SECONDS} ] \
    && {inspected} \
    && rm -f -- "{NATIVE_RESULT_REPAIR_PATH}" \
    && ! _pl_repair_paths=$(_pl_check_answer) \
    && [ "$(_pl_repair_left)" -ge {NATIVE_RESULT_REPAIR_MIN_SECONDS - NATIVE_RESULT_REPAIR_MARGIN_SECONDS} ]; do
    _pl_result_repair=$((_pl_result_repair + 1))
    echo '{REVIEW_CONTINUATION_MARKER} {{"attempt":'"$_pl_result_repair"',"reason":"result_schema_invalid","paths":'"$_pl_repair_paths"'}}' \
        | tee -a "{AGENT_OUTPUT_LOG_PATH}"
{note_call}    _pl_repair_limit=""
    if [ -n "$_pl_run_deadline" ]; then
        _pl_repair_limit="timeout -k 5 $(_pl_repair_left)"
    fi
    set +e
    $_pl_repair_limit $PRELOOP_AS_AGENT codex exec {native_args} --json \
        --skip-git-repo-check --model "{model}" {sandbox_flags} \
        < "{NATIVE_RESULT_REPAIR_PATH}" 2>&1 \
        | {event_filter} | tee -a "{AGENT_OUTPUT_LOG_PATH}"
    _pl_repair_codes=("${{PIPESTATUS[@]}}")
    set -e
    CODEX_EXIT_CODE=${{_pl_repair_codes[0]:-1}}
    if [ "$CODEX_EXIT_CODE" -eq 0 ]; then
        CODEX_EXIT_CODE=${{_pl_repair_codes[1]:-1}}
    fi
done
"""

    def _inspection_target(
        self, execution_context: Dict[str, Any]
    ) -> tuple[str, str, str] | None:
        """Share the exact eligibility and checkout between feedback and final checks."""
        from preloop.services.read_only_review import read_only_review
        from preloop.services.review_integrity import review_integrity_block

        config = execution_context.get("agent_config") or {}
        clone = execution_context.get("git_clone_config")
        if (
            not isinstance(config, dict)
            or config.get("native_result") is not True
            or not read_only_review(clone)
            or self._shell_locked(execution_context)
            or review_integrity_block(clone).get("require_inspection") is False
        ):
            return None

        base = execution_context.get("read_only_base_sha") or ""
        head = execution_context.get("read_only_head_sha") or ""
        root = self._primary_workspace_path(execution_context, clone)
        return root, base, head

    def _review_inspection_check(self, execution_context: Dict[str, Any]) -> str:
        """Shell command that succeeds when the latest session read the change.

        Shared by the inspection continuations and the result repair, so a
        repair only runs on top of a session that the inspection floor
        accepts.

        Args:
            execution_context: Execution context.

        Returns:
            The command, or an empty string when the inspection floor does
            not apply to this run (no native result, not a read-only review,
            no shell, or inspection turned off).
        """
        from preloop.services import review_inspection

        target = self._inspection_target(execution_context)
        if target is None:
            return ""
        root, base, head = target
        checker = (
            inspect.getsource(review_inspection)
            + """
import subprocess, sys
root, base, head, log = sys.argv[1:]
try:
    # The same inputs the controller has: the merge base and the changed
    # paths of the bound diff, renames listed under both names.
    merge_base = subprocess.check_output(
        ["git", "-C", root, "merge-base", base, head], stderr=subprocess.DEVNULL
    ).decode().strip()
    paths = subprocess.check_output(
        ["git", "-C", root, "diff", "--no-renames", "--name-only", "-z",
         merge_base, head, "--"],
        stderr=subprocess.DEVNULL,
    ).decode().split("\\0")
    with open(log) as lines:
        inspected = log_reads_change(
            lines, base=base, head=head, files=paths, root=root,
            merge_base=merge_base,
        )
except (OSError, ValueError, subprocess.SubprocessError):
    inspected = False
sys.exit(0 if inspected else 1)
"""
        )
        return (
            "python3 -c "
            + shlex.quote(checker)
            + " "
            + " ".join(
                shlex.quote(value) for value in (root, base, head, ATTEMPT_LOG_PATH)
            )
        )

    def _codex_sandbox_flags(self, shell_locked: bool) -> str:
        """Preserve read-only restrictions across both exec and exec resume.

        Codex 0.153.4 accepts --sandbox only on exec. Both subcommands accept
        config overrides, so pin the sandbox and approvals there and keep the
        shell tool disabled for locked flows, including reminders and recovery.
        """
        if shell_locked:
            return (
                "-c 'sandbox_mode=\"read-only\"' "
                "-c 'approval_policy=\"never\"' --disable shell_tool"
            )
        return "--yolo"

    def _build_codex_auth_config(
        self,
        model: str,
        model_provider: str,
        model_endpoint: str,
        limits: Optional[ModelContextLimits] = None,
        reasoning_effort: Optional[str] = None,
        attach_mcp: bool = True,
        shell_locked: bool = False,
        stream_idle_timeout_seconds: int = STREAM_IDLE_TIMEOUT_DEFAULT_SECONDS,
        cli_version: str = CODEX_CATALOG_VERSION,
        codex_tools: str = "default",
    ) -> str:
        """
        Build the auth.json and config.toml shell script block for Codex CLI.

        For OpenAI models, generates a standard config.
        For custom models, generates a custom_provider section with base_url,
        file-backed headers, and wire_api so Codex can reach the provider.
        Preloop MCP is attached only when ``attach_mcp`` is true. An empty
        flow allowlist passes false so Codex does not open an HTTP session.

        Args:
            model: Model identifier (e.g., "gpt-5.4", "claude-sonnet-4-20250514")
            model_provider: Provider name (e.g., "openai", "anthropic")
            model_endpoint: API base URL for custom providers
            limits: Context window and output ceiling for this model, when
                Preloop knows them. Omitted lines leave codex on its defaults.
            reasoning_effort: Effort this run should think at, when routing
                asked for one. Omitted leaves the model's own default.
            attach_mcp: When false, omit ``rmcp_client`` and
                ``[mcp_servers.preloop]``.
            shell_locked: When true, pin ``approval_policy = "never"`` and
                ``sandbox_mode = "read-only"``. Headless exec already
                defaults to never asking; the lines keep a resume from
                prompting. Not set on the ``--yolo`` path, because
                ``never`` plus ``danger-full-access`` is rejected.
            stream_idle_timeout_seconds: How long a custom-provider stream
                may send nothing before Codex treats it as dropped. See
                :func:`preloop.services.stream_stall.resolve_stream_idle_timeout_seconds`.
                Native OpenAI keeps Codex's built-in value.
            cli_version: Exact hosted CLI version, used to select a validated
                custom-model catalog schema and fallback profile.
            codex_tools: Optional tool profile. Default preserves CLI behavior.

        Returns:
            Shell script block to write auth.json and config.toml
        """
        is_custom = model_provider and model_provider != "openai"
        tool_lines = codex_tools_config(codex_tools, cli_version)
        limit_lines = self._build_codex_limit_lines(
            model, limits
        ) + self._build_codex_effort_line(model, reasoning_effort)
        rmcp_line = "rmcp_client = true\n\n" if attach_mcp else ""
        lock_lines = (
            'approval_policy = "never"\nsandbox_mode = "read-only"\n'
            if shell_locked
            else ""
        )
        mcp_server = (
            "[mcp_servers.preloop]\n"
            'url = "$PRELOOP_MCP_URL"\n'
            "http_headers = { Authorization = $PRELOOP_CODEX_MCP_AUTH }\n"
            # Optional MCP servers get only a short initial-catalog grace
            # period in Codex. A flow that requested tools must wait for them
            # or fail startup rather than silently run without those tools.
            "required = true\n"
            f"startup_timeout_sec = {CODEX_MCP_STARTUP_TIMEOUT_SECONDS}\n"
            "tool_timeout_sec = $MCP_TOOL_TIMEOUT_SEC\n"
            if attach_mcp
            else ""
        )
        if attach_mcp and shell_locked:
            mcp_server += codex_flow_write_approvals("preloop")

        if is_custom:
            catalog = custom_model_catalog(model, limits, cli_version=cli_version)
            catalog_block = (
                catalog_materialization_shell(catalog, limits) if catalog else ""
            )
            catalog_line = (
                'model_catalog_json = "$HOME/.codex/preloop-models.json"\n'
                # Match the pinned default used to render catalog instructions.
                + ("tools.update_plan.enabled = false\n" if not tool_lines else "")
                if catalog
                else ""
            )
            # Custom provider: generate provider-specific config
            provider_key = model_provider.replace("-", "_").replace(" ", "_")
            env_key = f"{model_provider.upper().replace('-', '_')}_API_KEY"
            # Current Codex releases accept only the Responses wire protocol.
            # Chat-only models are rejected before launch with gateway remediation.
            wire_api = "responses"

            if not model_endpoint:
                logger.warning(
                    f"Custom model provider '{model_provider}' has no api_endpoint configured. "
                    f"base_url will be omitted from config.toml."
                )

            # Only include base_url if we have an actual endpoint URL
            base_url_line = f'base_url = "{model_endpoint}"' if model_endpoint else ""

            auth_block = f"""{catalog_block}# Create auth.json with provider API key
cat > ~/.codex/auth.json << EOF
{{
  "{env_key}": $PRELOOP_CODEX_PROVIDER_KEY,
  "OPENAI_API_KEY": $PRELOOP_CODEX_OPENAI_KEY
}}
EOF

# Create config.toml with custom model provider and MCP server configuration
cat > ~/.codex/config.toml << EOF
model_provider = "{provider_key}"
model = "{model}"
{lock_lines}{limit_lines}{catalog_line}{tool_lines}{rmcp_line}[model_providers.{provider_key}]
name = "{model_provider.title()}"
{base_url_line}
http_headers = {{ Authorization = $PRELOOP_CODEX_PROVIDER_AUTH }}
wire_api = "{wire_api}"
request_max_retries = 4
stream_max_retries = 5
stream_idle_timeout_ms = {stream_idle_timeout_seconds * 1000}
{mcp_server}EOF"""
        else:
            # Built-in OpenAI already retries 4/5. Do not emit
            # [model_providers.openai]: merge is insert-only for that id
            # and a partial block still omits required provider fields.
            auth_block = f"""# Create auth.json with OpenAI API key
cat > ~/.codex/auth.json << EOF
{{
  "OPENAI_API_KEY": $PRELOOP_CODEX_OPENAI_KEY
}}
EOF

# Create config.toml with model and MCP server configuration
cat > ~/.codex/config.toml << EOF
model = "{model}"
{lock_lines}{limit_lines}{tool_lines}{rmcp_line}{mcp_server}EOF"""

        shell_policy = """
[shell_environment_policy]
exclude = ["*TOKEN*", "*KEY*", "*SECRET*", "*PASSWORD*", "*CREDENTIAL*", "*CAPABILITY*", "MCP_CONFIG_JSON"]
"""
        encoded_credentials = ""
        for variable, source, prefix in (
            ("PRELOOP_CODEX_OPENAI_KEY", "OPENAI_API_KEY", ""),
            (
                "PRELOOP_CODEX_PROVIDER_KEY",
                env_key if is_custom else "OPENAI_API_KEY",
                "",
            ),
            (
                "PRELOOP_CODEX_PROVIDER_AUTH",
                env_key if is_custom else "OPENAI_API_KEY",
                "Bearer ",
            ),
            ("PRELOOP_CODEX_MCP_AUTH", "PRELOOP_API_TOKEN", "Bearer "),
        ):
            encoder = (
                "import json, os; print(json.dumps("
                + repr(prefix)
                + " + os.environ.get("
                + repr(source)
                + ", '')))"
            )
            encoded_credentials += f"{variable}=$(python3 -c {shlex.quote(encoder)})\n"
        # This also applies to resumed sessions and runs without native hooks.
        return (
            "umask 077\n"
            + encoded_credentials
            + auth_block
            + "\nprintf '%s\n' "
            + shlex.quote(shell_policy)
            + " >> ~/.codex/config.toml\n"
            + "chmod 600 ~/.codex/auth.json ~/.codex/config.toml\n"
            + "unset OPENAI_API_KEY PRELOOP_MODEL_GATEWAY_TOKEN "
            + (env_key if is_custom else "")
            + " PRELOOP_CODEX_OPENAI_KEY PRELOOP_CODEX_PROVIDER_KEY "
            + "PRELOOP_CODEX_PROVIDER_AUTH PRELOOP_CODEX_MCP_AUTH\n"
        )

    async def _prepare_environment(
        self, execution_context: Dict[str, Any]
    ) -> Dict[str, str]:
        """
        Prepare Codex-specific environment variables.

        Args:
            execution_context: Execution context

        Returns:
            Environment variables dict
        """
        env = {}

        if (execution_context.get("agent_config") or {}).get(
            "native_result"
        ) is True and isinstance(execution_context.get("result_schema"), dict):
            from preloop.services.result_validation_capability import (
                result_validation_environment,
            )

            mcp_url = (
                os.getenv("PRELOOP_MCP_URL_K8S") if self.use_kubernetes else None
            ) or os.getenv(
                "PRELOOP_MCP_URL",
                "http://preloop-api:8000/mcp/v1"
                if self.use_kubernetes
                else "http://host.docker.internal:8000/mcp/v1",
            )
            api_url = mcp_url.rstrip("/")
            for suffix in ("/mcp/v1", "/mcp"):
                if api_url.endswith(suffix):
                    api_url = api_url[: -len(suffix)]
                    break
            env.update(
                result_validation_environment(
                    execution_context["result_schema"],
                    api_url=api_url,
                )
            )

        # Add API key - use provider-specific env var for custom models
        model_provider = execution_context.get("model_provider", "openai").lower()
        if execution_context.get("model_gateway_enabled"):
            gateway_provider = (
                execution_context.get("model_gateway_provider") or "preloop"
            ).lower()
            gateway_token = execution_context.get("model_gateway_token")
            if gateway_token:
                custom_env_key = f"{gateway_provider.upper().replace('-', '_')}_API_KEY"
                env[custom_env_key] = gateway_token
                env["OPENAI_API_KEY"] = gateway_token
                env["PRELOOP_MODEL_GATEWAY_TOKEN"] = gateway_token
        elif "model_api_key" in execution_context:
            if model_provider == "openai" or not model_provider:
                env["OPENAI_API_KEY"] = execution_context["model_api_key"]
            else:
                # Custom provider: set both the custom env var and OPENAI_API_KEY
                # (OPENAI_API_KEY is still needed as a fallback for codex internals)
                custom_env_key = f"{model_provider.upper()}_API_KEY"
                env[custom_env_key] = execution_context["model_api_key"]
                env["OPENAI_API_KEY"] = execution_context["model_api_key"]

        # HOME is set by the container setup (container.py) based on the
        # configured UID. Don't hardcode it here.

        # Configure language runtimes for codex-universal image
        # These env vars tell the image which versions to set up
        env["CODEX_ENV_PYTHON_VERSION"] = os.getenv("CODEX_ENV_PYTHON_VERSION", "3.12")
        env["CODEX_ENV_NODE_VERSION"] = os.getenv("CODEX_ENV_NODE_VERSION", "20")
        env["CODEX_ENV_RUST_VERSION"] = os.getenv("CODEX_ENV_RUST_VERSION", "1.87.0")
        env["CODEX_ENV_GO_VERSION"] = os.getenv("CODEX_ENV_GO_VERSION", "1.23.8")
        env["CODEX_ENV_SWIFT_VERSION"] = os.getenv("CODEX_ENV_SWIFT_VERSION", "6.2")
        env["CODEX_ENV_RUBY_VERSION"] = os.getenv("CODEX_ENV_RUBY_VERSION", "3.4.4")
        env["CODEX_ENV_PHP_VERSION"] = os.getenv("CODEX_ENV_PHP_VERSION", "8.4")

        # Configure MCP tool timeout based on approval workflows
        # Base timeout is 600 seconds (10 minutes) - increased from 5 minutes
        # This is higher than the default 60s to account for approval workflows
        mcp_timeout = 600

        # Check if there are approval workflows that may require longer timeouts
        account_id = execution_context.get("account_id")
        if account_id:
            try:
                # Query all tool configurations and approval workflows for this account
                from preloop.models.db.session import get_db_context
                from preloop.models.crud import tool_configuration as tool_config_crud
                from preloop.models.crud import (
                    approval_workflow as approval_workflow_crud,
                )

                with get_db_context() as db:
                    max_approval_timeout = 0
                    has_escalation = False

                    # Get all tool configurations for this account
                    tool_configs = tool_config_crud.get_multi_by_account(
                        db, account_id=account_id, limit=None
                    )

                    # Check each tool configuration for approval workflows
                    for config in tool_configs:
                        if config.approval_workflow_id:
                            # Get approval workflow
                            workflow = approval_workflow_crud.get(
                                db, id=config.approval_workflow_id
                            )
                            if workflow and workflow.timeout_seconds:
                                max_approval_timeout = max(
                                    max_approval_timeout, workflow.timeout_seconds
                                )
                                # Check for escalation
                                if workflow.escalation_workflow:
                                    has_escalation = True

                    # Set MCP timeout based on approval workflows
                    if max_approval_timeout > 0:
                        # Use twice the approval timeout if there's escalation
                        if has_escalation:
                            mcp_timeout = max_approval_timeout * 2
                        else:
                            mcp_timeout = max_approval_timeout

                        self.logger.info(
                            f"Set MCP_TOOL_TIMEOUT to {mcp_timeout}s based on approval workflows "
                            f"(max_approval_timeout={max_approval_timeout}, has_escalation={has_escalation})"
                        )
            except Exception as e:
                self.logger.warning(
                    f"Failed to query approval workflows for MCP timeout calculation: {type(e).__name__}. Using default timeout of {mcp_timeout}s"
                )

        env["MCP_TOOL_TIMEOUT"] = str(mcp_timeout)
        # Store timeout in context for use in config.toml generation
        execution_context["_mcp_tool_timeout"] = mcp_timeout
        self.logger.info(
            f"MCP_TOOL_TIMEOUT set to {mcp_timeout}s (will be configured in config.toml)"
        )

        return env
