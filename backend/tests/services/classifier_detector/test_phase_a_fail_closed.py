"""Phase A: a rule that uses a classifier fails closed, never reads clean.

Enforcement lands in Phase B. Until then the classifier is "unavailable" on
every path and follows ``on_detector_timeout`` (#2760 section 6 and the
rollback plan).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pytest

from preloop.services.model_content_policy import evaluate_model_io
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.policy.schema import (
    ModelIORule,
    SensitiveDataConfig,
)
from preloop.services.sensitive_data.tool_policy import (
    compile_model_io_rules,
    evaluate_tool_target,
)
from tests.services.classifier_detector.test_schema import CLASSIFIER

CANARY = "CANARY-55e1-kestrel"


def _rule(**overrides: Any) -> ModelIORule:
    raw: Dict[str, Any] = {
        "id": "deny-secrets",
        "target": "model.request",
        "detectors": {"classifier": {"name": "program_secrets"}},
        "conditions": [
            {"expression": "classifier.flagged == true", "action": "deny"},
        ],
    }
    raw.update(overrides)
    return ModelIORule.model_validate(raw)


def _block(**rule: Any) -> SensitiveDataConfig:
    raw: Dict[str, Any] = {
        "id": "hold",
        "on": ["model.request", "tool.args", "tool.result"],
        "classifiers": ["program_secrets"],
        "action": "require_approval",
    }
    raw.update(rule)
    return SensitiveDataConfig.model_validate(
        {"detectors": {"classifiers": [CLASSIFIER]}, "rules": [raw]}
    )


@pytest.mark.parametrize("flag", ["true", ""])
def test_default_fail_mode_denies_with_classifier_unavailable(
    flag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=AC5 default deny and the rollback plan (flag off fails
    closed); fails_when=a classifier rule allows or reads clean;
    no_claim=Phase B verdict evaluation."""
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", flag)
    with patch("preloop.services.model_content_policy._record_blocking_hit") as record:
        decision = evaluate_model_io(
            rules=[_rule()], target="model.request", text=f"hello {CANARY}"
        )
    assert decision.action == "deny"
    assert decision.rule_id == "deny-secrets"
    assert decision.detector_summary["classifier.unavailable"] == (
        "not_enforced" if flag else "disabled"
    )
    # No excerpt of the scanned text is handed to the hit store.
    assert record.call_args.kwargs["text"] == ""
    assert CANARY not in repr(decision)


def test_allow_fail_mode_skips_the_rule() -> None:
    """protects=AC5 allow mode; fails_when=on_detector_timeout: allow still
    denies; no_claim=none."""
    decision = evaluate_model_io(
        rules=[_rule(on_detector_timeout="allow")],
        target="model.request",
        text="hello",
        record=False,
    )
    assert decision.action == "allow"


def test_notify_only_rule_is_skipped() -> None:
    """protects=AC5 notify-only skip; fails_when=a notify-only classifier rule
    blocks; no_claim=none."""
    rule = _rule(
        conditions=[{"expression": "classifier.flagged == true", "action": "notify"}]
    )
    decision = evaluate_model_io(
        rules=[rule], target="model.request", text="hello", record=False
    )
    assert decision.action == "allow"


def test_earlier_deterministic_deny_wins() -> None:
    """protects=AC6 layering (deterministic rule first); fails_when=a classifier
    rule listed later decides a request an earlier rule denies; no_claim=none."""
    keyword = ModelIORule.model_validate(
        {
            "id": "deny-email",
            "target": "model.request",
            "detectors": {"pii": {"types": ["email"]}},
            "conditions": [{"expression": "pii.found == true", "action": "deny"}],
        }
    )
    decision = evaluate_model_io(
        rules=[keyword, _rule()],
        target="model.request",
        text="mail jane@example.com",
        record=False,
    )
    assert decision.rule_id == "deny-email"


def test_gateway_denies_before_the_provider_with_reason() -> None:
    """protects=AC2 shape (denied before the provider, provider mock records
    zero calls) and the section-6 deny message; fails_when=the provider is
    called or the message lacks the reason; no_claim=a classifier verdict
    (Phase B)."""
    service = OpenAIGatewayService(
        MagicMock(),
        ModelGatewayAuthContext(
            token="token", user=SimpleNamespace(id="user-1", account_id="account-1")
        ),
    )
    provider = MagicMock()
    model = SimpleNamespace(
        id="model-1",
        provider_name="openai",
        model_identifier="gpt-5",
        api_endpoint=None,
    )
    with (
        patch.object(service, "_resolve_requested_model", return_value=model),
        patch.object(service, "_check_budget", return_value=None),
        patch.object(service, "_record_gateway_request"),
        patch.object(service, "_emit_gateway_request_started"),
        patch.object(service, "_call_litellm", provider),
        patch(
            "preloop.services.model_content_policy.load_gateway_policy_blocks",
            return_value=([_rule()], SensitiveDataConfig()),
        ),
    ):
        with pytest.raises(ModelGatewayAPIError) as info:
            service.create_chat_completion(
                {
                    "model": "gpt-5",
                    "messages": [{"role": "user", "content": f"plan {CANARY}"}],
                }
            )
    provider.assert_not_called()
    assert info.value.status_code == 403
    assert info.value.message == (
        "Blocked by content policy (rule deny-secrets): classifier unavailable"
    )
    assert CANARY not in info.value.message


