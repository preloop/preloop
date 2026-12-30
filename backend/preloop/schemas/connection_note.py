"""The account note that every MCP client receives when it connects."""

import re
from typing import Any

from pydantic import BaseModel, Field, field_validator

# Claude Code cuts server instructions at 4,096 characters by default, and at
# 2,048 before version 2.1.296. Staying under both means nobody writes a note
# whose end is silently dropped.
MAX_CONNECTION_NOTE_LENGTH = 2000

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class ConnectionNoteUpdate(BaseModel, extra="forbid"):
    """Replace the note. An empty one removes it."""

    note: str = Field(
        max_length=MAX_CONNECTION_NOTE_LENGTH,
        description=(
            "Plain text sent to every MCP client that connects to this account. "
            "Everyone who connects can read it. Empty removes the note."
        ),
    )

    @field_validator("note", mode="before")
    @classmethod
    def _plain_text(cls, value: Any) -> Any:
        """Trim the note, and refuse characters that are not plain text."""
        if not isinstance(value, str):
            return value
        value = value.replace("\r\n", "\n").strip()
        if _CONTROL.search(value):
            raise ValueError("Use plain text without control characters")
        return value


class ConnectionNoteResponse(BaseModel):
    """The saved note and the limit an editor should show."""

    note: str = ""
    max_length: int = MAX_CONNECTION_NOTE_LENGTH


class AgentNoteUpdate(ConnectionNoteUpdate):
    """The member's agent must explain the proposed replacement."""

    reason: str = Field(min_length=1, max_length=200)

    @field_validator("reason", mode="before")
    @classmethod
    def _reason(cls, value: Any) -> Any:
        """Use the same plain text rules as the note."""
        return cls._plain_text(value)
