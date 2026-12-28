"""Turn raw agent-container logs into an actionable failure summary.

When an agent container fails, the only thing a user ever sees is
``FlowExecution.error_message``. Historically that was "the last few lines of
the log that happened to contain the word error", which for the common case of
an upstream model-provider outage produced text like::

    "  status: 504\\n}\\nAn unexpected critical error occurred:[object Object]"

That names no cause and suggests no action. The real signal — an agent CLI
retrying an upstream call and exhausting its attempts — sat hundreds of lines
earlier and was discarded.

This module scans the whole log for the *meaningful* failure signal instead of
the last error-shaped line, and classifies it using the shared upstream-error
taxonomy in :mod:`preloop.services.upstream_errors` so retry decisions and
recorded error classes speak the same vocabulary as the model gateway.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Optional

from preloop.services.flow_failure_category import allowance_refusal
from preloop.services.upstream_errors import (
    classify_recorded_error,
    is_terminal_error_class,
)
from preloop.agents.publication_failure import scan_publication_failure
from preloop.utils.execve_limits import PROMPT_NOT_DELIVERED_MARKER
from preloop.utils.secret_scrubbing import scrub_secrets
from preloop.utils.workspace_snapshot import SETUP_FAILED_MARKER

# Same cap the gateway uses when surfacing upstream text to end users
# (``model_gateway_errors._MAX_SURFACED_MESSAGE_CHARS``). Agent logs embed
# whole HTML error pages and multi-KB JSON blobs; the user needs the sentence.
MAX_SURFACED_MESSAGE_CHARS = 400

# Status/metadata lines the agent wrapper emits; never a failure cause.
_STATUS_PREFIXES = (
    "[Agent Status]",
    "[Status Update]",
    "Status:",
    '{"status":',
)

# A line that matches one of these carries no information on its own. They are
# skipped when choosing *which* line to surface, but a status code embedded in
# one is still harvested as a hint. ``[object Object]`` is the classic case: a
# JS runtime stringifying an error object instead of serialising it.
_LOW_VALUE_LINE_RES = (
    # "[object Object]", with or without a leading "...error occurred:" preamble
    re.compile(r"\[object \w+\]\s*$", re.IGNORECASE),
    # Bare "status: 504" / "code: 502" fragments from a dumped object
    re.compile(
        r"^\W*(?:status|statuscode|status_code|code)\W*\d{3}\W*$", re.IGNORECASE
    ),
    # Structural punctuation left over from a pretty-printed object
    re.compile(r"^[\s{}\[\](),;:'\"]*$"),
    # Proxy/server HTML error pages
    re.compile(r"^\s*<"),
    re.compile(r"^\s*\w+/[\d.]+\s*$"),
    # A "critical error" preamble with no payload after the colon
    re.compile(r"error occurred[:\s]*$", re.IGNORECASE),
)

# Lines that are program *source* rather than program *output*.
#
# ``error_message`` is client-visible over the flow-execution API, and the
# selection heuristics below pick a window of neighbouring log lines around
# whatever looked most like a failure. Agent containers routinely print source
# text (a checked-out repository being audited, a stack renderer that includes
# source context, a shell that echoes a heredoc), so a window can capture code
# that has nothing to do with the failure and does not belong in a client
# response. These shapes are dropped before any window is chosen, and again in
# ``_finalize`` as a second pass over everything surfaced.
#
# The cost of a false positive is one dropped line of a multi-line message; the
# cost of a false negative is disclosure. The patterns lean towards dropping.
_SOURCE_CONTEXT_RES = (
    # Python traceback frame headers.
    re.compile(r'^\s*File\s+"[^"]*",\s+line\s+\d+', re.IGNORECASE),
    # Column markers a stack renderer draws under the offending expression.
    re.compile(r"^\s*[\^~]{2,}\s*$"),
    # Comment-only lines: never runtime output, frequently internal prose.
    re.compile(r"^\s*(?:#|//)"),
    # A bare bracket closing a statement that spanned several lines.
    re.compile(r"^\s*[)\]}][,;:]?\s*$"),
    # The rest fire only on an *indented* line. A statement at column zero is
    # log output ("return code 3 from the packaging step"); the same words
    # inside a block are source. Indentation is the cheapest signal that
    # separates the two, and stack frames ("  at Fetch.onAborted (...)") do
    # not match any of these shapes, so transport stacks still survive.
    re.compile(
        r"^\s+(?:if|elif|else|for|while|try|except|finally|with|raise|return|"
        r"yield|def|class|import|from|assert|pass|del|global|nonlocal|lambda|"
        r"async|await|func|var|let|const|public|private|protected|switch|case)"
        r"\b"
    ),
    # An indented decorator.
    re.compile(r"^\s+@\w"),
    # An indented assignment, keyword argument, or argument-list continuation:
    # "x = f(a)", "status_code=500", "db_sync, approval_request_id=...".
    re.compile(r"^\s+[\w.\[\]\"']+\s*[,=](?!=)"),
    # An indented call statement: "db_sync.expire_all()".
    re.compile(r"^\s+[\w.]+\("),
)

# What replaces a message that was entirely source context. It names the place
# the full detail is kept, which is the log, per SECURITY.md.
GENERIC_FAILURE_MESSAGE = (
    "The agent run failed without a recognisable error message. "
    "See the execution logs for details."
)


def _is_source_context(line: str) -> bool:
    """True when a log line is program source rather than program output."""
    return any(pattern.search(line) for pattern in _SOURCE_CONTEXT_RES)


def _strip_source_context(text: str) -> str:
    """Drop source-code lines from text that is about to be surfaced."""
    kept = [line for line in text.split("\n") if not _is_source_context(line)]
    return "\n".join(kept).strip()


# Lines where an agent CLI reports one failed attempt of its internal retry
# loop. Deliberately generic: any "attempt N ... fail" phrasing, so this is not
# tied to one provider or one CLI's wording.
_ATTEMPT_LINE_RE = re.compile(
    r"\battempt\b[^\n]{0,40}?\bfail(?:ed|ure)?\b|\bfail(?:ed|ure)?\b[^\n]{0,40}?\battempt\b",
    re.IGNORECASE,
)
_ATTEMPT_NUMBER_RE = re.compile(
    r"\battempt\s*#?\s*(\d{1,3})(?:\s*(?:/|of)\s*(\d{1,3}))?", re.IGNORECASE
)

# "Max attempts reached", "max retries exceeded", "all attempts failed", …
_EXHAUSTED_RE = re.compile(
    r"\b(?:max(?:imum)?\s+(?:attempts?|retries|retry\s+attempts)\s+"
    r"(?:reached|exceeded|exhausted)"
    r"|all\s+(?:\d+\s+)?(?:attempts?|retries)\s+(?:failed|exhausted)"
    r"|retr(?:y|ies)\s+(?:limit\s+)?exhausted"
    r"|giving\s+up)\b",
    re.IGNORECASE,
)

# An HTTP status attached to a status-ish keyword. Requires the keyword so
# arbitrary three-digit numbers in agent prose are not mistaken for statuses.
_STATUS_RE = re.compile(
    r"\b(?:status(?:\s*_?\s*code)?|http(?:\s*status)?|response\s*code|returned)\b"
    r"\W{0,4}(\d{3})\b",
    re.IGNORECASE,
)

# Transport-level failures that never produced an HTTP status but are just as
# retryable as a 504. The undici entries are what Node's fetch reports when
# the server side of an in-flight stream goes away (observed when a gateway
# pod was cycled mid-response during a rollout): ``SocketError: other side
# closed`` and ``TypeError: terminated``. The latter is anchored to the
# ``TypeError:`` prefix on purpose — a bare "terminated" also appears in
# terminal failures ("run terminated by policy") that must never retry.
#
# These patterns are matched against *any* content line, not only "attempt N
# failed" lines: a CLI that crashes on a severed stream without running its
# own retry loop leaves nothing but a raw stack (``TypeError: terminated`` /
# ``[cause]: SocketError: other side closed``), and that shape must still be
# classified transient. The asymmetry is deliberate — a false positive costs
# one bounded, side-effect-safe flow retry, while a false negative terminally
# fails a recoverable run.
_TRANSIENT_NETWORK_RE = re.compile(
    r"\b(?:connection\s+(?:reset|refused|closed|aborted|error)"
    r"|econnreset|econnrefused|epipe|etimedout"
    r"|socket\s+hang\s+up"
    r"|other\s+side\s+closed"
    r"|typeerror:\s*terminated"
    r"|fetch\s+(?:failed|terminated)"
    r"|network\s+error"
    # "operation timed out" is OpenCode's client-side LLM abort: its provider
    # options.timeout fires AbortSignal.timeout and the CLI dies with
    # `error="The operation timed out."` while the request was still
    # completing upstream — the canonical recoverable shape.
    r"|(?:request|read|socket|operation)\s+timed?\s*out"
    r"|timeout\s+(?:of\s+)?\d+\s*ms\s+exceeded"
    # OpenRouter / LiteLLM mid-stream provider drop. The gateway remaps this
    # to HTTP 502 upstream_disconnect; agent logs often carry the raw
    # signature without a "status: 502" token.
    r"|provider_unavailable"
    r"|upstream_disconnect"
    r"|disconnected mid-stream"
    r"|midstreamfallbackerror"
    r"|incomplete chunked read"
    r"|peer closed connection without sending complete message body"
    r"|json error injected into sse stream)\b",
    re.IGNORECASE,
)

# HTTP statuses worth another attempt. 5xx gateway/overload family plus the
# throttling and request-timeout codes. 401/403/404/400/422 are deliberately
# absent: retrying them burns money and time and can never succeed.
_TRANSIENT_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529})

# Opening of the sentence this module generates for an upstream failure.
# The generated message is the only thing that survives into
# ``FlowExecution.error_message``. The full analysis (including the
# transient verdict) now travels on the agent result itself, but legacy
# results carry only the message — recognising our own phrasing keeps
# re-analysis of that message as faithful as possible. Note the message alone
# cannot encode every verdict (a no-status sentence loses the
# transient/terminal distinction), which is exactly why the attached verdict
# is authoritative when present.
_UPSTREAM_SENTENCE_PREFIX = "Upstream model provider"
_GENERATED_ATTEMPTS_RE = re.compile(r"after\s+(\d{1,3})\s+attempts?\b", re.IGNORECASE)
_GENERATED_EXHAUSTED_RE = re.compile(r"exhausted its retries", re.IGNORECASE)

# Human phrasing per status family. Generic across providers on purpose.
_STATUS_PHRASES = {
    400: "rejected the request as invalid",
    401: "rejected our credentials",
    403: "denied access",
    404: "could not find the requested model",
    408: "timed out",
    413: "rejected the request as too large",
    422: "rejected the request as unprocessable",
    429: "rate-limited the request",
    500: "returned an internal error",
    502: "returned a bad gateway error",
    503: "was unavailable",
    504: "timed out",
    529: "was overloaded",
}


def _status_phrase(status: int) -> str:
    if status in _STATUS_PHRASES:
        return _STATUS_PHRASES[status]
    if 500 <= status < 600:
        return "returned a server error"
    if 400 <= status < 500:
        return "rejected the request"
    return "failed the request"


@dataclass(frozen=True)
class AgentFailureAnalysis:
    """What actually went wrong inside an agent container.

    Attributes:
        message: The user-facing sentence stored on the execution. Always
            secret-scrubbed and length-capped; never empty unless the logs
            were.
        upstream_status: HTTP status reported by the upstream model provider,
            when the logs named one.
        attempts: How many attempts the agent's own retry loop made, when it
            reported them.
        retry_exhausted: True when the agent reported giving up after
            exhausting its internal retries.
        transient: True when another attempt could plausibly succeed. Drives
            flow-level retry; never True for auth, quota or request errors.
        error_class: Shared taxonomy value from
            :mod:`preloop.services.upstream_errors`, or ``None`` when the
            failure was not upstream-related.
    """

    message: str
    upstream_status: Optional[int] = None
    attempts: Optional[int] = None
    retry_exhausted: bool = False
    transient: bool = False
    error_class: Optional[str] = None
    # Raw log lines the classification was derived from (scrubbed, capped).
    # Travels with the agent result so the retry decision can be audited.
    evidence: str = ""
    # True when ``message`` is the best-effort pick of an error-shaped log
    # line, not a recognized failure shape.
    fallback: bool = False


def _content_lines(logs_text: str) -> list[str]:
    """Log lines with wrapper status/metadata noise removed."""
    return [
        line
        for line in logs_text.split("\n")
        if line.strip() and not line.strip().startswith(_STATUS_PREFIXES)
    ]


def _is_low_value(line: str) -> bool:
    """True when a line cannot, on its own, tell a human what broke."""
    stripped = line.strip()
    if not stripped:
        return True
    return any(pattern.search(stripped) for pattern in _LOW_VALUE_LINE_RES)


def _finalize(message: str) -> str:
    """Make text safe to store on ``error_message`` and show to a client.

    Three passes, in order: drop source-code lines, scrub credentials, cap the
    length. The source pass is here rather than only at the selection site so
    that every path out of this module is covered, including the generated
    sentences, which can embed provider text.
    """
    stripped = _strip_source_context(message)
    return (scrub_secrets(stripped) or "")[:MAX_SURFACED_MESSAGE_CHARS]


@dataclass(frozen=True)
class _RetrySignal:
    """What the agent's own retry loop reported, lifted out of the logs."""

    status: Optional[int] = None
    attempts: Optional[int] = None
    exhausted: bool = False
    saw_network_failure: bool = False
    # Raw text of the matching log lines. Classification runs against this,
    # not against the sentence we generate, so provider wording like
    # "you exceeded your current quota" still reaches the taxonomy.
    evidence: str = ""

    @property
    def found(self) -> bool:
        return self.status is not None or self.attempts is not None or self.exhausted


