"""Messages for failures raised by the flow controller and runtime adapters.

Keep the message and category together so changing user-facing wording cannot
silently remove classification. Templates accept named format arguments.
"""

NATIVE_RESULT_SCHEMA_REQUIRED = (
    "native_result requires an enabled result_schema. "
    "Set a result schema and enable result validation, or disable native_result."
)
AGENT_REPORTED_FAILURE = (
    "Agent reported an explicit failure in result.json ({field}={value!r})."
)
#: Longest agent-written summary carried into an execution's error message.
AGENT_SUMMARY_MAX_CHARS = 1000


def agent_reported_failure_message(result: object, field: str, value: object) -> str:
    """Return the agent-reported failure message, with the agent's summary.

    Args:
        result: The agent's result.json document.
        field: The field that classified the failure (``status``/``verdict``).
        value: That field's value.

    Returns:
        ``AGENT_REPORTED_FAILURE`` followed by the agent's own ``summary``
        (or ``reason``/``error``/``message``) when it wrote one.
    """
    message = AGENT_REPORTED_FAILURE.format(field=field, value=value)
    if isinstance(result, dict):
        for key in ("summary", "reason", "error", "message"):
            text = result.get(key)
            if isinstance(text, str) and text.strip():
                summary = text.strip()[:AGENT_SUMMARY_MAX_CHARS]
                return f"{message} {summary}"
    return message


AGENT_TOOL_LOOP = (
    "Execution stopped after detecting a repeated tool loop: {tools} repeated "
    "at least {repetitions} times with identical arguments."
)

RUNNER_UNAVAILABLE = (
    "No runner in pool {pool!r} picked up this execution after {wait_seconds} seconds. "
    "Check that a runner is online and eligible for this pool."
)
AGENT_NEVER_STARTED = (
    "The runner did not start the agent container within {wait_seconds} seconds, "
    "so no work ran. This is a runner startup failure, not this flow's "
    "timeout: raising timeout_seconds will not help."
)
CI_AUTHORIZATION_DENIED = "Restricted CI authorization denied"
CI_FLOW_DENIED = "Restricted CI flow denied"
CI_REVIEW_DENIED = "Restricted CI review denied"

#: A private runner reports only the exit code of a killed container.
PRIVATE_RUNNER_KILLED = (
    "The run was stopped, most likely because it ran out of memory.\n\n"
    "The agent's process was killed on your private runner. This happens when "
    "the machine, or Docker on it, has no memory left. It also happens when "
    "someone stops the container by hand.\n\n"
    "Preloop sets no memory limit on a private runner. Give the machine or "
    "Docker more memory, or run fewer flows on it at once. If this flow runs "
    "tests, builds or large installs, change its prompt, setup commands or checks "
    "so that fewer test or build workers run at once, or split the work into "
    "smaller runs.\n\n"
    "Technical detail: exit code 137."
)


def _memory_size(size: int) -> str:
    """Write a byte count the way memory limits are written."""
    if size < 1024**3:
        return f"{round(size / 1024**2)} MB"
    return f"{round(size / 1024**3, 1):g} GB"


def out_of_memory_message(
    *,
    limit_bytes: int | None,
    exit_code: int | None,
    hosted: bool,
    private_runner: bool = False,
) -> str:
    """Tell a flow's owner that its run was stopped for lack of memory.

    The first line stands alone: lists and commit statuses show only that one.

    Args:
        limit_bytes: The memory limit the container had, or None when unknown.
        exit_code: The container's exit code.
        hosted: Whether this is the hosted service, where no reader can raise
            the limit. Elsewhere the installation's operator can.
        private_runner: Whether a private runner can start this harness.

    Returns:
        What happened, the limit, and what the reader can change.
    """
    limit = f" The limit is {_memory_size(limit_bytes)}." if limit_bytes else ""
    if not hosted:
        other = (
            " Whoever runs this Preloop installation can also raise the limit "
            "(AGENT_MEMORY_LIMIT)."
        )
    elif private_runner:
        other = (
            " If this flow can use a private runner, you can also move it to one "
            "on a machine with more memory."
        )
    else:
        other = ""
    code = f", exit code {exit_code}" if exit_code is not None else ""
    return (
        f"The agent ran out of memory and the run was stopped.{limit}\n\n"
        "The agent program and every command it starts share this memory. "
        "Preloop did not record which of them used it.\n\n"
        "If this flow runs tests, builds, large installs or language servers, "
        "change its prompt, setup commands or checks so that fewer test or build "
        "workers run at once, or split the work into smaller runs. If it runs "
        "nothing like that, run it again: the agent program's own memory use "
        "differs from run to run."
        f"{other}\n\n"
        f"Technical detail: OOMKilled{code}."
    )


HOOK_CREDENTIAL_UNBOUND = (
    "Token is not bound to a managed agent or active flow execution"
)
HOOK_BINDING_INVALID = "Read-only native permission credential binding is invalid"

# Prefixes also recognize executions written before these messages were extended.
FAILURE_MESSAGE_CATEGORIES: dict[str, str] = {
    NATIVE_RESULT_SCHEMA_REQUIRED: "flow_config",
    AGENT_REPORTED_FAILURE: "agent_reported_failure",
    RUNNER_UNAVAILABLE: "runner_unavailable",
    AGENT_NEVER_STARTED: "runner_unavailable",
    AGENT_TOOL_LOOP: "agent_tool_loop",
    CI_AUTHORIZATION_DENIED: "ci_authorization",
    CI_FLOW_DENIED: "ci_authorization",
    CI_REVIEW_DENIED: "ci_authorization",
    HOOK_CREDENTIAL_UNBOUND: "hook_binding_invalid",
    HOOK_BINDING_INVALID: "hook_binding_invalid",
    PRIVATE_RUNNER_KILLED: "runner_error",
}
