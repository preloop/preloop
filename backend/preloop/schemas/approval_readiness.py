"""Read-only approval routing facts, without delivery secrets."""

from pydantic import BaseModel, Field

from preloop.route_fields import RouteFields


class ApprovalReadiness(RouteFields):
    """Configured human route, independent of enforcement or notification delivery."""

    enforced: bool = True
    claude_code_prompts: bool = Field(
        default=True,
        description=(
            "Whether prompts Claude Code raises itself are asked in Preloop. "
            "Only an off setting on the agent itself switches them off."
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