def _scan_upstream_retry_signal(lines: list[str]) -> _RetrySignal:
    """Find the agent's internal retry loop in the logs."""
    statuses: list[int] = []
    attempts: Optional[int] = None
    exhausted = False
    saw_network_failure = False
    evidence: list[str] = []

    for line in lines:
        is_attempt_line = bool(_ATTEMPT_LINE_RE.search(line))
        is_exhausted_line = bool(_EXHAUSTED_RE.search(line))
        if is_exhausted_line:
            exhausted = True
            evidence.append(line)

        if is_attempt_line:
            evidence.append(line)
            number_match = _ATTEMPT_NUMBER_RE.search(line)
            if number_match:
                seen = int(number_match.group(1))
                total = number_match.group(2)
                if total:
                    seen = max(seen, int(total))
                attempts = seen if attempts is None else max(attempts, seen)
            status_match = _STATUS_RE.search(line)
            if status_match:
                statuses.append(int(status_match.group(1)))

        # Checked on every content line, not only attempt lines: a severed
        # stream that crashed the CLI outright surfaces as a raw stack with
        # no retry-loop phrasing (see the _TRANSIENT_NETWORK_RE comment).
        if _TRANSIENT_NETWORK_RE.search(line):
            saw_network_failure = True
            if not is_attempt_line and not is_exhausted_line:
                evidence.append(line)

    return _RetrySignal(
        # The last reported attempt is the one that ended the run.
        status=statuses[-1] if statuses else None,
        attempts=attempts,
        exhausted=exhausted,
        saw_network_failure=saw_network_failure,
        evidence="\n".join(evidence),
    )


