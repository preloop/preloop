"""Tell the ticket why a run's changes were not published.

An implementation run whose changes the verification gate refuses opens no
pull request. The person who filed the ticket is waiting for one, so the run
leaves one comment there: which required check stopped it and what to do next.

The comment is written here from the flow's own verification profile and from
fixed sentences. A check's output, file names and anything else the agent
could have written never reach the ticket; the run page has them.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Mapping, Optional
from uuid import UUID

from preloop.models.schemas.verification import (
    PROFILE_REQUIRED_CHECK,
    VerificationCommand,
)
from preloop.services.azure_work_item_pr_link import azure_work_item_key
from preloop.services.flow_execution_notifications import (
    extract_trigger_comment_target,
)
from preloop.services.flow_failure_category import (
    FAILURE_CATEGORY_VERIFICATION_BLOCKED,
    FAILURE_CATEGORY_VERIFICATION_FAILED,
)
from preloop.services.jira_pr_writeback import jira_issue_key
from preloop.services.verification import (
    configured_verification_commands,
    resolve_verification_policy,
)
from preloop.utils.secret_scrubbing import scrub_secrets

logger = logging.getLogger(__name__)

REFUSAL_CATEGORIES = frozenset(
    {FAILURE_CATEGORY_VERIFICATION_FAILED, FAILURE_CATEGORY_VERIFICATION_BLOCKED}
)

#: First sentence of every comment, also how a run recognises one of its own.
REFUSAL_LEAD = "Preloop did not open a pull request for this run."

_RUN_AGAIN = "then run the flow again"

# Why a check did not run, by the verifier's own fixed reasons.
_NOT_RUN = {
    "dirty tracked tree": (
        "could not run because the run left uncommitted changes",
        f"Open the run to see what was left uncommitted, {_RUN_AGAIN}.",
    ),
    "verification budget exhausted": (
        "did not run because the checks before it used all the time allowed",
        "Raise the flow's verification time budget or shorten the checks, "
        f"{_RUN_AGAIN}.",
    ),
    "required check timed out": (
        "did not finish in the time allowed",
        f"Raise the check's timeout or shorten it, {_RUN_AGAIN}.",
    ),
    "required command is unavailable": (
        "could not run because a tool it needs is not installed where the run works",
        "Install the tool with a setup command or use an image that has it, "
        f"{_RUN_AGAIN}.",
    ),
}

_ISOLATED_FAILURE = re.compile(
    r"Isolated verification check ([A-Za-z0-9][A-Za-z0-9_.-]{0,119}) "
    r"failed with exit (\d{1,3})\b"
)


def _configured_checks(git_config: Any) -> dict[str, VerificationCommand]:
    """Return the flow's own checks by id, or none when it has no valid profile."""
    try:
        policy = resolve_verification_policy(git_config)
        if policy.profile is None:
            return {}
        return {c.id: c for c in configured_verification_commands(policy.profile)}
    except ValueError:
        return {}


def _refused_check(
    result: Any, error_message: Any, checks: Mapping[str, VerificationCommand]
) -> tuple[Optional[VerificationCommand], Optional[str], str]:
    """Find the first check that stopped publication.

    Args:
        result: Stored execution result.
        error_message: Stored execution error.
        checks: Checks the flow configures. An id outside it is not repeated:
            the record comes from a place the agent can write to.

    Returns:
        The check, the verifier's reason when it did not run, and its output,
        which is only ever compared with known text.
    """
    evidence = result.get("verification") if isinstance(result, dict) else None
    records = evidence.get("checks") if isinstance(evidence, dict) else None
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict):
            continue
        skipped = record.get("skipped_reason")
        if record.get("exit_code") in (None, 0) and not skipped:
            continue
        check = checks.get(str(record.get("id")))
        if check is not None:
            return check, str(skipped or "") or None, str(record.get("output_excerpt"))
    isolated = _ISOLATED_FAILURE.search(str(error_message or ""))
    if isolated and isolated[1] in checks:
        missing = isolated[2] in {"126", "127"}
        return (
            checks[isolated[1]],
            "required command is unavailable" if missing else None,
            str(error_message),
        )
    return None, None, ""


