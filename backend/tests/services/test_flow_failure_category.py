"""Failure category derivation.

Every message below is a real (or faithfully shaped) staging failure. The
point of the category is that an operator can COUNT failures instead of
reading a hundred error messages by hand, so the tests are written as the
classification table itself.
"""

import pytest

from preloop.services import flow_failure_messages

from preloop.agents.errors import AgentStartError
from preloop.agents.failure_analysis import analyze_agent_failure
from preloop.services.host_exec import (
    ISOLATED_PUBLICATION_UNAVAILABLE,
    PULL_REQUEST_UNAVAILABLE,
)
from preloop.services.host_exec_publication import PUBLICATION_READ_ONLY
from preloop.services.flow_failure_category import (
    FAILURE_CATEGORIES,
    FAILURE_CATEGORY_MAX_LENGTH,
    derive_failure_category,
)

# (message observed on staging, expected category)
STAGING_MESSAGES = [
    (
        "Failed to start agent Job: (409)\nReason: Conflict\njobs.batch "
        '"agent-3f2c1b0e-1c2d-4f5a-8b9c-0d1e2f3a4b5c" already exists',
        "runner_conflict",
    ),
    (
        "Failed to start agent Job: (500)\nReason: Internal Server Error",
        "runner_error",
    ),
    (
        "Failed to start agent container: exec /opt/entrypoint.sh: argument "
        "list too long",
        "runner_error",
    ),
    # preloop/preloop#609, the review bot's verdict on a Dependabot PR whose
    # body was 34,908 bytes of release notes.
    (
        "Preloop review failed: exec /bin/bash: argument list too long",
        "runner_error",
    ),
    # The same failure caught by the pre-launch guard instead of by the
    # kernel. Launch refusal has its own category and names the size limit.
    (
        "Cannot start agent Job agent-a8844f7a: launch payload exceeds the "
        "execve string limit. env[PRELOOP_INNER_SCRIPT_0] is 133000 bytes, "
        "which exceeds the 126976 byte per-string launch budget by 6024 "
        "bytes (Linux caps one execve string at MAX_ARG_STRLEN, 131072 "
        "bytes).",
        "launch_payload_too_large",
    ),
    (
        "Cannot start opencode container for a8844f7a: launch payload "
        "exceeds the total argument budget. The launch would pass 2097152 "
        "bytes of arguments and environment",
        "launch_payload_too_large",
    ),
    (
        "stream error: Upstream provider disconnected mid-stream after 41s",
        "model_transient",
    ),
    # Production 2026-09-18: the gateway refused a hosted model the operator
    # had never priced, and the harness read the 503 as a provider outage and
    # reconnected five times. The surrounding transient noise is exactly why
    # this must be matched structurally, before the executor's verdict.
    (
        "Upstream model provider returned an error (HTTP 503) after 5 "
        "attempts. Reconnecting... 5/5. Hosted model google/gemini-3.8-flash "
        "has no operator tariff; use your own provider key or pick another "
        "model.",
        "model_config",
    ),
    (
        "Upstream model provider timed out (HTTP 504) after 3 attempts.",
        "model_transient",
    ),
    ("exceeded retry limit, last status: 429", "model_transient"),
    ("TypeError: terminated ... SocketError: other side closed", "model_transient"),
    (
        "AI_APICallError: Invalid authentication credentials",
        "model_auth",
    ),
    ("Upstream model provider rejected our credentials (HTTP 401).", "model_auth"),
    (
        "unexpected status 403 Forbidden: Model credentials could not be refreshed. "
        "The subscription authorization is no longer valid. Run `codex login`.",
        "model_auth",
    ),
    (
        "unexpected status 502 Bad Gateway: Model credentials could not be "
        "refreshed. The provider refresh failed; retry later.",
        "model_transient",
    ),
    ("insufficient_quota: You exceeded your current quota", "provider_billing"),
    # The staging run that read "model transient: usually works on a retry".
    (
        'timestamp=2026-09-03T21:32:45Z level=error msg="model call failed" '
        'error.error="AI_APICallError: Insufficient Balance"',
        "provider_billing",
    ),
    (
        "Upstream model provider refused the call (HTTP 402 Payment Required).",
        "provider_billing",
    ),
    ("exceeded retry limit, last status: 402", "provider_billing"),
    # 402 only means "pay first" when it is written as a status. A pod name,
    # a line number or an issue number that happens to contain 402 belongs to
    # the layer that failed, not to the billing bucket.
    (
        "Failed to start agent pod preloop-run-402: evicted by the node",
        "runner_error",
    ),
    ("Execution timed out after 402 seconds", "timeout"),
    ("zai does not support parameters: ['parallel_tool_calls']", "model_config"),
    (
        "Agent exited with code 0 but did not confirm success on either "
        "channel: the FLOW_EXECUTION_SUCCESS sentinel was not printed",
        "no_confirmation",
    ),
    # The live guard's own stop message (#851). Production execution
    # a50ba8ff read files for 54 minutes, spent 10.13M prompt tokens and
    # edited nothing; it was recorded as "unknown".
    (
        "Execution stopped after 1500 seconds with no change in the "
        "workspace: the agent read and planned but never edited a file.",
        "agent_no_progress",
    ),
    ("Execution timed out after 3600 seconds", "timeout"),
    ("Execution stopped by user request after 45 seconds.", "cancelled"),
    ("Traceback (most recent call last): ModuleNotFoundError: no numpy", "tool_error"),
    ("opencode command failed", "agent_error"),
    # Production 2026-11-15: a reviewer flow whose tracker token no longer
    # had repository access was chipped "Unknown" with a retry button.
    (
        "fatal: Authentication failed for 'https://gitlab.example.com/acme/app.git/'",
        "repository_access",
    ),
    (
        "fatal: could not read Username for 'https://github.com': "
        "terminal prompts disabled",
        "repository_access",
    ),
    (
        "remote: Repository not found.\n"
        "fatal: repository 'https://github.com/acme/api.git/' not found",
        "repository_access",
    ),
]