def _scan_any_upstream_status(lines: list[str]) -> Optional[int]:
    """Last upstream HTTP status mentioned anywhere, including in dumps.

    A bare ``status: 504`` fragment is useless *as a message*, but the number
    in it is still the best clue about what happened, so it is harvested even
    from lines that are otherwise discarded.
    """
    found: Optional[int] = None
    for line in lines:
        match = _STATUS_RE.search(line)
        if match:
            status = int(match.group(1))
            if 400 <= status < 600:
                found = status
    return found


def _build_upstream_message(
    status: Optional[int], attempts: Optional[int], exhausted: bool
) -> str:
    """Compose the user-facing sentence for an upstream provider failure."""
    if status is not None:
        subject = f"Upstream model provider {_status_phrase(status)} (HTTP {status})"
    else:
        subject = "Upstream model provider was unreachable"

    if attempts and attempts > 1:
        return f"{subject} after {attempts} attempts."
    if exhausted:
        return f"{subject}; the agent exhausted its retries."
    return f"{subject}."


def _fallback_message(lines: list[str]) -> str:
    """Legacy best-effort extraction, skipping information-free lines.

    Priority: explicit ``ERROR:`` lines, then exceptions/tracebacks, then any
    error-shaped line, then the log tail. Unlike the original implementation,
    lines that carry no information (``[object Object]``, bare ``status: NNN``,
    HTML error pages, stray braces) are never selected as the answer, and
    lines that are program source are removed before a window is chosen, so a
    window can neither start on nor spill into code.

    ``raise `` used to be one of the exception markers. It is not a marker of
    runtime output at all: it only ever matches a source line, which is how a
    window of unrelated code reached a client-visible field. Real stacks are
    still found by ``traceback`` and ``exception:``.
    """
    lines = [line for line in lines if not _is_source_context(line)]
    if not lines:
        return GENERIC_FAILURE_MESSAGE

    def window(index: int, before: int, after: int) -> str:
        start = max(0, index - before)
        end = min(len(lines), index + after)
        return "\n".join([lines[index], *lines[start:index], *lines[index + 1 : end]])

    for index in range(len(lines) - 1, -1, -1):
        if lines[index].strip().upper().startswith("ERROR:"):
            return window(index, 2, 3)

    for index in range(len(lines) - 1, -1, -1):
        lowered = lines[index].lower()
        if any(marker in lowered for marker in ("traceback", "exception:")):
            return window(index, 0, 10)

    for index in range(len(lines) - 1, -1, -1):
        if _is_low_value(lines[index]):
            continue
        lowered = lines[index].lower()
        if any(
            marker in lowered
            for marker in (
                "error",
                "failed",
                "fatal",
                "no longer supported",
                "trailing whitespace",
            )
        ):
            return window(index, 2, 3)

    informative = [line for line in lines if not _is_low_value(line)]
    return "\n".join((informative or lines)[-5:])


