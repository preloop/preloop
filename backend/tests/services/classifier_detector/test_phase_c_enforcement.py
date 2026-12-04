"""Phase C: tool targets and segment redaction (#2760 section 8, #2763).

Every classifier is a scripted fake; no model or provider is called.
"""

from __future__ import annotations

import copy
import logging
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from preloop.services.classifier_detector.cache import VerdictCache
from preloop.services.classifier_detector.client import ClassifierPool
from preloop.services.classifier_detector.runtime import (
    ClassifierRuntime,
    tool_target_segment,
)
from preloop.services.classifier_detector.segments import extract_request_segments
from preloop.services.dynamic_fastmcp import _segment_redacted_result
from preloop.services.model_content_policy import (
    evaluate_model_io,
    redact_request_segments,
)
from preloop.services.model_gateway_auth import ModelGatewayAuthContext
from preloop.services.openai_gateway import OpenAIGatewayService
from preloop.services.policy.schema import SensitiveDataConfig
from preloop.services.sensitive_data.tool_policy import evaluate_tool_target
from tests.services.classifier_detector.fakes import (
    MemoryStateStore,
    MemoryVerdictStore,
    ScriptedFake,
    judge_secret,
)
from tests.services.classifier_detector.phase_b import (
    ACCOUNT_ID,
    binding,
    rule,
    runtime,
)

CANARY = "SECRET-CANARY-4b1d-plover"
SESSION = uuid.UUID("00000000-0000-4000-8000-00000000c0de")

CLASSIFIER = {
    "name": "program_secrets",
    "model": "local-classifier",
    "policy": "Flag internal program names.",
    "categories": [{"name": "program_name", "description": "A program"}],
}


def _redact_rule(**overrides: Any) -> Any:
    return rule("redact", redact_upstream=True, **overrides)


def _agent_turn() -> List[Dict[str, Any]]:
    """A tool round trip with a flagged tool result."""
    return [
        {"role": "system", "content": "you are an agent"},
        {"role": "user", "content": "read the notes file"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": f"notes: {CANARY}"},
        {"role": "user", "content": "now summarise them"},
    ]


def _sensitive(rule_spec: Dict[str, Any]) -> SensitiveDataConfig:
    return SensitiveDataConfig.model_validate(
        {"detectors": {"classifiers": [CLASSIFIER]}, "rules": [rule_spec]}
    )


def _tool_runtime(
    fake: Optional[ScriptedFake] = None,
    *,
    store: Optional[MemoryVerdictStore] = None,
    cache: Optional[VerdictCache] = None,
    **binding_overrides: Any,
) -> ClassifierRuntime:
    bound = binding(fake, **binding_overrides)
    return ClassifierRuntime(
        account_id=ACCOUNT_ID,
        segments=[],
        bindings={bound.name: bound},
        store=store if store is not None else MemoryVerdictStore(),
        state=MemoryStateStore(),
        cache=cache if cache is not None else VerdictCache(),
        pool=ClassifierPool(max_workers=4),
    )


# --- segment redaction on model.request ------------------------------------


def test_redact_rule_replaces_flagged_tool_result_and_keeps_pairing(
    pool: ClassifierPool,
) -> None:
    """protects=section 8 (a flagged tool-result segment is replaced by
    [REDACTED:<category>]; role, tool_call_id and the assistant tool_calls
    stay, so tool-call pairing holds; clean segments are untouched);
    fails_when=the canary reaches the upstream messages, a message is
    dropped or reordered, or a clean message changes; no_claim=provider
    request formats other than normalized chat messages."""
    messages = _agent_turn()
    original = copy.deepcopy(messages)
    rt = runtime(messages, binding(ScriptedFake(judge_secret)), pool=pool)
    decision = evaluate_model_io(
        rules=[_redact_rule()],
        target="model.request",
        text="\n".join(seg.text for seg in rt.segments),
        classifier_runtime=rt,
        record=False,
    )
    assert decision.action == "redact"
    # The assistant turn has no text, so the tool result is segment 3.
    assert decision.upstream_redaction_segments() == [(3, "program_name")]
    assert redact_request_segments(messages, {}, decision.upstream_redaction_segments())
    assert CANARY not in repr(messages)
    assert messages[3] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "[REDACTED:program_name]",
    }
    assert [m for i, m in enumerate(messages) if i != 3] == [
        m for i, m in enumerate(original) if i != 3
    ]


