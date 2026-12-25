"""Closed value sets for the account hierarchy, sharing, tag and rule tables.

Each set is enforced by a CHECK constraint built with ``in_list_check``. The
Alembic revisions that create those constraints spell the same lists out
literally, because a revision must not change when this module does.
"""

from __future__ import annotations

GRANT_SUBJECT_TYPES = ("user", "team")
GRANT_ACCESS_LEVELS = ("read", "operate", "admin")
GRANT_TARGET_MODES = ("all", "selected")

# The resource kinds a ``resource_share`` can carry.
SHARE_RESOURCE_TYPES = (
    "ai_model",
    "mcp_server",
    "managed_agent",
    "flow",
    "runner_pool",
    "policy_baseline",
)
# The closed set for ``resource_tag.resource_type`` and
# ``access_rule.resource_type``. Wider than the shareable kinds: rules gate
# ``tool:call`` and ``runner:accept`` on MCP tools and runners, which are never
# shared on their own, and account tags (``customer:<x>``) select subaccounts.
# Closed so that a typo in a ``forbid`` rule fails instead of matching nothing.
TAGGABLE_RESOURCE_TYPES = (
    *SHARE_RESOURCE_TYPES,
    "account",
    "mcp_tool",
    "runner",
    "policy",
    "tracker",
    "api_key",
)
SHARE_TARGET_MODES = ("all", "selected", "rule")

TAG_KEY_PATTERN = "^[a-z0-9._/-]{1,63}$"
TAG_VALUE_MAX_LENGTH = 128
TAG_GOVERNED_BY = ("owner", "parent")

RULE_EFFECTS = ("permit", "forbid")
RULE_ACTIONS = (
    "model:invoke",
    "tool:call",
    "flow:run",
    "runner:accept",
    "resource:view",
    "resource:share",
)
RULE_SCOPES = ("self", "subaccounts", "self_and_subaccounts")

# Budget policies need no table: ``budget_policies.subject_type`` is a free
# string. Plugins reserve these values. The hierarchy stores the first two
# under the parent account's ``account_id``; a ``team`` policy is stored under
# the team's own account with ``subject_id`` the team. Core neither writes nor
# enforces them: ``crud.budget_configuration.validate_budget_subject`` refuses
# all three, and the plugin that owns a subject validates it, serves its
# endpoints and enforces it through account hook H5.
BUDGET_SUBJECT_SUBACCOUNT = "subaccount"
BUDGET_SUBJECT_SUBACCOUNTS_TOTAL = "subaccounts_total"
BUDGET_SUBJECT_TEAM = "team"

# Alert-only budgets on the API-equivalent estimate have subject types of their
# own, for policies and for rollup rows. Whatever reads metered budgets selects
# ``user`` or ``team`` and so never sees an estimate: the two are different
# numbers, and only a metered budget may refuse a call. The API shows the plain
# subject next to ``basis``. ``team_estimate`` has no rollup of its own: it is
# the sum over the team's current members.
BUDGET_SUBJECT_USER_ESTIMATE = "user_estimate"
BUDGET_SUBJECT_TEAM_ESTIMATE = "team_estimate"
ESTIMATE_BUDGET_SUBJECTS = {
    "user": BUDGET_SUBJECT_USER_ESTIMATE,
    BUDGET_SUBJECT_TEAM: BUDGET_SUBJECT_TEAM_ESTIMATE,
}
BUDGET_BASIS_METERED = "metered"
BUDGET_BASIS_ESTIMATE = "api_equivalent_estimate"

RESERVED_BUDGET_SUBJECTS = (
    BUDGET_SUBJECT_SUBACCOUNT,
    BUDGET_SUBJECT_SUBACCOUNTS_TOTAL,
    BUDGET_SUBJECT_TEAM,
)


def in_list_check(column: str, values: tuple[str, ...]) -> str:
    """SQL for ``column IN (...)`` over a closed value set."""
    quoted = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({quoted})"
