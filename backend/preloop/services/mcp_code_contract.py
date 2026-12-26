"""Input contract for the version-one read-only MCP Code Mode endpoint."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator


class CodeExecute(BaseModel, strict=True, extra="forbid"):
    """Run an async JavaScript function with await tools.call(id, args).

    Search first. Reads are the default. Writes require a fresh UUIDv4 request_id
    and human review. In plan mode use await tools.propose(id, args) for writes
    without results. Interactive calls wait for decisions. Return a small JSON value.
    """

    source: str = Field(min_length=1, max_length=16384)
    mode: Literal["read", "interactive", "plan"] = "read"
    request_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9._:-]{1,128}$")

    @model_validator(mode="after")
    def require_write_id(self) -> "CodeExecute":
        """Only explicit write modes can use the live approval protocol."""
        if self.mode != "read" and (
            not self.request_id
            or UUID(self.request_id).version != 4
            or str(UUID(self.request_id)) != self.request_id
        ):
            raise ValueError("A canonical UUIDv4 request ID is required.")
        return self

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: str) -> str:
        """Bound UTF-8 bytes before sending code to the worker."""
        if not value.strip() or len(value.encode()) > 16384:
            raise ValueError("Provide 1 to 16384 bytes of JavaScript.")
        return value