def test_every_copy_of_a_flagged_segment_is_replaced(pool: ClassifierPool) -> None:
    """protects=section 8 when the same flagged text appears twice (one cache
    key, two positions); fails_when=the second copy reaches upstream;
    no_claim=none."""
    messages = [
        {"role": "user", "content": f"first {CANARY}"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": f"first {CANARY}"},
    ]
    rt = runtime(messages, binding(ScriptedFake(judge_secret)), pool=pool)
    decision = evaluate_model_io(
        rules=[_redact_rule()],
        target="model.request",
        text="",
        classifier_runtime=rt,
        record=False,
    )
    assert (
        redact_request_segments(messages, {}, decision.upstream_redaction_segments())
        == 2
    )
    assert CANARY not in repr(messages)
    assert messages[1] == {"role": "assistant", "content": "ok"}


def test_list_content_keeps_block_shape() -> None:
    """protects=structure of list contents (text parts keep their type and
    ids; a nested tool_result block keeps tool_use_id; images stay);
    fails_when=a block is dropped or its non-text keys change, or the
    positions disagree with extract_request_segments; no_claim=none."""
    messages: List[Any] = [
        {"role": "user", "content": ""},
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "tu_1", "content": CANARY},
                {"type": "image_url", "image_url": {"url": "https://example.com/x"}},
            ],
        },
    ]
    segments = extract_request_segments(messages)
    assert [seg.index for seg in segments] == [1]  # the empty message is skipped
    assert redact_request_segments(messages, {}, [(1, None)]) == 1
    assert messages[1]["content"] == [
        {
            "type": "tool_result",
            "tool_use_id": "tu_1",
            "content": "[REDACTED:sensitive]",
        },
        {"type": "image_url", "image_url": {"url": "https://example.com/x"}},
    ]
    payload = {"input": CANARY}
    assert redact_request_segments([], payload, [(1, "program_name")]) == 1
    assert payload["input"] == "[REDACTED:program_name]"


def test_unavailable_classifier_on_a_redact_rule_fails_closed(
    pool: ClassifierPool,
) -> None:
    """protects=section 6 for redact rules (a redact rule cannot rewrite what
    it could not judge, so unavailability follows on_detector_timeout instead
    of being skipped like notify); fails_when=an unavailable classifier lets
    the segment pass unredacted under the default; no_claim=none."""
    messages = _agent_turn()
    decision = evaluate_model_io(
        rules=[_redact_rule()],
        target="model.request",
        text="",
        classifier_runtime=runtime(
            messages, binding(unavailable="model_not_local"), pool=pool
        ),
        record=False,
    )
    assert decision.action == "deny"
    assert decision.detector_summary["classifier.unavailable"] == "model_not_local"
    allowed = evaluate_model_io(
        rules=[_redact_rule(on_detector_timeout="allow")],
        target="model.request",
        text="",
        classifier_runtime=runtime(
            messages, binding(unavailable="model_not_local"), pool=pool
        ),
        record=False,
    )
    assert allowed.action == "allow"
    assert allowed.upstream_redaction_segments() == []


def test_gateway_sends_the_redacted_request_upstream() -> None:
    """protects=section 8 end to end through the gateway (the provider gets
    the marker, never the canary, and the request still goes out);
    fails_when=the provider sees the canary or is not called;
    no_claim=classifier model resolution (bindings are faked)."""
    seen = _gateway_run([_redact_rule()])
    assert "error" not in seen
    assert len(seen["provider"]) == 1
    assert CANARY not in repr(seen["provider"])
    assert "[REDACTED:program_name]" in repr(seen["provider"])


# --- tool.args / tool.result -----------------------------------------------


def _tool_rule(**overrides: Any) -> Dict[str, Any]:
    spec: Dict[str, Any] = {
        "id": "hold-program-secrets",
        "on": ["tool.args", "tool.result"],
        "classifiers": ["program_secrets"],
        "action": "deny",
    }
    spec.update(overrides)
    return spec


def _evaluate_tool(
    config: SensitiveDataConfig,
    target: str,
    payload: Any,
    rt: Optional[ClassifierRuntime],
    **kwargs: Any,
) -> Any:
    return evaluate_tool_target(
        config=config,
        detector_config=None,
        target=target,
        payload=payload,
        tool_name="send_note",
        server_name="preloop-mcp",
        managed_agent_id=None,
        record=False,
        classifier_runtime=rt,
        **kwargs,
    )


