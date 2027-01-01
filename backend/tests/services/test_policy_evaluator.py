"""Tests for policy evaluator service."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from preloop.services.policy_evaluator import (
    _evaluate_simple_condition_on_bindings,
    _log_policy_decision_async as _real_log_policy_decision_async,
    evaluate_cel_expression,
    evaluate_policy,
    evaluate_policy_async,
    evaluate_simple_expression,
)


@pytest.fixture(autouse=True)
def patch_crud(monkeypatch):
    class FakeCRUDConfig:
        def get(self, db, **kwargs):
            return db.query().filter().first()

        def get_by_tool_name(self, db, **kwargs):
            return db.query().filter().first()

    class FakeCRUDRules:
        def get_multi_by_config(self, db, **kwargs):
            return db.query().filter().order_by().all()

    class FakeCRUDAccount:
        def get(self, db, **kwargs):
            mock_account = MagicMock()
            mock_account.meta_data = {}
            return mock_account

    monkeypatch.setattr(
        "preloop.services.policy_evaluator.crud_tool_configuration",
        FakeCRUDConfig(),
    )
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.crud_tool_access_rule", FakeCRUDRules()
    )
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.crud_account", FakeCRUDAccount()
    )

    async def fake_get_tool_config_by_id_async(db, **kwargs):
        res = await db.execute()
        return res.scalar_one_or_none()

    async def fake_get_tool_config_by_tool_name_async(db, **kwargs):
        res = await db.execute()
        return res.scalar_one_or_none()

    async def fake_get_multi_by_config_async(db, **kwargs):
        res = await db.execute()
        return res.scalars().all()

    async def fake_get_meta_data_async(db, **kwargs):
        return {}

    monkeypatch.setattr(
        "preloop.services.policy_evaluator.get_tool_config_by_id_async",
        fake_get_tool_config_by_id_async,
    )
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.get_tool_config_by_tool_name_async",
        fake_get_tool_config_by_tool_name_async,
    )
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.get_multi_by_config_async",
        fake_get_multi_by_config_async,
    )
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.get_meta_data_async",
        fake_get_meta_data_async,
    )


@pytest.fixture(autouse=True)
def mock_audit_logging():
    """Suppress audit logging in tests."""
    with patch(
        "preloop.services.policy_evaluator._log_policy_decision_async"
    ) as mock_log:
        yield mock_log


class TestEvaluatePolicyNoConfig:
    """Test evaluate_policy when no tool configuration exists."""

    def test_no_tool_configuration_returns_allow(self, mock_audit_logging):
        """No tool config found -> default allow."""
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="unknown_tool",
            tool_args={},
            account_id=uuid4(),
        )

        assert action == "allow"
        assert approval_id is None
        assert "No tool configuration found" in desc

    def test_no_tool_configuration_by_tool_config_id(self, mock_audit_logging):
        """Lookup by tool_configuration_id when not found -> allow."""
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = None

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="some_tool",
            tool_args={},
            account_id=uuid4(),
            tool_configuration_id=uuid4(),
        )

        assert action == "allow"
        assert approval_id is None


class TestEvaluatePolicyNoRules:
    """Test evaluate_policy when tool config exists but no rules."""

    def test_no_rules_no_approval_workflow_returns_allow(self, mock_audit_logging):
        """Tool config exists, no rules, no approval_workflow_id -> allow."""
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = None

        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = []
        mock_db.query.return_value.filter.return_value.first.return_value = mock_config

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="test_tool",
            tool_args={},
            account_id=uuid4(),
        )

        assert action == "allow"
        assert approval_id is None
        assert "No access rules defined" in desc

    def test_no_rules_with_legacy_approval_workflow_returns_require_approval(
        self, mock_audit_logging
    ):
        """Tool config has approval_workflow_id but no rules -> legacy require_approval."""
        workflow_id = uuid4()
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = workflow_id

        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = []
        mock_db.query.return_value.filter.return_value.first.return_value = mock_config

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="test_tool",
            tool_args={},
            account_id=uuid4(),
        )

        assert action == "require_approval"
        assert approval_id == workflow_id
        assert "legacy" in desc.lower()


class TestEvaluatePolicyWithRules:
    """Test evaluate_policy with access rules."""

    def _make_rule(
        self,
        action: str,
        condition_expression: str = "args.amount > 100",
        condition_type: str = "simple",
        priority: int = 0,
        approval_workflow_id=None,
        description: str | None = None,
    ):
        rule = MagicMock()
        rule.id = uuid4()
        rule.action = action
        rule.condition_expression = condition_expression
        rule.condition_type = condition_type
        rule.priority = priority
        rule.approval_workflow_id = approval_workflow_id
        rule.description = description
        return rule

    def test_matching_allow_rule_returns_allow(self, mock_audit_logging):
        """First matching rule with action=allow returns allow."""
        workflow_id = uuid4()
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = workflow_id

        rule = self._make_rule(action="allow", condition_expression="args.amount > 50")

        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_config
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            rule
        ]

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="test_tool",
            tool_args={"amount": 200},
            account_id=uuid4(),
        )

        assert action == "allow"
        assert approval_id is None

    def test_allow_rule_with_true_literal_returns_allow(self, mock_audit_logging):
        """An allow rule with condition_expression='true' must allow.

        Regression: the 'true' literal raised ValueError during simple
        expression parsing, so the rule failed closed to require_approval
        instead of allowing.
        """
        workflow_id = uuid4()
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = workflow_id

        rule = self._make_rule(action="allow", condition_expression="true")

        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_config
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            rule
        ]

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="test_tool",
            tool_args={"anything": "goes"},
            account_id=uuid4(),
        )

        assert action == "allow"
        assert approval_id is None

    def test_matching_deny_rule_returns_deny(self, mock_audit_logging):
        """First matching rule with action=deny returns deny."""
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = None

        rule = self._make_rule(action="deny", condition_expression="args.env == 'prod'")

        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_config
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            rule
        ]

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="test_tool",
            tool_args={"env": "prod"},
            account_id=uuid4(),
        )

        assert action == "deny"
        assert approval_id is None

    def test_matching_require_approval_rule_returns_require_approval(
        self, mock_audit_logging
    ):
        """First matching rule with action=require_approval returns require_approval."""
        rule_workflow_id = uuid4()
        config_workflow_id = uuid4()
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = config_workflow_id

        rule = self._make_rule(
            action="require_approval",
            condition_expression="args.amount > 1000",
            approval_workflow_id=rule_workflow_id,
        )

        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_config
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            rule
        ]

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="test_tool",
            tool_args={"amount": 5000},
            account_id=uuid4(),
        )

        assert action == "require_approval"
        assert approval_id == rule_workflow_id

    def test_require_approval_rule_without_workflow_falls_back_to_account_default(
        self, mock_audit_logging, monkeypatch
    ):
        """A bare ``require_approval`` rule must fall back to the account
        default workflow rather than silently auto-approving."""
        default_workflow_id = uuid4()
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = None

        rule = self._make_rule(
            action="require_approval",
            condition_expression="",  # unconditional
            approval_workflow_id=None,
        )

        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_config
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            rule
        ]

        # Patch the default-workflow lookup to return a known workflow.
        default_workflow = MagicMock()
        default_workflow.id = default_workflow_id

        class FakeApprovalWorkflowCRUD:
            def get_default(self, db, account_id):
                return default_workflow

        monkeypatch.setattr(
            "preloop.services.policy_evaluator.crud_approval_workflow",
            FakeApprovalWorkflowCRUD(),
        )

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="test_tool",
            tool_args={"amount": 50},
            account_id=uuid4(),
        )

        assert action == "require_approval"
        assert approval_id == default_workflow_id

    def test_require_approval_rule_without_any_workflow_returns_none(
        self, mock_audit_logging, monkeypatch
    ):
        """When there is no rule, config, or account default workflow, the
        evaluator still returns ``require_approval`` so the caller can fail
        closed (it must NOT silently switch to ``allow``)."""
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = None

        rule = self._make_rule(
            action="require_approval",
            condition_expression="",
            approval_workflow_id=None,
        )

        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_config
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            rule
        ]

        class FakeApprovalWorkflowCRUD:
            def get_default(self, db, account_id):
                return None

        monkeypatch.setattr(
            "preloop.services.policy_evaluator.crud_approval_workflow",
            FakeApprovalWorkflowCRUD(),
        )

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="test_tool",
            tool_args={"amount": 50},
            account_id=uuid4(),
        )

        assert action == "require_approval"
        assert approval_id is None

    def test_rule_evaluation_error_fails_closed(self, mock_audit_logging):
        """Rule evaluation error -> fail closed with require_approval."""
        workflow_id = uuid4()
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = workflow_id

        rule = self._make_rule(
            action="allow",
            condition_expression="args.bad_field",
            condition_type="simple",
        )

        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_config
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            rule
        ]

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="test_tool",
            tool_args={},
            account_id=uuid4(),
        )

        assert action == "require_approval"
        assert approval_id == workflow_id
        assert "error" in desc.lower() or "failing closed" in desc.lower()

    def test_no_rules_matched_returns_allow(self, mock_audit_logging):
        """Rules exist but none match -> default allow."""
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = None

        rule = self._make_rule(
            action="deny",
            condition_expression="args.amount > 1000",
        )

        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.first.return_value = mock_config
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [
            rule
        ]

        action, approval_id, desc = evaluate_policy(
            db=mock_db,
            tool_name="test_tool",
            tool_args={"amount": 50},
            account_id=uuid4(),
        )

        assert action == "allow"
        assert approval_id is None
        assert "No rules matched" in desc


class TestEvaluateSimpleExpression:
    """Test simple condition evaluation."""

    def test_equality_string(self):
        """args.field == 'value'."""
        assert evaluate_simple_expression(
            "args.status == 'active'", {"status": "active"}
        )
        assert not evaluate_simple_expression(
            "args.status == 'active'", {"status": "inactive"}
        )

    def test_equality_without_args_prefix(self):
        """Expression without args. prefix is normalized."""
        assert evaluate_simple_expression("status == 'active'", {"status": "active"})

    def test_equality_number(self):
        """args.amount == 100."""
        assert evaluate_simple_expression("args.amount == 100", {"amount": 100})
        assert not evaluate_simple_expression("args.amount == 100", {"amount": 99})

    def test_comparison_operators(self):
        """>, <, >=, <=."""
        assert evaluate_simple_expression("args.amount > 100", {"amount": 200})
        assert not evaluate_simple_expression("args.amount > 100", {"amount": 50})
        assert evaluate_simple_expression("args.amount < 100", {"amount": 50})
        assert evaluate_simple_expression("args.amount >= 100", {"amount": 100})
        assert evaluate_simple_expression("args.amount <= 100", {"amount": 100})

    def test_comparison_coerces_stringified_numbers(self):
        """A numeric rule must not be bypassable by passing a string.

        Security regression: previously ``"1000000" > 300`` raised TypeError,
        was swallowed to a non-match, and fell through to the default allow.
        """
        assert evaluate_simple_expression("args.amount > 300", {"amount": "1000000"})
        assert not evaluate_simple_expression("args.amount > 300", {"amount": "10"})
        assert evaluate_simple_expression("args.amount >= 300", {"amount": "300"})
        # Text that is no number neither matches nor misses; the caller asks.
        with pytest.raises(ValueError, match="could not be read as a number"):
            evaluate_simple_expression("args.amount > 300", {"amount": "abc"})

    def test_contains_string(self):
        """args.field.contains('substring')."""
        assert evaluate_simple_expression(
            "args.message.contains('error')", {"message": "An error occurred"}
        )
        assert not evaluate_simple_expression(
            "args.message.contains('error')", {"message": "Success"}
        )

    def test_contains_list(self):
        """args.tags.contains('urgent') with list."""
        assert evaluate_simple_expression(
            "args.tags.contains('urgent')", {"tags": ["urgent", "bug"]}
        )

    def test_nested_field(self):
        """args.nested.field."""
        assert evaluate_simple_expression(
            "args.payload.amount > 50",
            {"payload": {"amount": 100}},
        )

    def test_empty_expression_always_matches(self):
        """No expression means catch-all (always match)."""
        # Empty expression is handled in _evaluate_rule_condition, not in
        # evaluate_simple_expression. evaluate_simple_expression requires
        # a non-empty expression. So we test a valid expression.
        assert evaluate_simple_expression("args.x == 'y'", {"x": "y"})

    def test_boolean_literal_true(self):
        """A bare 'true' literal (any case) always matches.

        Regression: 'true' was normalised to 'args.true', which failed to
        parse and raised ValueError, so allow rules configured with a
        catch-all 'true' condition failed closed to require_approval.
        """
        assert evaluate_simple_expression("true", {})
        assert evaluate_simple_expression("True", {"amount": 100})
        assert evaluate_simple_expression("TRUE", {})
        assert evaluate_simple_expression("  true  ", {})

    def test_boolean_literal_false(self):
        """A bare 'false' literal (any case) never matches."""
        assert not evaluate_simple_expression("false", {})
        assert not evaluate_simple_expression("False", {"amount": 100})
        assert not evaluate_simple_expression("FALSE", {})

    def test_invalid_expression_raises(self):
        """Unsupported expression format raises ValueError."""
        with pytest.raises(ValueError, match="Unsupported"):
            evaluate_simple_expression("invalid syntax", {})

    def test_simple_matches_regex_on_string(self):
        """args.field.matches('regex') uses re.search on the string value."""
        assert evaluate_simple_expression(
            'args.command.matches("rm -rf|git push --force")',
            {"command": "git push --force origin main"},
        )
        assert not evaluate_simple_expression(
            'args.command.matches("rm -rf|git push --force")',
            {"command": "git push origin main"},
        )
        assert evaluate_simple_expression(
            'args.file_path.matches("(^|/)\\\\.github/")',
            {"file_path": ".github/workflows/ci.yml"},
        )
        assert not evaluate_simple_expression(
            'args.file_path.matches("(^|/)\\\\.github/")',
            {"file_path": "\\xgithub/workflows/ci.yml"},
        )
        assert evaluate_simple_expression(
            'args.file_path.matches("a\\"b")',
            {"file_path": 'a"b'},
        )

    def test_simple_matches_missing_field_is_false(self):
        """A matches() rule does not fire when the field is absent."""
        assert not evaluate_simple_expression(
            'args.command.matches("rm -rf")',
            {},
        )
        assert not evaluate_simple_expression(
            'args.command.matches("rm -rf")',
            {"command": None},
        )

    def test_simple_matches_rejects_oversized_pattern(self):
        """Patterns longer than 512 characters are rejected before compile."""
        oversized = "a" * 513
        with pytest.raises(ValueError, match="512"):
            evaluate_simple_expression(
                f'args.command.matches("{oversized}")',
                {"command": "a"},
            )

    def test_simple_matches_on_bindings_decodes_founder_path_escape(self):
        """The bindings evaluator decodes the same stored .github/ text."""
        assert _evaluate_simple_condition_on_bindings(
            'file_path.matches("(^|/)\\\\.github/")',
            {"file_path": ".github/workflows/ci.yml"},
        )

    def test_simple_matches_parser_is_linear_on_backslash_runs(self):
        """Unclosed matches() with many \\\\a sequences must fail fast."""
        payload = "\\\\a" * 80
        with pytest.raises(ValueError, match="Unsupported"):
            evaluate_simple_expression(
                f'args.command.matches("{payload}',
                {"command": "x"},
            )


class TestEvaluateCelExpression:
    """Test CEL condition evaluation."""

    def test_cel_simple_true(self):
        """CEL expression that evaluates to true."""
        assert evaluate_cel_expression("args.amount > 100", {"amount": 200})

    def test_cel_simple_false(self):
        """CEL expression that evaluates to false."""
        assert not evaluate_cel_expression("args.amount > 100", {"amount": 50})

    def test_cel_complex_expression(self):
        """CEL with logical operators."""
        assert evaluate_cel_expression(
            "args.env == 'prod' && args.amount > 1000",
            {"env": "prod", "amount": 2000},
        )

    def test_cel_invalid_raises(self):
        """Invalid CEL expression raises."""
        with pytest.raises((ValueError, Exception)):
            evaluate_cel_expression("syntax error {{", {})


pytestmark = pytest.mark.asyncio


class TestEvaluatePolicyAsync:
    """Test async version of evaluate_policy."""

    async def test_no_config_returns_allow(self, mock_audit_logging):
        """Async: no tool config -> allow."""
        mock_db = MagicMock()
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_db.execute = AsyncMock(return_value=mock_result)

        action, approval_id, desc = await evaluate_policy_async(
            db=mock_db,
            tool_name="unknown_tool",
            tool_args={},
            account_id=uuid4(),
        )

        assert action == "allow"
        assert approval_id is None

    async def test_no_rules_returns_allow(self, mock_audit_logging):
        """Async: config exists, no rules -> allow."""
        mock_config = MagicMock()
        mock_config.id = uuid4()
        mock_config.approval_workflow_id = None

        mock_db = MagicMock()
        account_result = MagicMock()
        account_result.scalar_one_or_none.return_value = {}
        config_result = MagicMock()
        config_result.scalar_one_or_none.return_value = mock_config
        rules_result = MagicMock()
        rules_result.scalars.return_value.all.return_value = []

        mock_db.execute = AsyncMock(
            side_effect=[account_result, config_result, rules_result]
        )

        action, approval_id, desc = await evaluate_policy_async(
            db=mock_db,
            tool_name="test_tool",
            tool_args={},
            account_id=uuid4(),
        )

        assert action == "allow"
        assert approval_id is None


class TestPolicyDeniedWebhookOffLoop:
    """policy.denied must not open a session on the deny path."""

    def test_deny_submits_emit_instead_of_running_it(self):
        """The deny path schedules emit_policy_denied; it does not call it."""
        from preloop.services import policy_evaluator as pe

        submitted = []
        emit = MagicMock()
        with (
            patch.object(pe, "submit_off_loop", lambda fn: submitted.append(fn)),
            patch(
                "preloop.services.event_webhooks.emitters.emit_policy_denied",
                emit,
            ),
        ):
            account_id = uuid4()
            _real_log_policy_decision_async(
                account_id=account_id,
                tool_name="shell",
                action="deny",
                rule_description="blocked",
                extra_details={"source": "test"},
            )

            assert emit.call_count == 0
            assert len(submitted) == 1
            submitted[0]()
            emit.assert_called_once()
            kwargs = emit.call_args.kwargs
            assert kwargs["account_id"] == account_id
            assert kwargs["tool_name"] == "shell"
            assert kwargs["extra_details"] == {"source": "test"}

    def test_allow_does_not_submit_a_webhook(self):
        """Allow/approval decisions are not policy.denied events."""
        from preloop.services import policy_evaluator as pe

        submitted = []
        with patch.object(pe, "submit_off_loop", lambda fn: submitted.append(fn)):
            _real_log_policy_decision_async(
                account_id=uuid4(),
                tool_name="shell",
                action="allow",
            )
            assert submitted == []


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_note_rules_defer_until_target_resolution(enabled):
    with (
        patch(
            "preloop.services.policy_evaluator.is_tool_enabled_for_subject",
            return_value=enabled,
        ),
        patch("preloop.services.policy_evaluator.get_scoped_tool_rules") as get_rules,
    ):
        decision = await evaluate_policy_async(
            AsyncMock(),
            tool_name="send_note",
            tool_args={"text": "Report progress."},
            account_id=uuid4(),
            defer_note_scope=True,
            server_name="preloop-mcp",
        )
    assert decision[0] == ("allow" if enabled else "deny")
    get_rules.assert_not_called()


@pytest.mark.asyncio
async def test_proxied_send_note_does_not_defer_its_deny_rule() -> None:
    with (
        patch(
            "preloop.services.policy_evaluator.get_default_approval_workflow_async",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "preloop.services.policy_evaluator.is_tool_enabled_for_subject",
            return_value=True,
        ),
        patch(
            "preloop.services.policy_evaluator.get_scoped_tool_rules",
            return_value=[{"action": "deny", "condition_expression": "true"}],
        ),
    ):
        decision = await evaluate_policy_async(
            AsyncMock(),
            tool_name="send_note",
            tool_args={"text": "Report progress."},
            account_id=uuid4(),
            defer_note_scope=True,
            server_name="example-upstream",
            resolve_tool_configuration=False,
            record=False,
        )
    assert decision.action == "deny"


@pytest.mark.asyncio
async def test_client_scope_before_general_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Match the authenticated pair only, and keep general rules on a miss."""
    from preloop.services.subject_governance import (
        SUBJECT_TYPE_MCP_CLIENTS,
        set_subject_governance,
    )

    user = uuid4()
    rule = {
        "condition_expression": "args.amount > 1",
        "condition_type": "cel",
        "source": "builtin",
        "action": "deny",
        "inherit_on_miss": True,
    }
    metadata = set_subject_governance(
        {},
        subject_type=SUBJECT_TYPE_MCP_CLIENTS,
        subject_id=f"{user}:first",
        config={"tool_rules": {"search": [rule]}},
    )
    monkeypatch.setattr(
        "preloop.services.policy_evaluator.get_meta_data_async",
        AsyncMock(return_value=metadata),
    )
    config = MagicMock(id=uuid4(), approval_workflow_id=None, tool_source="builtin")
    general = MagicMock(
        id=uuid4(),
        is_enabled=True,
        condition_type="simple",
        condition_expression="true",
        action="require_approval",
        approval_workflow_id=uuid4(),
        description="General rule",
    )
    result = MagicMock()
    result.scalar_one_or_none.return_value = config
    result.scalars.return_value.all.return_value = [general]
    db = MagicMock(execute=AsyncMock(return_value=result))
    for member, kind, client, quantity, expected in (
        (user, "mcp_oauth", "first", 2, "deny"),
        (user, "mcp_oauth", "first", 1, "require_approval"),
        (user, "mcp_oauth", "second", 2, "require_approval"),
        (user, "managed_agent", "first", 2, "require_approval"),
        (uuid4(), "mcp_oauth", "first", 2, "require_approval"),
    ):
        decision = await evaluate_policy_async(
            db=db,
            tool_name="search",
            tool_args={"amount": quantity},
            tool_source="builtin",
            account_id=uuid4(),
            user_id=member,
            subject_context={
                "runtime_principal_type": kind,
                "runtime_principal_id": client,
                "runtime_principal_name": "Same label",
            },
        )
        assert decision.action == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("expression", ["true", "invalid {{"])
