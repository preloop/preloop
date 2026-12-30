"""Explicit native restricted-CI checkout without provider publication authority."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy.orm import Session

from preloop.models import crud, models
from preloop.services.publication_credentials import mint_repository_lease
from preloop.services.review_context import require_primary_only
from preloop.services.submodule_access import CONTEXT_KEY as SUBMODULE_ACCESS_KEY
from preloop.services.submodule_access import lease_review_submodules
from preloop.services.trusted_publisher import PublicationLease

logger = logging.getLogger(__name__)

# Initial native capability is verified against the actual Codex executor.
# New executors require an explicit exact-checkout and launch-boundary review.
READ_ONLY_NATIVE_AGENT_TYPES: frozenset[str] = frozenset({"codex"})
SERVER_POOL = "server"
AUTO_POOL = "auto"

#: Stands in the bound-review preamble for the time-limit paragraph. The
#: prompt is assembled before admission, and the deadline is anchored at
#: admission, so the orchestrator replaces this with
#: :func:`state_review_deadline` when it fixes the deadline.
REVIEW_DEADLINE_PLACEHOLDER = "[time limit: stated when the run is admitted]\n"

#: What a bound reviewer is told to do with its time limit. The result schema
#: belongs to the flow owner, so this names no fields.
REVIEW_DEADLINE_GUIDANCE = (
    "Run `date -u` to see the current time. Plan your reading so that your "
    "answer is written before the limit: a run that reaches the limit without "
    "an answer returns nothing. If you cannot finish the review in time, say "
    "so in your answer. Never report a pass or no issues for a change you "
    "have not finished reading. Use the failure or incomplete form that the "
    "result format defines, list the findings you have verified so far, and "
    "name the files or areas you did not review.\n"
)


def review_deadline_text(budget_seconds: int | None, deadline: datetime | None) -> str:
    """The time-limit paragraph of a bound-review preamble.

    Args:
        budget_seconds: The run's total budget, as the monitor enforces it.
        deadline: The absolute time the monitor stops the run.

    Returns:
        The paragraph, ending in a newline. Without a budget or deadline it
        keeps the guidance and states no time it cannot vouch for.
    """
    if budget_seconds is None or deadline is None:
        return "Time limit: this run has a time limit. " + REVIEW_DEADLINE_GUIDANCE
    at = deadline.astimezone(timezone.utc).replace(microsecond=0)
    return (
        f"Time limit: this run has {int(budget_seconds)} seconds in total, "
        f"counted from when it was admitted, and is stopped at "
        f"{at.strftime('%Y-%m-%dT%H:%M:%SZ')} (UTC). " + REVIEW_DEADLINE_GUIDANCE
    )


def review_output_limit_text(limit_tokens: int | None) -> str:
    """The per-result output limit paragraph of a bound-review preamble.

    Args:
        limit_tokens: The catalog limit in effect, in tokens, or None when it
            is not known where the prompt is finished.

    Returns:
        The paragraph, ending in a newline.
    """
    if limit_tokens is None:
        stated = "Each command result has a size limit"
    else:
        stated = (
            f"Each command result is limited to {limit_tokens} tokens "
            f"(about {limit_tokens * 4} bytes); request max_output_tokens up "
            "to that on long reads, since the default is lower"
        )
    return (
        f"Output limit: {stated}. A longer result is cut in the middle and "
        "starts with `Warning: truncated output`. Read a long patch per file "
        "or in line ranges, and confirm you reached its end.\n"
    )


def without_review_deadline_placeholder(prompt: Any) -> Any:
    """A prompt that is safe to send: no unfilled time-limit placeholder.

    Every place a prompt leaves for a runner or a model calls this, so a
    path that never fixed the deadline (a row stored before the limit was
    persisted, a rebuilt context) still sends the guidance, with no time it
    cannot vouch for, and never the literal placeholder.

    Args:
        prompt: The outgoing prompt; anything that is not a string is
            returned unchanged.

    Returns:
        The prompt with any placeholder replaced by the time-free paragraph.
    """
    if isinstance(prompt, str) and REVIEW_DEADLINE_PLACEHOLDER in prompt:
        return prompt.replace(
            REVIEW_DEADLINE_PLACEHOLDER,
            review_deadline_text(None, None) + review_output_limit_text(None),
        )
    return prompt


def state_review_deadline(
    context: dict[str, Any],
    budget_seconds: int | None,
    deadline: datetime | None,
) -> None:
    """Replace the preamble placeholder with the time and output limits.

    A prompt without the placeholder (any run that is not a bound read-only
    review, or one already stated) is left unchanged.

    Args:
        context: Execution context whose ``prompt`` is updated in place.
        budget_seconds: The run's total budget.
        deadline: The absolute time the run is stopped.
    """
    prompt = context.get("prompt")
    if isinstance(prompt, str) and REVIEW_DEADLINE_PLACEHOLDER in prompt:
        from preloop.agents.codex_model_catalog import (
            tool_output_limit_for_context,
        )

        try:
            limit: int | None = tool_output_limit_for_context(context)
        except Exception:  # noqa: BLE001 - never block a launch on wording
            logger.warning("Could not resolve the Codex tool output limit")
            limit = None
        context["prompt"] = prompt.replace(
            REVIEW_DEADLINE_PLACEHOLDER,
            review_deadline_text(budget_seconds, deadline)
            + review_output_limit_text(limit),
            1,
        )


def read_only_review(config: Any) -> bool:
    """Whether an administrator selected the read-only review contract."""
    return isinstance(config, dict) and config.get("publication_mode") == "read_only"


#: Where the CI-identity trigger is documented.
READ_ONLY_TRIGGER_DOC = "docs/guide/flows/restricted-ci.md"


class ReadOnlyHumanTriggerError(ValueError):
    """A person (console, session or account key) triggered a read-only review.

    Read-only review runs only as a restricted CI execution, so such a trigger
    would create an execution that fails at startup. Raised before any row is
    written; the API answers 409.
    """


def read_only_trigger_message(flow_id: Any) -> str:
    """The refusal a human trigger of a read-only review flow receives.

    A CI-only flow keeps the original sentence. An event-started posting
    flow names the pull request event. A flow that has both names both.

    Args:
        flow_id: The flow that was triggered, or its id. An id alone is
            treated as a CI-only flow.

    Returns:
        The 409 detail. No execution was created.
    """
    flow = flow_id if not isinstance(flow_id, (str, int)) else None
    identifier = getattr(flow, "id", flow_id)
    ci_only = (
        "This flow is a read-only review, which runs only from its restricted "
        "CI identity; no execution was created. Trigger it with that "
        f"identity's CI key: POST /api/v1/flows/{identifier}/trigger with a body "
        'of exactly {"pr_number": <pull request number>, "head_sha": '
        '"<full head commit SHA>"}. See '
        f"{READ_ONLY_TRIGGER_DOC}."
    )
    from preloop.services.event_review import (
        event_review_posting_configured,
        flow_has_ci_identity,
    )

    if flow is None or not event_review_posting_configured(flow):
        return ci_only
    if flow_has_ci_identity(flow):
        return (
            "This flow is a read-only review. A pull request event on its "
            "GitHub App tracker starts it, or its restricted CI key does: "
            f"POST /api/v1/flows/{identifier}/trigger with a body of exactly "
            '{"pr_number": <pull request number>, "head_sha": '
            '"<full head commit SHA>"}. The console, a manual trigger, and '
            "a retry do not. No execution was created. See "
            f"{READ_ONLY_TRIGGER_DOC}."
        )
    return (
        "This flow is a read-only review. A pull request event on its "
        "GitHub App tracker starts it. The console, the trigger API, and "
        "a retry do not. No execution was created."
    )


def reject_human_read_only_trigger(flow: Any) -> None:
    """Refuse a non-CI trigger of a read-only review flow before insert.

    Args:
        flow: Flow row or namespace.

    Raises:
        ReadOnlyHumanTriggerError: The flow is in read-only review mode.
    """
    if read_only_review(getattr(flow, "git_clone_config", None)):
        raise ReadOnlyHumanTriggerError(read_only_trigger_message(flow))


def validate_read_only_configuration(config: dict[str, Any]) -> None:
    """Reject publication and alternate repository selection in this mode."""
    require_primary_only(config)
    shared = config.get("ci_project_selection") is True
    if shared and not read_only_review(config):
        raise ValueError("CI project selection requires read_only publication mode")
    if not read_only_review(config):
        if config.get("platform_review") is not None:
            raise ValueError("platform_review requires read_only publication mode")
        if config.get("review_integrity") is not None:
            raise ValueError("review_integrity requires read_only publication mode")
        return
    from preloop.services.review_integrity import validate_review_integrity_block

    validate_review_integrity_block(config.get("review_integrity"))
    # ``platform_review`` is the one publication block this mode accepts: the
    # control plane posts the validated result itself and the run still gets
    # no write credential. Its shape is checked when the flow is saved and
    # again before every publication, never here: this function also runs
    # when a CI identity authenticates, and the flow's posting settings give
    # an identity no authority, so they must not be able to invalidate it.
    repositories = config.get("repositories") or []
    if shared and (
        not isinstance(repositories, list)
        or not repositories
        or any(
            not isinstance(repo, dict)
            or not repo.get("project_id")
            or not repo.get("tracker_id")
            or repo.get("repository_url")
            for repo in repositories
        )
        or len({repo["project_id"] for repo in repositories}) != len(repositories)
    ):
        raise ValueError(
            "Shared CI review requires unique explicit project repositories"
        )
    if (
        config.get("enabled") is not True
        or (not shared and len(repositories) != 1)
        or config.get("repository_bindings")
        or config.get("create_pull_request")
        or config.get("publication_approval")
        or any(
            config.get(key)
            for key in (
                "report_publication",
                "follow_up_filing",
                "backport",
                "verification",
            )
        )
    ):
        raise ValueError(
            "Read-only review requires one native repository and no publication configuration"
        )


def _flow_pool(flow: Any) -> str | None:
    pool = getattr(flow, "runner_pool", None)
    if not isinstance(pool, str) or not pool.strip():
        return None
    return pool.strip()


def read_only_private_runner(flow: Any) -> bool:
    """Whether the flow runs read-only review on a private runner host profile.

    The pool must be named explicitly (not ``server``, ``auto`` or the
    account default) and the flow's own ``agent_config`` must name the Codex
    host profile. Everything else about the executor is checked by
    :func:`validate_read_only_executor`.

    Args:
        flow: Flow row or namespace.

    Returns:
        True for the private-runner shape, False for the hosted shape.
    """
    from preloop.services.host_exec import host_exec_profile_name

    pool = _flow_pool(flow)
    if pool is None or pool.lower() in {SERVER_POOL, AUTO_POOL}:
        return False
    return bool(host_exec_profile_name(getattr(flow, "agent_config", None)))


def validate_read_only_flow(flow: Any) -> None:
    """Read-only review has no external MCP tools or restored workspace.

    Two executors are admitted: the hosted ephemeral Codex executor on the
    ``server`` pool, and a Codex host profile on an explicitly named private
    runner pool (the host CLI's own login serves the model).
    """
    config = flow.git_clone_config or {}
    if not read_only_review(config):
        return
    validate_read_only_configuration(config)
    validate_read_only_executor(flow)
    if flow.allowed_mcp_servers or flow.allowed_mcp_tools:
        raise ValueError("Read-only review requires no MCP tools or servers")


def _own_runner_reference(reference: str, execution: Any) -> bool:
    """A private-runner lease reference that names this very execution."""
    execution_id = getattr(execution, "id", None)
    parts = reference.split(":")
    return (
        execution_id is not None
        and len(parts) >= 3
        and parts[-1].lower() == str(execution_id).lower()
    )


def validate_read_only_executor(
    flow: Any, context: dict[str, Any] | None = None, execution: Any = None
) -> None:
    """Check effective routing at admission, before lease issuance, and launch.

    Args:
        flow: Flow row or namespace.
        context: Execution context (agent type/config overrides, trigger data).
        execution: Execution row, used to reject resumed runner sessions.

    Raises:
        ValueError: When the effective executor is not an admitted read-only
            review executor.
    """
    from preloop.services.host_exec import host_exec_profile_name, host_exec_workspace
    from preloop.services.runner_service import unwrap_agent_config

    private = read_only_private_runner(flow)
    reference = getattr(execution, "agent_session_reference", None)
    if (
        isinstance(reference, str)
        and reference.startswith("runner:")
        and not (private and _own_runner_reference(reference, execution))
    ):
        raise ValueError("Read-only review cannot resume a private runner session")
    context = context or {}
    kind = context.get("agent_type", getattr(flow, "agent_type", None))
    if kind not in READ_ONLY_NATIVE_AGENT_TYPES or (
        not private and getattr(flow, "runner_pool", None) != SERVER_POOL
    ):
        raise ValueError(
            "Read-only review requires a supported native executor: hosted "
            "Codex on the server pool, or a Codex host_exec_profile on a "
            "named private runner pool"
        )
    profile = (
        host_exec_profile_name(getattr(flow, "agent_config", None)) if private else None
    )
    configs = [getattr(flow, "agent_config", None), context.get("agent_config")]
    for config in configs:
        config = unwrap_agent_config(config) or {}
        if not isinstance(config, dict):
            raise ValueError("Read-only review requires valid native configuration")
        for source in (config, config.get("agent_config") or {}):
            if not isinstance(source, dict):
                continue
            if source.get("execution_path") == "persistent" or source.get("harness"):
                raise ValueError(
                    "Read-only review requires a supported native executor"
                )
            selected = source.get("host_exec_profile")
            if selected and (not private or selected != profile):
                raise ValueError(
                    "Read-only review requires a supported native executor"
                )
            if private and source.get("workspace") is not None:
                raise ValueError(
                    "Read-only review clones the admitted revision; an "
                    "authorized host directory is not supported"
                )
    if private and host_exec_workspace(getattr(flow, "agent_config", None)):
        raise ValueError(
            "Read-only review clones the admitted revision; an authorized "
            "host directory is not supported"
        )
    details = context.get("trigger_event_data") or {}
    payload = details.get("payload") or {}
    override = context.get("host_exec_profile")
    allowed_runner = (None, _flow_pool(flow)) if private else (None, SERVER_POOL)
    if (
        (override and (not private or override != profile))
        or any(
            source.get("_runner") not in allowed_runner
            for source in (details, payload)
            if isinstance(source, dict)
        )
        or (
            private
            and any(
                context.get(key)
                for key in ("host_exec_resume", "resume_from", "session_id")
            )
        )
    ):
        raise ValueError("Read-only review cannot override native routing")


async def prepare_read_only_review(
    db: Session,
    flow: models.Flow,
    execution: models.FlowExecution,
    context: dict[str, Any],
    *,
    mint: bool = True,
) -> PublicationLease | None:
    """Reauthorize persisted ownership, then mint only a read-scoped App lease.

    Args:
        db: Database session.
        flow: Read-only review flow.
        execution: Restricted CI execution row.
        context: Execution or host checkout context, extended in place.
        mint: Mint the lease. A private-runner execution context only needs
            the checks and the exact revision; its lease is minted when the
            checkout plan is delivered to the runner.

    Returns:
        The minted lease, or None when ``mint`` is False.

    Raises:
        ValueError: When authority, binding or executor checks fail.
    """
    validate_read_only_flow(flow)
    validate_read_only_executor(flow, context, execution)
    from pydantic import ValidationError

    from preloop.schemas.ci_execution import CiReviewBinding, EventReviewBinding

    binding: CiReviewBinding | EventReviewBinding | None = (
        crud.crud_ci_execution.authorize_dispatch(db, execution=execution)
    )
    if binding is None:
        try:
            binding = EventReviewBinding.model_validate(execution.ci_review_binding)
        except ValidationError:
            binding = None
    if binding is None or not read_only_review(flow.git_clone_config):
        raise ValueError("Read-only review requires a restricted CI execution")
    if str(flow.id) != str(binding.flow_id) or str(flow.account_id) != str(
        binding.account_id
    ):
        raise ValueError("Read-only review flow binding changed")
    if any(
        context.get(key)
        for key in (
            "workspace_restore_archive",
            "cli_session_restore_archive",
            "native_session_reference",
            "checkpoint_resume_authorized",
            "published_branch_handoff_authorized",
        )
    ) or (context.get("trigger_event_data") or {}).get("_resume"):
        raise ValueError(
            "Read-only review does not support workspace or session restoration"
        )
    tracker = crud.crud_tracker.get_by_id_and_account(
        db, id=str(binding.tracker_id), account_id=str(binding.account_id)
    )
    if tracker is None or binding.tracker_type != "github":
        raise ValueError("Read-only review requires the owning GitHub App tracker")
    candidates = [
        repo
        for repo in flow.git_clone_config["repositories"]
        if repo.get("project_id") == str(binding.project_id)
    ]
    if len(candidates) != 1:
        raise ValueError("Read-only review requires one principal-bound repository")
    repository = dict(candidates[0])
    pinned = (
        isinstance(binding, EventReviewBinding) and binding.context_grant_id is not None
    )
    if pinned:
        # Only the controller handles the additional sources. The agent
        # continues to get one repository and exactly one scoped lease.
        repository.pop("context_repositories", None)
    require_primary_only(repository)
    if (
        repository.get("project_id") != str(binding.project_id)
        or repository.get("tracker_id") != str(binding.tracker_id)
        or repository.get("repository_url")
    ):
        raise ValueError("Read-only review repository binding changed")
    url = f"https://github.com/{binding.repository_slug}.git"
    repository.update(
        repository_url=url, branch=binding.base_branch, commit=binding.head_sha
    )
    config = dict(flow.git_clone_config)
    config.update(
        repositories=[repository],
        source_branch=binding.head_sha,
        target_branch=None,
        ci_project_selection=False,
    )
    from preloop.services.review_integrity import result_binding_instruction

    context["read_only_head_sha"] = binding.head_sha
    context["read_only_base_sha"] = getattr(binding, "base_sha", None)
    context["read_only_base_ref"] = binding.base_branch
    if isinstance(binding, EventReviewBinding):
        context["read_only_fetch_ref"] = f"pull/{binding.pr_number}/head"
    context["prompt"] = (
        "Preloop review target (controller-bound):\n"
        f"Head SHA: {binding.head_sha}\n"
        f"Base SHA: {context['read_only_base_sha'] or 'unavailable'}\n"
        f"Base ref: {binding.base_branch}\n"
        + result_binding_instruction(
            flow,
            {"head_sha": binding.head_sha, "base_sha": context["read_only_base_sha"]},
        )
        + "The checked-out source of a submodule is at its path. When the change "
        "moves a submodule, its base commit is normally there too: compare them with "
        "`git -C <path> diff <old> <new>`. An empty submodule directory means "
        "that its source was not fetched. Say so, and review the rest.\n"
        + 'Before answering, read `git diff "$PRELOOP_REVIEW_BASE_SHA"...'
        '"$PRELOOP_REVIEW_HEAD_SHA"` and the changed files. '
        "Return an evidence-based review with actionable findings, or a clear "
        "no-issues conclusion. If the change cannot be read, report failure.\n"
        "For changed binaries, inspect the available static evidence. A source "
        "review alone does not require firmware signature verification or "
        "functional testing. Follow all controller and flow requirements. "
        "If any required check is incomplete, report failure with the gap and "
        "provisional findings. Otherwise, report unverified release checks as "
        "limitations and return the normal review verdict based on findings. "
        "Report observed discrepancies even for optional checks. Never claim "
        "assurance beyond the evidence.\n"
        + REVIEW_DEADLINE_PLACEHOLDER
        + "\n"
        + context.get("prompt", "")
    )
    if not mint:
        context["git_clone_config"] = config
        context["read_only_review"] = True
        context["git_credentials_map"] = {}
        return None
    if isinstance(binding, EventReviewBinding) and (
        binding.source == "operator_recovery" or pinned
    ):
        from preloop.services.event_review import ensure_event_review_admission

        await ensure_event_review_admission(db, execution=execution)
    async with httpx.AsyncClient() as client:
        lease = await mint_repository_lease(tracker, url, write=False, client=client)
        valid = (
            isinstance(lease.token, str)
            and bool(lease.token)
            and lease.repository_url == url
            and lease.expires_at.tzinfo is not None
            and lease.expires_at > datetime.now(timezone.utc)
        )
        submodules: list[PublicationLease] = []
        advice = "read_only"
        # A private runner receives exactly one lease and one repository. A
        # pinned context review has its own separately approved sources.
        if valid and not pinned and not read_only_private_runner(flow):
            submodules, advice = await lease_review_submodules(
                db, flow, binding, lease, client
            )
    if not valid:
        raise ValueError("Read-only review lease is invalid or expired")
    context["git_clone_config"] = config
    context["read_only_review"] = True
    context["git_credentials_map"] = {
        url: {
            "token": lease.token,
            "tracker_type": "github",
            "permission": "read",
            "username": "x-access-token",
        }
    }
    context["_submodule_leases"] = submodules
    context[SUBMODULE_ACCESS_KEY] = {
        "advice": advice,
        "repositories": [
            {
                "url": item.repository_url,
                "username": "x-access-token",
                "token": item.token,
            }
            for item in submodules
        ],
    }
    return lease


#: Lease key naming a read-only review on a host profile. Persisted leases
#: carry only ``{"mode": "read_only"}``; delivery adds the admitted commit.
HOST_READ_ONLY_LEASE_KEY = "host_exec_read_only"
#: Profile capability a runner advertises when it enforces this contract.
HOST_READ_ONLY_CAPABILITY = "host_read_only_review"
#: Control-plane key on the execution result for the runner receipt.
HOST_READ_ONLY_RESULT_KEY = "host_read_only_review"
_SHA_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")

# Leases delivered to a runner from this process, by execution id. Runner
# delivery and completion share one WebSocket (one process), and the
# orchestrator that starts the lease delivers the first plan itself. GitHub
# expiry bounds a lease this process cannot see, and the runner revokes its
# copy as soon as the checkout is done.
_delivered_read_leases: dict[str, list[PublicationLease]] = {}


def register_delivered_read_lease(execution_id: Any, lease: PublicationLease) -> None:
    """Remember a delivered read lease so completion can revoke it."""
    _delivered_read_leases.setdefault(str(execution_id), []).append(lease)


async def revoke_delivered_read_leases(execution_id: Any) -> int:
    """Revoke every read lease this process delivered for an execution.

    Args:
        execution_id: Execution id.

    Returns:
        Number of leases whose revocation GitHub confirmed.
    """
    from preloop.services.publication_credentials import revoke_repository_lease
    from preloop.services.trusted_publisher import PublicationError

    leases = _delivered_read_leases.pop(str(execution_id), [])
    revoked = 0
    if not leases:
        return 0
    async with httpx.AsyncClient() as client:
        for lease in leases:
            try:
                await revoke_repository_lease(lease, client)
                revoked += 1
            except PublicationError:
                logger.warning(
                    "Read-only review lease revocation failed; expiry remains enforced"
                )
    return revoked


def host_read_only_receipt_error(
    message: Mapping[str, Any], pending_job: Mapping[str, Any]
) -> tuple[str | None, dict[str, Any] | None]:
    """Check the runner's read-only receipt for a successful host completion.

    Args:
        message: Runner completion envelope.
        pending_job: Persisted lease, which names the admitted commit.

    Returns:
        ``(error, receipt)``. ``error`` is None when the runner proves it
        checked out the admitted commit and ran Codex in the read-only sandbox.
    """
    lease = pending_job.get(HOST_READ_ONLY_LEASE_KEY)
    expected = lease.get("commit") if isinstance(lease, Mapping) else None
    receipt = message.get(HOST_READ_ONLY_LEASE_KEY)
    if not isinstance(receipt, Mapping):
        return "Runner did not confirm the read-only review contract", None
    commit = receipt.get("commit")
    clean = {
        "commit": commit if isinstance(commit, str) else None,
        "sandbox": receipt.get("sandbox"),
        "lease_revoked": receipt.get("lease_revoked") is True,
    }
    if (
        not isinstance(expected, str)
        or not _SHA_RE.fullmatch(expected)
        or commit != expected
    ):
        return "Runner checkout does not match the admitted revision", clean
    if clean["sandbox"] != "read-only":
        return "Runner did not run Codex in the read-only sandbox", clean
    return None, clean


#: Line the hosted read-only container prints, with the admitted commit, as
#: the last step of its startup chain: after the pinned checkout is verified
#: and setup commands completed, before the agent starts. Any earlier failure
#: exits the container first, so the line is never printed for it.
READ_ONLY_STARTUP_MARKER = "PRELOOP_READ_ONLY_STARTUP"
#: Version of the startup receipt shape. Fields are only ever added.
STARTUP_RECEIPT_VERSION = 1
#: Line a hosted harness prints with its CLI version before the agent starts.
HARNESS_VERSION_MARKER = "PRELOOP_HARNESS_VERSION"
_HARNESS_VERSION_RE = re.compile(
    rf"^{HARNESS_VERSION_MARKER} (codex) codex-cli "
    r"(\d{1,4}\.\d{1,4}\.\d{1,4}(?:-[0-9A-Za-z.]{1,32})?)$"
)


def harness_cli_from_line(line: str) -> dict[str, str] | None:
    """Parse the harness version line a hosted container prints.

    Args:
        line: One stripped agent log line.

    Returns:
        ``{"name", "version"}`` for a well-formed Codex version line, else
        None.
    """
    match = _HARNESS_VERSION_RE.fullmatch(line) if isinstance(line, str) else None
    if match is None:
        return None
    return {"name": match.group(1), "version": match.group(2)}


def read_only_startup_line(commit: str) -> str:
    """The exact startup line for an admitted commit.

    Args:
        commit: Admitted full-length lowercase head SHA.

    Returns:
        The line the container prints once startup completed.

    Raises:
        ValueError: When ``commit`` is not a full-length lowercase SHA.
    """
    if not isinstance(commit, str) or not _SHA_RE.fullmatch(commit):
        raise ValueError("Read-only review requires a full admitted commit SHA")
    return f"{READ_ONLY_STARTUP_MARKER} {commit}"


def hosted_startup_receipt(
    commit: str,
    *,
    setup_completed: bool,
    agent_started_at: str | None,
    agent_cli: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build the controller-observed startup receipt for a hosted review.

    Args:
        commit: Admitted head SHA the pinned checkout was verified against.
        setup_completed: Whether the startup chain finished without a setup
            failure being reported.
        agent_started_at: ISO-8601 UTC time the agent start was observed.
        agent_cli: CLI name and version the container printed before the
            agent started, or None when no version line was seen.

    Returns:
        The receipt stored on ``flow_execution.startup_receipt``.
    """
    return {
        "version": STARTUP_RECEIPT_VERSION,
        "executor": "hosted",
        "commit": commit,
        "checkout_verified": setup_completed,
        "setup_completed": setup_completed,
        "agent_started_at": agent_started_at,
        "lease_revoked": None,
        "agent_cli": dict(agent_cli) if agent_cli else None,
    }


def public_startup_receipt(execution: Any) -> dict[str, Any] | None:
    """Project the startup receipt for a restricted CI caller.

    The hosted receipt comes from ``flow_execution.startup_receipt``. A
    private-runner review reports the runner receipt it stored on the result
    under ``host_read_only_review``, mapped to the same shape.

    Args:
        execution: Flow execution row.

    Returns:
        The receipt, or None when the execution has none (yet).
    """
    stored = getattr(execution, "startup_receipt", None)
    if isinstance(stored, Mapping) and stored.get("commit"):
        from preloop.services.review_diff import review_diff_identity

        diff = review_diff_identity(execution)
        reason = None
        if diff is None:
            reason = stored.get("diff_unavailable_reason")
            if reason not in {
                "base_unknown",
                "invalid_revision",
                "head_mismatch",
                "ambiguous_merge_base",
                "receipt_too_large",
                "unverified_receipt",
                "history_unavailable",
                "unsupported_path_encoding",
            }:
                reason = "unverified_receipt" if stored.get("diff") else "not_recorded"
        return {
            "version": STARTUP_RECEIPT_VERSION,
            "executor": "hosted",
            "commit": stored.get("commit"),
            "checkout_verified": stored.get("checkout_verified") is True,
            "setup_completed": stored.get("setup_completed") is True,
            "agent_started_at": stored.get("agent_started_at"),
            "lease_revoked": stored.get("lease_revoked"),
            "diff": diff,
            "diff_unavailable_reason": reason,
            "agent_cli": _stored_agent_cli(stored.get("agent_cli")),
        }
    result = getattr(execution, "result", None)
    runner = (
        result.get(HOST_READ_ONLY_RESULT_KEY) if isinstance(result, Mapping) else None
    )
    if not isinstance(runner, Mapping):
        return None
    binding = getattr(execution, "ci_review_binding", None)
    admitted = binding.get("head_sha") if isinstance(binding, Mapping) else None
    commit = runner.get("commit")
    verified = isinstance(commit, str) and commit == admitted
    return {
        "version": STARTUP_RECEIPT_VERSION,
        "executor": "private_runner",
        "commit": commit if isinstance(commit, str) else None,
        "checkout_verified": verified,
        "setup_completed": verified and runner.get("sandbox") == "read-only",
        "agent_started_at": None,
        "lease_revoked": runner.get("lease_revoked") is True,
        "sandbox": runner.get("sandbox"),
        # The runner does not report its CLI version yet.
        "agent_cli": None,
    }


def startup_receipt_status(
    execution: Any, receipt: Mapping[str, Any] | None
) -> str | None:
    """Say whether a null receipt is still expected or final.

    The controller records the hosted receipt when it sees the agent start
    marker, which follows checkout, setup and the diff identity. A run is
    RUNNING from the moment its container starts, so the trigger response
    and early status reads legitimately carry no receipt yet.

    Args:
        execution: Flow execution row.
        receipt: Its ``public_startup_receipt`` projection.

    Returns:
        ``recorded``, ``failed`` or ``pending``; None without a CI binding.
    """
    binding = getattr(execution, "ci_review_binding", None)
    if not isinstance(binding, Mapping):
        return None
    if isinstance(receipt, Mapping):
        verified = (
            receipt.get("checkout_verified") is True
            and receipt.get("setup_completed") is True
        )
        return "recorded" if verified else "failed"
    terminal = crud.crud_flow_execution.TERMINAL_EXECUTION_STATUSES
    if getattr(execution, "status", None) in terminal:
        return "failed"
    return "pending"


def _stored_agent_cli(value: Any) -> dict[str, str] | None:
    """Project a stored ``agent_cli`` entry; anything malformed is None."""
    if not isinstance(value, Mapping):
        return None
    name, version = value.get("name"), value.get("version")
    if not isinstance(name, str) or not isinstance(version, str):
        return None
    return {"name": name, "version": version}