def _reanalyze_generated_message(text: str) -> Optional[AgentFailureAnalysis]:
    """Re-derive an analysis from a message this module previously generated.

    This is the *legacy* retry-decision path: agent results that predate the
    attached first-pass verdict carry only the stored sentence, so the
    orchestrator falls back to re-analysing it. Parsing our own output keeps
    that fallback as close as possible to the full-log classification —
    though not identical: a no-status sentence ("was unreachable") cannot
    distinguish a severed stream from a terminal failure that also exhausted
    attempts, so it is treated as transient here. Results carrying the
    first-pass verdict do not take this path.
    """
    stripped = text.strip()
    if not stripped.startswith(_UPSTREAM_SENTENCE_PREFIX):
        return None

    status_match = re.search(r"\bHTTP\s+(\d{3})\b", stripped)
    status = int(status_match.group(1)) if status_match else None

    attempts_match = _GENERATED_ATTEMPTS_RE.search(stripped)
    attempts = int(attempts_match.group(1)) if attempts_match else None
    exhausted = bool(_GENERATED_EXHAUSTED_RE.search(stripped)) or bool(attempts)

    error_class = (
        classify_recorded_error(status, stripped) if status is not None else None
    )
    if status is not None:
        transient = status in _TRANSIENT_STATUSES and not is_terminal_error_class(
            error_class
        )
    else:
        # "Upstream model provider was unreachable" — a transport failure.
        transient = True

    return AgentFailureAnalysis(
        message=_finalize(stripped),
        upstream_status=status,
        attempts=attempts,
        retry_exhausted=exhausted,
        transient=transient,
        error_class=error_class,
    )