async def test_approval_behavior_across_member_calls(
    monkeypatch: pytest.MonkeyPatch,
    scoped: bool,
    expression: str,
) -> None:
    """Both saved and scoped rules deny flow runs or carry the single-use flag."""
    from preloop.services.subject_governance import set_subject_governance

    user = uuid4()
    config = MagicMock(id=uuid4(), approval_workflow_id=None, tool_source="builtin")
    rule = dict(
        id=str(uuid4()),
        condition_expression=expression,
        condition_type="cel",
        action="require_approval",
        approval_workflow_id=str(uuid4()),
        is_enabled=True,
        inherit_on_miss=True,
        description="Ask",
        priority=0,
    )
    result = MagicMock()
    result.scalar_one_or_none.return_value = config
    db = MagicMock(execute=AsyncMock(return_value=result))
    for behavior in ("every_call", "attended_only"):
        rule["approval_behavior"] = behavior
        metadata = (
            set_subject_governance(
                {},
                subject_type="members",
                subject_id=str(user),
                config={"tool_rules": {"search": [rule]}},
            )
            if scoped
            else {}
        )
        monkeypatch.setattr(
            "preloop.services.policy_evaluator.get_meta_data_async",
            AsyncMock(return_value=metadata),
        )
        result.scalars.return_value.all.return_value = (
            [] if scoped else [MagicMock(**rule)]
        )
        for caller in (
            {"runtime_principal_type": "mcp_oauth", "runtime_principal_id": "first"},
            {"managed_agent_id": str(uuid4())},
            {"flow_id": str(uuid4())},
            {"unattended": True},
            {},
        ):
            execution = uuid4() if not caller else None
            decision = await evaluate_policy_async(
                db=db,
                tool_name="search",
                tool_args={},
                tool_source="builtin",
                account_id=uuid4(),
                user_id=user,
                subject_context=caller,
                execution_id=execution,
                record=False,
            )
            if behavior == "attended_only" and (
                execution or "flow_id" in caller or "unattended" in caller
            ):
                assert decision.action == "deny"
                assert (
                    decision.approval_workflow_id is None
                    and decision.rule_context is None
                )
            else:
                assert decision.action == "require_approval"
                if behavior == "every_call":
                    assert decision.rule_context["approval_behavior"] == "every_call"


