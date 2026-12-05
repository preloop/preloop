"""Per-argument tool restrictions for one flow, through a governance override.

Covers the documented recipe in docs/guide/concepts/subject-scoped-governance.md:
allow ``create_issue`` only for one project, deny every other call.
"""

from typing import Any, Optional
from unittest.mock import patch
from uuid import uuid4

import pytest

from preloop.schemas.subject_governance import SubjectGovernanceConfig
from preloop.services.policy_evaluator import _evaluate_rule_candidates
from preloop.services.subject_governance import (
    SUBJECT_TYPE_FLOWS,
    get_scoped_tool_rules,
    sanitize_subject_governance_config,
    set_subject_governance,
)

FLOW_ID = "00000000-0000-0000-0000-000000000001"
OTHER_FLOW_ID = "00000000-0000-0000-0000-000000000002"


def _meta_with_override() -> dict[str, Any]:
    payload = SubjectGovernanceConfig(
        tool_rules={
            "create_issue": [
                {
                    "action": "allow",
                    "condition_expression": "args.project == 'example-org/app'",
                    "condition_type": "simple",
                    "description": "Only the app repository",
                },
                {
                    "action": "deny",
                    "condition_expression": None,
                    "condition_type": "simple",
                    "description": "Any other repository",
                },
            ]
        }
    )
    config = sanitize_subject_governance_config(payload.model_dump())
    return set_subject_governance(
        {}, subject_type=SUBJECT_TYPE_FLOWS, subject_id=FLOW_ID, config=config
    )


def _decide(flow_id: str, args: dict[str, Any]) -> Optional[str]:
    rules = get_scoped_tool_rules(
        _meta_with_override(),
        tool_name="create_issue",
        subject_context={"flow_id": flow_id},
    )
    with patch("preloop.services.policy_evaluator._log_policy_decision_async"):
        outcome = _evaluate_rule_candidates(
            rules=rules,
            tool_name="create_issue",
            tool_args=args,
            context={},
            account_id=uuid4(),
            user_id=None,
            execution_id=None,
        )
    return outcome.action if outcome else None


@pytest.mark.parametrize(
    ("project", "expected"),
    [("example-org/app", "allow"), ("example-org/infra", "deny")],
)
def test_flow_override_restricts_tool_by_argument(project: str, expected: str) -> None:
    assert _decide(FLOW_ID, {"project": project, "title": "t"}) == expected


def test_override_does_not_apply_to_other_flows() -> None:
    assert _decide(OTHER_FLOW_ID, {"project": "example-org/infra"}) is None