@pytest.mark.parametrize("target", ["tool.args", "tool.result"])
def test_tool_target_denies_on_a_flagged_payload(target: str) -> None:
    """protects=Phase C tool targets (a classifier rule on tool.args /
    tool.result now judges the payload instead of failing closed as
    not_enforced); fails_when=a flagged payload is allowed or a clean one
    denied, or the summary carries the canary; no_claim=MCP wiring (see
    test_tool_wiring_*)."""
    config = _sensitive(_tool_rule())
    payload: Any = {"body": f"plan {CANARY}"} if target == "tool.args" else CANARY
    fake = ScriptedFake(judge_secret)
    denied = _evaluate_tool(config, target, payload, _tool_runtime(fake))
    assert denied.action == "deny"
    summary = denied.detector_summary()
    assert summary["classifier.category"] == "program_name"
    assert "classifier.unavailable" not in summary
    assert CANARY not in repr(summary)
    clean: Any = {"body": "plan lunch"} if target == "tool.args" else "lunch"
    assert _evaluate_tool(config, target, clean, _tool_runtime(fake)).action == "allow"
    assert len(fake.calls) == 2


def test_tool_target_unavailable_follows_fail_mode() -> None:
    """protects=AC5 on tool targets (unavailable denies under the default,
    allows under allow, notify-only is skipped; no runtime is unavailable);
    fails_when=an unavailable classifier reads as clean under deny;
    no_claim=none."""
    payload = {"body": CANARY}
    deny = _evaluate_tool(
        _sensitive(_tool_rule()),
        "tool.args",
        payload,
        _tool_runtime(unavailable="model_not_local"),
    )
    assert deny.action == "deny"
    assert deny.detector_summary()["classifier.unavailable"] == "model_not_local"
    no_runtime = _evaluate_tool(_sensitive(_tool_rule()), "tool.args", payload, None)
    assert no_runtime.action == "deny"
    allow = _evaluate_tool(
        _sensitive(_tool_rule(on_detector_timeout="allow")),
        "tool.args",
        payload,
        _tool_runtime(unavailable="model_not_local"),
    )
    assert allow.action == "allow"
    notify = _evaluate_tool(
        _sensitive(_tool_rule(action="notify")),
        "tool.args",
        payload,
        _tool_runtime(unavailable="model_not_local"),
    )
    assert notify.action == "allow" and not notify.notices


def test_tool_result_redact_replaces_the_whole_result() -> None:
    """protects=section 8 on tool.result (the agent receives
    [REDACTED:<category>] as a normal, non-error result); fails_when=the
    canary reaches the agent or the result becomes an error; no_claim=none."""
    config = _sensitive(
        _tool_rule(on=["tool.result"], action="redact", redact_upstream=True)
    )
    outcome = _evaluate_tool(
        config, "tool.result", CANARY, _tool_runtime(ScriptedFake(judge_secret))
    )
    assert outcome.action == "redact"
    assert outcome.segment_redaction_category() == "program_name"
    redacted = _segment_redacted_result(SimpleNamespace(is_error=False), "program_name")
    assert [block.text for block in redacted.content] == ["[REDACTED:program_name]"]
    assert not redacted.is_error
    assert CANARY not in repr(redacted)


def test_tool_result_verdict_is_shared_with_the_next_model_request(
    pool: ClassifierPool,
) -> None:
    """protects=the latency contract across paths (a tool result judged on
    tool.result is keyed like the role: tool message that later carries it,
    so the next model.request needs no call for it); fails_when=the
    model.request classifies the tool result again; no_claim=other roles."""
    store = MemoryVerdictStore()
    cache = VerdictCache()
    fake = ScriptedFake(judge_secret)
    config = _sensitive(_tool_rule(on=["tool.result"]))
    result = SimpleNamespace(content=[SimpleNamespace(text=f"notes: {CANARY}")])
    _evaluate_tool(
        config, "tool.result", result, _tool_runtime(fake, store=store, cache=cache)
    )
    assert len(fake.calls) == 1
    segment = tool_target_segment("tool.result", result)
    assert segment is not None and segment.role == "tool"
    messages = [{"role": "tool", "tool_call_id": "c", "content": f"notes: {CANARY}"}]
    # Same durable store, a cold LRU: the verdict comes from the store.
    rt = runtime(messages, binding(fake), store=store, pool=pool)
    decision = evaluate_model_io(
        rules=[rule()],
        target="model.request",
        text="",
        classifier_runtime=rt,
        record=False,
    )
    assert decision.action == "deny"
    assert len(fake.calls) == 1