def test_sensitive_data_rule_compiles_to_a_classifier_binding() -> None:
    """protects=section 1 rule form maps onto model_io; fails_when=the
    compiled rule scans default PII types or drops the classifier;
    no_claim=none."""
    compiled = compile_model_io_rules(_block())
    assert len(compiled) == 1
    rule = compiled[0]
    assert rule.classifier_name() == "program_secrets"
    assert rule.detectors is not None and rule.detectors.pii is None
    assert rule.conditions[0].expression == "classifier.flagged == true"

    both = compile_model_io_rules(_block(types=["email"]))[0]
    assert both.detectors is not None and both.detectors.pii is not None
    assert both.conditions[0].expression == (
        "pii.found == true || classifier.flagged == true"
    )


def test_tool_target_fails_closed_and_deterministic_types_still_apply() -> None:
    """protects=tool targets never read clean; fails_when=a classifier rule on
    tool.args allows, or a types match is overridden; no_claim=Phase C tool
    enforcement."""
    outcome = evaluate_tool_target(
        config=_block(),
        detector_config=None,
        target="tool.args",
        payload={"q": f"text {CANARY}"},
        tool_name="search",
        server_name="docs",
        managed_agent_id=None,
        record=False,
    )
    assert outcome.action == "deny"
    assert outcome.reason == "classifier unavailable on rule hold"

    allowed = evaluate_tool_target(
        config=_block(on_detector_timeout="allow"),
        detector_config=None,
        target="tool.result",
        payload="plain result",
        tool_name="search",
        server_name="docs",
        managed_agent_id=None,
        record=False,
    )
    assert allowed.action == "allow"

    typed = evaluate_tool_target(
        config=_block(types=["email"], on_detector_timeout="allow"),
        detector_config=None,
        target="tool.args",
        payload={"to": "jane@example.com"},
        tool_name="mail",
        server_name="docs",
        managed_agent_id=None,
        record=False,
    )
    assert typed.action == "require_approval"


def test_deterministic_types_still_decide_on_a_classifier_model_rule() -> None:
    """protects=review finding (fail open): a types match on a rule that also
    uses a classifier is enforced; fails_when=on_detector_timeout: allow lets
    a matching email through because the classifier is unavailable;
    no_claim=classifier verdicts (Phase B)."""
    compiled = compile_model_io_rules(
        _block(types=["email"], action="deny", on_detector_timeout="allow")
    )
    hit = evaluate_model_io(
        rules=compiled,
        target="model.request",
        text="mail jane@example.com",
        record=False,
    )
    assert hit.action == "deny"
    assert hit.detector_summary.get("pii.found") is True
    miss = evaluate_model_io(
        rules=compiled, target="model.request", text="hello", record=False
    )
    assert miss.action == "allow"  # allow mode: unavailable classifier skipped
    deny_mode = compile_model_io_rules(_block(types=["email"], action="deny"))
    assert (
        evaluate_model_io(
            rules=deny_mode, target="model.request", text="hello", record=False
        ).detector_summary["classifier.unavailable"]
        is not None
    )


def test_notify_types_rule_with_classifier_still_notifies() -> None:
    """protects=review finding (notices lost); fails_when=a notify rule with
    types and a classifier emits no notice on a types match; no_claim=none."""
    from uuid import uuid4

    compiled = compile_model_io_rules(_block(types=["email"], action="notify"))
    decision = evaluate_model_io(
        rules=compiled,
        target="model.request",
        text="mail jane@example.com",
        account_id=uuid4(),
        record=False,
    )
    assert decision.action == "notify"


@pytest.mark.parametrize("first_action", ["allow", "notify"])
def test_allow_on_classifier_placeholder_never_matches(first_action: str) -> None:
    """protects=never read as clean; fails_when=a condition such as
    classifier.flagged == false -> allow/notify matches the Phase A
    placeholder and suppresses the unavailable deny; no_claim=none."""
    from uuid import uuid4

    rule = _rule(
        conditions=[
            {"expression": "classifier.flagged == false", "action": first_action},
            {"expression": "classifier.flagged == true", "action": "deny"},
        ]
    )
    decision = evaluate_model_io(
        rules=[rule],
        target="model.request",
        text="hello",
        account_id=uuid4(),
        record=False,
    )
    assert decision.action == "deny"
    assert decision.detector_summary["classifier.unavailable"]


def test_classifier_only_tool_deny_fingerprints_the_payload() -> None:
    """protects=review finding (audit correlation); fails_when=the deny
    records sha256 of the empty string; no_claim=none."""
    import hashlib

    outcome = evaluate_tool_target(
        config=_block(),
        detector_config=None,
        target="tool.args",
        payload={"q": "some text"},
        tool_name="search",
        server_name="docs",
        managed_agent_id=None,
        record=False,
    )
    assert outcome.summary is not None
    assert outcome.summary.text_sha256 != hashlib.sha256(b"").hexdigest()