@pytest.mark.parametrize("message,expected", STAGING_MESSAGES)
def test_staging_messages_are_classified(message, expected):
    assert derive_failure_category(status="FAILED", error_message=message) == expected


class TestVocabulary:
    def test_every_category_fits_the_column(self):
        assert all(
            len(category) <= FAILURE_CATEGORY_MAX_LENGTH
            for category in FAILURE_CATEGORIES
        )

    def test_result_is_always_from_the_vocabulary(self):
        for message, _ in STAGING_MESSAGES:
            assert (
                derive_failure_category(status="FAILED", error_message=message)
                in FAILURE_CATEGORIES
            )

    def test_unclassifiable_failure_names_the_catching_layer(self):
        """Unexpected failures name the write boundary and retain their message."""
        assert (
            derive_failure_category(status="FAILED", error_message="something odd")
            == "execution_error"
        )

    def test_missing_message_still_yields_a_category(self):
        assert (
            derive_failure_category(status="FAILED", error_message=None)
            == "execution_error"
        )


class TestNonFailures:
    """Only terminal failures get a category."""

    @pytest.mark.parametrize("status", ["SUCCEEDED", "RUNNING", "PENDING", "STARTING"])
    def test_no_category_for_non_failures(self, status):
        assert derive_failure_category(status=status, error_message="504") is None

    @pytest.mark.parametrize("status", ["STOPPED", "CANCELLED"])
    def test_stop_is_cancelled_whatever_the_message_says(self, status):
        # A user pressing stop mid-stream leaves a transient-looking message
        # behind; that is not a provider failure and must not be counted as one.
        assert (
            derive_failure_category(
                status=status, error_message="stream error: disconnected"
            )
            == "cancelled"
        )