def test_tool_notice_and_audit_hold_no_text(caplog: pytest.LogCaptureFixture) -> None:
    """protects=AC7 on tool targets (notice excerpt is synthesised; the audit
    row carries the classifier summary and a hash; logs at INFO+ hold no
    text); fails_when=the canary reaches a notice, audit row or log;
    no_claim=OTel (covered by the usage/OTel canary test)."""
    caplog.set_level(logging.INFO)
    config = _sensitive(_tool_rule(action="notify"))
    notices: List[Any] = []
    audits: List[Dict[str, Any]] = []
    with (
        patch(
            "preloop.services.sensitive_data.tool_policy.schedule_policy_notice",
            side_effect=notices.append,
        ),
        patch(
            "preloop.services.policy_evaluator._log_policy_decision_async",
            side_effect=lambda **kw: audits.append(kw),
        ),
    ):
        outcome = evaluate_tool_target(
            config=config,
            detector_config=None,
            target="tool.args",
            payload={"body": CANARY},
            tool_name="send_note",
            server_name="preloop-mcp",
            managed_agent_id=None,
            account_id=ACCOUNT_ID,
            classifier_runtime=_tool_runtime(ScriptedFake(judge_secret)),
        )
    assert outcome.action == "notify"
    assert len(notices) == 1 and len(audits) == 1
    assert notices[0].excerpt.startswith("send_note: classifier program_secrets:")
    assert audits[0]["extra_details"]["detector_summary"]["classifier.flagged"]
    for blob in (repr(notices), repr(audits), caplog.text):
        assert CANARY not in blob


def test_tool_wiring_builds_a_runtime_only_for_classifier_rules() -> None:
    """protects=the MCP path wiring (a classifier rule in scope gets a
    runtime resolved in its own session; a rule without one never opens a
    session); fails_when=classifier rules reach evaluation without a runtime
    or plain rules resolve classifiers; no_claim=binding resolution."""
    from preloop.services import dynamic_fastmcp

    config = _sensitive(_tool_rule())
    fake_runtime = _tool_runtime(ScriptedFake(judge_secret))
    with (
        patch.object(dynamic_fastmcp, "get_db", return_value=iter([MagicMock()])),
        patch(
            "preloop.services.classifier_detector.runtime.prepare_tool_runtime",
            return_value=fake_runtime,
        ) as prepare,
    ):
        outcome = dynamic_fastmcp._evaluate_sensitive_tool_target(
            config=config,
            detector_config=None,
            target="tool.args",
            payload={"body": CANARY},
            tool_name="send_note",
            server_name="preloop-mcp",
            managed_agent_id=None,
            runtime_session_id=str(SESSION),
            record=False,
        )
    assert outcome.action == "deny"
    assert outcome.classifier_runtime is fake_runtime
    assert prepare.call_args.kwargs["runtime_session_id"] == SESSION
    assert prepare.call_args.kwargs["names"] == ["program_secrets"]

    plain = SensitiveDataConfig.model_validate(
        {
            "rules": [
                {
                    "id": "cards",
                    "on": ["tool.args"],
                    "types": ["credit_card"],
                    "action": "deny",
                }
            ]
        }
    )
    with patch.object(dynamic_fastmcp, "get_db") as get_db:
        outcome = dynamic_fastmcp._evaluate_sensitive_tool_target(
            config=plain,
            detector_config=None,
            target="tool.args",
            payload={"body": "hello"},
            tool_name="send_note",
            server_name="preloop-mcp",
            managed_agent_id=None,
            runtime_session_id=None,
            record=False,
        )
    get_db.assert_not_called()
    assert outcome.action == "allow"


# --- usage and OTel canary sweep (AC7) ---------------------------------------


