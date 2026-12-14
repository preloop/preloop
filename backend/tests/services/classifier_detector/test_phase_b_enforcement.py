"""Phase B: classifier verdicts enforced on model.request (#2760 sections 4, 6,
7 and 10). Every classifier is a scripted fake."""

from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

from preloop.services.classifier_detector.cache import VerdictCache
from preloop.services.classifier_detector.client import (
    ClassifierPool,
    ClassifierTransportError,
    ClassifierUnavailableError,
)
from preloop.services.model_content_policy import (
    ModelIODecision,
    _apply_decision,
    evaluate_model_io,
)
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.model_gateway_errors import ModelGatewayAPIError
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.policy.schema import ModelIORule, SensitiveDataConfig
from tests.services.classifier_detector.fakes import (
    MemoryStateStore,
    ScriptedFake,
    judge_secret,
    reply_for,
)
from tests.services.classifier_detector.phase_b import (
    ACCOUNT_ID,
    binding,
    rule,
    runtime,
)

CANARY = "SECRET-CANARY-7f3e-heron"
SESSION = uuid.UUID("00000000-0000-4000-8000-0000000005e5")


def _messages(*extra: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        {"role": "system", "content": "you are an agent"},
        {"role": "user", "content": "summarise the attached notes"},
        *extra,
    ]


def _evaluate(rules: List[ModelIORule], rt: Any, **kwargs: Any) -> ModelIODecision:
    return evaluate_model_io(
        rules=rules,
        target="model.request",
        text="\n".join(seg.text for seg in rt.segments),
        account_id=ACCOUNT_ID,
        classifier_runtime=rt,
        runtime_session_id=rt.runtime_session_id,
        **kwargs,
    )


def test_flagged_segment_denies(pool: ClassifierPool) -> None:
    """protects=AC2 at the evaluator (denied on a classifier verdict alone);
    fails_when=a flagged request is allowed; no_claim=gateway wiring (see
    test_gateway_denies_on_verdict_before_the_provider)."""
    fake = ScriptedFake(judge_secret)
    rt = runtime(
        _messages({"role": "tool", "content": CANARY}), binding(fake), pool=pool
    )
    decision = _evaluate([rule()], rt, record=False)
    assert decision.action == "deny"
    assert decision.detector_summary["classifier.category"] == "program_name"
    assert decision.detector_summary["classifier.segment_role"] == "tool"
    assert decision.detector_summary["classifier.segment_index"] == 3
    assert CANARY not in repr(decision.detector_summary)


def test_clean_request_allows_and_binds_attributes(pool: ClassifierPool) -> None:
    """protects=section 1 bindings (classifier.*, model.local); fails_when=a
    clean verdict blocks or bindings are missing; no_claim=none."""
    rt = runtime(_messages(), binding(), pool=pool)
    allow_rule = rule(
        conditions=[
            {
                "expression": (
                    "classifier.flagged == false && classifier.new_segments == 2 "
                    "&& model.local == false"
                ),
                "action": "allow",
                "condition_type": "cel",
            }
        ]
    )
    decision = _evaluate([allow_rule, rule()], rt, record=False)
    assert decision.action == "allow"
    assert decision.rule_id == "classify-secrets"


def test_threshold_applies_at_evaluation(pool: ClassifierPool) -> None:
    """protects=threshold outside the cache; fails_when=a low-confidence
    verdict flags or a lowered threshold needs a new call; no_claim=none."""
    fake = ScriptedFake(lambda text: ("sensitive", "program_name", 0.5))
    cache = VerdictCache()
    rt = runtime(_messages(), binding(fake), cache=cache, pool=pool)
    assert _evaluate([rule()], rt, record=False).action == "allow"
    calls = len(fake.calls)
    rt = runtime(_messages(), binding(fake, threshold=0.4), cache=cache, pool=pool)
    assert _evaluate([rule()], rt, record=False).action == "deny"
    assert len(fake.calls) == calls


