"""The closed v1 machine trigger and persisted review correlation."""

from datetime import datetime
from typing import Any, Literal
from urllib.parse import quote, urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def gitlab_review_url(tracker_url: str | None, slug: str, iid: int) -> str:
    """Derive an MR URL from the trusted integration host and bound repository."""
    base = (tracker_url or "https://gitlab.com").rstrip("/")
    if base.endswith("/api/v4"):
        base = base[:-7]
    parsed = urlsplit(base)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Unsupported GitLab review URL host")
    parts = slug.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Unsupported GitLab repository path")
    path = "/".join(quote(part, safe="") for part in parts)
    return f"{base}/{path}/-/merge_requests/{iid}"


class CiReviewRequest(BaseModel):
    """Caller-controlled review inputs; no runtime or configuration authority."""

    model_config = ConfigDict(
        extra="forbid", frozen=True, revalidate_instances="always"
    )

    pr_number: int = Field(strict=True, gt=0)
    head_sha: str = Field(strict=True, pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")


class CiReviewBinding(CiReviewRequest):
    """Immutable server-owned identity, repository and provider PR snapshot."""

    version: Literal[1]
    account_id: UUID
    principal_id: UUID
    key_id: UUID
    project_id: UUID
    flow_id: UUID
    tracker_id: UUID
    repository_identifier: str = Field(min_length=1)
    repository_slug: str = Field(min_length=1)
    tracker_type: Literal["github", "gitlab"]
    tracker_url: str | None
    provider_pr_id: str = Field(min_length=1)
    base_branch: str = Field(
        strict=True,
        min_length=1,
        max_length=255,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]*$",
    )
    # Target-branch commit the provider reported when the review was accepted.
    # Optional so bindings persisted before it was recorded stay valid.
    base_sha: str | None = Field(
        default=None, strict=True, pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$"
    )
    review_url: str | None = Field(default=None, max_length=2048)
    review_title: str | None = Field(default=None, max_length=1024)
    review_description: str | None = Field(default=None, max_length=16384)
    review_author: str | None = Field(default=None, max_length=255)
    review_source_branch: str | None = Field(
        default=None,
        strict=True,
        min_length=1,
        max_length=255,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]*$",
    )

    @model_validator(mode="after")
    def bound_review_url(self) -> "CiReviewBinding":
        """An accepted URL cannot point outside its immutable GitLab binding."""
        if self.review_url is None and any(
            value is not None
            for value in (
                self.review_title,
                self.review_description,
                self.review_author,
                self.review_source_branch,
            )
        ):
            raise ValueError("Restricted CI review metadata requires a bound URL")
        if self.review_url is not None and (
            self.tracker_type != "gitlab"
            or self.review_url
            != gitlab_review_url(self.tracker_url, self.repository_slug, self.pr_number)
        ):
            raise ValueError("Restricted CI review URL is outside the bound repository")
        return self

    @field_validator("version", mode="before")
    @classmethod
    def strict_version(cls, version: object) -> object:
        """A coerced numeric value is not a stored protocol version."""
        if type(version) is not int:
            raise ValueError("CI review version must be an integer")
        return version

    @field_validator("base_branch", "review_source_branch")
    @classmethod
    def safe_review_branch(cls, branch: str | None) -> str | None:
        """Use a provider-confirmed conventional Git ref, never shell syntax."""
        if branch is None:
            return None
        if (
            ".." in branch
            or "//" in branch
            or "/." in branch
            or branch.endswith((".", "/"))
            or any(part.endswith(".lock") for part in branch.split("/"))
        ):
            raise ValueError("Unsupported review target branch")
        return branch