def _gateway_run(rules: List[Any]) -> Dict[str, Any]:
    """Send one request with a canary through the gateway; record what the
    usage writer and the OTel exporters were given."""
    service = OpenAIGatewayService(
        MagicMock(),
        ModelGatewayAuthContext(
            token="token", user=SimpleNamespace(id="user-1", account_id=str(ACCOUNT_ID))
        ),
    )
    from preloop.models.models import AIModel

    # A transient row, never added to a session: the real usage recorder
    # reads many model attributes.
    model = AIModel(
        id=uuid.UUID("00000000-0000-4000-8000-0000000000a1"),
        name="gpt-5",
        provider_name="openai",
        model_identifier="gpt-5",
        account_id=ACCOUNT_ID,
        meta_data={},
        model_parameters={},
    )
    seen: Dict[str, Any] = {"provider": [], "usage": None, "otel": [], "index": []}

    def provider(*args: Any, **kwargs: Any) -> Any:
        seen["provider"].append(copy.deepcopy((args, kwargs)))
        return {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "model": "gpt-5",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "done"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
        }

    sensitive = SensitiveDataConfig.model_validate(
        {"detectors": {"classifiers": [CLASSIFIER]}}
    )
    crud_usage = MagicMock()
    crud_usage.get_previous_gateway_input.return_value = None
    with (
        patch.object(service, "_resolve_requested_model", return_value=model),
        patch.object(service, "_check_budget", return_value=None),
        patch("preloop.services.openai_gateway.crud_api_usage", crud_usage),
        patch.object(service, "_emit_gateway_request_started"),
        patch.object(service, "_call_litellm", side_effect=provider),
        patch(
            "preloop.services.model_content_policy.load_gateway_policy_blocks",
            return_value=(rules, sensitive),
        ),
        patch(
            "preloop.services.classifier_detector.runtime.resolve_bindings",
            return_value={"program_secrets": binding(ScriptedFake(judge_secret))},
        ),
        patch(
            "preloop.services.classifier_detector.runtime.DbVerdictStore",
            return_value=MemoryVerdictStore(),
        ),
        patch("preloop.services.model_content_policy._audit_redaction"),
        patch(
            "preloop.services.model_content_policy._record_blocking_hit",
        ),
        patch(
            "preloop.services.openai_gateway.index_gateway_interaction",
            side_effect=lambda *a, **k: seen["index"].append(copy.deepcopy(k)),
        ),
        patch(
            "preloop.services.otel_export.emit_gateway_usage",
            side_effect=lambda *a, **k: seen["otel"].append((a, k)),
        ),
        patch(
            "preloop.services.otel_export.emit_tool_call",
            side_effect=lambda *a, **k: seen["otel"].append((a, k)),
        ),
    ):
        try:
            service.create_chat_completion(
                {"model": "gpt-5", "messages": _agent_turn()}
            )
        except Exception as exc:  # noqa: BLE001 - deny raises; redact returns
            seen["error"] = exc
    # What the usage row is written from (the real recorder ran).
    seen["usage"] = crud_usage.log_gateway_request.call_args_list
    assert seen["usage"], "the request wrote no usage row"
    return seen


@pytest.mark.parametrize("action", ["deny", "redact"])
def test_canary_never_reaches_usage_or_otel(action: str) -> None:
    """protects=AC7 for usage records and OTel spans (classifier calls write
    neither; the request's own usage record and spans carry no scanned text
    when a classifier rule denies or redacts); fails_when=the canary appears
    in any argument given to the usage writer or an OTel exporter;
    no_claim=body capture of allowed, unflagged requests (captures follow the
    account's capture settings)."""
    rules = [_redact_rule()] if action == "redact" else [rule()]
    seen = _gateway_run(rules)
    assert CANARY not in repr(seen["usage"])
    assert CANARY not in repr(seen["otel"])
    # The interaction search document is written from the request payload.
    assert CANARY not in repr(seen["index"])
    if action == "redact":
        assert len(seen["provider"]) == 1
        assert CANARY not in repr(seen["provider"])
    else:
        assert seen["provider"] == []


# --- review follow-ups --------------------------------------------------------