def test_confidence_condition(pool: ClassifierPool) -> None:
    """protects=section 1 example (deny at high confidence, approval below);
    fails_when=classifier.confidence is not the highest flagged confidence;
    no_claim=none."""
    rt = runtime(_messages({"role": "user", "content": CANARY}), binding(), pool=pool)
    two_tier = rule(
        conditions=[
            {
                "expression": "classifier.flagged == true && classifier.confidence >= 0.95",
                "action": "deny",
                "condition_type": "cel",
            },
            {
                "expression": "classifier.flagged == true",
                "action": "require_approval",
            },
        ],
        approval_workflow="security-review",
    )
    decision = _evaluate([two_tier], rt, record=False)
    assert decision.action == "require_approval"


def test_earlier_deterministic_deny_makes_no_classifier_call(
    pool: ClassifierPool,
) -> None:
    """protects=AC6; fails_when=a classifier call happens although an earlier
    regex rule already denied; no_claim=none."""
    fake = ScriptedFake(judge_secret)
    keyword = ModelIORule.model_validate(
        {
            "id": "deny-email",
            "target": "model.request",
            "detectors": {"pii": {"types": ["email"]}},
            "conditions": [{"expression": "pii.found == true", "action": "deny"}],
        }
    )
    rt = runtime(
        _messages({"role": "user", "content": "mail jane@example.com"}),
        binding(fake),
        pool=pool,
    )
    decision = _evaluate([keyword, rule()], rt, record=False)
    assert decision.rule_id == "deny-email"
    assert fake.calls == []


def test_skip_local_destinations(pool: ClassifierPool) -> None:
    """protects=section 4 skip_local_destinations; fails_when=a local
    destination is classified or blocked; no_claim=none."""
    fake = ScriptedFake(judge_secret)
    rt = runtime(
        _messages({"role": "user", "content": CANARY}),
        binding(fake, skip_local_destinations=True),
        destination_local=True,
        pool=pool,
    )
    decision = _evaluate([rule()], rt, record=False)
    assert decision.action == "allow"
    assert fake.calls == []


def _transport_raising(exc: Exception) -> Any:
    def send(call: Any) -> Any:
        raise exc

    return send


def _replies(*replies: str) -> Any:
    return lambda: ScriptedFake(replies=list(replies))


#: Each case builds a fresh binding (fakes consume their scripted replies).
UNAVAILABLE_CASES: Dict[str, Any] = {
    "timeout": lambda: binding(
        ScriptedFake(judge_secret, delay_s=2.0), timeout_ms=1000
    ),
    "runner_offline": lambda: binding(
        _transport_raising(ClassifierTransportError("down"))
    ),
    "model_error": lambda: binding(_transport_raising(RuntimeError("boom"))),
    "not_local": lambda: binding(unavailable="model_not_local"),
    "flag_off": lambda: binding(unavailable="disabled"),
    "invalid_after_retry": lambda: binding(_replies("nope", "nope")()),
    "unknown_category": lambda: binding(
        _replies(
            *[
                reply_for(
                    [{"verdict": "sensitive", "category": "made_up", "confidence": 1}]
                    * 3
                )
            ]
            * 2
        )()
    ),
    "wrong_count": lambda: binding(
        _replies(
            *[reply_for([{"verdict": "clean", "category": None, "confidence": 1}])] * 2
        )()
    ),
}


def _unavailable_binding(case: str) -> Any:
    return UNAVAILABLE_CASES[case]()


@pytest.mark.parametrize("case", sorted(UNAVAILABLE_CASES))
def test_fail_closed_matrix(case: str, pool: ClassifierPool) -> None:
    """protects=AC5 (every unavailability case denies by default, allows under
    on_detector_timeout: allow, skips notify-only, never reads clean);
    fails_when=any case allows by default or is read as clean;
    no_claim=Attention cards (console, Phase C)."""
    messages = _messages({"role": "user", "content": CANARY})
    deny = _evaluate(
        [rule()], runtime(messages, _unavailable_binding(case), pool=pool), record=False
    )
    assert deny.action == "deny"
    assert deny.detector_summary.get("classifier.unavailable")
    allow = _evaluate(
        [rule(on_detector_timeout="allow")],
        runtime(messages, _unavailable_binding(case), pool=pool),
        record=False,
    )
    assert allow.action == "allow"
    notify = _evaluate(
        [rule("notify")],
        runtime(messages, _unavailable_binding(case), pool=pool),
        record=False,
    )
    assert notify.action == "allow" and not notify.notices
    # A non-blocking "clean" condition never matches on an unavailable verdict.
    clean_allow = rule(
        conditions=[{"expression": "classifier.flagged == false", "action": "allow"}]
    )
    decision = _evaluate(
        [clean_allow],
        runtime(messages, _unavailable_binding(case), pool=pool),
        record=False,
    )
    assert decision.action == "deny"