# Captured CLI versions use integer milliseconds even for long commands.
# Accept seconds/minutes too, while requiring the full completion-header shape.
_CODEX_COMMAND_COMPLETED_RE = re.compile(
    r" (?:succeeded|exited -?\d+) in "
    r"(?:\d+ms|(?:\d+m )?\d+(?:\.\d+)?s):"
)


#: Codex ``--json`` item types that carry tool input/output, not CLI state.
_CODEX_TOOL_ITEM_TYPES = frozenset(
    {
        "command_execution",
        "mcp_tool_call",
        "file_change",
        "web_search",
        "todo_list",
        "reasoning",
    }
)


def _is_codex_tool_event(line: str) -> bool:
    """Whether a log line is one Codex ``--json`` event for a tool item.

    The hosted Codex run streams JSONL. A ``command_execution`` item holds the
    command and its full output, which for a CI review is often a failing
    job's traceback; that is the agent's subject matter, not a harness
    failure. Agent messages and ``error`` items are kept.

    Args:
        line: One log line.

    Returns:
        True when the line is a JSON event whose item is a tool item.
    """
    stripped = line.strip()
    if not stripped.startswith("{") or '"item' not in stripped:
        return False
    try:
        event = json.loads(stripped)
    except ValueError:
        return False
    if not isinstance(event, dict):
        return False
    item = event.get("item")
    return isinstance(item, dict) and item.get("type") in _CODEX_TOOL_ITEM_TYPES