class EventReviewBinding(BaseModel):
    """Server-owned pull request snapshot for a tracker-event review.

    Version 2 has no CI principal and no CI key. Repository fields always
    identify the base. Forks require a server-proven label application;
    older bindings without that proof still require the head repository
    to match the base.
    """

    model_config = ConfigDict(
        extra="forbid", frozen=True, revalidate_instances="always"
    )

    version: Literal[2]
    source: Literal["tracker_event", "operator_recovery"]
    account_id: UUID
    flow_id: UUID
    tracker_id: UUID
    installation_id: str = Field(strict=True, pattern=r"^[1-9][0-9]{0,18}$")
    project_id: UUID
    repository_identifier: str = Field(min_length=1, max_length=100)
    repository_slug: str = Field(min_length=1, max_length=255)
    tracker_type: Literal["github"]
    tracker_url: str | None = None
    provider_pr_id: str = Field(min_length=1, max_length=64)
    pr_number: int = Field(strict=True, gt=0)
    head_sha: str = Field(strict=True, pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    base_sha: str = Field(strict=True, pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    base_branch: str = Field(
        strict=True,
        min_length=1,
        max_length=255,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]*$",
    )
    event_type: Literal[
        "pull_request_opened",
        "pull_request_updated",
        "pull_request_reopened",
        "pull_request_ready_for_review",
    ]
    action: Literal["opened", "synchronize", "reopened", "ready_for_review", "labeled"]
    delivery_id: str = Field(strict=True, min_length=1, max_length=128)
    draft: bool = Field(strict=True)
    fork_label_event_id: str | None = Field(
        default=None, strict=True, pattern=r"^[1-9][0-9]*$", max_length=64
    )

    context_grant_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    recovery_requested_by: UUID | None = None
    #: True when Preloop started the recovery itself after a runner failure.
    #: Such a recovery names no operator.
    recovery_automatic: bool = False
    paused_project_revision: int | None = Field(
        default=None, ge=1, strict=True, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def validate_recovery_source(self) -> "EventReviewBinding":
        """Require recovery provenance and exclude fork reviews.

        A recovery names the operator who asked for it or is marked
        automatic, never both and never neither.
        """
        if self.context_grant_id is not None and (
            self.source != "tracker_event" or self.fork_label_event_id is not None
        ):
            raise ValueError(
                "Pinned review context requires a same-repository tracker event"
            )
        if self.paused_project_revision is not None and (
            self.source != "operator_recovery" or self.recovery_requested_by is None
        ):
            raise ValueError("Paused projects require an explicit operator recovery")
        if self.source == "operator_recovery":
            if (
                self.recovery_requested_by is None
            ) != self.recovery_automatic or self.fork_label_event_id is not None:
                raise ValueError("Invalid operator recovery provenance")
        elif self.recovery_requested_by is not None or self.recovery_automatic:
            raise ValueError("Tracker events do not have a recovery operator")
        return self

    @field_validator("version", mode="before")
    @classmethod
    def strict_version(cls, version: object) -> object:
        """A coerced numeric value is not a stored protocol version."""
        if type(version) is not int:
            raise ValueError("Event review version must be an integer")
        return version

    @field_validator("base_branch")
    @classmethod
    def safe_base_branch(cls, branch: str) -> str:
        """Use a provider-confirmed conventional Git ref, never shell syntax."""
        checked = CiReviewBinding.safe_review_branch(branch)
        if not isinstance(checked, str):
            raise ValueError("Unsupported review target branch")
        return checked

    @field_validator("delivery_id")
    @classmethod
    def bounded_delivery_id(cls, delivery_id: str) -> str:
        """Keep the provider delivery id as an opaque token, not a path."""
        if delivery_id.strip() != delivery_id or any(
            character.isspace() for character in delivery_id
        ):
            raise ValueError("Event review delivery id is not a single token")
        return delivery_id


def parse_stored_review_binding(
    document: Any,
) -> CiReviewBinding | EventReviewBinding | None:
    """Parse a stored binding, version 1 first, then an event binding.

    Args:
        document: The ``ci_review_binding`` column value.

    Returns:
        The binding, or None when the document is neither version.
    """
    from pydantic import ValidationError

    try:
        return CiReviewBinding.model_validate(document)
    except ValidationError:
        pass
    try:
        return EventReviewBinding.model_validate(document)
    except ValidationError:
        return None


def ci_review_event(binding: CiReviewBinding) -> dict[str, Any]:
    """Build provenance only from server-accepted immutable review fields."""
    repository = {
        "id": binding.repository_identifier,
        "full_name": binding.repository_slug,
        "default_branch": binding.base_branch,
    }
    if binding.tracker_type == "github":
        payload = {
            "repository": repository,
            "pull_request": {
                "id": binding.provider_pr_id,
                "number": binding.pr_number,
                "title": f"PR #{binding.pr_number}",
                "head": {
                    "sha": binding.head_sha,
                    "ref": binding.head_sha,
                    "repo": repository,
                },
                "base": {"repo": repository, "ref": binding.base_branch},
            },
        }
        event_type = "pull_request_updated"
    else:
        attributes = {
            "id": binding.provider_pr_id,
            "iid": binding.pr_number,
            "title": binding.review_title or f"MR !{binding.pr_number}",
            "sha": binding.head_sha,
            "last_commit": {"id": binding.head_sha},
            "source_branch": binding.review_source_branch or binding.head_sha,
            "target_branch": binding.base_branch,
            "source_project_id": binding.repository_identifier,
            "target_project_id": binding.repository_identifier,
        }
        if binding.review_url is not None:
            attributes.update(
                {
                    "url": binding.review_url,
                    "description": binding.review_description or "",
                    "author": binding.review_author or "",
                }
            )
        payload = {
            "project": {
                "id": binding.repository_identifier,
                "path_with_namespace": binding.repository_slug,
                "default_branch": binding.base_branch,
            },
            "object_attributes": attributes,
        }
        event_type = "merge_request_updated"
    return {
        "type": event_type,
        "source": binding.tracker_type,
        "project_id": str(binding.project_id),
        "payload": payload,
    }


class CiStopRequest(BaseModel):
    """Stop only, without arbitrary controller command payloads."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    command: Literal["stop"]
    payload: None = None


class ReviewEffectiveRequest(BaseModel):
    """Aggregated controls recorded from resolved upstream requests."""

    model: str | None
    provider: str | None
    reasoning_effort: str | None
    max_output_tokens: int | None
    request_count: int
    upstream_parameters: dict[str, Any] | None = None
    upstream_provider: str | None = None


class UpstreamProviderCount(BaseModel):
    """One upstream provider and how many recorded requests it served."""

    provider: str
    request_count: int


class ReviewTimings(BaseModel):
    """Recorded durations in seconds; absent observations remain null."""

    queue_wait_seconds: float | None
    startup_seconds: float | None
    clone_seconds: float | None
    setup_seconds: float | None
    first_model_response_seconds: float | None
    first_model_response_unavailable_reason: Literal["not_recorded"] | None
    model_request_count: int
    retry_count: int | None
    total_model_seconds: float
    finalization_seconds: float | None
    terminal_cause: (
        Literal[
            "completed",
            "timeout",
            "budget",
            "upstream_error",
            "no_result",
            "stopped",
            "post_result_failure",
            "failed",
        ]
        | None
    )
    first_causal_upstream_error_class: str | None
    effective_requests: list[ReviewEffectiveRequest]
    upstream_providers: list[UpstreamProviderCount] = Field(
        default_factory=list,
        description=(
            "OpenRouter upstream providers that served this execution's model "
            "requests, with request counts, first seen first."
        ),
    )
    final_answer_upstream_provider: str | None = Field(
        default=None,
        description="Upstream provider of the last request that ended with stop.",
    )
    upstream_provider_pinned: bool = Field(
        default=False,
        description="Whether the recorded routing preference pinned a provider.",
    )
    upstream_hint: str | None = Field(
        default=None,
        description=(
            "One sentence for a native-result failure on an unpinned or "
            "multi-provider OpenRouter route, naming the final answer's host."
        ),
    )


class ReviewCapturedResult(BaseModel):
    """Capture evidence; the digest covers the restricted result projection."""

    captured: bool | None
    source: Literal["native_structured_result", "file"] | None
    result_sha256: str | None
    answer_unwrapped: Literal["markdown_fence"] | None = Field(
        default=None,
        description=(
            "Set when the native final answer was one JSON document inside a "
            "Markdown code fence and the fence was removed before validation."
        ),
    )


class ReviewAgentFinished(BaseModel):
    """Observed process outcome, independently of verdict validity."""

    status: str
    exit_code: int | None


class ReviewIntegrityBinding(BaseModel):
    """One result field checked against a controller fact; never its value."""

    field: str
    fact: Literal["head_sha", "base_sha", "merge_base_sha", "diff_sha256"]
    outcome: Literal["matched", "missing", "absent", "mismatch", "fact_unavailable"]


class ReviewIntegrityInspection(BaseModel):
    """Repository inspection counted from Preloop-captured tool evidence."""

    required: bool
    inspected: bool
    repository_tool_calls: int
    other_tool_calls: int
    native_commands: int
    diff_commands: int = 0


class ReviewIntegrity(BaseModel):
    """Result binding and evidence floor for a read-only review."""

    status: Literal["verified", "rejected"]
    category: (
        Literal["review_binding_mismatch", "review_not_inspected", "review_degenerate"]
        | None
    )
    reasons: list[str]
    bindings: list[ReviewIntegrityBinding]
    inspection: ReviewIntegrityInspection


class ToolEvidenceSummary(BaseModel):
    """Counts of stored tool evidence. No values, paths or text."""

    model_config = ConfigDict(extra="forbid")

    gateway_requests: int = Field(description="Gateway requests for this execution.")
    missing_records: int = Field(
        description="Gateway requests with no stored evidence record."
    )
    records: int = Field(description="Stored evidence records, gateway and native.")
    incomplete_records: int = Field(
        description=(
            "Records that are incomplete, unreadable, a capture failure, or "
            "stored with content capture off."
        )
    )
    masking_only_records: int = Field(
        description=(
            "Incomplete records whose only stored reason is a named "
            "credential-masking rule."
        )
    )
    masking_by_rule: dict[str, int] = Field(
        description="How many times each named masking rule fired. Rule ids only."
    )
    incomplete_by_reason: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Incomplete records by reason: a stored reason (masking, "
            "lone_surrogates, credential_scrub, storage_rule, truncated, "
            "capped, scan_depth, value_depth, missing_id, invalid_name, "
            "unsafe_text) or "
            "integrity_invalid, capture_failed, content_capture_off, unstated. "
            "A record with two reasons counts under both."
        ),
    )
    removed_by_category: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Characters removed because they cannot be stored, by category "
            "(lone_surrogates). Counts only, never the removed text."
        ),
    )
    agent_clipped_results: int = Field(
        default=0,
        description=(
            "Tool results the agent CLI cut to its per-result limit before the "
            "model saw them. Not an incompleteness: the record is whole."
        ),
    )
    bound_reads: int = Field(
        default=0,
        description=(
            "Successful commands the inspection floor's matcher accepts as "
            "printing the bound patch or a changed file, joined to their "
            "result by call id."
        ),
    )
    clipped_bound_reads: int = Field(
        default=0,
        description="Of bound_reads, those whose result the agent CLI clipped.",
    )
    unknown_bound_reads: int = Field(
        default=0,
        description=(
            "Shell calls that may be bound reads but whose command, working "
            "directory, result or exit code could not be joined. Zero here and "
            "in clipped_bound_reads means every joined read was seen whole."
        ),
    )


class ReviewCompletion(BaseModel):
    """Independent completion facts, with later failures named separately."""

    agent_finished: ReviewAgentFinished | None
    result_captured: ReviewCapturedResult
    result_valid: bool | None
    review_integrity: ReviewIntegrity | None = Field(
        default=None,
        description="Controller result binding and evidence floor; null when the checks did not run.",
    )
    publication: Literal["#/platform_review"] | None
    post_result_failures: list[
        Literal[
            "checkpoint_upload",
            "artifact_quota",
            "artifact_capture",
            "artifact_storage",
            "log_shipping",
            "lease_revocation",
            "completion_event_queueing",
            "publication",
            "finalization",
        ]
    ]


class CiExecutionResponse(BaseModel):
    """Owned execution correlation and readiness without runtime internals."""

    model_config = ConfigDict(extra="forbid")
    id: UUID
    flow_id: UUID
    project_id: UUID
    repository_identifier: str
    pr_number: int
    provider_pr_id: str
    head_sha: str
    # Base commit recorded when the review was accepted; null on older rows.
    base_sha: str | None = None
    status: str
    start_time: datetime | None
    end_time: datetime | None
    failure_category: str | None
    flow_revision: int | None = Field(
        default=None,
        description="The flow's configuration revision when this execution was created; null on executions created before revisions existed.",
    )
    # Controller-observed startup receipt for a read-only review; null when
    # startup did not complete or the execution is not a read-only review.
    startup_receipt: dict[str, Any] | None = None
    startup_receipt_status: Literal["pending", "recorded", "failed"] | None = Field(
        default=None,
        description="pending until the controller observes checkout and agent start; recorded once startup_receipt is set; failed when the run ended or setup failed without one. Null when the execution is not a read-only review.",
    )
    timings: ReviewTimings | None = Field(
        default=None,
        description="Sanitised recorded phase durations in seconds, request counts, effective upstream settings and terminal cause. Unknown boundaries are null.",
    )

    # What Preloop itself posted on the pull request for this execution
    # (review and commit status); null when the flow has not opted in.
    platform_review: dict[str, Any] | None = None


class CiExecutionResultResponse(CiExecutionResponse):
    """Restricted result envelope, including independent completion facts."""

    execution_id: str
    result: dict[str, Any]
    partial: bool = Field(
        description=(
            "True when the run was stopped before the agent finished; "
            "``result`` is then the last document it had written."
        )
    )
    result_withheld_paths: list[str]
    result_sha256: str = Field(
        description=(
            "SHA-256 of ``result`` in canonical form (keys sorted, compact "
            "separators, UTF-8). Send it as ``expected_result_sha256`` to the "
            "platform-review publish call so only this document is posted."
        )
    )
    schema_validation: dict[str, Any] | None
    completion: ReviewCompletion
    tool_evidence: ToolEvidenceSummary = Field(
        description=(
            "Stored tool-evidence counts for this execution. The same object "
            "is on platform_review.tool_evidence. No observation values, "
            "paths or text."
        )
    )