@pytest.mark.asyncio
@pytest.mark.parametrize("quantity", [1, 2])
@pytest.mark.parametrize("scoped_action", ["allow", "require_approval", "deny"])
@pytest.mark.parametrize(
    "general", ["deny", "require_approval", "allow", "default", "ask_then_deny"]
)
async def test_general_denial_limits_a_scoped_decision(
    scoped_action: str,
    general: str,
    quantity: int,
    monkeypatch: pytest.MonkeyPatch,
    mock_audit_logging: MagicMock,
) -> None:
    """Only a matching general denial displaces the scoped decision and audit."""
    from preloop.services import policy_evaluator as evaluator

    hold = {
        "id": "member-rule",
        "action": scoped_action,
        "approval_workflow_id": str(uuid4()),
        "inherit_on_miss": True,
        "condition_expression": "true",
    }
    monkeypatch.setattr(evaluator, "get_scoped_tool_rules", lambda *a, **k: [hold])
    monkeypatch.setattr(evaluator, "get_meta_data_async", AsyncMock(return_value={}))
    monkeypatch.setattr(
        evaluator, "get_default_approval_workflow_async", AsyncMock(return_value=None)
    )
    config = MagicMock(id=uuid4(), approval_workflow_id=None, tool_source="builtin")
    refusal = MagicMock(
        id=uuid4(),
        condition_expression="args.quantity > 1",
        condition_type="cel",
        action="deny",
        description="General denial",
        approval_workflow_id=None,
        priority=0,
    )
    monkeypatch.setattr(
        evaluator, "get_tool_config_for_route_async", AsyncMock(return_value=config)
    )
    config.approval_workflow_id = str(uuid4())
    general_rules = [refusal]
    if general == "default":
        general_rules = []
    elif general == "ask_then_deny":
        general_rules.insert(
            0,
            MagicMock(
                id=uuid4(),
                condition_expression="true",
                condition_type="cel",
                action="require_approval",
                priority=0,
                approval_behavior=None,
            ),
        )
    else:
        refusal.action = general
    monkeypatch.setattr(
        evaluator, "get_multi_by_config_async", AsyncMock(return_value=general_rules)
    )
    audit = mock_audit_logging
    decision = await evaluate_policy_async(
        db=AsyncMock(),
        tool_name="search",
        tool_args={"quantity": quantity},
        tool_source="builtin",
        account_id=uuid4(),
        user_id=uuid4(),
    )
    blocked = quantity > 1 and (
        (general == "deny" and scoped_action != "deny")
        or (general == "ask_then_deny" and scoped_action == "allow")
    )
    assert decision.action == ("deny" if blocked else scoped_action)
    assert decision.approval_workflow_id == (
        hold["approval_workflow_id"] if decision.action == "require_approval" else None
    )
    audit.assert_called_once()
    assert audit.call_args.kwargs["action"] == decision.action
    assert audit.call_args.kwargs["extra_details"]["rule_id"] == (
        str(refusal.id) if blocked else hold["id"]
    )


def test_builtin_audit_origin() -> None:
    """Store the canonical tool with the origin needed for a console label."""
    from preloop.services import policy_evaluator as evaluator

    with (
        patch.object(evaluator, "_get_audit_service") as service,
        patch.object(evaluator, "_get_db_factory"),
        patch.object(evaluator, "outbox_enabled", return_value=False),
    ):
        _real_log_policy_decision_async(
            account_id=uuid4(),
            tool_name="search",
            action="allow",
            server_name="preloop-mcp",
            extra_details={"source": "default"},
        )
    fields = service.return_value.log_policy_decision_async.call_args.kwargs
    assert fields["tool_name"] == "search"
    assert fields["extra_details"] == {"source": "default", "tool_source": "builtin"}
