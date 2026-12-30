"""Per-field inheritance for notification deadlines and item switches."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

Channel = Literal["email", "mobile_push", "slack", "mattermost", "discord", "teams"]


class NotificationPolicy(BaseModel):
    """Seconds from admission, with equal offsets meaning simultaneous delivery."""

    model_config = ConfigDict(extra="forbid")
    delays: dict[Channel, Annotated[int, Field(strict=True, ge=0, le=3600)]] = Field(
        default_factory=dict
    )
    alerts: dict[str, StrictBool] = Field(default_factory=dict, max_length=64)

    @classmethod
    def resolve(cls, *levels: object) -> "NotificationPolicy":
        """Overlay only fields chosen at the more specific level."""
        result = cls()
        for level in levels:
            if isinstance(level, dict):
                choice = cls.model_validate(level)
                result.delays.update(choice.delays)
                result.alerts.update(choice.alerts)
        return result
