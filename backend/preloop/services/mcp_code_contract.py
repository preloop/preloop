"""Input contract for the version-one read-only MCP Code Mode endpoint."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class CodeExecute(BaseModel, strict=True, extra="forbid"):
    """Run one read-only async JavaScript function. Use await tools.call(id, args).

    Look up IDs and schemas with search first. Return a small JSON result.
    """

    source: str = Field(min_length=1, max_length=16384)
    mode: Literal["read"] = "read"
    request_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9._:-]{1,128}$")

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: str) -> str:
        """Bound UTF-8 bytes before sending code to the worker."""
        if not value.strip() or len(value.encode()) > 16384:
            raise ValueError("Provide 1 to 16384 bytes of JavaScript.")
        return value
