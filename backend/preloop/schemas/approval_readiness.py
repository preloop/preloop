"""Read-only approval routing facts, without delivery secrets."""

from typing import Literal

from pydantic import BaseModel, Field

from preloop.route_fields import RouteFields
from preloop.schemas.subject_governance import ClaudeCodePrompts


class ApprovalReadiness(RouteFields):
    """Configured human route, independent of enforcement or notification delivery."""

    enforced: bool = True
    claude_code_prompts: ClaudeCodePrompts | None = Field(
        default=None,
        description=(
            "How prompts Claude Code raises itself are answered: ask (a person "
            "in Preloop), rules (allow rules and AI review first, then a "
            "person), auto (approved at once), or terminal. Independent of "
            "enforced. Null where "
            "it is not evaluated, as for one request."
        ),
    )
    claude_code_prompts_source: Literal["agent", "account", "default"] | None = Field(
        default=None,
        description=(
            "What decides claude_code_prompts: the agent's own setting, the "
            "account default, or nothing set."
        ),
    )
    workflow_name: str | None = None
    workflow_id: str | None = None
    recipients: list[str] = Field(default_factory=list)
    deciders: list[str] = Field(default_factory=list)
    destinations: list[str] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)
    issue_codes: list[str] = Field(default_factory=list)

    timeout_seconds: int | None = None
    ai_fallback: str | None = None
    external: bool = False
    human_items: "HumanItemsSettings" = Field(
        default_factory=lambda: HumanItemsSettings(),
        description=(
            "The account's human items switches, read by the CLI at onboarding "
            "to decide whether to install the ask_user bridge."
        ),
    )

    def report(self, code: str, message: str) -> None:
        """Keep stable identifiers in the same order as display messages."""
        self.issue_codes.append(code)
        self.issues.append(message)


class HumanItemsSettings(BaseModel):
    """Human items ("Needs you") switches from ``Account.meta_data``."""

    enabled: bool = False
    terminal_answers: bool = True
    auto_defaults: bool = True


ApprovalReadiness.model_rebuild()
