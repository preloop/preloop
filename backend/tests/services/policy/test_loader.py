"""Tests for policy loader functionality."""

import json
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
import yaml
from pytest_mock import MockerFixture
from sqlalchemy.orm import Session

from preloop.services.policy.loader import (
    PolicyApplier,
    compute_policy_diff,
    export_current_policy,
    export_policy_to_json,
    export_policy_to_yaml,
    load_policy_from_string,
)
from preloop.services.policy.schema import (
    ApprovalWorkflowDefinition,
    DefaultsDefinition,
    MCPServerDefinition,
    ModelIORule,
    PolicyDocument,
    PolicyMetadata,
    PolicyVersion,
    ToolDefinition,
    UnknownToolsPolicy,
)


class TestLoadPolicyFromString:
    """Test load_policy_from_string function."""

    def test_load_valid_yaml(self):
        """Test loading valid YAML policy."""
        yaml_content = """
version: "1.0"
metadata:
  name: Test Policy
  description: A test policy
mcp_servers:
  - name: test-server
    url: http://localhost:8080
approval_workflows:
  - name: default-policy
    timeout_seconds: 300
tools:
  - name: test_tool
    source: test-server
    approval_workflow: default-policy
"""
        policy, result = load_policy_from_string(yaml_content, format="yaml")

        assert result.is_valid is True
        assert len(result.errors) == 0
        assert policy is not None
        assert policy.metadata.name == "Test Policy"
        assert len(policy.mcp_servers) == 1
        assert len(policy.approval_workflows) == 1
        assert len(policy.tools) == 1

    def test_load_model_io_yaml(self):
        """YAML model_io targets round-trip through the loader."""
        yaml_content = """
version: "1.0"
metadata:
  name: Content Policy
approval_workflows:
  - name: high-risk
    timeout_seconds: 300
model_io:
  - id: deny-pii
    target: model.request
    detectors:
      pii:
        types: [email]
    conditions:
      - expression: "pii.found == true"
        action: deny
"""
        policy, result = load_policy_from_string(yaml_content, format="yaml")
        assert result.is_valid is True
        assert policy is not None
        assert policy.model_io is not None
        assert policy.model_io[0].id == "deny-pii"
        assert policy.model_io[0].target == "model.request"

    def test_load_valid_json(self):
        """Test loading valid JSON policy."""
        json_content = json.dumps(
            {
                "version": "1.0",
                "metadata": {
                    "name": "JSON Policy",
                },
                "tools": [
                    {
                        "name": "builtin_tool",
                        "source": "builtin",
                    },
                ],
            }
        )
        policy, result = load_policy_from_string(json_content, format="json")

        assert result.is_valid is True
        assert policy is not None
        assert policy.metadata.name == "JSON Policy"

    def test_load_invalid_yaml_syntax(self):
        """Test loading YAML with syntax errors."""
        invalid_yaml = """
version: "1.0"
metadata:
  name: Test
  invalid: [unclosed bracket
"""
        policy, result = load_policy_from_string(invalid_yaml, format="yaml")

        assert result.is_valid is False
        assert policy is None
        assert len(result.errors) > 0
        assert "yaml" in result.errors[0].message.lower()

    def test_load_invalid_json_syntax(self):
        """Test loading JSON with syntax errors."""
        invalid_json = '{"version": "1.0", "metadata": {"name": }'
        policy, result = load_policy_from_string(invalid_json, format="json")

        assert result.is_valid is False
        assert policy is None
        assert len(result.errors) > 0
        assert "json" in result.errors[0].message.lower()

    def test_load_empty_content(self):
        """Test loading empty content."""
        policy, result = load_policy_from_string("", format="yaml")

        assert result.is_valid is False
        assert policy is None
        assert len(result.errors) > 0

    def test_load_missing_required_fields(self):
        """Test loading policy missing required fields."""
        yaml_content = """
version: "1.0"
# Missing metadata
"""
        policy, result = load_policy_from_string(yaml_content, format="yaml")

        assert result.is_valid is False
        assert policy is None
        assert len(result.errors) > 0
        assert "metadata" in result.errors[0].path.lower()

    def test_load_with_warnings(self):
        """Test loading policy that generates warnings."""
        yaml_content = """
version: "1.0"
metadata:
  name: Test Policy
tools:
  - name: test_tool
    source: builtin
    conditions:
      - expression: "args.amount > 100"
        action: require_approval
    # No approval_workflow set - should generate warning
"""
        policy, result = load_policy_from_string(yaml_content, format="yaml")

        assert result.is_valid is True
        assert policy is not None
        assert len(result.warnings) > 0
        assert "account default workflow" in result.warnings[0]