def test_gateway_message_names_the_unavailable_classifier(pool: ClassifierPool) -> None:
    """protects=section 6 deny message; fails_when=the message lacks the reason
    or leaks text; no_claim=none."""
    from preloop.services.model_content_policy import _gateway_error

    decision = _evaluate(
        [rule()],
        runtime(_messages(), binding(unavailable="model_not_local"), pool=pool),
        record=False,
    )
    error = _gateway_error("openai", decision)
    assert error.message == (
        "Blocked by content policy (rule classify-secrets): classifier unavailable"
    )


def test_hit_excerpt_is_synthesised_and_written_once_per_session(
    pool: ClassifierPool,
) -> None:
    """protects=section 10 (no scanned text in hits; one hit per flagged segment
    per session, audit on every repeat); fails_when=an excerpt holds scanned
    text or repeats write new hits; no_claim=none."""
    state = MemoryStateStore()
    cache = VerdictCache()
    messages = _messages({"role": "tool", "content": f"notes {CANARY}"})
    hits: List[Any] = []
    audits: List[Any] = []
    with (
        patch(
            "preloop.services.model_content_policy.schedule_policy_match_hit",
            side_effect=hits.append,
        ),
        patch(
            "preloop.services.model_content_policy._log_policy_decision_async",
            side_effect=lambda **fields: audits.append(fields),
        ),
        patch(
            "preloop.services.model_content_policy.outbox_enabled", return_value=False
        ),
    ):
        for _ in range(3):
            rt = runtime(
                messages,
                binding(),
                state=state,
                cache=cache,
                session=SESSION,
                pool=pool,
            )
            assert _evaluate([rule()], rt).action == "deny"
        other = runtime(
            messages, binding(), cache=cache, session=uuid.uuid4(), pool=pool
        )
        _evaluate([rule()], other)
    assert len(audits) == 4
    assert len(hits) == 2
    assert hits[0].excerpt == (
        "classifier program_secrets: program_name (0.93), tool result, segment 3 of 3"
    )
    for item in hits + audits:
        assert CANARY not in repr(item)
    # Verdict metadata rides on the hit so policy viewers see it (no audit).
    first, repeat = hits
    assert (first.classifier_name, first.classifier_category) == (
        "program_secrets",
        "program_name",
    )
    assert isinstance(first.classifier_latency_ms, int)
    assert first.classifier_cache_hit is False
    assert repeat.classifier_cache_hit is True


def test_notify_classifier_hit_has_no_text(pool: ClassifierPool) -> None:
    """protects=section 10 for notify hits; fails_when=build_excerpt runs for
    a classifier condition; no_claim=none."""
    rt = runtime(_messages({"role": "user", "content": CANARY}), binding(), pool=pool)
    with patch(
        "preloop.services.model_content_policy.build_excerpt",
        side_effect=AssertionError("build_excerpt called"),
    ):
        decision = _evaluate([rule("notify")], rt, record=False, user_id=None)
    assert decision.action == "notify"
    assert decision.notices[0].excerpt.startswith("classifier program_secrets:")
    assert CANARY not in repr(decision.notices)