class TestPrecedence:
    """The most authoritative available signal wins."""

    def test_explicit_category_beats_the_message(self):
        assert (
            derive_failure_category(
                status="FAILED",
                error_message="stream error",
                explicit_category="runner_conflict",
            )
            == "runner_conflict"
        )

    def test_exception_category_is_used(self):
        error = AgentStartError("boom", category="runner_conflict")
        assert (
            derive_failure_category(status="FAILED", exception=error)
            == "runner_conflict"
        )

    def test_unknown_explicit_category_is_ignored(self):
        """A typo must not smuggle a value outside the vocabulary into the DB."""
        assert (
            derive_failure_category(
                status="FAILED",
                error_message="stream error",
                explicit_category="not-a-real-category",
            )
            == "model_transient"
        )

    def test_structural_shapes_beat_the_provider_verdict(self):
        """A 409-killed run is a runner conflict even if the logs look flaky.

        This is the staging shape exactly: the 409 overwrote the original
        transient message, and the executor's analysis of the same logs still
        said "transient". Counting it as model_transient would hide the bug.
        """
        analysis = analyze_agent_failure(
            "Attempt 1 failed with status 504. Retrying..."
        )
        assert analysis.transient is True
        assert (
            derive_failure_category(
                status="FAILED",
                error_message='Failed to start agent Job: (409) jobs.batch "agent-x" '
                "already exists",
                failure_analysis=analysis,
            )
            == "runner_conflict"
        )

    def test_analysis_verdict_beats_a_lossy_message(self):
        """The executor saw the full logs; the stored message is a summary."""
        assert (
            derive_failure_category(
                status="FAILED",
                error_message="Agent run failed",
                failure_analysis={
                    "transient": True,
                    "error_class": "upstream_overloaded",
                },
            )
            == "model_transient"
        )

    def test_402_is_billing_not_transient(self):
        """A retry cannot pay the bill, so it must not be promised one.

        This is the staging run behind C04: HTTP 402 "Insufficient Balance"
        classified as model_transient, whose console tooltip says the run
        "usually works on a retry".
        """
        assert (
            derive_failure_category(
                status="FAILED",
                error_message="Agent run failed",
                failure_analysis={"transient": True, "upstream_status": 402},
            )
            == "provider_billing"
        )

    def test_quota_exhausted_class_is_billing(self):
        assert (
            derive_failure_category(
                status="FAILED",
                error_message="Agent run failed",
                failure_analysis={
                    "transient": True,
                    "error_class": "upstream_quota_exhausted",
                },
            )
            == "provider_billing"
        )

    @pytest.mark.parametrize(
        "message",
        [
            "Runner pod preloop-run-402 was evicted by the node",
            "Agent exited with code 1 at line 402 of run.py: connection reset by peer",
            "Tool call failed for issue #402: not found",
        ],
    )
    def test_a_bare_402_in_the_text_is_not_a_billing_refusal(self, message):
        """Only a 402 written as a status is the provider asking for money.

        The billing rule runs before the runner and setup rules, so a digit
        match here would mislabel a pod eviction and tell the operator to top
        up an account that is fine.
        """
        assert (
            derive_failure_category(status="FAILED", error_message=message)
            != "provider_billing"
        )

    def test_analysis_status_maps_auth_before_transient(self):
        assert (
            derive_failure_category(
                status="FAILED",
                error_message="Agent run failed",
                failure_analysis={"transient": False, "upstream_status": 401},
            )
            == "model_auth"
        )


class TestRobustness:
    """Classification must never be the reason a failure is not recorded."""

    def test_unserialised_analysis_object_is_tolerated(self):
        analysis = analyze_agent_failure(
            "Attempt 1 failed with status 504. Retrying..."
        )
        assert (
            derive_failure_category(
                status="FAILED",
                error_message="Agent run failed",
                failure_analysis=analysis,
            )
            in FAILURE_CATEGORIES
        )

    def test_plain_exception_without_category_falls_back_to_the_text(self):
        assert (
            derive_failure_category(
                status="FAILED", exception=RuntimeError("stream error: disconnected")
            )
            == "model_transient"
        )

    def test_garbage_analysis_does_not_raise(self):
        assert (
            derive_failure_category(
                status="FAILED", error_message="stream error", failure_analysis=object()
            )
            == "model_transient"
        )