class TestExportPolicy:
    """Test policy export functions."""

    @pytest.fixture
    def sample_policy(self):
        """Create a sample policy for testing."""
        return PolicyDocument(
            version=PolicyVersion.V1_0,
            metadata=PolicyMetadata(
                name="Test Policy",
                description="For testing exports",
            ),
            mcp_servers=[
                MCPServerDefinition(
                    name="test-server",
                    url="http://localhost:8080",
                ),
            ],
            approval_workflows=[
                ApprovalWorkflowDefinition(
                    name="test-policy",
                    timeout_seconds=300,
                ),
            ],
            tools=[
                ToolDefinition(
                    name="test_tool",
                    source="test-server",
                    approval_workflow="test-policy",
                ),
            ],
        )

    def test_export_to_yaml(self, sample_policy):
        """Test exporting policy to YAML."""
        yaml_output = export_policy_to_yaml(sample_policy)

        assert isinstance(yaml_output, str)
        assert "version:" in yaml_output
        assert "metadata:" in yaml_output
        assert "Test Policy" in yaml_output

        # Should be parseable back
        parsed = yaml.safe_load(yaml_output)
        assert parsed["metadata"]["name"] == "Test Policy"

    def test_export_to_json(self, sample_policy):
        """Test exporting policy to JSON."""
        json_output = export_policy_to_json(sample_policy)

        assert isinstance(json_output, str)
        assert '"version"' in json_output
        assert '"metadata"' in json_output
        assert "Test Policy" in json_output

        # Should be parseable back
        parsed = json.loads(json_output)
        assert parsed["metadata"]["name"] == "Test Policy"

    def test_roundtrip_yaml(self, sample_policy):
        """Test YAML export and reimport produces equivalent policy."""
        yaml_output = export_policy_to_yaml(sample_policy)
        reimported, result = load_policy_from_string(yaml_output, format="yaml")

        assert result.is_valid is True
        assert reimported is not None
        assert reimported.metadata.name == sample_policy.metadata.name
        assert len(reimported.mcp_servers) == len(sample_policy.mcp_servers)
        assert len(reimported.approval_workflows) == len(
            sample_policy.approval_workflows
        )
        assert len(reimported.tools) == len(sample_policy.tools)


