"""Public inputs and catalogue entries for opt-in administrative reads."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class AuditSearch(BaseModel):
    """Filter stored audit records before applying the page offset."""

    start: datetime | None = None
    end: datetime | None = None
    tool: str | None = None
    decision: str | None = None
    caller: str | None = Field(
        default=None, description="Exact user, API key, or OAuth client ID"
    )
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=200)


MANAGEMENT_TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_audit_log",
        "description": "Read a filtered page of the account audit log.",
        "source": "builtin",
        "default_enabled": False,
        "schema": {
            "type": "object",
            "properties": {"filters": AuditSearch.model_json_schema()},
            "required": ["filters"],
        },
    },
    {
        "name": "export_policy",
        "description": "Read the account's current policy as YAML with credentials redacted.",
        "source": "builtin",
        "default_enabled": False,
        "schema": {"type": "object", "properties": {}},
    },
]
MANAGEMENT_NAMES: frozenset[str] = frozenset(tool["name"] for tool in MANAGEMENT_TOOLS)