class TestModelStreamIdle:
    """A timeout on a silent model stream is named, not lumped in (#872)."""

    STALL = (
        "Execution timed out after 900 seconds (this flow's timeout budget) "
        "while waiting on a silent model stream. The model provider sent "
        "nothing for 450 seconds at a time. Codex reconnected once after the "
        "stream sent nothing."
    )

    def test_in_the_vocabulary_and_fits_the_column(self):
        assert "model_stream_idle" in FAILURE_CATEGORIES
        assert len("model_stream_idle") <= FAILURE_CATEGORY_MAX_LENGTH

    def test_stall_sentence_wins_over_the_plain_timeout(self):
        assert (
            derive_failure_category(status="FAILED", error_message=self.STALL)
            == "model_stream_idle"
        )

    def test_stall_sentence_wins_over_a_transient_verdict(self):
        """The log also says 'stream disconnected'; the stall is the cause."""
        assert (
            derive_failure_category(
                status="FAILED",
                error_message=self.STALL,
                failure_analysis={"error_class": "network", "transient": True},
            )
            == "model_stream_idle"
        )

    def test_plain_timeout_is_still_a_timeout(self):
        message = (
            "Execution timed out after 900 seconds (this flow's timeout "
            "budget). Raise timeout_seconds on the flow if the work "
            "genuinely needs longer."
        )
        assert (
            derive_failure_category(status="FAILED", error_message=message) == "timeout"
        )

    def test_codex_idle_text_alone_does_not_claim_a_timeout(self):
        """Codex giving up on its own is a non-timeout failure."""
        message = "stream disconnected before completion: idle timeout waiting for SSE"
        assert (
            derive_failure_category(status="FAILED", error_message=message)
            == "model_transient"
        )

    def test_classifier_follows_the_message_marker(self, monkeypatch):
        """Rewording the marker must not silently demote the stall to timeout.

        The rule is built from stream_stall.STALL_MESSAGE_MARKER, so a new
        wording is classified without anyone touching the regex.
        """
        import importlib

        categories = importlib.import_module(derive_failure_category.__module__)
        stream_stall = importlib.import_module("preloop.services.stream_stall")

        reworded = "while the model stream stayed silent"
        monkeypatch.setattr(stream_stall, "STALL_MESSAGE_MARKER", reworded)
        try:
            importlib.reload(categories)
            message = (
                "Execution timed out after 900 seconds (this flow's timeout "
                f"budget) {reworded}. The model provider sent nothing."
            )
            assert (
                categories.derive_failure_category(
                    status="FAILED", error_message=message
                )
                == "model_stream_idle"
            )
        finally:
            monkeypatch.undo()
            importlib.reload(categories)


class TestApiDescription:
    def test_field_description_lists_the_whole_vocabulary(self):
        """API clients read the closed vocabulary from the schema text."""
        from preloop.models.schemas.flow_execution import FlowExecutionBase

        description = FlowExecutionBase.model_fields["failure_category"].description

        missing = [c for c in FAILURE_CATEGORIES if c not in description]
        assert missing == []


# The gateway's budget denial is a 429 since #1447. Whatever status and body
# shape the harness logs, it is Preloop's budget, never an upstream rate limit
# or an upstream billing failure.
GATEWAY_BUDGET_429_MESSAGES = [
    "APIError: 429 {'error': {'message': 'Model gateway budget exceeded: "
    "account monthly limit reached', 'type': 'insufficient_quota', 'code': "
    "'insufficient_quota', 'preloop_code': 'budget_limit_exceeded'}}",
    'API Error: 429 {"type":"error","error":{"type":"billing_error","message":'
    '"Model gateway budget exceeded: flow monthly limit reached"}}',
    "exceeded retry limit, last status: 429 Too Many Requests, "
    "preloop_code execution_budget_exceeded",
    '[API Error: {"error":{"code":429,"message":"Model gateway budget exceeded",'
    '"status":"RESOURCE_EXHAUSTED"}}]',
    "429 {'error': {'message': 'Preloop trial limit for hosted model reached. "
    "Please configure your own OpenAI/Anthropic API key.', 'type': "
    "'insufficient_quota', 'code': 'insufficient_quota'}}",
    'API Error: 429 {"type":"error","error":{"type":"billing_error","message":'
    '"Preloop free-tier limit for hosted models reached."}}',
]