def test_approved_segment_does_not_ask_again_in_the_same_session(
    pool: ClassifierPool,
) -> None:
    """protects=AC8 (approval per segment and runtime session); fails_when=an
    approved segment asks again in its session or not in another;
    no_claim=the approval workflow itself (existing hold)."""
    state = MemoryStateStore()
    cache = VerdictCache()
    messages = _messages({"role": "user", "content": CANARY})
    first = runtime(
        messages, binding(), state=state, cache=cache, session=SESSION, pool=pool
    )
    decision = _evaluate([rule("require_approval")], first, record=False)
    assert decision.action == "require_approval"
    gateway = SimpleNamespace(
        db=MagicMock(),
        auth_context=SimpleNamespace(account_id=ACCOUNT_ID),
        _classifier_runtime=first,
    )
    with patch(
        "preloop.services.model_content_policy._await_model_io_hold",
        side_effect=lambda awaitable: (awaitable.close(), True)[1],
    ):
        _apply_decision(
            gateway=gateway,
            decision=decision,
            target="model.request",
            provider="openai",
            before_provider=True,
        )
    later = messages + [
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "thanks"},
    ]
    same = runtime(
        later, binding(), state=state, cache=cache, session=SESSION, pool=pool
    )
    assert _evaluate([rule("require_approval")], same, record=False).action == "allow"
    other = runtime(
        later, binding(), state=state, cache=cache, session=uuid.uuid4(), pool=pool
    )
    assert (
        _evaluate([rule("require_approval")], other, record=False).action
        == "require_approval"
    )
    no_session = runtime(later, binding(), state=state, cache=cache, pool=pool)
    assert (
        _evaluate([rule("require_approval")], no_session, record=False).action
        == "require_approval"
    )


def test_approval_ticket_is_metadata_only(pool: ClassifierPool) -> None:
    """The durable ticket carries detector metadata without original text."""
    from preloop.services.model_content_policy import _approval_arguments

    rt = runtime(_messages({"role": "user", "content": CANARY}), binding(), pool=pool)
    decision = _evaluate([rule("require_approval")], rt, record=False)
    ticket = _approval_arguments(decision, "model.request")
    summary = ticket["detector_summary"]
    assert ticket["rule_id"] == "classify-secrets"
    for key in (
        "classifier.name",
        "classifier.category",
        "classifier.confidence",
        "classifier.segment_role",
        "classifier.segment_index",
        "classifier.segment_count",
        "classifier.segment_chars",
        "classifier.segment_key",
        "classifier.model_alias",
        "classifier.latency_ms",
        "classifier.cache_hit",
    ):
        assert key in summary, key
    assert CANARY not in repr(ticket)


def test_classifier_hold_exposes_only_flagged_segments(pool: ClassifierPool) -> None:
    """The pending display uses flagged positions and honors redacted mode."""
    from preloop.services.model_content_policy import _held_model_content

    messages = _messages(
        {"role": "user", "content": "Generic request"},
        {"role": "user", "content": CANARY},
    )
    rt = runtime(messages, binding(), pool=pool)
    segments = [(item.index, item.role, item.text) for item in rt.segments]

    decision = _evaluate([rule("require_approval")], rt, record=False)
    assert _held_model_content(decision, segments, None) == {
        "segments": [{"role": "user", "text": CANARY, "flagged": True, "spans": []}]
    }
    hidden_rule = rule("require_approval").model_copy(
        update={"approver_view": "redacted"}
    )
    decision = _evaluate([hidden_rule], rt, record=False)
    assert _held_model_content(decision, segments, None) is None


def test_canary_never_reaches_logs(
    pool: ClassifierPool, caplog: pytest.LogCaptureFixture
) -> None:
    """protects=AC7 for application logs (INFO and above) across allow, deny,
    approval and unavailable paths; fails_when=a log record carries scanned
    text; no_claim=OTel spans (none are emitted by this path)."""
    caplog.set_level(logging.INFO)
    messages = _messages({"role": "tool", "content": CANARY})
    for bound in (
        binding(),
        binding(ScriptedFake(replies=[f"bad {CANARY}", f"bad {CANARY}"])),
        binding(_transport_raising(RuntimeError(CANARY))),
    ):
        for action in ("deny", "require_approval", "notify"):
            _evaluate([rule(action)], runtime(messages, bound, pool=pool), record=False)
    assert caplog.records
    for record in caplog.records:
        assert CANARY not in record.getMessage()


