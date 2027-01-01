"""Exact exceptions survive old and new storage and policy transports."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from preloop.services.policy.loader import (
    export_policy_to_yaml,
    load_policy_from_string,
)
from preloop.services.policy.schema import PolicyDocument, SensitiveDataScope
from preloop.services.proposal_effect import tool_effect
from preloop.services.sensitive_data.policy_store import (
    parse_sensitive_data_config,
    serialize_sensitive_data_config,
)
from preloop.services.sensitive_data.reference import reference_rule_for
from preloop.services.sensitive_data.storage import StorageScope, redact_rules_for
from preloop.services.sensitive_data.tool_policy import applicable_rules
from pydantic import BaseModel, Field, ValidationError


class LegacyScope(BaseModel):
    """The three fields accepted by the previous reader."""

    agents: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    servers: list[str] = Field(default_factory=list)


EXCEPT: dict[str, Any] = {
    "exclude_tools": [{"server": "mail", "tool": "send-email"}],
    "exclude_servers": ["archive"],
}


@pytest.mark.parametrize("scope", [{"tools": ["lookup"]}, EXCEPT])
def test_storage_and_yaml(scope: dict[str, Any]) -> None:
    """Check both directions and the projection understood by older readers."""
    raw = {
        "rules": [
            {
                "id": "hide",
                "action": "redact",
                "on": ["tool.args", "tool.result"],
                "scope": scope,
            }
        ]
    }
    config = parse_sensitive_data_config(raw, strict=True)
    assert serialize_sensitive_data_config(config) == raw
    policy = PolicyDocument(metadata={"name": "Sample"}, sensitive_data=config)
    encoded = export_policy_to_yaml(policy)
    loaded, validation = load_policy_from_string(encoded)
    assert validation.is_valid and loaded and loaded.sensitive_data
    assert serialize_sensitive_data_config(loaded.sensitive_data) == raw
    if scope != EXCEPT:
        assert "exclude_" not in encoded
    for document in (
        serialize_sensitive_data_config(config),
        yaml.safe_load(encoded)["sensitive_data"],
    ):
        old = LegacyScope.model_validate(document["rules"][0]["scope"])
        assert old.tools == scope.get("tools", [])
        assert old.servers == [] and old.agents == []


@pytest.mark.parametrize("target", ["tool.args", "tool.result"])
@pytest.mark.parametrize(
    ("server", "tool", "protected"),
    [
        ("mail", "send-email", False),
        ("other", "send-email", True),
        ("mail", "new-tool", True),
        ("archive", "lookup", False),
        (None, "send-email", True),
    ],
)
def test_paths(server: str | None, tool: str, protected: bool, target: str) -> None:
    """Exempt only the exact route even after discovery of another namesake."""
    config = parse_sensitive_data_config(
        {
            "rules": [
                {"id": "mask", "action": "redact", "on": [target], "scope": EXCEPT}
            ],
            "reference_only": [{"id": "minimal", "scope": EXCEPT}],
        },
        strict=True,
    )
    args: dict[str, Any] = dict(
        tool_name=tool, server_name=server, managed_agent_id=None
    )
    assert bool(applicable_rules(config, target, **args)) == protected
    assert (
        bool(redact_rules_for(config, StorageScope(target=target, **args))) == protected
    )
    assert bool(reference_rule_for(config, **args)) == protected


def test_precedence() -> None:
    """Bare or misspelled exception keys must not silently broaden access."""
    selector = SensitiveDataScope(tools=["send-email"], servers=["mail"], **EXCEPT)
    assert not selector.matches(tool_name="send-email", server_name="mail")
    with pytest.raises(ValidationError):
        SensitiveDataScope.model_validate({"exclude_tools": ["send-email"]})


def test_conditional_effect() -> None:
    """Describe only the verified branch and fallback, even without replay."""
    tool: dict[str, Any] = dict(
        name="write", source="analytics", approval_workflow="Review"
    )
    live = PolicyDocument(metadata={"name": "Sample"}, tools=[tool])
    tool["conditions"] = [
        dict(expression="args.count > 2", action="allow", description="Batch"),
        dict(expression="true", action="require_approval"),
    ]
    patch = PolicyDocument(metadata={"name": "Sample"}, tools=[tool])
    effect = tool_effect(live, patch)
    assert effect["risk"] == "loosens"
    branch = effect["branches"][0]
    assert branch["otherwise"].startswith("Ask Review")
    assert branch["description"] == "Batch"
    assert branch["condition"] == "args.count > 2"


@pytest.mark.parametrize("target", ["tool.args", "tool.result"])
def test_live_storage_and_backfill(target: str) -> None:
    """Verify redaction itself and placeholder revisions across scope edits."""
    from types import SimpleNamespace

    from preloop.services.sensitive_data.placeholders import _revision
    from preloop.services.sensitive_data.stored_rows import apply_rules_to_value
    from preloop.services.sensitive_data.tool_policy import (
        compile_model_io_rules,
        evaluate_tool_target,
    )

    config = parse_sensitive_data_config(
        {
            "rules": [
                {
                    "id": "mail",
                    "on": [target, "model.request"],
                    "types": ["email"],
                    "action": "redact",
                    "redact_upstream": True,
                    "scope": EXCEPT,
                }
            ]
        },
        strict=True,
    )
    assert compile_model_io_rules(config)
    caller = SimpleNamespace(managed_agent_id=None)
    original = config.model_copy(deep=True)
    original.rules[0].scope = SensitiveDataScope()
    payload = {"to": "jane@example.com"}
    for server, protected in [("mail", False), ("shared", True), ("archive", False)]:
        args: dict[str, Any] = dict(
            target=target,
            tool_name="send-email",
            server_name=server,
            managed_agent_id=None,
        )
        result = evaluate_tool_target(
            config=config, detector_config=None, payload=payload, record=False, **args
        )
        assert bool(result.upstream_redaction_types(config)) == protected
        stored = apply_rules_to_value(
            "sample", payload, config=config, scope=StorageScope(**args)
        )
        assert stored.changed == protected
        if not protected:
            assert _revision(config, caller, server, "send-email", target) != _revision(
                original, caller, server, "send-email", target
            )


def test_inventory_warnings() -> None:
    """Validate unknown tools and servers even for reference entries."""
    from preloop.services.sensitive_data import restore_warnings as warnings

    config = parse_sensitive_data_config(
        {"reference_only": [{"id": "minimal", "scope": EXCEPT}]}, strict=True
    )
    with patch.object(
        warnings.crud_mcp_server, "get_active_visible_by_account", return_value=[]
    ):
        messages = warnings.restore_warnings(MagicMock(), "sample", config)
    assert any("archive" in m for m in messages)
    assert any("send-email" in m for m in messages)
    with pytest.raises(ValidationError):
        SensitiveDataScope.model_validate({"exclude_tool": ["send-email"]})


def test_condition_words() -> None:
    """Explain a complete supported predicate without guessing about extra clauses."""
    from preloop.services.proposal_effect import condition_words

    expression = (
        r'args.command.matches("^\\s*(call\\s+)?switch-project\\b")'
        ' && (args.command.contains("one") || args.command.contains("two"))'
    )
    words = condition_words(expression)
    assert "switch-project" in words and "2 listed strings" in words
    assert condition_words(expression + " || true") == "when the condition matches"


def test_queued_review_and_chat() -> None:
    """An older queue item has a frozen patch but no structured condition."""
    from datetime import UTC, datetime

    from preloop.services.policy_proposal_delivery import content
    from preloop.services.policy_proposals import display

    row = MagicMock(
        created_at=datetime.now(UTC), expires_at=datetime.now(UTC), delivery={}
    )
    row.patch = {
        "metadata": {"name": "Example"},
        "tools": [
            {
                "name": "write",
                "source": "analytics",
                "conditions": [
                    {
                        "action": "allow",
                        "expression": "args.value > 2",
                        "description": "Example note",
                    },
                    {
                        "action": "require_approval",
                        "expression": "true",
                        "approval_workflow": "Review",
                    },
                ],
            }
        ],
    }
    row.review = {
        "tool_revision": "sample",
        "summary": {"added": 1, "removed": 0, "changed": 0, "loosens": False},
        "effect": {
            "caller": "All callers",
            "risk": "unknown",
            "groups": [
                {
                    "server": "analytics",
                    "tools": ["write"],
                    "before": "Ask Review",
                    "after": "Depends on arguments",
                }
            ],
        },
        "simulation": {"days": 7, "sampled": 2, "compared": 1, "changed": 1},
    }
    review = display(row)
    assert review["effect"]["branches"][0]["other_route"] == "Review"
    assert review["summary"]["loosens"]
    assert "branches" not in row.review["effect"]
    row.review["simulation"]["changes"] = [
        {"before": "require_approval", "after": "allow"}
    ]
    title, body, _ = content(row, "proposed", None)
    assert "May loosen" in title and "without approval" in body
    assert "Ask → Allow" in body
    assert "1 skipped" in body and "Other calls" in body
    assert "args.value" not in body and "Example note" not in body