def runtime_log_text(logs_text: str) -> str:
    """Exclude Codex command transcripts from runtime failure heuristics.

    A coding agent deliberately runs failing tests and reads source containing
    our own error markers. Those command results are not harness failures.
    Keep the surrounding CLI output, including terminal errors and summaries.
    """
    lines = [line for line in logs_text.splitlines() if not _is_codex_tool_event(line)]
    result: list[str] = []
    command: list[str] | None = None
    completed = False
    for index, line in enumerate(lines):
        starts_command = (
            line == "exec"
            and index + 1 < len(lines)
            and lines[index + 1].startswith(("/bin/", "/usr/bin/"))
        )
        # Only CLI phase headers delimit output. Bare "user"/"tool" lines
        # commonly occur in source listings and are not transcript boundaries.
        boundary = starts_command or line in {"codex", "thinking", "tokens used"}
        if boundary and command is not None:
            if not completed:
                result.extend(command)
            command = None
        if starts_command:
            command = [line]
            completed = False
        elif command is not None:
            command.append(line)
            if _CODEX_COMMAND_COMPLETED_RE.fullmatch(line):
                completed = True
        else:
            result.append(line)
    # An unterminated block may end in a CLI crash, not tool output. Preserve
    # it so diagnostics never hide that failure. Complete transcripts carry a
    # following phase header (including the final token summary).
    if command is not None:
        result.extend(command)
    return "\n".join(result)


# The container-side setup block prints this marker before exiting when a
# ``git_clone_config.setup_commands`` entry fails. Setup runs before the agent
# ever starts, so "setup broke" must never be reported as an agent failure.
_SETUP_FAILED_LINE_RE = re.compile(
    rf"^{re.escape(SETUP_FAILED_MARKER)}(?: exit=(\d+)| [a-z_]+(?::[a-zA-Z0-9_,.+/-]+)?)?[ \t]*$",
    re.MULTILINE,
)


def _scan_setup_failure(logs_text: str) -> Optional[AgentFailureAnalysis]:
    """Return a verdict when the run died in the repository setup step."""

    match = _SETUP_FAILED_LINE_RE.search(logs_text or "")
    if match is None:
        return None
    exit_code = match.group(1)
    detail = ""
    for line in reversed(_content_lines(logs_text)):
        if SETUP_FAILED_MARKER in line or line.startswith("Setup commands failed"):
            continue
        # A source line inlined here would survive ``_finalize``, which drops
        # whole lines and cannot see code embedded after a prefix.
        if _is_source_context(line):
            continue
        detail = line.strip()
        break
    message = "Setup commands failed"
    if exit_code:
        message += f" (exit {exit_code})"
    if detail:
        message += f": {detail}"
    return AgentFailureAnalysis(message=_finalize(message), transient=False)


# The harnesses feed the prompt to their CLI on stdin, so a prompt that never
# arrived would otherwise surface as the CLI's own wording ("No input provided
# via stdin") or, worse, as a session that ran with no instructions. The
# container-side guard and the chunk transport print these markers instead; a
# run that carries one failed before the model was ever called, and no retry
# of the same payload can help.
#
# Match the rest of the actual echo, not the marker name alone. A fixture,
# review note, or prompt that quotes PRELOOP_PROMPT_NOT_DELIVERED would
# otherwise steal a 429 or transport retry and mark it non-transient.
_PROMPT_DELIVERY_LINE_RE = re.compile(
    r"^.*(?:"
    rf"{re.escape(PROMPT_NOT_DELIVERED_MARKER)} .+ is missing or empty"
    r"|PRELOOP_LAUNCH_PAYLOAD_MISSING \S+ for "
    r"|PRELOOP_LAUNCH_PAYLOAD_TRUNCATED .+got \d+ bytes, expected \d+"
    r").*$",
    re.MULTILINE,
)


def _scan_prompt_delivery_failure(logs_text: str) -> Optional[AgentFailureAnalysis]:
    """Return a verdict when the prompt never reached the agent CLI."""

    match = _PROMPT_DELIVERY_LINE_RE.search(logs_text or "")
    if match is None:
        return None
    detail = match.group(0).strip()
    message = "The agent prompt did not reach the container"
    if detail:
        message += f": {detail}"
    return AgentFailureAnalysis(
        message=_finalize(message),
        transient=False,
        evidence=_finalize(detail),
    )