def test_gateway_denies_on_verdict_before_the_provider(pool: ClassifierPool) -> None:
    """protects=AC2 through the gateway (flagged by the fake classifier only,
    denied before the provider; provider mock records zero calls);
    fails_when=the provider is called; no_claim=classifier model resolution
    (resolve_binding is replaced by the fake binding)."""
    service = OpenAIGatewayService(
        MagicMock(),
        ModelGatewayAuthContext(
            token="token", user=SimpleNamespace(id="user-1", account_id=str(ACCOUNT_ID))
        ),
    )
    provider = MagicMock()
    model = SimpleNamespace(
        id="model-1",
        provider_name="openai",
        model_identifier="gpt-5",
        api_endpoint=None,
    )
    fake = ScriptedFake(judge_secret)
    sensitive = SensitiveDataConfig.model_validate(
        {
            "detectors": {
                "classifiers": [
                    {
                        "name": "program_secrets",
                        "model": "local-classifier",
                        "policy": "Flag internal program names.",
                        "categories": [
                            {"name": "program_name", "description": "A program"}
                        ],
                    }
                ]
            }
        }
    )

    def fake_bindings(db: Any, account_id: Any, config: Any, names: Any) -> Any:
        return {"program_secrets": binding(fake)}

    with (
        patch.object(service, "_resolve_requested_model", return_value=model),
        patch.object(service, "_check_budget", return_value=None),
        patch.object(service, "_record_gateway_request"),
        patch.object(service, "_emit_gateway_request_started"),
        patch.object(service, "_call_litellm", provider),
        patch(
            "preloop.services.model_content_policy.load_gateway_policy_blocks",
            return_value=([rule()], sensitive),
        ),
        patch(
            "preloop.services.classifier_detector.runtime.resolve_bindings",
            side_effect=fake_bindings,
        ),
        patch(
            "preloop.services.classifier_detector.runtime.DbVerdictStore",
            return_value=SimpleNamespace(
                get_many=lambda *a, **k: {},
                put=lambda *a, **k: None,
                put_many=lambda *a, **k: None,
            ),
        ),
    ):
        with pytest.raises(ModelGatewayAPIError) as info:
            service.create_chat_completion(
                {
                    "model": "gpt-5",
                    "messages": [
                        {"role": "user", "content": f"plan {CANARY}"},
                    ],
                }
            )
    provider.assert_not_called()
    assert len(fake.calls) == 1
    assert info.value.status_code == 403
    assert info.value.message == "Blocked by content policy (rule classify-secrets)"
    assert CANARY not in info.value.message


def test_runtime_reports_not_configured_for_unknown_classifier(
    pool: ClassifierPool,
) -> None:
    """protects=fail closed on a rule naming a classifier the account no longer
    defines; fails_when=it reads clean; no_claim=none."""
    rt = runtime(_messages(), binding(), pool=pool)
    with pytest.raises(ClassifierUnavailableError) as info:
        rt.evaluate("r", "other_classifier")
    assert info.value.reason == "not_configured"


def test_resolving_a_binding_never_commits_the_request_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """protects=the gateway's request session (the account salt is read in a
    session of its own, which may create and commit the first salt);
    fails_when=resolve_binding hands the request session to the salt loader
    or commits it; no_claim=locality (Phase A tests)."""
    from preloop.services.classifier_detector import runtime as runtime_module
    from tests.services.classifier_detector.fakes import classifier_definition

    seen: List[Any] = []

    def fake_secret(account_id: Any, db: Any = None) -> bytes:
        seen.append(db)
        return b"s" * 32

    monkeypatch.setattr(
        "preloop.services.sensitive_data.reference.newest_salt_secret", fake_secret
    )
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "")
    db = MagicMock()
    bound = runtime_module.resolve_binding(db, ACCOUNT_ID, classifier_definition())
    # The salt is not read inside the policy-read window (it may write the
    # account row the request transaction holds); it is read on first use.
    assert seen == []
    assert bound.unavailable == "disabled"
    assert len(bound.resolved_account_key()) == 32
    bound.resolved_account_key()
    assert seen == [None]
    db.commit.assert_not_called()


def test_repeat_notify_hit_is_audited_without_a_new_notice(
    pool: ClassifierPool,
) -> None:
    """protects=section 10 for notify repeats (audit row, no new hit or
    notification); fails_when=a repeat writes no audit row or a second notice;
    no_claim=none."""
    state = MemoryStateStore()
    cache = VerdictCache()
    messages = _messages({"role": "user", "content": CANARY})
    scheduled: List[Any] = []
    audits: List[Any] = []
    with (
        patch(
            "preloop.services.model_content_policy.schedule_policy_notice",
            side_effect=scheduled.append,
        ),
        patch(
            "preloop.services.model_content_policy._log_policy_decision_async",
            side_effect=lambda **fields: audits.append(fields),
        ),
        patch(
            "preloop.services.model_content_policy.outbox_enabled", return_value=False
        ),
    ):
        for _ in range(2):
            rt = runtime(
                messages,
                binding(),
                state=state,
                cache=cache,
                session=SESSION,
                pool=pool,
            )
            _evaluate([rule("notify")], rt)
    assert len(scheduled) == 1
    assert len(audits) == 2
    assert all(a["action"] == "notify" for a in audits)
    assert CANARY not in repr(audits)