def format_refusal_comment(
    *,
    git_config: Any,
    result: Any,
    error_message: Any,
    failure_category: str,
    execution_url: str,
) -> str:
    """Say in plain words why nothing was published and what to do about it.

    Args:
        git_config: The flow's ``git_clone_config``.
        result: Stored execution result.
        error_message: Stored execution error.
        failure_category: ``verification_failed`` or ``verification_blocked``.
        execution_url: Console page of the run.

    Returns:
        Plain text without markup, which every tracker shows as written.
    """
    check, skipped, output = _refused_check(
        result, error_message, _configured_checks(git_config)
    )
    if check is None:
        if failure_category == FAILURE_CATEGORY_VERIFICATION_BLOCKED:
            reason = "A check it must pass before publishing could not run."
        else:
            reason = "A check it must pass before publishing failed."
        action = f"Open the run to see which check it was, fix the cause, {_RUN_AGAIN}."
    elif check.id == PROFILE_REQUIRED_CHECK:
        reason = (
            "The flow has no test or lint command for the files that changed, so "
            "the changes could not be checked."
        )
        action = (
            "Open the flow, add this repository's own commands under "
            f"Verification commands, {_RUN_AGAIN}."
        )
    elif skipped:
        how, action = _NOT_RUN.get(
            skipped,
            (
                "could not run",
                f"Open the run to see why, fix the cause, {_RUN_AGAIN}.",
            ),
        )
        reason = f'The required check "{check.id}" {how}.'
    elif "git diff --check" in check.command and ": trailing whitespace." in output:
        reason = (
            f'The required check "{check.id}" failed: the changes have spaces or '
            "tabs at the end of a line."
        )
        action = (
            "Run the flow again. To have Preloop remove them before it checks, "
            "set strip_trailing_whitespace: true in the flow's verification "
            "profile first."
        )
    elif "git diff --check" in check.command:
        reason = (
            f'The required check "{check.id}" failed: the changes have whitespace '
            "errors or leftover conflict markers."
        )
        action = "Open the run to see the lines, then run the flow again."
    else:
        reason = f'The required check "{check.id}" ran on the changes and failed.'
        action = (
            "Open the run to see its output. Add what was missing to this ticket, or "
            f"correct the check in the flow, {_RUN_AGAIN}."
        )
    return "\n\n".join(
        [f"{REFUSAL_LEAD} {reason}", f"What to do: {action}", f"Run: {execution_url}"]
    )


def refusal_comment_target(trigger: Any) -> Optional[str]:
    """Return the ticket a trigger snapshot refers to, if it is one.

    Args:
        trigger: Execution trigger snapshot.

    Returns:
        Issue number, Jira key or work item key. None for a pull request, whose
        number names another object on some code hosts, and for a run started
        by one of these comments, which would otherwise answer itself forever.
    """
    if not isinstance(trigger, dict):
        return None
    payload = trigger.get("payload")
    payload = payload if isinstance(payload, dict) else trigger
    if payload.get("pull_request") or payload.get("merge_request"):
        return None
    if payload.get("object_kind") == "merge_request":
        return None
    # GitHub reports a comment on a pull request as one on an issue.
    issue = payload.get("issue")
    if isinstance(issue, dict) and issue.get("pull_request"):
        return None
    if REFUSAL_LEAD in json.dumps(
        [payload.get("comment"), payload.get("object_attributes")], default=str
    ):
        return None
    return (
        jira_issue_key(trigger)
        or azure_work_item_key(trigger)
        or extract_trigger_comment_target(trigger)
    )


async def post_refusal_comment(
    *, tracker_client: Any, trigger: Any, body: str, execution_id: UUID | str
) -> bool:
    """Post the comment on the triggering ticket. Never raises.

    Args:
        tracker_client: Client of the tracker the ticket lives in, or None.
        trigger: Execution trigger snapshot.
        body: Text from :func:`format_refusal_comment`.
        execution_id: Execution id, for logs.

    Returns:
        True when the comment was posted.
    """
    target = refusal_comment_target(trigger)
    if tracker_client is None or not target:
        return False
    if jira_issue_key(trigger) and not callable(
        getattr(tracker_client, "add_remote_link", None)
    ):
        # A code host client must not receive a Jira key.
        return False
    try:
        await tracker_client.add_comment(target, scrub_secrets(body) or body)
    except Exception as exc:  # noqa: BLE001 - best effort, status is persisted
        logger.warning(
            "Could not say on ticket %s why execution %s published nothing: %s",
            target,
            execution_id,
            type(exc).__name__,
        )
        return False
    logger.info("Said on ticket %s why %s published nothing", target, execution_id)
    return True