@pytest.mark.parametrize("message", GATEWAY_BUDGET_429_MESSAGES)
def test_gateway_budget_429_is_budget_not_rate_limit(message):
    assert (
        derive_failure_category(status="FAILED", error_message=message)
        == "budget_exceeded"
    )


def test_budget_error_class_wins_over_generated_rate_limit_sentence():
    """Review finding on #1458: the analysis path, not only the raw text."""
    from preloop.services.upstream_errors import is_terminal_error_class

    assert is_terminal_error_class("budget_exceeded")
    assert (
        derive_failure_category(
            status="FAILED",
            error_message="Upstream model provider rate limited us (HTTP 429).",
            failure_analysis={
                "error_class": "budget_exceeded",
                "transient": True,
                "upstream_status": 429,
            },
        )
        == "budget_exceeded"
    )


def test_unsupported_wire_api_is_model_configuration() -> None:
    assert (
        derive_failure_category(
            status="FAILED",
            error_message='ERROR: wire_api = "chat" is no longer supported',
        )
        == "model_config"
    )


@pytest.mark.parametrize(
    "message",
    [
        "checkpoint_resume_not_authorized",
        "workspace_checkpoint_missing",
        "resume_failed: checkpoint binding mismatch",
    ],
)
def test_refused_resume_checkpoint_is_resume_failed(message: str) -> None:
    assert (
        derive_failure_category(status="FAILED", error_message=message)
        == "resume_failed"
    )
    assert (
        derive_failure_category(status="FAILED", exception=ValueError(message))
        == "resume_failed"
    )


@pytest.mark.parametrize(
    "message,category",
    [
        ("native_result requires an enabled result_schema", "flow_config"),
        ("AI model is not available to this flow account", "model_config"),
        (
            "Recorded routing model model-1 is not available; refusing to start without a fallback.",
            "model_config",
        ),
        (
            "No runner can take this run on harness codex (offline) and fallback model 'model-1' is not available to the account",
            "model_config",
        ),
        ("No model specified for OpenCode agent.", "model_config"),
        ("A model endpoint is required for provider custom", "model_config"),
        ("A model credential is required for codex", "model_config"),
        ("codex_cli_version must be an exact release version", "flow_config"),
        ("opencode_cli_version must be an exact release version", "flow_config"),
        ("Invalid agent memory limit", "flow_config"),
        ("Unsupported agent type: sample", "flow_config"),
        ("Read-only review requires a restricted CI execution", "flow_config"),
        ("Read-only review requires its admitted repository", "flow_config"),
        ("Read-only review requires its admitted commit", "flow_config"),
        ("Write API tokens cannot enter an isolated agent", "flow_config"),
        ("host execution profiles cannot run on hosted compute", "flow_config"),
        (PULL_REQUEST_UNAVAILABLE, "flow_config"),
        (ISOLATED_PUBLICATION_UNAVAILABLE, "flow_config"),
        (PUBLICATION_READ_ONLY, "flow_config"),
        (
            "Host profiles do not support remote workspace seeds or native resume",
            "flow_config",
        ),
        ("Unsupported private Docker harness", "flow_config"),
        ("kubernetes_asyncio is not installed", "runner_error"),
        ("Invalid native host lease", "runner_error"),
        ("Runner execution no longer exists", "runner_error"),
        ("Invalid Agent Control session reference: example", "runner_error"),
        ("Private runner launch has an empty bootstrap script", "runner_error"),
        ("NATS client not available or not connected", "orchestrator_error"),
        ("Completion event enqueue failed", "orchestrator_error"),
        ("Unsupported post-result failure", "orchestrator_error"),
        ("Flow with id missing-flow not found", "orchestrator_error"),
        *[
            (f"Failed to start {harness} container: launch failed", "runner_error")
            for harness in (
                "Codex CLI",
                "OpenCode CLI",
                "Gemini CLI",
                "Aider",
                "OpenHands",
            )
        ],
    ],
)
def test_controller_and_adapter_failure_sites(message: str, category: str) -> None:
    """Each refusal found in the controller/adapter sweep names its cause."""
    assert derive_failure_category(status="FAILED", error_message=message) == category