def test_failing_classifier_condition_stores_no_excerpt(pool: ClassifierPool) -> None:
    """protects=section 10 on the condition-error path; fails_when=a classifier
    condition that raises stores an excerpt of the scanned text; no_claim=none."""
    hits: List[Any] = []
    failing = rule(
        conditions=[
            {
                "expression": "classifier.categories[0] == 'program_name'",
                "action": "deny",
                "condition_type": "cel",
            }
        ]
    )
    rt = runtime(
        _messages({"role": "user", "content": "clean " + CANARY.lower()}),
        binding(),
        pool=pool,
    )
    with (
        patch(
            "preloop.services.model_content_policy.schedule_policy_match_hit",
            side_effect=hits.append,
        ),
        patch("preloop.services.model_content_policy._audit_decision"),
    ):
        decision = _evaluate([failing], rt)
    assert decision.action == "deny"
    assert len(hits) == 1
    assert hits[0].excerpt is None


# --- rule order across model_io and sensitive_data --------------------------


def _keyword_block(*rules: Dict[str, Any]) -> SensitiveDataConfig:
    return SensitiveDataConfig.model_validate(
        {
            "detectors": {
                "keywords": [{"name": "codenames", "terms": ["Phoenix"]}],
                "classifiers": [
                    {
                        "name": "program_secrets",
                        "model": "local-classifier",
                        "policy": "Flag internal program names.",
                        "categories": [
                            {"name": "program_name", "description": "A program"}
                        ],
                    }
                ],
            },
            "rules": list(rules),
        }
    )


def test_keyword_deny_decides_before_a_model_io_classifier_rule(
    pool: ClassifierPool,
) -> None:
    """protects=AC6 across blocks (a deterministic deny produces zero
    classifier calls); fails_when=a sensitive_data keyword deny runs after a
    model_io classifier rule, so the classifier is called first;
    no_claim=classifier verdicts."""
    from preloop.services.sensitive_data.policy_store import detector_config_from
    from preloop.services.sensitive_data.tool_policy import (
        compile_model_io_rules,
        merge_model_io_rules,
    )

    sensitive = _keyword_block(
        {
            "id": "deny-codenames",
            "on": ["model.request"],
            "types": ["codenames"],
            "action": "deny",
        }
    )
    rules = merge_model_io_rules([rule("deny")], compile_model_io_rules(sensitive))
    fake = ScriptedFake(judge_secret)
    rt = runtime(
        _messages({"role": "user", "content": "status of Phoenix?"}),
        binding(fake),
        pool=pool,
    )
    decision = _evaluate(
        rules, rt, record=False, detector_config=detector_config_from(sensitive)
    )
    assert decision.action == "deny"
    assert decision.rule_id is not None and "deny-codenames" in decision.rule_id
    assert fake.calls == []


def test_merge_keeps_model_io_order_and_puts_classifier_rules_last() -> None:
    """protects=documented merge order; fails_when=model_io rules are
    reordered or a compiled classifier rule runs before a deterministic one;
    no_claim=evaluation (test above)."""
    from preloop.services.sensitive_data.tool_policy import (
        compile_model_io_rules,
        merge_model_io_rules,
    )

    deterministic_io = ModelIORule.model_validate(
        {
            "id": "io-first",
            "target": "model.request",
            "conditions": [{"expression": "text.size() > 0", "action": "notify"}],
        }
    )
    sensitive = _keyword_block(
        {
            "id": "sd-classifier",
            "on": ["model.request"],
            "classifiers": ["program_secrets"],
            "action": "deny",
        },
        {
            "id": "sd-keyword",
            "on": ["model.request"],
            "types": ["codenames"],
            "action": "deny",
        },
    )
    merged = merge_model_io_rules(
        [deterministic_io, rule("deny")], compile_model_io_rules(sensitive)
    )
    order = [r.id for r in merged]
    assert order[0] == "io-first"
    assert "sd-keyword" in order[1]
    assert order[2] == "classify-secrets"
    assert "sd-classifier" in order[3]


