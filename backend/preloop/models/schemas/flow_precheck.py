"""Schema of a flow's deterministic pre-check (#2541).

A pre-check is a short list of read-only tracker checks the server evaluates
before it dispatches an execution. When nothing matches, the tick is
recorded as a ``SKIPPED`` execution and no agent starts; when something
matches, the run starts and receives the matched items.

These models validate the shape only. Whether the named repositories belong
to the flow, and whether their tracker has a reader, needs the database and
is checked by ``preloop.services.flow_precheck.validate_precheck_scope`` when
the flow is saved and again when the pre-check is evaluated.
"""

from __future__ import annotations

from typing import Annotated, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

#: Most checks one pre-check may hold.
MAX_PRECHECK_CHECKS = 8
#: Default and largest number of items one check returns to the run.
DEFAULT_PRECHECK_MAX_ITEMS = 25
MAX_PRECHECK_MAX_ITEMS = 50
#: Most repositories one check may name.
MAX_PRECHECK_REPOSITORIES = 10
#: Most entries in one name list (labels, authors, branches, workflows).
MAX_PRECHECK_NAMES = 20
#: Upper bound of every hour-valued setting: one year.
MAX_PRECHECK_HOURS = 24 * 365

PrecheckName = Annotated[str, Field(min_length=1, max_length=200)]
NameList = Annotated[List[PrecheckName], Field(max_length=MAX_PRECHECK_NAMES)]
Hours = Annotated[float, Field(gt=0, le=MAX_PRECHECK_HOURS)]

#: Reasons an open pull request can need attention.
PullRequestNeed = Literal[
    "failing_checks",
    "merge_conflict",
    "unresolved_review_threads",
    "changes_requested",
]


class _Strict(BaseModel):
    """Refuse unknown keys, so a typo is a 422 rather than a silent no-op."""

    model_config = ConfigDict(extra="forbid")


class PrecheckLabelFilter(_Strict):
    """Label conditions; every non-empty list must hold."""

    any: NameList = Field(
        default_factory=list, description="At least one of these labels."
    )
    all: NameList = Field(default_factory=list, description="Every one of these.")
    none: NameList = Field(default_factory=list, description="None of these.")


class PrecheckAuthorFilter(_Strict):
    """Author logins to keep or drop."""

    include: NameList = Field(
        default_factory=list,
        description="Only these authors; empty means every author.",
    )
    exclude: NameList = Field(default_factory=list, description="Never these.")


class PullRequestExclusions(_Strict):
    """Pull requests the check leaves out even when they need attention."""

    approved_and_mergeable: bool = Field(
        default=True,
        description="Leave out a pull request that is approved and mergeable.",
    )
    active_execution: bool = Field(
        default=True,
        description=(
            "Leave out a pull request a non-terminal Preloop execution is "
            "bound to (it triggered the run, or the run publishes to it)."
        ),
    )
    claim_labels: NameList = Field(
        default_factory=list,
        description="Labels that mean someone owns the pull request right now.",
    )
    claim_max_age_hours: Optional[Hours] = Field(
        default=None,
        description=(
            "A claim label applied longer ago than this is stale and ignored, "
            "as is one whose application is not among the pull request's "
            "last 100 label events. Unset: a claim label never goes stale."
        ),
    )


class _CheckBase(_Strict):
    """Fields every check carries."""

    id: str = Field(
        pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$",
        description=(
            "Name of the check in the decision document, for example "
            "'stale_prs'. Lower case letters, digits, '-' and '_'."
        ),
    )
    repositories: List[PrecheckName] = Field(
        default_factory=list,
        max_length=MAX_PRECHECK_REPOSITORIES,
        description=(
            "owner/name of the repositories to read. Empty means every "
            "repository of the flow's projects. Each one must belong to the "
            "flow's projects."
        ),
    )
    min_count: int = Field(
        default=1,
        ge=1,
        le=MAX_PRECHECK_MAX_ITEMS,
        description="The check matches when at least this many items are found.",
    )
    max_items: int = Field(
        default=DEFAULT_PRECHECK_MAX_ITEMS,
        ge=1,
        le=MAX_PRECHECK_MAX_ITEMS,
        description="Most items passed to the run; the rest set truncated.",
    )


