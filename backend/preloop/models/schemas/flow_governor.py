"""Schema of the account flow governor policy (#2542).

A governor rule is a pre-check check: the same params models and the same
``extra="forbid"`` validation. A rule *holds* a governed flow when the check
matches. Rules never name repositories: each is evaluated against the
governed flow's own repositories, so a policy cannot read a repository a
flow is not connected to.
"""

from __future__ import annotations

from typing import Annotated, List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .flow_precheck import (
    MAX_PRECHECK_CHECKS,
    CiQueueCheck,
    DefaultBranchCiCheck,
    OpenPullRequestsCheck,
)

#: Most rules one policy may hold.
MAX_GOVERNOR_RULES = MAX_PRECHECK_CHECKS
#: Escalation period of a policy that does not set one (decision 3 of #2542).
DEFAULT_ESCALATE_HOURS = 6
#: Upper bound of ``escalate_after_hours``: one year.
MAX_ESCALATE_HOURS = 24 * 365

#: Check types usable as rules. ``failed_ci_runs`` and ``issues`` describe
#: work to do, not capacity, so they are refused.
GovernorRule = Annotated[
    Union[OpenPullRequestsCheck, DefaultBranchCiCheck, CiQueueCheck],
    Field(discriminator="type"),
]

#: Fields a rule may not set, per check type.
_REFUSED_FIELDS = {
    "open_pull_requests": ("repositories", "needs_any", "idle_hours", "exclude"),
    "default_branch_ci": ("repositories", "skip_if_own_fix_open"),
    "ci_queue": ("repositories",),
}


class FlowGovernorPolicyDocument(BaseModel):
    """The policy as the API reads and writes it."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        default=False,
        description="Off means no flow is held, whatever its pre-check says.",
    )
    escalate_after_hours: Optional[int] = Field(
        default=DEFAULT_ESCALATE_HOURS,
        ge=1,
        le=MAX_ESCALATE_HOURS,
        description=(
            "A hold lasting longer than this raises one attention item. "
            "Null turns escalation off."
        ),
    )
    rules: List[GovernorRule] = Field(
        default_factory=list,
        max_length=MAX_GOVERNOR_RULES,
        description="A governed flow is held while any rule matches.",
    )

    @field_validator("rules")
    @classmethod
    def _validate_rules(cls, value: List[GovernorRule]) -> List[GovernorRule]:
        """Refuse duplicate ids and fields that have no meaning on a rule."""
        seen: set[str] = set()
        for rule in value:
            if rule.id in seen:
                raise ValueError(f"duplicate governor rule id '{rule.id}'")
            seen.add(rule.id)
            for name in _REFUSED_FIELDS[rule.type]:
                if name in rule.model_fields_set:
                    raise ValueError(
                        f"governor rule '{rule.id}' may not set '{name}': a rule "
                        "reads the governed flow's own repositories and counts "
                        "every item its filters allow"
                    )
        return value

    def rules_as_json(self) -> List[dict]:
        """The rules as stored: only the fields the caller set."""
        return [rule.model_dump(mode="json", exclude_unset=True) for rule in self.rules]
