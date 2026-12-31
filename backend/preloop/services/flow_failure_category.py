"""Derive the stable failure category recorded on a failed flow execution.

``FlowExecution.error_message`` is free-form text: a Kubernetes API dump, a
provider stack trace, the tail of a shell script. It tells a user what
happened but nothing can *count* it, alert on it, or route it. Staging showed
the cost of that — 100 failed executions collapsing into nine distinct causes
that nobody could see without reading a hundred messages by hand.

``failure_category`` is the small, closed vocabulary those causes map onto.
It is derived once, at failure time, from the most authoritative signal
available and stored on the execution so the list/detail APIs and the console
can group by it. The precedence is: an explicit category named by the runner,
then structural message shapes that identify the failing layer regardless of
provider noise (a Job name conflict, a wall-clock timeout, a stop, the
completion contract), then the agent executor's full-log analysis verdict,
then provider-message patterns.

The vocabulary is deliberately about *where* a run broke and *who can fix
it*, not about severity:

``runner_conflict``
    The agent Job/container could not be created because its name was already
    taken (Kubernetes 409 AlreadyExists). Infrastructure, always transient.
``runner_error``
    Runtime infrastructure failures, including startup errors (bad manifest,
    quota) and confirmed container memory kills.
``launch_payload_too_large``
    Setup was refused before launch because a process or transport size limit
    was exceeded; the diagnostic records repository count, bytes and limit.
``model_transient``
    The model provider dropped, throttled or 5xx'd the request mid-run.
    Retryable, and the reason the run-level retry exists.
``model_auth``
    Credentials were rejected upstream (or by the gateway). Retrying is
    hopeless until a key/subscription is fixed.
``provider_billing``
    The provider refused the call on billing, credit or quota grounds (HTTP
    402, or a 429 whose body names a quota). Hopeless until the account is
    topped up, which is exactly what ``model_transient`` used to promise the
    opposite of: staging showed HTTP 402 "Insufficient Balance" runs chipped
    "model transient: usually works on a retry".
``model_quota``
    Superseded by ``provider_billing``, which is written instead. Kept in the
    vocabulary so executions classified before it still read as something.
``repeated_upstream_failure``
    The gateway stopped the run because its model calls kept failing the same
    way: the same request, error class and status several times in a row
    (``agent_config.limits.max_consecutive_identical_upstream_failures``,
    default 3; 2 for a class that can never succeed on retry). Retrying the
    run only helps once the cause (a key, a model config, a provider outage)
    has changed.
``model_config``
    The model rejected the request as configured (unsupported parameters,
    model not bound to the caller's credentials), or the gateway refused it
    because the deployment gave the hosted model no operator tariff. All of
    these are deterministic: the answer is a different model or a BYOK key,
    never another attempt.
``no_confirmation``
    The agent exited 0 but never confirmed completion on either channel. The
    work may well have succeeded; this is Preloop's contract failing, not the
    provider's.
``context_truncated_suspected``
    The request exceeds the registered context window, or provider-reported
    input is substantially smaller than the sent prompt and tool schemas.
    Raise the model server's context window or use a model with a larger one.
``agent_no_progress``
    The agent ran and reported failure, and the container's post-execution git
    block found nothing to push: no commit, and (for a live run stopped by the
    no-progress guard) not even an uncommitted edit. The run spent its budget
    reading and planning. Nothing upstream broke, so a retry only helps when it
    changes something about the attempt, which is what
    ``agent_config.retry_on_no_progress`` does.
``setup_failed``
    A repository setup command (``git_clone_config.setup_commands``) failed
    after the clone/restore and before the agent ever started. Nothing the
    agent did caused it, and nothing it could have done would have avoided
    it.
``verification_failed``
    The publication gate (issue #428) refused to publish because a required
    check ran and failed. The implementation itself is the problem: the work
    goes back to the agent, not to the environment.
``verification_blocked``
    The publication gate refused to publish because a required check could
    not run (unavailable dependency, exit 126/127, exhausted gate budget).
    An environment gap, like ``setup_failed`` — runnable after bounded setup
    repair, never evidence of broken code.
``repository_access``
    Git could not clone or fetch the flow's repository because the remote
    refused the credential or does not show the repository to it. The
    tracker's token is the fix; a retry fails the same way.
``tool_error``
    A command or script the agent ran inside the workspace failed.
``agent_error``
    The agent process itself exited non-zero without a classifiable cause.
``budget_exceeded``
    The execution crossed a ceiling an operator set on the run itself
    (``agent_config.limits``): total tokens, USD, or turns, or a model
    gateway budget hard limit (the gateway's ``429`` budget denial, #1447).
    The gateway refuses further model requests once the limit is reached and
    the run ends here. Unlike ``provider_billing`` (the upstream says "pay us"), this
    is the account's own per-run cap doing its job. An account that used its
    allowance for built-in models is stored here too.
``model_stream_idle``
    The execution exceeded its wall-clock budget while the model stream was
    silent: the harness hit its stream idle timeout, reconnected, and the
    model had produced nothing since (issue #872). Distinct from ``timeout``
    because the fix is a shorter ``agent_config.stream_idle_timeout_seconds``
    or another model or provider, not a larger budget.
``approval_denied``
    A command in an unattended run matched a rule that requires approval,
    the run parked, and a human refused (or cancelled) the request. The run
    fails closed instead of continuing without the command.
``approval_timeout``
    The same park, but nobody decided within the flow's approval window.
``approval_unavailable``
    The run needed a per-command approval the executor cannot ask for (a
    hosted Codex container whose Preloop command hook could not be
    installed, or another hosted harness without one), so it was refused
    rather than run ungated.
``hook_binding_invalid``
    A hosted Codex run's native command-hook credential was refused by
    ``POST /api/v1/agents/permission-check`` before launch (for example a
    read-only review key with a widened scope or an attached managed
    agent), so the run ended before the container started.
``resume_failed``
    A run that parked (for an approval or for its child runs) could not be
    continued: the resume refused the parked run's checkpoint before the
    agent started. Also recorded on the parked run itself when the
    execution that continues it fails, so the parked row never reads as an
    uncategorised failure.
``gateway_bypassed``
    A private-runner Codex or Claude Code host CLI produced model output
    without a single request through the Preloop gateway, so the run was
    neither governed nor metered. Fixed by keeping the onboarded CLI
    configuration; ``agent_config.allow_unmetered_host_model`` is the
    break-glass (never in read-only review).
``timeout``
    The execution exceeded its wall-clock budget.
``cancelled``
    A human (or a policy) stopped the run.
``agent_tool_loop``
    The agent repeated the same tool calls without progress and was stopped.
``flow_config``
    The saved flow configuration cannot run.
``precheck_failed``
    The flow's pre-check (#2541) could not decide whether there was work: the
    tracker was unreachable, refused the credential, rate limited the read, or
    the evaluation ran out of time or requests. The agent never started.
``agent_reported_failure``
    The result document explicitly says the work could not complete.
``orchestrator_error`` / ``execution_error``
    An unexpected failure caught by the controller or execution persistence.
    The original message is retained for diagnosis.
``model_policy``
    The upstream provider refused the request under its safety or content policy.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from preloop.services.stream_stall import STALL_MESSAGE_MARKER
from preloop.services.upstream_errors import (
    ERROR_CLASS_BUDGET_EXCEEDED,
    ERROR_CLASS_HOSTED_TARIFF_UNCONFIGURED,
    ERROR_CLASS_NETWORK,
    ERROR_CLASS_STREAM_ABANDONED,
    ERROR_CLASS_UPSTREAM_AUTH,
    ERROR_CLASS_UPSTREAM_POLICY_REFUSAL,
    PROVIDER_POLICY_REFUSAL_MARKERS,
    ERROR_CLASS_UPSTREAM_DISCONNECT,
    ERROR_CLASS_UPSTREAM_OVERLOADED,
    ERROR_CLASS_UPSTREAM_QUOTA_EXHAUSTED,
    ERROR_CLASS_UPSTREAM_RATE_LIMITED,
)

FAILURE_CATEGORY_RUNNER_CONFLICT = "runner_conflict"
FAILURE_CATEGORY_RUNNER_ERROR = "runner_error"
FAILURE_CATEGORY_LAUNCH_PAYLOAD_TOO_LARGE = "launch_payload_too_large"
FAILURE_CATEGORY_MODEL_TRANSIENT = "model_transient"
FAILURE_CATEGORY_MODEL_AUTH = "model_auth"
FAILURE_CATEGORY_MODEL_QUOTA = "model_quota"
FAILURE_CATEGORY_PROVIDER_BILLING = "provider_billing"
FAILURE_CATEGORY_BUDGET_EXCEEDED = "budget_exceeded"
#: A run stopped by a default per-execution ceiling the flow did not set.
FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED = "default_limit_reached"
#: The gateway stopped a run whose model calls kept failing identically (#1336).
FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE = "repeated_upstream_failure"
FAILURE_CATEGORY_MODEL_CONFIG = "model_config"
FAILURE_CATEGORY_CONTEXT_TRUNCATED = "context_truncated_suspected"
FAILURE_CATEGORY_NO_CONFIRMATION = "no_confirmation"
FAILURE_CATEGORY_AGENT_NO_PROGRESS = "agent_no_progress"
# The run succeeded but the pull request it was configured to open does not
# exist (nothing pushed, or the push/PR request did not complete).
FAILURE_CATEGORY_PUBLICATION_MISSING = "publication_missing"
# The agent's commit exists but the code host refused the push (for example a
# GitHub App without the workflows permission and a change under
# .github/workflows/). The work is in the evidence pack's recovery bundle.
FAILURE_CATEGORY_PUBLICATION_FAILED = "publication_failed"
# The run finished but its result.json does not match the flow result schema
# (#868), so the result is not usable even though the agent reported success.
FAILURE_CATEGORY_RESULT_SCHEMA_INVALID = "result_schema_invalid"
#: The agent finished and its answer arrived, but Preloop could not select the
#: result from the native result transport. Our failure, never the model's.
FAILURE_CATEGORY_RESULT_SELECTION_FAILED = "result_selection_failed"
#: A read-only review result names a revision other than the admitted one
#: (for example an all-zero ``head_sha``), so it does not review this change.
FAILURE_CATEGORY_REVIEW_BINDING_MISMATCH = "review_binding_mismatch"
#: No successful command read the bound patch or a changed file.
FAILURE_CATEGORY_REVIEW_NOT_INSPECTED = "review_not_inspected"
FAILURE_CATEGORY_REVIEW_DEGENERATE = "review_degenerate"
#: The review ran, but Preloop has no record of it on the pull request.
FAILURE_CATEGORY_REVIEW_NOT_POSTED = "review_not_posted"
FAILURE_CATEGORY_SETUP_FAILED = "setup_failed"
FAILURE_CATEGORY_VERIFICATION_FAILED = "verification_failed"
FAILURE_CATEGORY_VERIFICATION_BLOCKED = "verification_blocked"
#: Git refused the repository credential, or the remote hides the repository.
FAILURE_CATEGORY_REPOSITORY_ACCESS = "repository_access"
FAILURE_CATEGORY_TOOL_ERROR = "tool_error"
FAILURE_CATEGORY_AGENT_ERROR = "agent_error"
FAILURE_CATEGORY_MODEL_STREAM_IDLE = "model_stream_idle"
FAILURE_CATEGORY_APPROVAL_DENIED = "approval_denied"
FAILURE_CATEGORY_APPROVAL_TIMEOUT = "approval_timeout"
FAILURE_CATEGORY_APPROVAL_UNAVAILABLE = "approval_unavailable"
#: A hosted run was refused before launch because the runtime credential
#: its native command hook would present is refused by permission-check.
FAILURE_CATEGORY_HOOK_BINDING_INVALID = "hook_binding_invalid"
#: A parked run's continuation failed (or refused its checkpoint).
FAILURE_CATEGORY_RESUME_FAILED = "resume_failed"
#: A private-runner host CLI produced model output without any request
#: through the Preloop gateway (and the flow did not opt out).
FAILURE_CATEGORY_GATEWAY_BYPASSED = "gateway_bypassed"
FAILURE_CATEGORY_TIMEOUT = "timeout"
FAILURE_CATEGORY_CANCELLED = "cancelled"
# Legacy value remains readable, but is never returned for a new failure.
FAILURE_CATEGORY_UNKNOWN = "unknown"
FAILURE_CATEGORY_AGENT_TOOL_LOOP = "agent_tool_loop"
FAILURE_CATEGORY_FLOW_CONFIG = "flow_config"
FAILURE_CATEGORY_RUNNER_UNAVAILABLE = "runner_unavailable"
FAILURE_CATEGORY_CI_AUTHORIZATION = "ci_authorization"
FAILURE_CATEGORY_AGENT_REPORTED_FAILURE = "agent_reported_failure"
FAILURE_CATEGORY_ORCHESTRATOR_ERROR = "orchestrator_error"
FAILURE_CATEGORY_EXECUTION_ERROR = "execution_error"
FAILURE_CATEGORY_MODEL_POLICY = "model_policy"
FAILURE_CATEGORY_PRECHECK_FAILED = "precheck_failed"

FAILURE_CATEGORIES = (
    FAILURE_CATEGORY_PUBLICATION_FAILED,
    FAILURE_CATEGORY_LAUNCH_PAYLOAD_TOO_LARGE,
    FAILURE_CATEGORY_AGENT_TOOL_LOOP,
    FAILURE_CATEGORY_RUNNER_UNAVAILABLE,
    FAILURE_CATEGORY_CI_AUTHORIZATION,
    FAILURE_CATEGORY_FLOW_CONFIG,
    FAILURE_CATEGORY_AGENT_REPORTED_FAILURE,
    FAILURE_CATEGORY_ORCHESTRATOR_ERROR,
    FAILURE_CATEGORY_EXECUTION_ERROR,
    FAILURE_CATEGORY_MODEL_POLICY,
    FAILURE_CATEGORY_PRECHECK_FAILED,
    FAILURE_CATEGORY_RUNNER_CONFLICT,
    FAILURE_CATEGORY_RUNNER_ERROR,
    FAILURE_CATEGORY_MODEL_TRANSIENT,
    FAILURE_CATEGORY_MODEL_AUTH,
    FAILURE_CATEGORY_PROVIDER_BILLING,
    FAILURE_CATEGORY_BUDGET_EXCEEDED,
    FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED,
    FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE,
    FAILURE_CATEGORY_MODEL_QUOTA,
    FAILURE_CATEGORY_MODEL_CONFIG,
    FAILURE_CATEGORY_CONTEXT_TRUNCATED,
    FAILURE_CATEGORY_NO_CONFIRMATION,
    FAILURE_CATEGORY_AGENT_NO_PROGRESS,
    FAILURE_CATEGORY_PUBLICATION_MISSING,
    FAILURE_CATEGORY_RESULT_SCHEMA_INVALID,
    FAILURE_CATEGORY_RESULT_SELECTION_FAILED,
    FAILURE_CATEGORY_REVIEW_BINDING_MISMATCH,
    FAILURE_CATEGORY_REVIEW_NOT_INSPECTED,
    FAILURE_CATEGORY_REVIEW_DEGENERATE,
    FAILURE_CATEGORY_REVIEW_NOT_POSTED,
    FAILURE_CATEGORY_SETUP_FAILED,
    FAILURE_CATEGORY_VERIFICATION_FAILED,
    FAILURE_CATEGORY_VERIFICATION_BLOCKED,
    FAILURE_CATEGORY_REPOSITORY_ACCESS,
    FAILURE_CATEGORY_TOOL_ERROR,
    FAILURE_CATEGORY_AGENT_ERROR,
    FAILURE_CATEGORY_MODEL_STREAM_IDLE,
    FAILURE_CATEGORY_APPROVAL_DENIED,
    FAILURE_CATEGORY_APPROVAL_TIMEOUT,
    FAILURE_CATEGORY_APPROVAL_UNAVAILABLE,
    FAILURE_CATEGORY_HOOK_BINDING_INVALID,
    FAILURE_CATEGORY_RESUME_FAILED,
    FAILURE_CATEGORY_GATEWAY_BYPASSED,
    FAILURE_CATEGORY_TIMEOUT,
    FAILURE_CATEGORY_CANCELLED,
    FAILURE_CATEGORY_UNKNOWN,
)

#: Group key for a failed run whose category was never recorded.
CAUSE_KEY_UNKNOWN = FAILURE_CATEGORY_UNKNOWN
#: Group key for every run that did not fail.
CAUSE_KEY_NONE = "none"

#: Readable label for each closed key, for grouped views. Wording follows the
#: console's chips (frontend/src/utils/failure-category.ts), sentence cased.
FAILURE_CATEGORY_LABELS = {
    FAILURE_CATEGORY_RUNNER_UNAVAILABLE: "No runner available",
    FAILURE_CATEGORY_CI_AUTHORIZATION: "CI authorization denied",
    FAILURE_CATEGORY_FLOW_CONFIG: "Flow configuration",
    FAILURE_CATEGORY_AGENT_TOOL_LOOP: "Repeated tool loop",
    FAILURE_CATEGORY_AGENT_REPORTED_FAILURE: "Agent reported failure",
    FAILURE_CATEGORY_ORCHESTRATOR_ERROR: "Flow controller error",
    FAILURE_CATEGORY_EXECUTION_ERROR: "Execution error",
    FAILURE_CATEGORY_MODEL_POLICY: "Provider policy refusal",
    FAILURE_CATEGORY_PRECHECK_FAILED: "Pre-check failed",
    FAILURE_CATEGORY_RUNNER_CONFLICT: "Runner conflict",
    FAILURE_CATEGORY_RUNNER_ERROR: "Runner error",
    FAILURE_CATEGORY_LAUNCH_PAYLOAD_TOO_LARGE: "Setup too large",
    FAILURE_CATEGORY_MODEL_TRANSIENT: "Model provider interrupted",
    FAILURE_CATEGORY_MODEL_AUTH: "Model credentials rejected",
    FAILURE_CATEGORY_PROVIDER_BILLING: "Provider billing",
    FAILURE_CATEGORY_BUDGET_EXCEEDED: "Budget exceeded",
    FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED: "Default limit reached",
    FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE: "Repeated upstream failure",
    FAILURE_CATEGORY_MODEL_QUOTA: "Model quota",
    FAILURE_CATEGORY_MODEL_CONFIG: "Model configuration",
    FAILURE_CATEGORY_NO_CONFIRMATION: "No completion confirmation",
    FAILURE_CATEGORY_CONTEXT_TRUNCATED: "Context truncation suspected",
    FAILURE_CATEGORY_AGENT_NO_PROGRESS: "Agent made no progress",
    FAILURE_CATEGORY_PUBLICATION_MISSING: "No pull request",
    FAILURE_CATEGORY_PUBLICATION_FAILED: "Publication failed",
    FAILURE_CATEGORY_RESULT_SCHEMA_INVALID: "Result schema invalid",
    FAILURE_CATEGORY_RESULT_SELECTION_FAILED: "Result selection failed",
    FAILURE_CATEGORY_REPOSITORY_ACCESS: "Repository access",
    FAILURE_CATEGORY_REVIEW_BINDING_MISMATCH: "Review not bound",
    FAILURE_CATEGORY_REVIEW_DEGENERATE: "Review has no substance",
    FAILURE_CATEGORY_REVIEW_NOT_POSTED: "Review not posted",
    FAILURE_CATEGORY_REVIEW_NOT_INSPECTED: "Review not inspected",
    FAILURE_CATEGORY_SETUP_FAILED: "Setup failed",
    FAILURE_CATEGORY_VERIFICATION_FAILED: "Verification failed",
    FAILURE_CATEGORY_VERIFICATION_BLOCKED: "Verification blocked",
    FAILURE_CATEGORY_TOOL_ERROR: "Tool error",
    FAILURE_CATEGORY_AGENT_ERROR: "Agent error",
    FAILURE_CATEGORY_MODEL_STREAM_IDLE: "Model stream idle",
    FAILURE_CATEGORY_APPROVAL_DENIED: "Approval denied",
    FAILURE_CATEGORY_APPROVAL_TIMEOUT: "Approval timed out",
    FAILURE_CATEGORY_APPROVAL_UNAVAILABLE: "Approval unavailable",
    FAILURE_CATEGORY_HOOK_BINDING_INVALID: "Hook binding invalid",
    FAILURE_CATEGORY_RESUME_FAILED: "Resume failed",
    FAILURE_CATEGORY_GATEWAY_BYPASSED: "Gateway bypassed",
    FAILURE_CATEGORY_TIMEOUT: "Timed out",
    FAILURE_CATEGORY_CANCELLED: "Cancelled",
    CAUSE_KEY_UNKNOWN: "Cause unknown",
    CAUSE_KEY_NONE: "No failure",
}


def failure_category_label(key: Optional[str]) -> str:
    """Return the readable label for a cause key, with a fallback.

    Args:
        key: A failure category, ``unknown``, ``none`` or None (a failed run
            without a recorded category).

    Returns:
        The mapped label; ``Cause unknown`` for None or empty; a sentence-cased
        rendering of an unmapped key, so a category added later still reads
        as words rather than an identifier.
    """
    if not key:
        return FAILURE_CATEGORY_LABELS[CAUSE_KEY_UNKNOWN]
    label = FAILURE_CATEGORY_LABELS.get(key)
    if label is not None:
        return label
    words = key.replace("_", " ").replace("-", " ").strip()
    return (words[:1].upper() + words[1:]) if words else "Cause unknown"


# Column width; keep in sync with the migration.
FAILURE_CATEGORY_MAX_LENGTH = 32

# Statuses that get a category. Deliberately a positive list: a status this
# module does not recognise (a new in-flight stage, a future terminal state)
# yields no category rather than a fabricated one. An empty status is allowed
# so callers holding only an exception can still classify it. The flows-list
# window ``failed`` count uses the same set so a TIMEOUT is not a silent
# success next to a FAILED.
FAILURE_STATUSES = frozenset({"FAILED", "ERROR", "TIMEOUT", "TIMED_OUT", "ABORTED"})
_FAILURE_STATUSES = FAILURE_STATUSES
_CANCELLED_STATUSES = frozenset({"STOPPED", "CANCELLED", "CANCELED"})

# Upstream taxonomy -> category. Keeps the gateway's vocabulary and the
# execution's vocabulary from drifting apart.
_ERROR_CLASS_CATEGORIES = {
    "container_oom_killed": FAILURE_CATEGORY_RUNNER_ERROR,
    ERROR_CLASS_NETWORK: FAILURE_CATEGORY_MODEL_TRANSIENT,
    ERROR_CLASS_UPSTREAM_OVERLOADED: FAILURE_CATEGORY_MODEL_TRANSIENT,
    ERROR_CLASS_UPSTREAM_RATE_LIMITED: FAILURE_CATEGORY_MODEL_TRANSIENT,
    ERROR_CLASS_UPSTREAM_DISCONNECT: FAILURE_CATEGORY_MODEL_TRANSIENT,
    ERROR_CLASS_STREAM_ABANDONED: FAILURE_CATEGORY_MODEL_TRANSIENT,
    ERROR_CLASS_UPSTREAM_QUOTA_EXHAUSTED: FAILURE_CATEGORY_PROVIDER_BILLING,
    ERROR_CLASS_UPSTREAM_AUTH: FAILURE_CATEGORY_MODEL_AUTH,
    ERROR_CLASS_UPSTREAM_POLICY_REFUSAL: FAILURE_CATEGORY_MODEL_POLICY,
    # The deployment never gave this hosted model a tariff. Nothing upstream
    # failed, and no retry can change it: it is a configuration fault.
    ERROR_CLASS_HOSTED_TARIFF_UNCONFIGURED: FAILURE_CATEGORY_MODEL_CONFIG,
    # The gateway's own budget 429 (#1447): Preloop's cap, not a rate limit.
    ERROR_CLASS_BUDGET_EXCEEDED: FAILURE_CATEGORY_BUDGET_EXCEEDED,
}

# --- Message patterns, most specific first -------------------------------
# Every pattern below is anchored on a real staging failure message; the
# comment names the shape it was taken from.

# "Failed to start agent Job: (409) ... jobs.batch "agent-<id>" already exists"
_RUNNER_CONFLICT_RE = re.compile(
    r"failed to start agent (?:job|container)[\s\S]{0,200}?"
    r"(?:\(409\)|already exists|alreadyexists|conflict)",
    re.IGNORECASE,
)
# Any other "Failed to start agent Job/container: ..." (e.g. the observed
# "exec /opt/entrypoint.sh: argument list too long"), plus the pre-launch
# guard is classified separately as launch_payload_too_large before this
# generic runtime rule.
_RUNNER_ERROR_RE = re.compile(
    r"failed to start (?:agent|Codex CLI|Gemini CLI|OpenCode CLI|Aider|OpenHands) (?:job|container|pod)"
    r"|failed to create (?:kubernetes )?job"
    r"|argument list too long"
    r"|launch payload exceeds"
    r"|imagepullbackoff|errimagepull|createcontainerconfigerror",
    re.IGNORECASE,
)
# "Execution timed out after 900 seconds (this flow's timeout budget) while
# waiting on a silent model stream." Preloop's own sentence, written only when
# the timed-out run's log shows the stream was still idle (see
# preloop.services.stream_stall). Matched before the plain timeout rule. Built
# from the marker the message is written with, so the two cannot drift.
_MODEL_STREAM_IDLE_RE = re.compile(
    r"timed out after \d+ seconds[^\n]{0,80}" + re.escape(STALL_MESSAGE_MARKER),
    re.IGNORECASE,
)
# "Execution timed out after 3600 seconds"
_TIMEOUT_RE = re.compile(
    r"execution timed out after|timed out after \d+ seconds|deadline exceeded",
    re.IGNORECASE,
)
# "Execution stopped by user" / agent status STOPPED
_CANCELLED_RE = re.compile(
    r"\b(?:stopped by (?:the )?user|cancelled by|canceled by|execution cancelled"
    r"|execution canceled|halt requested|kill switch prevented agent launch)\b",
    re.IGNORECASE,
)
# 'AI_APICallError: Invalid authentication credentials', 'unexpected status
# 401 Unauthorized: Invalid authentication credentials'
_MODEL_AUTH_RE = re.compile(
    r"invalid authentication credentials"
    r"|provider rejected (?:the|this) model(?:\'s)? (?:API )?key"
    r"|\b401\b[^\n]{0,40}unauthorized"
    r"|subscription authorization is no longer valid"
    r"|authenticationerror"
    r"|rejected our credentials"
    r"|invalid api key|incorrect api key",
    re.IGNORECASE,
)
# Our own sentences for a run stopped for lack of memory (see
# ``flow_failure_messages``), and the one stored before them. Shared with
# PostgreSQL, like the allowance pattern below.
OUT_OF_MEMORY_PATTERN = (
    r"^(the agent ran out of memory and the run was stopped"
    r"|the run was stopped, most likely because it ran out of memory"
    r"|agent container was OOMKilled)"
)
_OUT_OF_MEMORY_RE = re.compile(OUT_OF_MEMORY_PATTERN, re.IGNORECASE)


def is_out_of_memory(message: Optional[str]) -> bool:
    """Whether a stored error is our own sentence for a memory kill."""
    return bool(message and _OUT_OF_MEMORY_RE.search(message))


# "The monthly allowance for built-in models cannot cover this request: ..."
# The gateway's own refusal once an account's allowance is used. It carries
# HTTP 402 like a provider's, but no provider asked for money, so it is matched
# before the repeated-failure and provider billing rules. The amount or date
# after it is part of the match, so that source code and prose which only
# mention the sentence are not taken for a refusal.
_ALLOWANCE_CORE = (
    r"for built-in models cannot cover this request"
    r"(?:: \$[\d.,]+ of \$|\. The allowance renews on \d)"
)
ALLOWANCE_USED_PATTERN = rf"{_ALLOWANCE_CORE}|hosted_credit_exhausted"
_ALLOWANCE_USED_RE = re.compile(ALLOWANCE_USED_PATTERN, re.IGNORECASE)
# The whole refusal as the gateway writes it.
_ALLOWANCE_REFUSAL_RE = re.compile(
    rf"The [\w -]{{3,60}} {_ALLOWANCE_CORE}" r"[^\"\\\n]{0,800}"
)


def allowance_refusal(text: Optional[str]) -> Optional[str]:
    """Return the last allowance refusal in a text, whole, or None.

    It names the renewal date and how to continue, so whoever reports the
    failure shows it instead of the HTTP status it travelled with.

    Args:
        text: A log or an error detail.

    Returns:
        The refusal, or None when the text has none.
    """
    found = _ALLOWANCE_REFUSAL_RE.findall(text or "")
    return found[-1].strip() if found else None


# 'insufficient_quota', 'exceeded your current quota', 'credit balance',
# 'AI_APICallError: Insufficient Balance' (deepseek, HTTP 402). A refusal on
# money is not a hiccup: it identifies the failing layer whatever else the
# logs say, so it is matched structurally, before the executor's verdict.
# The status code is only read when it is written as a status: a bare 402 is
# just as likely to be a pod name, a line number or an issue number, and this
# rule runs before the runner and setup rules.
_PROVIDER_BILLING_RE = re.compile(
    r"insufficient_quota|exceeded your current quota|credit balance"
    r"|quota exhausted|out of credits|insufficient balance"
    r"|payment required"
    r"|\bhttp[ /]?402\b|\b402 payment required\b"
    r"|status(?:_code)?[ =:]+402\b",
    re.IGNORECASE,
)
# "Hosted model openai/gpt-5.4 has no operator tariff; use your own provider
# key or pick another model." The gateway's own 503-shaped refusal for a
# hosted model the deployment never priced. Matched structurally, before the
# executor's verdict, because the surrounding log is full of the harness
# reconnecting five times against what it read as a provider outage.
_HOSTED_TARIFF_RE = re.compile(
    r"hosted_tariff_unconfigured|has no operator tariff",
    re.IGNORECASE,
)
# "Execution budget exceeded: execution token ceiling reached: 2100000 tokens
# used of 2000000 allowed (limit agent_config.limits.max_total_tokens=2000000)"
# (rows written before that suffix end at "allowed"). Preloop's own refusal when a run crosses the
# per-execution ceiling (agent_config.limits). Matched structurally, before
# the provider rules: the agent may also log an upstream 429/5xx it produced
# while retrying the same refused request, and the money rule is the cause.
# "Execution budget exceeded: default execution token ceiling reached: ...
# (instance default PRELOOP_DEFAULT_MAX_TOTAL_TOKENS=...; ...)", or the older
# "built-in default ..." wording of rows written before built-in defaults were
# removed. The same refusal as
# below, but for a ceiling the flow never set; matched first so it keeps its
# own category.
_DEFAULT_LIMIT_RE = re.compile(
    r"default execution [_a-z]+ ceiling reached",
    re.IGNORECASE,
)
_EXECUTION_BUDGET_RE = re.compile(
    r"execution budget exceeded|execution [_a-z]+ ceiling reached"
    # The gateway's own budget denial (account, flow, user, key, subject or
    # per-model hard limit). Since #1447 it is a 429 whose OpenAI body also
    # says ``insufficient_quota``, so it must win over the provider billing
    # and rate limit rules: it is Preloop's cap, not the upstream's.
    r"|model gateway budget exceeded|preloop budget exceeded"
    r"|budget_limit_exceeded|execution_budget_exceeded"
    r"|limit for hosted models? reached",
    re.IGNORECASE,
)
# "zai does not support parameters: ['parallel_tool_calls']",
# "Model 'openai/gpt-5.4' is bound to another agent's subscription credentials"
# "unexpected status 400 Bad Request: ... This response_format type is
# unavailable now" (built-in DeepSeek asked for a JSON schema)
_MODEL_CONFIG_RE = re.compile(
    r"does not support parameters"
    r"|wire_api.{0,80}(?:no longer supported|unsupported)"
    r"|is bound to another agent"
    r"|model metadata for [`'\"][^`'\"]+[`'\"] not found"
    r"|\bmodel not found\b|unsupported model|invalid model"
    # DeepSeek's refusal of a json_schema response_format, the gateway's own
    # structured-output refusal, and any other model 400 the Codex harness
    # surfaces as "unexpected status 400 Bad Request" (its model-request
    # phrase; a bare "400 Bad Request" from a tool is not matched). A model
    # 400 is the request as configured, never a retry, matching the analysis
    # rule for status 400.
    r"|response_format type is unavailable"
    r"|does not support structured response_format"
    r"|unexpected status 400 bad request",
    re.IGNORECASE,
)
# 'stream error ... Upstream provider disconnected mid-stream',
# 'Reconnecting... 5/5', 'exceeded retry limit, last status: 429'
_MODEL_TRANSIENT_RE = re.compile(
    r"stream error"
    r"|stream disconnected before completion"
    r"|disconnected mid-stream"
    r"|peer closed connection"
    r"|apiconnectionerror"
    r"|reconnecting\.\.\."
    r"|exceeded retry limit"
    r"|upstream model provider"
    r"|\b429\b|too many requests|rate limit"
    r"|\b50[024]\b|bad gateway|service unavailable|overloaded"
    r"|connection reset|connection refused|socket hang up|other side closed"
    r"|typeerror:\s*terminated|fetch failed",
    re.IGNORECASE,
)
# Git's own refusals when cloning or fetching over HTTPS: the remote rejected
# the credential ("fatal: Authentication failed for '<url>'"), there was no
# credential to offer ("could not read Username"), or the remote hides the
# repository from it ("Repository not found").
_REPOSITORY_ACCESS_RE = re.compile(
    r"fatal: Authentication failed for '"
    r"|fatal: could not read (?:Username|Password) for '"
    r"|remote: Repository not found"
    r"|fatal: repository '[^']+' not found",
    re.IGNORECASE,
)
# The container-side setup block's marker, and the sentence
# analyze_agent_failure builds from it.
_SETUP_FAILED_RE = re.compile(
    r"PRELOOP_SETUP_FAILED|setup commands? failed",
    re.IGNORECASE,
)
# The publication gate's denial lines (issue #428). A required check that
# ran and failed puts the work back with the agent; a check that could not
# run (exit 126/127, missing dependency) is an environment gap and gets its
# own category so "needs a database" never reads as "broken code".
# Blocked is matched before failed: the VERDICT line carries the status.
# Alternatives match the verifier's real output (VERDICT status=blocked,
# the crash DENIED line, and the blocked-run reason), including either
# order of the publisher's DENIED echo vs the VERDICT line.
_VERIFICATION_BLOCKED_RE = re.compile(
    r"Verification blocked:"
    r"|PRELOOP_VERIFICATION_VERDICT DENY status=blocked"
    r"|PRELOOP_VERIFICATION_DENIED status=blocked"
    r"|verification gate refused publication.{0,400}status=blocked"
    r"|required checks unavailable, empty, timed out, or working tree changed"
    r"|required command is unavailable"
    r"|Isolated verification check .+ failed with exit (?:126|127)\b"
    r"|Isolated verification exceeded its configured budget"
    r"|Isolated verifier runtime unavailable or removal unconfirmed"
    r"|No required checks selected; publication blocked"
    r"|verification gate requires a valid trusted test profile"
    r"|Missing trusted verifier runtime adapter",
    re.IGNORECASE | re.DOTALL,
)
_VERIFICATION_FAILED_RE = re.compile(
    r"Verification failed:"
    r"|PRELOOP_VERIFICATION_DENIED"
    r"|PRELOOP_VERIFICATION_VERDICT DENY"
    r"|Isolated verification check .+ failed with exit",
    re.IGNORECASE,
)
# The no-progress guard's own stop sentence, and the sentence the explicit
# failure path writes when the post-execution git block found no commit. Both
# are Preloop's own words, so they identify the failing layer directly. The
# wording deliberately avoids "timed out", which would be read by the timeout
# rule below: a run that never edited anything is not a run that ran out of
# time.
_AGENT_NO_PROGRESS_RE = re.compile(
    r"no change in the workspace"
    r"|made no changes after"
    r"|without changing the workspace"
    r"|produced no commit",
    re.IGNORECASE,
)
# The completion-contract message written by the orchestrator.
_NO_CONFIRMATION_RE = re.compile(
    r"success sentinel|flow_execution_success|did not confirm\s+success",
    re.IGNORECASE,
)
# A command the agent ran in the workspace blew up (python traceback, a
# non-zero `bash -lc` invocation, a failed CLI).
_TOOL_ERROR_RE = re.compile(
    r"traceback \(most recent call last\)"
    r"|\bexited \d+ in \d+"
    r"|systemexit|assertionerror|modulenotfounderror"
    r"|\berror:root:"
    r"|\bnpm err!|command not found",
    re.IGNORECASE,
)
# The agent harness itself failed without naming a cause.
_AGENT_ERROR_RE = re.compile(
    r"opencode command failed"
    r"|cli exited with code"
    r"|agent exited with"
    r"|monitoring error"
    r"|agent monitoring failed"
    r"|confirmation round that the original task did not complete|exit status \d+",
    re.IGNORECASE,
)

# Messages Preloop itself writes, or shapes that identify the failing layer
# regardless of what the provider said. Matched BEFORE the provider verdict:
# a run killed by a Job name conflict, a wall-clock timeout, a human stop, or
# the completion contract is that thing even if the logs also contain a
# transient blip the executor's analyser latched onto.
_RESULT_SCHEMA_INVALID_RE = re.compile(
    r"^Result document does not match the flow result schema\b"
)
_RESULT_SELECTION_FAILED_RE = re.compile(r"^Result selection failed:")

# The gateway's breaker for identical failing model calls (#1336); see
# flow_execution_limits.repeated_failure_message.
_REPEATED_UPSTREAM_FAILURE_RE = re.compile(
    r"repeated upstream failure:|repeated_upstream_failure", re.IGNORECASE
)

# The completion handler's bypass refusal (host_exec_gateway) and the
# hosted Codex hook setup refusal both lead with their category.
_GATEWAY_BYPASSED_RE = re.compile(r"^gateway_bypassed:", re.IGNORECASE)
_APPROVAL_UNAVAILABLE_RE = re.compile(
    r"PRELOOP_SETUP_FAILED approval_unavailable|\bapproval_unavailable:",
    re.IGNORECASE,
)
# checkpoint_runtime.checkpoint_context's refusals of a resume binding.
_RESUME_FAILED_RE = re.compile(
    r"\bcheckpoint_resume_not_authorized\b|\bworkspace_checkpoint_missing\b"
    # flow_feedback.resolve_native_checkpoint's refusals of a thread resume.
    r"|^resume_failed:"
)

_PROVIDER_SCHEMA_RE = re.compile(
    r"invalid schema for (?:response_format|text\.format)"
    r"|^model configuration rejected by the provider",
    re.IGNORECASE,
)
_MODEL_KEY_REJECTION_RE = re.compile(
    r"^provider rejected this model's API key", re.IGNORECASE
)

# Controller and adapter refusals. These are our own messages, rather than
# guesses about arbitrary model prose.
_FLOW_CONFIG_RE = re.compile(
    r"native_result requires an enabled result_schema"
    r"|(?:codex|opencode)_cli_version must be an exact release version"
    r"|Invalid agent memory limit|Unsupported agent type:"
    r"|Read-only review requires|Write API tokens cannot enter an isolated agent"
    r"|host execution profiles cannot run on hosted compute"
    r"|a host flow that runs in an authorized directory"
    r"|Host profiles do not support remote workspace seeds"
    r"|Unsupported private Docker harness|requires agent_config.host_exec_profile"
    r"|Read-only review does not resume|Isolated agent clone requires"
    r"|repo_index must be a non-negative int"
    r"|Private publication requires a trusted policy snapshot"
    r"|Isolated recovery has no publication policy"
    r"|host_exec_profile|harness routing cannot run on hosted compute"
    r"|host execution (?:does not|cannot)|isolated publication is unavailable"
    r"|host execution opens a pull request only through"
    r"|a read_only review flow cannot open a pull request",
    re.IGNORECASE,
)
_AGENT_REPORTED_FAILURE_RE = re.compile(
    r"Agent reported an explicit failure in result.json", re.IGNORECASE
)
_ADAPTER_MODEL_CONFIG_RE = re.compile(
    r"No model specified for|A model endpoint is required for"
    r"|A model credential is required for"
    r"|AI model is not available to this flow account"
    r"|Recorded routing model .+ is not available"
    r"|No runner can take this run .+ fallback model",
    re.IGNORECASE,
)
_ADAPTER_RUNNER_ERROR_RE = re.compile(
    r"kubernetes_asyncio is not installed|Invalid native host lease"
    r"|Runner execution no longer exists|Invalid Agent Control session reference"
    r"|Private runner (?:launch|bootstrap script)|invalid private runner bootstrap script",
    re.IGNORECASE,
)
_ORCHESTRATOR_ERROR_RE = re.compile(
    r"NATS client not available|Completion event enqueue failed"
    r"|Unsupported post-result failure|Flow with id .+ not found",
    re.IGNORECASE,
)

_STRUCTURAL_MESSAGE_RULES = (
    # First: the advice in this message names setup, checks and limits.
    (_OUT_OF_MEMORY_RE, FAILURE_CATEGORY_RUNNER_ERROR),
    (
        re.compile(r"^Publication failed:"),
        FAILURE_CATEGORY_PUBLICATION_FAILED,
    ),
    (
        re.compile(
            r"launch payload exceeds|Repository setup for \d+ repositories is "
            r"|Private runner bootstrap script is \d+ bytes"
            r"|Private runner launch variable .* is \d+ bytes",
            re.IGNORECASE,
        ),
        FAILURE_CATEGORY_LAUNCH_PAYLOAD_TOO_LARGE,
    ),
    (
        re.compile(
            r"Private publication execution is no longer authorized|Private publication has no controller-accepted completion receipt|Agent runtime cleanup was not confirmed",
            re.IGNORECASE,
        ),
        FAILURE_CATEGORY_PUBLICATION_MISSING,
    ),
    (
        re.compile(
            r"The runner owner declined this run, or the approval request timed out",
            re.IGNORECASE,
        ),
        FAILURE_CATEGORY_APPROVAL_DENIED,
    ),
    (
        re.compile(
            r"No runner in pool .+ picked up this execution|No matching self-hosted runner for pool|No eligible runner took this run|No runner can take this run on harness [^:]+:|The runner did not start the agent container",
            re.IGNORECASE,
        ),
        FAILURE_CATEGORY_RUNNER_UNAVAILABLE,
    ),
    (
        re.compile(r"Restricted CI .+ denied", re.IGNORECASE),
        FAILURE_CATEGORY_CI_AUTHORIZATION,
    ),
    (
        re.compile(
            r"Read-only native permission credential binding is invalid|Token is not bound to a managed agent or active flow execution|PreToolUse hook .{0,30}403",
            re.IGNORECASE,
        ),
        FAILURE_CATEGORY_HOOK_BINDING_INVALID,
    ),
    (
        re.compile(
            "|".join(map(re.escape, PROVIDER_POLICY_REFUSAL_MARKERS)), re.IGNORECASE
        ),
        FAILURE_CATEGORY_MODEL_POLICY,
    ),
    (
        re.compile(
            r"Execution stopped after detecting a repeated (?:MCP )?tool loop:",
            re.IGNORECASE,
        ),
        FAILURE_CATEGORY_AGENT_TOOL_LOOP,
    ),
    (_FLOW_CONFIG_RE, FAILURE_CATEGORY_FLOW_CONFIG),
    (_AGENT_REPORTED_FAILURE_RE, FAILURE_CATEGORY_AGENT_REPORTED_FAILURE),
    (_ADAPTER_MODEL_CONFIG_RE, FAILURE_CATEGORY_MODEL_CONFIG),
    (_ADAPTER_RUNNER_ERROR_RE, FAILURE_CATEGORY_RUNNER_ERROR),
    (_ORCHESTRATOR_ERROR_RE, FAILURE_CATEGORY_ORCHESTRATOR_ERROR),
    (
        re.compile(
            r"appears to have truncated the prompt|exceeds the model server's registered context window",
            re.IGNORECASE,
        ),
        FAILURE_CATEGORY_CONTEXT_TRUNCATED,
    ),
    (_PROVIDER_SCHEMA_RE, FAILURE_CATEGORY_MODEL_CONFIG),
    (_MODEL_KEY_REJECTION_RE, FAILURE_CATEGORY_MODEL_AUTH),
    (_GATEWAY_BYPASSED_RE, FAILURE_CATEGORY_GATEWAY_BYPASSED),
    (_APPROVAL_UNAVAILABLE_RE, FAILURE_CATEGORY_APPROVAL_UNAVAILABLE),
    (_RESUME_FAILED_RE, FAILURE_CATEGORY_RESUME_FAILED),
    (_RESULT_SCHEMA_INVALID_RE, FAILURE_CATEGORY_RESULT_SCHEMA_INVALID),
    (_RESULT_SELECTION_FAILED_RE, FAILURE_CATEGORY_RESULT_SELECTION_FAILED),
    (_AGENT_NO_PROGRESS_RE, FAILURE_CATEGORY_AGENT_NO_PROGRESS),
    (_HOSTED_TARIFF_RE, FAILURE_CATEGORY_MODEL_CONFIG),
    (_ALLOWANCE_USED_RE, FAILURE_CATEGORY_BUDGET_EXCEEDED),
    (_REPEATED_UPSTREAM_FAILURE_RE, FAILURE_CATEGORY_REPEATED_UPSTREAM_FAILURE),
    (_DEFAULT_LIMIT_RE, FAILURE_CATEGORY_DEFAULT_LIMIT_REACHED),
    (_EXECUTION_BUDGET_RE, FAILURE_CATEGORY_BUDGET_EXCEEDED),
    (_PROVIDER_BILLING_RE, FAILURE_CATEGORY_PROVIDER_BILLING),
    (_REPOSITORY_ACCESS_RE, FAILURE_CATEGORY_REPOSITORY_ACCESS),
    (_SETUP_FAILED_RE, FAILURE_CATEGORY_SETUP_FAILED),
    (_VERIFICATION_BLOCKED_RE, FAILURE_CATEGORY_VERIFICATION_BLOCKED),
    (_VERIFICATION_FAILED_RE, FAILURE_CATEGORY_VERIFICATION_FAILED),
    (_RUNNER_CONFLICT_RE, FAILURE_CATEGORY_RUNNER_CONFLICT),
    (_RUNNER_ERROR_RE, FAILURE_CATEGORY_RUNNER_ERROR),
    (_MODEL_STREAM_IDLE_RE, FAILURE_CATEGORY_MODEL_STREAM_IDLE),
    (_TIMEOUT_RE, FAILURE_CATEGORY_TIMEOUT),
    (_CANCELLED_RE, FAILURE_CATEGORY_CANCELLED),
    (_NO_CONFIRMATION_RE, FAILURE_CATEGORY_NO_CONFIRMATION),
)

# Consulted only after the executor's failure analysis had its say, because
# for these the analysis (which saw the full logs) is the better witness and
# the message is a lossy summary of it.
_PROVIDER_MESSAGE_RULES = (
    (_MODEL_AUTH_RE, FAILURE_CATEGORY_MODEL_AUTH),
    (_MODEL_CONFIG_RE, FAILURE_CATEGORY_MODEL_CONFIG),
    (_MODEL_TRANSIENT_RE, FAILURE_CATEGORY_MODEL_TRANSIENT),
    (_TOOL_ERROR_RE, FAILURE_CATEGORY_TOOL_ERROR),
    (_AGENT_ERROR_RE, FAILURE_CATEGORY_AGENT_ERROR),
)


def _from_failure_analysis(analysis: Any) -> Optional[str]:
    """Category implied by an :class:`AgentFailureAnalysis`-shaped verdict."""
    if analysis is None:
        return None
    if isinstance(analysis, Mapping):
        error_class = analysis.get("error_class")
        transient = analysis.get("transient")
        status = analysis.get("upstream_status")
    else:
        error_class = getattr(analysis, "error_class", None)
        transient = getattr(analysis, "transient", None)
        status = getattr(analysis, "upstream_status", None)

    if error_class in _ERROR_CLASS_CATEGORIES:
        return _ERROR_CLASS_CATEGORIES[error_class]
    if isinstance(status, int):
        if status in (401, 403):
            return FAILURE_CATEGORY_MODEL_AUTH
        # 402 Payment Required is the provider saying "pay first", which no
        # retry can satisfy. It used to fall through to ``transient``.
        if status == 402:
            return FAILURE_CATEGORY_PROVIDER_BILLING
        if status in (400, 404, 422):
            return FAILURE_CATEGORY_MODEL_CONFIG
    if transient:
        return FAILURE_CATEGORY_MODEL_TRANSIENT
    return None


def derive_failure_category(
    *,
    status: Optional[str] = None,
    error_message: Optional[str] = None,
    explicit_category: Optional[str] = None,
    failure_analysis: Any = None,
    exception: Optional[BaseException] = None,
    fallback_category: str = FAILURE_CATEGORY_EXECUTION_ERROR,
) -> Optional[str]:
    """Classify one terminal execution outcome.

    Args:
        status: Terminal execution status (``FAILED``, ``STOPPED``, …).
        error_message: The message being stored on the execution.
        explicit_category: Category named by the code that raised, when it
            knew (see :class:`preloop.agents.errors.AgentStartError`). Wins
            over everything else.
        failure_analysis: The agent executor's log-analysis verdict
            (``AgentFailureAnalysis`` or its dict form), when present.
        fallback_category: Layer that caught an otherwise unclassified failure.
        exception: Exception that ended the run, when the failure came from
            an exception path rather than an agent result.

    Returns:
        A value from :data:`FAILURE_CATEGORIES`, or None when the outcome was
        not a failure. Never raises: a failure that cannot be classified is
        named after the catching layer, and an execution is never left uncategorized because
        classification itself went wrong.
    """
    normalized_status = (status or "").strip().upper()
    if normalized_status in _CANCELLED_STATUSES:
        return FAILURE_CATEGORY_CANCELLED
    if normalized_status and normalized_status not in _FAILURE_STATUSES:
        # Success, or a run still in flight: there is nothing to categorise.
        return None
    if normalized_status in ("TIMEOUT", "TIMED_OUT"):
        return FAILURE_CATEGORY_TIMEOUT

    if (
        explicit_category in FAILURE_CATEGORIES
        and explicit_category != FAILURE_CATEGORY_UNKNOWN
    ):
        return explicit_category

    exception_category = getattr(exception, "category", None)
    if (
        exception_category in FAILURE_CATEGORIES
        and exception_category != FAILURE_CATEGORY_UNKNOWN
    ):
        return exception_category

    text = " ".join(
        part
        for part in (error_message or "", str(exception) if exception else "")
        if part
    ).strip()

    for pattern, category in _STRUCTURAL_MESSAGE_RULES:
        if text and pattern.search(text):
            return category

    exception_type_categories = {
        "WorkspaceSeedError": FAILURE_CATEGORY_FLOW_CONFIG,
        "SessionRestoreError": FAILURE_CATEGORY_RESUME_FAILED,
        "RunnerLaunchConfigurationChangedError": FAILURE_CATEGORY_FLOW_CONFIG,
        "RunnerLaunchRejectedError": FAILURE_CATEGORY_RUNNER_ERROR,
        "PublicationError": FAILURE_CATEGORY_PUBLICATION_MISSING,
        "ExecutionStoppedError": FAILURE_CATEGORY_CANCELLED,
        "FlowHaltActiveError": FAILURE_CATEGORY_CANCELLED,
    }
    if exception is not None:
        for cls in type(exception).__mro__:
            if cls.__name__ in exception_type_categories:
                return exception_type_categories[cls.__name__]

    analysis_category = _from_failure_analysis(failure_analysis)
    if analysis_category is not None:
        return analysis_category

    for pattern, category in _PROVIDER_MESSAGE_RULES:
        if text and pattern.search(text):
            return category

    return (
        fallback_category
        if fallback_category in FAILURE_CATEGORIES
        and fallback_category != FAILURE_CATEGORY_UNKNOWN
        else FAILURE_CATEGORY_EXECUTION_ERROR
    )
