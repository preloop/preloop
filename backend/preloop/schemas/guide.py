"""Request and response bodies for ``/api/v1/guide/me``."""

from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

GuideIntent = Literal["govern", "flows", "explore"]

#: A Next steps step id, as the console's catalogue defines them.
STEP_ID = r"^[a-z0-9-]{1,64}$"

#: Most skipped steps one user can store; the catalogue has 15.
MAX_SKIPPED_STEPS = 32

StepId = Annotated[str, StringConstraints(pattern=STEP_ID)]
Fingerprint = Annotated[str, StringConstraints(max_length=128)]


class GuidePreferenceResponse(BaseModel):
    """The caller's guide state, with defaults when nothing is stored."""

    intent: Optional[GuideIntent]
    welcome_dismissed: bool
    next_steps_hidden: bool
    #: Step id to the fingerprint the step had when it was skipped.
    skipped_steps: dict[str, str]
    legacy_migrated: bool
    #: The account's Delivery Report is on; ``None`` without ``view_flows``.
    delivery_report_enabled: Optional[bool]


class GuidePreferenceUpdate(BaseModel):
    """A partial update. Only the keys sent are applied."""

    model_config = ConfigDict(extra="forbid")

    intent: Optional[GuideIntent] = None
    welcome_dismissed: Optional[bool] = None
    next_steps_hidden: Optional[bool] = None
    #: Replaces the whole map.
    skipped_steps: Optional[dict[StepId, Fingerprint]] = Field(
        default=None, max_length=MAX_SKIPPED_STEPS
    )
    legacy_migrated: Optional[bool] = None