class OpenPullRequestsCheck(_CheckBase):
    """Open pull requests that need attention and nobody owns."""

    type: Literal["open_pull_requests"]
    authors: PrecheckAuthorFilter = Field(default_factory=PrecheckAuthorFilter)
    labels: PrecheckLabelFilter = Field(default_factory=PrecheckLabelFilter)
    include_drafts: bool = False
    needs_any: List[PullRequestNeed] = Field(
        default_factory=list,
        description=(
            "Keep a pull request only when it has at least one of these "
            "reasons. Empty keeps every open pull request the filters allow."
        ),
    )
    idle_hours: Optional[Hours] = Field(
        default=None,
        description="Keep a pull request only when it was not updated for N hours.",
    )
    exclude: PullRequestExclusions = Field(default_factory=PullRequestExclusions)


class DefaultBranchCiCheck(_CheckBase):
    """The combined check state of a branch head."""

    type: Literal["default_branch_ci"]
    branch: str = Field(
        default="",
        max_length=200,
        description="Branch to read; empty means the repository default branch.",
    )
    state: Literal["failing", "passing"] = "failing"
    skip_if_own_fix_open: bool = Field(
        default=False,
        description="Skip the tick when this flow has an open fix for the red default branch.",
    )
    required_only: bool = Field(
        default=True,
        description=(
            "Count only the checks branch protection requires. Falls back to "
            "every check when the branch has no required checks or the "
            "credential cannot read branch protection."
        ),
    )

    @model_validator(mode="after")
    def _validate_own_fix_guard(self) -> DefaultBranchCiCheck:
        """Only a failing default-branch check can guard red-branch fixes."""
        if self.skip_if_own_fix_open and (self.branch or self.state != "failing"):
            raise ValueError(
                "skip_if_own_fix_open requires a failing default-branch check"
            )
        return self


class PrecheckSinceHours(_Strict):
    """A fixed look-back window."""

    hours: Hours


class FailedCiRunsCheck(_CheckBase):
    """Workflow runs that failed since a point in time."""

    type: Literal["failed_ci_runs"]
    since: Union[Literal["last_run", "previous_tick"], PrecheckSinceHours] = Field(
        default="last_run",
        description=(
            "last_run: since the newest execution of this flow that was not "
            "skipped. previous_tick: since the schedule's previous fire time. "
            "{hours: N}: the last N hours."
        ),
    )
    branches: NameList = Field(
        default_factory=list, description="Only these branches; empty means all."
    )
    scope: Literal["all", "default_branch_and_pull_requests"] = Field(
        default="all",
        description=(
            "With default_branch_and_pull_requests, include runs on the default "
            "branch and runs triggered by pull or merge requests. Omit branches "
            "when using this scope."
        ),
    )
    workflows: NameList = Field(
        default_factory=list,
        description="Only these workflow names; empty means all.",
    )

    @model_validator(mode="after")
    def _exclusive_branch_filters(self) -> FailedCiRunsCheck:
        """Keep a named branch list and the default-branch scope unambiguous."""
        if self.branches and self.scope != "all":
            raise ValueError(
                "branches and default_branch_and_pull_requests are exclusive"
            )
        return self


class IssuesCheck(_CheckBase):
    """Open issues (not pull requests) matching labels and a milestone."""

    type: Literal["issues"]
    labels: PrecheckLabelFilter = Field(default_factory=PrecheckLabelFilter)
    milestone: Optional[str] = Field(default=None, min_length=1, max_length=200)
    unassigned: bool = False
    order_by_labels: NameList = Field(
        default_factory=list,
        description=(
            "Order matched issues by the first of these labels they carry "
            "(for example P0, P1, P2), then oldest first."
        ),
    )


#: Upper bound of ``ci_queue.max_queued``: one page of the runs API.
MAX_CI_QUEUE_COUNT = 100
#: Upper bound of ``ci_queue.max_oldest_minutes``: one week.
MAX_CI_QUEUE_MINUTES = 7 * 24 * 60