def analyze_agent_failure(logs_text: str) -> AgentFailureAnalysis:
    """Explain why an agent container failed, from its logs.

    Args:
        logs_text: Full (or tailed) container log text.

    Returns:
        An :class:`AgentFailureAnalysis`. ``message`` is always safe to store
        on ``FlowExecution.error_message`` and show to a user.
    """
    logs_text = runtime_log_text(logs_text)
    lines = _content_lines(logs_text)
    if not lines:
        return AgentFailureAnalysis(message="")

    # Gate output follows the agent and supersedes earlier provider noise.
    for line in reversed(logs_text.splitlines()):
        marker = "PRELOOP_VERIFICATION_VERDICT "
        if line.startswith(marker + "ALLOW "):
            break
        if line.startswith(marker + "DENY ") or line.startswith(
            "PRELOOP_VERIFICATION_DENIED status=blocked reason="
        ):
            reason = line.partition(" reason=")[2]
            status = (
                "blocked"
                if line.startswith(marker + "DENY status=blocked ")
                or line.startswith("PRELOOP_VERIFICATION_DENIED status=blocked ")
                else "failed"
            )
            detail = " ".join(reason.split()) or "publication refused"
            message = f"Verification {status}: {detail}"
            return AgentFailureAnalysis(
                message=_finalize(message), evidence=_finalize(line)
            )

    # A refused push comes after the agent finished its work; it is the
    # reason the run failed, whatever noise the agent's output carried.
    publication = scan_publication_failure(logs_text)
    if publication is not None:
        # A generated sentence, longer than the cap for log-derived text.
        return AgentFailureAnalysis(message=scrub_secrets(publication[1]) or "")

    setup_failure = _scan_setup_failure(logs_text)
    if setup_failure is not None:
        return setup_failure

    prompt_failure = _scan_prompt_delivery_failure(logs_text)
    if prompt_failure is not None:
        return prompt_failure

    # The account's allowance is used. The gateway's own sentence says when it
    # renews and how to continue; its HTTP 402 would read as the provider's.
    refused = allowance_refusal(logs_text)
    if refused is not None:
        return AgentFailureAnalysis(message=scrub_secrets(refused) or "")

    # The gateway's breaker (#1336) stopped the run after identical failing
    # calls. Its sentence names the HTTP status it saw, which must not read as
    # a transient upstream blip worth another attempt.
    for line in reversed(lines):
        if "repeated upstream failure:" in line.lower():
            return AgentFailureAnalysis(
                message=_finalize(line), transient=False, evidence=_finalize(line)
            )

    already_analyzed = _reanalyze_generated_message(logs_text)
    if already_analyzed is not None:
        return already_analyzed

    signal = _scan_upstream_retry_signal(lines)
    status = signal.status

    # No retry loop reported: an upstream status may still be the only real
    # clue, hiding inside an otherwise information-free object dump.
    if not signal.found:
        tail_is_noise = all(_is_low_value(line) for line in lines[-3:])
        harvested = _scan_any_upstream_status(lines)
        if harvested is not None and tail_is_noise:
            status = harvested

    if signal.found or status is not None:
        message = _build_upstream_message(status, signal.attempts, signal.exhausted)
        # Classify against the original log text, not the sentence we just
        # generated: provider wording ("exceeded your current quota") is what
        # separates a hard quota exhaustion from a transient 429.
        error_class = (
            classify_recorded_error(status, signal.evidence or logs_text)
            if status is not None
            else None
        )
        if status is not None:
            transient = status in _TRANSIENT_STATUSES and not is_terminal_error_class(
                error_class
            )
        else:
            # Attempts were reported but no status: only treat as transient
            # when the logs showed a transport-level failure.
            transient = signal.saw_network_failure
        return AgentFailureAnalysis(
            message=_finalize(message),
            upstream_status=status,
            attempts=signal.attempts,
            retry_exhausted=signal.exhausted,
            transient=transient,
            error_class=error_class,
            evidence=_finalize(signal.evidence),
        )

    # Fallback path: no retry loop and no HTTP status anywhere. A raw
    # transport-failure stack (undici "TypeError: terminated" with
    # "[cause]: SocketError: other side closed") lands here, and it is
    # exactly as retryable as the attempt-line shapes above — the verdict
    # comes from the same _TRANSIENT_NETWORK_RE scan of the full log.
    return AgentFailureAnalysis(
        message=_finalize(_fallback_message(lines)),
        transient=signal.saw_network_failure,
        evidence=_finalize(signal.evidence),
        fallback=True,
    )