@pytest.mark.parametrize(
    "message,category", flow_failure_messages.FAILURE_MESSAGE_CATEGORIES.items()
)
def test_every_failure_message_constant(message: str, category: str) -> None:
    """Changing a shared message must not silently lose its classification."""
    assert derive_failure_category(status="FAILED", error_message=message) == category


def test_failure_message_catalog_is_complete() -> None:
    """Every message constant must have a classification test row."""
    messages = {
        value
        for name, value in vars(flow_failure_messages).items()
        if name.isupper() and isinstance(value, str)
    }
    assert messages == set(flow_failure_messages.FAILURE_MESSAGE_CATEGORIES)


@pytest.mark.parametrize("explicit", [None, "", "unknown", "invalid_category"])
def test_fallback_names_the_catching_layer(explicit: str | None) -> None:
    """Legacy and invalid categories cannot escape as new unknown failures."""
    assert (
        derive_failure_category(
            status="FAILED",
            explicit_category=explicit,
            fallback_category="orchestrator_error",
        )
        == "orchestrator_error"
    )


@pytest.mark.parametrize(
    "message,category",
    [
        ("invalid private runner bootstrap script", "runner_error"),
        ("exit status 1", "agent_error"),
        ("No runner can take this run on harness codex: offline", "runner_unavailable"),
        (
            "agent type cursor requires agent_config.host_exec_profile on a private runner",
            "flow_config",
        ),
        (
            "Read-only review does not resume sessions or run in an authorized host directory",
            "flow_config",
        ),
        (
            "Isolated agent clone requires a controller-issued read-only credential",
            "flow_config",
        ),
        ("repo_index must be a non-negative int", "flow_config"),
        ("Private publication requires a trusted policy snapshot", "flow_config"),
        ("Isolated recovery has no publication policy", "flow_config"),
        (
            "verification gate requires a valid trusted test profile",
            "verification_blocked",
        ),
        ("Missing trusted verifier runtime adapter", "verification_blocked"),
        (
            "Private publication execution is no longer authorized",
            "publication_missing",
        ),
        (
            "Private publication has no controller-accepted completion receipt",
            "publication_missing",
        ),
        (
            "Agent runtime cleanup was not confirmed; refusing to issue publication credentials",
            "publication_missing",
        ),
        (
            "The runner owner declined this run, or the approval request timed out.",
            "approval_denied",
        ),
    ],
)
def test_remaining_prelaunch_and_publication_failures(
    message: str, category: str
) -> None:
    """Own configuration, publication and queue refusals have specific categories."""
    assert derive_failure_category(status="FAILED", error_message=message) == category


@pytest.mark.parametrize(
    "name,category",
    [
        ("WorkspaceSeedError", "flow_config"),
        ("SessionRestoreError", "resume_failed"),
        ("RunnerLaunchConfigurationChangedError", "flow_config"),
        ("RunnerLaunchRejectedError", "runner_error"),
        ("PublicationError", "publication_missing"),
        ("ExecutionStoppedError", "cancelled"),
        ("FlowHaltActiveError", "cancelled"),
    ],
)
def test_typed_failure_uses_its_own_layer(name: str, category: str) -> None:
    """Typed own failures retain their category when their message is dynamic."""
    error_type = type(name, (ValueError,), {})
    assert (
        derive_failure_category(status="FAILED", exception=error_type("detail"))
        == category
    )


def test_legacy_tool_loop_failure_is_named() -> None:
    """Existing loop-stop messages retain their own cause after backfill."""
    assert (
        derive_failure_category(
            status="FAILED",
            error_message="Execution stopped after detecting a repeated tool loop: native/Bash repeated 20 times with identical arguments.",
        )
        == "agent_tool_loop"
    )
