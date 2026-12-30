"""Public inputs and catalogue entries for opt-in management tools."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from preloop.route_fields import normalize_fields
from preloop.tools.builtin_defs import READ_NOTE_TOOL, WRITE_NOTE_TOOL


class AuditSearch(BaseModel):
    """Filter stored audit records before applying the page offset."""

    start: datetime | None = None
    end: datetime | None = None
    tool: str | None = None
    matched_rule: str | None = Field(None, min_length=1, max_length=512)
    decision: str | None = None
    caller: str | None = Field(
        default=None, description="Exact user, API key, or OAuth client ID"
    )
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=200)


class RuleOperation(BaseModel, extra="forbid"):
    """Target an exposed tool, all tools of a named server, or an exact set rule."""

    op: Literal["add", "replace", "remove", "set_default"]
    server: str | None = Field(None, min_length=1)
    tool: str | None = Field(None, min_length=1)
    tool_set: str | None = Field(
        None, min_length=1, description="Tool set slug. Use the upstream tool name."
    )
    index: int | None = Field(
        None, ge=0, description="Zero-based condition index. Add appends by default."
    )
    rule: dict[str, Any] | None = Field(
        None, description="Tool condition (expression, action) or set rule (decision)."
    )
    defaults: dict[str, Any] | None = None

    @model_validator(mode="after")
    def check_target(self) -> "RuleOperation":
        """Reject ignored fields and ambiguous targets."""
        if self.rule is not None and not self.tool_set:
            self.rule = normalize_fields(self.rule, {"approval_workflow"})
        if self.op == "set_default":
            if not self.defaults or self.model_fields_set - {"op", "defaults"}:
                raise ValueError("Provide only defaults with set_default")
        elif self.defaults is not None or not (self.tool or self.server):
            raise ValueError("Choose a tool or server")
        elif (self.rule is None) != (self.op == "remove"):
            raise ValueError("Provide a rule only for add or replace")
        elif self.tool_set:
            if not self.tool or self.index is not None:
                raise ValueError("Set rules require an exact tool and no index")
        elif self.op != "add" and self.index is None:
            raise ValueError("Select the condition index")
        return self


class Change(BaseModel, extra="forbid"):
    """Supply one policy YAML document or a sequence of rule edits."""

    yaml: str | None = Field(None, min_length=1, max_length=1000000)
    operations: list[RuleOperation] | None = Field(None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def one_source(self) -> "Change":
        """A proposal always has exactly one source."""
        if (self.yaml is None) == (self.operations is None):
            raise ValueError("Supply either yaml or operations")
        return self


MANAGEMENT_TOOLS: list[dict[str, Any]] = [
    READ_NOTE_TOOL,
    WRITE_NOTE_TOOL,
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
for name, description, schema in (
    (
        "propose_policy_change",
        "Validate and submit a diff for human review. Never applies it.",
        Change.model_json_schema(),
    ),
    (
        "simulate_policy",
        "Replay recent calls against current policy, a draft or your proposal.",
        {
            **Change.model_json_schema(),
            "properties": {
                **Change.model_json_schema()["properties"],
                "proposal_id": {"type": "string", "format": "uuid"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
        },
    ),
    (
        "get_policy_proposal",
        "Read one of your policy proposals.",
        {
            "type": "object",
            "properties": {"proposal_id": {"type": "string", "format": "uuid"}},
            "required": ["proposal_id"],
        },
    ),
    (
        "list_policy_proposals",
        "List your policy proposals.",
        {
            "type": "object",
            "properties": {
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
        },
    ),
):
    MANAGEMENT_TOOLS.append(
        {
            "name": name,
            "description": description,
            "source": "builtin",
            "default_enabled": False,
            "schema": schema,
        }
    )

MANAGEMENT_NAMES: frozenset[str] = frozenset(tool["name"] for tool in MANAGEMENT_TOOLS)