class TestComputePolicyDiff:
    """Test policy diff computation."""

    @pytest.fixture
    def base_policy(self):
        """Create base policy for diff testing."""
        return PolicyDocument(
            metadata=PolicyMetadata(name="Base Policy"),
            mcp_servers=[
                MCPServerDefinition(name="server1", url="http://a.com"),
            ],
            approval_workflows=[
                ApprovalWorkflowDefinition(name="policy1", timeout_seconds=300),
            ],
            tools=[
                ToolDefinition(
                    name="tool1", source="server1", approval_workflow="policy1"
                ),
            ],
        )

    def test_no_changes(self, base_policy):
        """Test diff with identical policies."""
        diff = compute_policy_diff(base_policy, base_policy)

        assert diff.has_changes is False
        assert len(diff.changes) == 0
        assert diff.summary == "No changes"

    def test_added_server(self, base_policy):
        """Test diff with added MCP server."""
        modified = PolicyDocument(
            metadata=base_policy.metadata,
            mcp_servers=[
                MCPServerDefinition(name="server1", url="http://a.com"),
                MCPServerDefinition(name="server2", url="http://b.com"),
            ],
            approval_workflows=base_policy.approval_workflows,
            tools=base_policy.tools,
        )
        diff = compute_policy_diff(base_policy, modified)

        assert diff.has_changes is True
        assert any(c.operation == "add" and "server2" in c.path for c in diff.changes)
        assert "addition" in diff.summary.lower()

    def test_empty_server_section_preserves_existing(self, base_policy):
        """Importing an empty server section does not delete current servers."""
        modified = PolicyDocument(
            metadata=base_policy.metadata,
            mcp_servers=[],
            approval_workflows=base_policy.approval_workflows,
            tools=[
                ToolDefinition(name="tool1", source="builtin"),
            ],
        )
        diff = compute_policy_diff(base_policy, modified)

        assert not any(c.path.startswith("$.mcp_servers") for c in diff.changes)

    def test_modified_policy(self, base_policy):
        """Test diff with modified approval workflow."""
        modified = PolicyDocument(
            metadata=base_policy.metadata,
            mcp_servers=base_policy.mcp_servers,
            approval_workflows=[
                ApprovalWorkflowDefinition(
                    name="policy1", timeout_seconds=600
                ),  # Changed
            ],
            tools=base_policy.tools,
        )
        diff = compute_policy_diff(base_policy, modified)

        assert diff.has_changes is True
        assert any(
            c.operation == "modify" and "policy1" in c.path for c in diff.changes
        )
        assert "modification" in diff.summary.lower()

    def test_metadata_change(self, base_policy):
        """Test diff with metadata changes."""
        modified = PolicyDocument(
            metadata=PolicyMetadata(name="Modified Policy"),
            mcp_servers=base_policy.mcp_servers,
            approval_workflows=base_policy.approval_workflows,
            tools=base_policy.tools,
        )
        diff = compute_policy_diff(base_policy, modified)

        assert diff.has_changes is True
        assert any("metadata" in c.path for c in diff.changes)


class TestPolicyApplierDefaults:
    """Regression tests for restrictive default validation."""

    def test_restrictive_defaults_return_validation_error_without_exception(
        self, db_session, test_user
    ):
        """Unsupported defaults should fail cleanly without BaseModel errors."""
        applier = PolicyApplier(db_session, account_id=str(test_user.account_id))
        defaults = DefaultsDefinition.model_construct(
            unknown_tools=UnknownToolsPolicy.REQUIRE_APPROVAL,
            require_approval_for_new_tools=True,
            default_approval_workflow="missing-review",
        )

        assert applier._apply_defaults(defaults, dry_run=True) is False
        # protects=approve-once requires a resolvable workflow;
        # fails_when=missing workflow accepted; no_claim=dry-run validation.
        assert any(
            "default_approval_workflow" in error for error in applier._result.errors
        )
        assert "BaseModel.__init__" not in applier._result.errors[0]


class TestModelIOConditionUpgrade:
    """YAML model_io CEL expressions left as 'simple' are upgraded on apply."""

    @staticmethod
    def _applier() -> PolicyApplier:
        """Build an applier whose DB is unused by ``_apply_model_io``."""
        return PolicyApplier(
            cast(Session, MagicMock()),
            account_id="00000000-0000-4000-8000-000000000001",
        )

    def _rule(self, expression: str, condition_type: str = "simple") -> ModelIORule:
        return ModelIORule.model_validate(
            {
                "id": "deny-pii",
                "target": "model.request",
                "conditions": [
                    {
                        "expression": expression,
                        "action": "deny",
                        "condition_type": condition_type,
                    }
                ],
            }
        )

    def test_apply_model_io_upgrades_cel_shaped_conditions(
        self, mocker: MockerFixture
    ) -> None:
        """CEL syntax, including forms only the parser rejects, becomes CEL."""
        applier = self._applier()
        rules = [
            self._rule("'credit_card' in pii.types_found"),
            self._rule("(pii.found == true)"),
            self._rule("pii.found"),
            self._rule("pii.found == true"),
        ]
        replace = mocker.patch(
            "preloop.services.model_content_policy.replace_model_io_rules",
            return_value=rules,
        )

        applier._apply_model_io(rules, dry_run=False)

        applied = replace.call_args.args[2]
        assert [rule.conditions[0].condition_type for rule in applied] == [
            "cel",
            "cel",
            "cel",
            "simple",
        ]

    def test_apply_model_io_keeps_an_explicit_cel_type(
        self, mocker: MockerFixture
    ) -> None:
        applier = self._applier()
        rules = [self._rule("pii.found == true", condition_type="cel")]
        replace = mocker.patch(
            "preloop.services.model_content_policy.replace_model_io_rules",
            return_value=rules,
        )

        applier._apply_model_io(rules, dry_run=False)

        applied = replace.call_args.args[2]
        assert applied[0].conditions[0].condition_type == "cel"