def test_deterministic_approval_hold_does_not_preempt_a_classifier_deny(
    pool: ClassifierPool,
) -> None:
    """protects=classifier deny over a sensitive_data approval hold;
    fails_when=a deterministic require_approval rule is hoisted before a
    model_io classifier deny, so approving the hold bypasses the deny;
    no_claim=none."""
    from preloop.services.sensitive_data.policy_store import detector_config_from
    from preloop.services.sensitive_data.tool_policy import (
        compile_model_io_rules,
        merge_model_io_rules,
    )

    sensitive = _keyword_block(
        {
            "id": "hold-codenames",
            "on": ["model.request"],
            "types": ["codenames"],
            "action": "require_approval",
            "approval_workflow": "security-review",
        }
    )
    rules = merge_model_io_rules([rule("deny")], compile_model_io_rules(sensitive))
    assert [r.id for r in rules][0] == "classify-secrets"
    rt = runtime(
        _messages({"role": "user", "content": f"Phoenix {CANARY} secret"}),
        binding(ScriptedFake(judge_secret)),
        pool=pool,
    )
    decision = _evaluate(
        rules, rt, record=False, detector_config=detector_config_from(sensitive)
    )
    assert decision.action == "deny"
    assert decision.rule_id == "classify-secrets"


def test_compiled_hold_runs_after_a_compiled_classifier_deny(
    pool: ClassifierPool,
) -> None:
    """protects=classifier deny over a sensitive_data approval hold in the
    same block; fails_when=a hold listed before a sensitive_data classifier
    rule ends the evaluation first; no_claim=none."""
    from preloop.services.sensitive_data.policy_store import detector_config_from
    from preloop.services.sensitive_data.tool_policy import (
        compile_model_io_rules,
        merge_model_io_rules,
    )

    sensitive = _keyword_block(
        {
            "id": "hold-codenames",
            "on": ["model.request"],
            "types": ["codenames"],
            "action": "require_approval",
            "approval_workflow": "security-review",
        },
        {
            "id": "deny-secrets",
            "on": ["model.request"],
            "classifiers": ["program_secrets"],
            "action": "deny",
        },
    )
    rules = merge_model_io_rules([], compile_model_io_rules(sensitive))
    rt = runtime(
        _messages({"role": "user", "content": f"Phoenix {CANARY} secret"}),
        binding(ScriptedFake(judge_secret)),
        pool=pool,
    )
    decision = _evaluate(
        rules, rt, record=False, detector_config=detector_config_from(sensitive)
    )
    assert decision.action == "deny"
    assert decision.rule_id is not None and "deny-secrets" in decision.rule_id


def test_compiled_classifier_hold_runs_after_a_compiled_classifier_deny(
    pool: ClassifierPool,
) -> None:
    """protects=classifier deny over a classifier approval hold in the same
    block; fails_when=a hold that binds a classifier, listed first, ends the
    evaluation before the deny; no_claim=none."""
    from preloop.services.sensitive_data.tool_policy import (
        compile_model_io_rules,
        merge_model_io_rules,
    )

    sensitive = _keyword_block(
        {
            "id": "hold-secrets",
            "on": ["model.request"],
            "classifiers": ["program_secrets"],
            "action": "require_approval",
            "approval_workflow": "security-review",
        },
        {
            "id": "deny-secrets",
            "on": ["model.request"],
            "classifiers": ["program_secrets"],
            "action": "deny",
        },
    )
    rules = merge_model_io_rules([], compile_model_io_rules(sensitive))
    rt = runtime(
        _messages({"role": "user", "content": f"{CANARY} secret"}),
        binding(ScriptedFake(judge_secret)),
        pool=pool,
    )
    decision = _evaluate(rules, rt, record=False)
    assert decision.action == "deny"
    assert decision.rule_id is not None and "deny-secrets" in decision.rule_id