class CiQueueCheck(_CheckBase):
    """Queued CI runs: too many of them, or the oldest waiting too long (#2542)."""

    type: Literal["ci_queue"]
    max_queued: Optional[int] = Field(
        default=None,
        ge=1,
        le=MAX_CI_QUEUE_COUNT,
        description="Match when at least this many runs are queued.",
    )
    max_oldest_minutes: Optional[int] = Field(
        default=None,
        ge=1,
        le=MAX_CI_QUEUE_MINUTES,
        description="Match when the oldest queued run has waited this long.",
    )
    workflows: NameList = Field(
        default_factory=list,
        description="Only these workflow names; empty means all.",
    )

    @model_validator(mode="after")
    def _one_threshold(self) -> CiQueueCheck:
        """Require a threshold; ``min_count`` has no meaning here."""
        if self.max_queued is None and self.max_oldest_minutes is None:
            raise ValueError("ci_queue needs max_queued or max_oldest_minutes")
        if "min_count" in self.model_fields_set:
            raise ValueError("ci_queue does not take min_count; use max_queued instead")
        return self


PrecheckCheck = Annotated[
    Union[
        OpenPullRequestsCheck,
        DefaultBranchCiCheck,
        FailedCiRunsCheck,
        IssuesCheck,
        CiQueueCheck,
    ],
    Field(discriminator="type"),
]

#: Trigger kinds a pre-check can gate.
PrecheckTriggerKind = Literal["schedule", "manual", "event"]


def _default_applies_to() -> List[PrecheckTriggerKind]:
    return ["schedule"]


class FlowPrecheck(_Strict):
    """A flow's pre-check: run only when the tracker says there is work."""

    version: Literal[1] = 1
    governor: Literal["obey", "exempt"] = Field(
        default="exempt",
        description="Whether this flow opts into the account governor.",
    )
    applies_to: List[PrecheckTriggerKind] = Field(
        default_factory=_default_applies_to,
        min_length=1,
        description=(
            "Trigger kinds that evaluate the pre-check. schedule: every tick. "
            "manual: console, API and CLI runs, unless the caller passes "
            "skip_precheck. event: tracker and webhook events that matched "
            "the trigger, except continuations of an earlier run. Retries, continuations, delegated children and "
            "restricted CI runs never evaluate it."
        ),
    )
    run_if: Literal["any", "all"] = Field(
        default="any",
        description="Run when any check matches, or only when all of them do.",
    )
    on_error: Literal["fail", "run"] = Field(
        default="fail",
        description=(
            "fail: a tracker error records a FAILED execution "
            "(precheck_failed) and the agent does not start. run: the run "
            "starts and the context names the error."
        ),
    )
    max_skip_hours: Optional[Hours] = Field(
        default=None,
        description=(
            "Run anyway (forced) once the newest execution that was not "
            "skipped is older than this."
        ),
    )
    skip_unchanged: bool = Field(
        default=False,
        description=(
            "Skip (reason unchanged) when the matched items are the same as "
            "the newest run that was not skipped, and that run succeeded. "
            "max_skip_hours still forces a run."
        ),
    )
    checks: List[PrecheckCheck] = Field(
        max_length=MAX_PRECHECK_CHECKS,
        description="At least one check is required unless governor is obey.",
    )

    @model_validator(mode="after")
    def _require_checks_when_exempt(self) -> FlowPrecheck:
        """Permit an empty check list for a governor-only pre-check."""
        if not self.checks and self.governor != "obey":
            raise ValueError("checks may be empty only when governor is obey")
        return self

    @field_validator("applies_to")
    @classmethod
    def _unique_kinds(cls, value: List[str]) -> List[str]:
        """Drop repeated trigger kinds, keeping the first order."""
        return list(dict.fromkeys(value))

    @field_validator("checks")
    @classmethod
    def _unique_ids(cls, value: List[_CheckBase]) -> List[_CheckBase]:
        """Refuse two checks with the same id; the decision is keyed by it."""
        seen: set[str] = set()
        for check in value:
            if check.id in seen:
                raise ValueError(f"duplicate pre-check id '{check.id}'")
            seen.add(check.id)
        return value