class TestPolicyApplierAccountReferences:
    """Cross-references resolve against objects already in the account (#1134)."""

    @pytest.fixture
    def existing_objects(self, db_session, test_user):
        from preloop.models import models

        server = models.MCPServer(
            name="my-server",
            url="http://localhost:8080/mcp",
            transport="http-streaming",
            auth_type="none",
            account_id=test_user.account_id,
            status="active",
        )
        workflow = models.ApprovalWorkflow(
            account_id=test_user.account_id, name="my-workflow"
        )
        db_session.add_all([server, workflow])
        db_session.flush()
        return server, workflow

    @staticmethod
    def _yaml(source: str, workflow: str) -> str:
        return f"""
version: "1.0"
metadata:
  name: "refs"
tools:
  - name: "do_thing"
    source: "{source}"
    approval_workflow: "{workflow}"
"""

    def test_existing_server_and_workflow_validate_and_apply(
        self, db_session, test_user, existing_objects
    ):
        policy, result = load_policy_from_string(self._yaml("my-server", "my-workflow"))
        assert result.is_valid, result.errors
        applier = PolicyApplier(db_session, account_id=str(test_user.account_id))
        applied = applier.apply(policy, dry_run=True)
        assert applied.errors == []
        assert applied.success is True

    @pytest.mark.parametrize(
        ("setting", "expected"), [("", 25), ("blocking_wait_seconds: 45", 45)]
    )
    def test_import_preserves_omitted_blocking_limit(
        self,
        db_session: Session,
        existing_objects: tuple,
        test_user: Any,
        setting: str,
        expected: int,
    ) -> None:
        """Only explicit blocking limits overwrite a stored workflow setting."""
        _, workflow = existing_objects
        workflow.approver_user_ids = [str(test_user.id)]
        workflow.blocking_wait_seconds = 25
        db_session.flush()
        policy, result = load_policy_from_string(
            f'\nversion: "1.0"\nmetadata: {{name: test}}\napproval_workflows:\n'
            f"  - name: my-workflow\n    {setting}\n"
        )
        assert result.is_valid
        applied = PolicyApplier(db_session, account_id=str(workflow.account_id)).apply(
            policy
        )
        assert not applied.errors
        db_session.refresh(workflow)
        assert workflow.blocking_wait_seconds == expected

    @pytest.mark.parametrize(
        ("name", "setting", "expected"),
        [
            ("my-workflow", "", False),
            ("my-workflow", "close_on_decline: true", True),
            ("new-workflow", "", True),
            ("new-workflow", "close_on_decline: false", False),
        ],
    )
    def test_workflow_decline_rule_import_and_export(
        self,
        db_session: Session,
        test_user: Any,
        existing_objects: tuple,
        name: str,
        setting: str,
        expected: bool,
    ) -> None:
        """Import old and new policies, then read the persisted rule through export."""
        from preloop.models.crud import crud_approval_workflow

        _, legacy = existing_objects
        legacy.workflow_config = {}
        db_session.flush()
        policy, result = load_policy_from_string(
            'version: "1.0"\nmetadata: {name: test}\napproval_workflows:\n'
            f"  - name: {name}\n    {setting}\n"
        )
        assert result.is_valid and policy is not None
        account = str(test_user.account_id)
        applied = PolicyApplier(db_session, account, actor_id=test_user.id).apply(
            policy
        )
        assert applied.success, applied.errors
        stored = crud_approval_workflow.get_by_name(db_session, account, name)
        assert stored is not None and stored.close_on_decline is expected
        exported = export_current_policy(db_session, account, include_mcp_servers=False)
        document = yaml.safe_load(export_policy_to_yaml(exported))
        rule = next(
            row for row in document["approval_workflows"] if row["name"] == name
        )
        assert rule["close_on_decline"] is expected

    @pytest.mark.parametrize(("stored", "expected"), [(5, 30), (604800, 86400)])
    def test_legacy_out_of_range_timeout_round_trips(
        self,
        db_session: Session,
        test_user: Any,
        existing_objects: tuple,
        stored: int,
        expected: int,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Export clamps a legacy timeout so export -> validate -> apply works."""
        _, workflow = existing_objects
        workflow.approver_user_ids = [str(test_user.id)]
        workflow.timeout_seconds = stored
        db_session.flush()
        account = str(test_user.account_id)

        exported = export_current_policy(db_session, account, include_mcp_servers=False)
        assert any("outside" in rec.getMessage() for rec in caplog.records)
        text = export_policy_to_yaml(exported, include_mcp_servers=False)
        policy, result = load_policy_from_string(text)
        assert result.is_valid, result.errors
        assert policy is not None
        rule = next(w for w in policy.approval_workflows if w.name == "my-workflow")
        assert rule.timeout_seconds == expected
        db_session.refresh(workflow)
        assert workflow.timeout_seconds == stored

        applied = PolicyApplier(db_session, account, actor_id=test_user.id).apply(
            policy
        )
        assert applied.success, applied.errors
        db_session.refresh(workflow)
        assert workflow.timeout_seconds == expected

    def test_existing_workflow_only(self, db_session, test_user, existing_objects):
        policy, result = load_policy_from_string(self._yaml("builtin", "my-workflow"))
        assert result.is_valid, result.errors
        applier = PolicyApplier(db_session, account_id=str(test_user.account_id))
        assert applier.apply(policy, dry_run=True).success is True

    def test_missing_server_fails_with_available_names(
        self, db_session, test_user, existing_objects
    ):
        policy, result = load_policy_from_string(
            self._yaml("missing-server", "my-workflow")
        )
        assert result.is_valid, result.errors
        applier = PolicyApplier(db_session, account_id=str(test_user.account_id))
        applied = applier.apply(policy, dry_run=True)
        assert applied.success is False
        assert any(
            "missing-server" in e and "my-server" in e for e in applied.errors
        ), applied.errors

    def test_missing_server_skipped_when_requested(
        self, db_session, test_user, existing_objects
    ):
        policy, _ = load_policy_from_string(self._yaml("missing-server", "my-workflow"))
        applier = PolicyApplier(db_session, account_id=str(test_user.account_id))
        applied = applier.apply(policy, dry_run=True, skip_missing_servers=True)
        assert applied.success is True
        assert applied.tools_skipped == 1
        assert any("missing-server" in w for w in applied.warnings)

    def test_missing_workflow_fails_with_available_names(
        self, db_session, test_user, existing_objects
    ):
        policy, _ = load_policy_from_string(self._yaml("my-server", "nope"))
        applier = PolicyApplier(db_session, account_id=str(test_user.account_id))
        applied = applier.apply(policy, dry_run=True, skip_missing_servers=True)
        assert applied.success is False
        assert any("nope" in e and "my-workflow" in e for e in applied.errors)

    def test_missing_escalation_workflow_fails(self, db_session, test_user):
        policy, result = load_policy_from_string(
            """
version: "1.0"
metadata:
  name: "esc"
approval_workflows:
  - name: "ai"
    approval_type: "ai_driven"
    ai_model: "claude-sonnet-4-20250514"
    ai_guidelines: "Review"
    escalation_workflow: "absent"
"""
        )
        assert result.is_valid, result.errors
        applier = PolicyApplier(db_session, account_id=str(test_user.account_id))
        applied = applier.apply(policy, dry_run=True)
        assert applied.success is False
        assert any("absent" in e for e in applied.errors)

    def test_resolves_workflows_beyond_first_page(self, db_session, test_user):
        from preloop.models import models

        db_session.add_all(
            models.ApprovalWorkflow(account_id=test_user.account_id, name=f"wf-{i:03d}")
            for i in range(105)
        )
        db_session.flush()
        policy, _ = load_policy_from_string(self._yaml("builtin", "wf-104"))
        applier = PolicyApplier(db_session, account_id=str(test_user.account_id))
        applied = applier.apply(policy, dry_run=True)
        assert applied.errors == []