def test_clean_classifier_does_not_suppress_type_redaction(
    pool: ClassifierPool,
) -> None:
    """protects=deterministic redaction on a rule with types and classifiers
    (``pii.found || classifier.flagged``): an email found by the type scan is
    redacted when the classifier is clean; fails_when=the hit carries no
    types and the email reaches upstream; no_claim=none."""
    from preloop.services.sensitive_data.tool_policy import compile_model_io_rules

    config = SensitiveDataConfig.model_validate(
        {
            "detectors": {"classifiers": [CLASSIFIER]},
            "rules": [
                {
                    "id": "mixed",
                    "on": ["model.request"],
                    "types": ["email"],
                    "classifiers": ["program_secrets"],
                    "action": "redact",
                    "redact_upstream": True,
                }
            ],
        }
    )
    messages = [{"role": "user", "content": "write to jane.doe@example.com"}]
    rt = runtime(messages, binding(ScriptedFake(judge_secret)), pool=pool)
    decision = evaluate_model_io(
        rules=compile_model_io_rules(config),
        target="model.request",
        text=messages[0]["content"],
        classifier_runtime=rt,
        record=False,
    )
    assert decision.action == "redact"
    assert decision.upstream_redaction_types() == ["email"]
    assert decision.upstream_redaction_segments() == []


def test_responses_and_anthropic_payloads_are_rewritten() -> None:
    """protects=segment redaction on ingress shapes the gateway forwards as
    they arrived (Responses ``input`` items with function_call_output,
    Anthropic ``system`` and ``tool_result`` blocks); fails_when=the canary
    stays in the provider payload or an id/role/type key changes;
    no_claim=end-to-end ingress handlers (the walk is shape-agnostic)."""
    from preloop.services.model_content_policy import redact_payload_segments

    texts = {f"notes: {CANARY}": "program_name"}
    responses = {
        "input": [
            {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
            {
                "type": "function_call",
                "call_id": "c1",
                "name": "read",
                "arguments": "{}",
            },
            {
                "type": "function_call_output",
                "call_id": "c1",
                "output": f"notes: {CANARY}",
            },
        ]
    }
    assert redact_payload_segments(responses, texts) == 1
    assert responses["input"][2] == {
        "type": "function_call_output",
        "call_id": "c1",
        "output": "[REDACTED:program_name]",
    }
    anthropic = {
        "system": f"notes: {CANARY}",
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "tu_1",
                        "content": [{"type": "text", "text": f"notes: {CANARY}"}],
                    }
                ],
            }
        ],
    }
    assert redact_payload_segments(anthropic, texts) == 2
    assert CANARY not in repr(anthropic) and CANARY not in repr(responses)
    block = anthropic["messages"][0]["content"][0]
    assert block["tool_use_id"] == "tu_1" and block["type"] == "tool_result"


def test_redaction_that_cannot_reach_the_payload_denies() -> None:
    """protects=fail closed when segment redaction cannot rewrite the
    provider payload, and AC7 for that deny (the payload is withheld from
    the usage recorder's search documents); fails_when=the request proceeds
    with flagged text or the withhold flag stays unset; no_claim=none."""
    from preloop.services.model_content_policy import (
        ModelIODecision,
        RedactionHit,
        _redact_segments_everywhere,
    )
    from preloop.services.model_gateway_errors import ModelGatewayAPIError

    gateway = SimpleNamespace(
        _classifier_runtime=None,
        auth_context=SimpleNamespace(account_id=ACCOUNT_ID),
    )
    decision = ModelIODecision(
        action="redact",
        redactions=[
            RedactionHit(
                rule_id="r",
                types=[],
                counts={},
                redact_upstream=True,
                segments=[(1, "program_name")],
            )
        ],
    )
    # The flagged text is embedded inside a larger string the walk does not
    # own (it never matches a whole node), so it survives the rewrite.
    messages: List[Any] = [{"role": "user", "content": f"notes: {CANARY}"}]
    payload = {"prompt_cache": {"note": f"prefix notes: {CANARY} suffix"}}
    with pytest.raises(ModelGatewayAPIError):
        _redact_segments_everywhere(
            gateway, decision, messages, payload, [(1, "program_name")], "openai"
        )
    # The denied request's payload is withheld from at-rest indexes.
    assert gateway._withhold_request_payload is True


def test_unavailable_tool_classifier_is_attributed_by_name() -> None:
    """protects=the Attention count for tool-only classifiers (the audit
    summary of an unavailable tool decision names the classifier);
    fails_when=classifier.name is missing; no_claim=the endpoint query."""
    outcome = _evaluate_tool(
        _sensitive(_tool_rule()),
        "tool.result",
        CANARY,
        _tool_runtime(unavailable="model_not_local"),
    )
    summary = outcome.detector_summary()
    assert summary["classifier.unavailable"] == "model_not_local"
    assert summary["classifier.name"] == "program_secrets"
