"""Locality check and the shared account-aware validation (#2760 section 2)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from preloop.services.classifier_detector.client import ClassifierUnavailableError
from preloop.services.classifier_detector.locality import (
    check_model,
    resolve_gateway_alias,
)
from preloop.services.classifier_detector.validation import check_policy_classifiers
from preloop.services.policy import PolicyDocument
from preloop.services.policy.loader import PolicyApplier
from preloop.services.policy.schema import ModelIORule, SensitiveDataConfig
from tests.services.classifier_detector.test_schema import _document


def _model(
    alias: str,
    *,
    endpoint_type: str = "direct",
    api_endpoint: Optional[str] = None,
    provider: str = "openai",
    local_flag: bool = False,
    enabled: bool = True,
) -> SimpleNamespace:
    meta: Dict[str, Any] = {"gateway": {"enabled": enabled, "model_alias": alias}}
    if local_flag:
        meta["local_inference"] = True
    return SimpleNamespace(
        id=uuid.uuid4(),
        account_id=uuid.uuid4(),
        provider_name=provider,
        model_identifier=alias.split("/")[-1],
        endpoint_type=endpoint_type,
        runner_id=uuid.uuid4() if endpoint_type == "runner" else None,
        api_endpoint=api_endpoint,
        meta_data=meta,
        model_parameters=None,
    )


@pytest.mark.parametrize(
    "model,local",
    [
        (_model("local-qwen", endpoint_type="runner"), True),
        (_model("marked", local_flag=True), True),
        (_model("ollama/qwen", provider="ollama"), True),
        (_model("hosted"), False),
        (_model("public", api_endpoint="https://api.example.com/v1"), False),
    ],
)
def test_locality_follows_uses_local_inference(model: Any, local: bool) -> None:
    """protects=section 2 locality rule; fails_when=a hosted model passes or a
    runner/marked/local-provider model fails; no_claim=private-network
    allowlists (covered by uses_local_inference's own tests)."""
    check = check_model(model, "alias")
    assert check.ok is local
    if not local:
        assert check.problem == "not_local"
        assert "not a local model" in check.message("classifier 'x'")


def test_alias_resolution_exact_then_suffix() -> None:
    """protects=alias resolution mirrors the gateway order; fails_when=an
    exact alias loses to a suffix match, or a disabled model resolves;
    no_claim=per-credential authorization."""
    suffix = _model("runner/qwen")
    exact = _model("qwen")
    disabled = _model("other", enabled=False)
    assert resolve_gateway_alias([suffix, exact], "qwen") is exact
    assert resolve_gateway_alias([suffix], "qwen") is suffix
    assert resolve_gateway_alias([disabled], "other") is None
    assert check_model(None, "nope").problem == "not_found"


def _patch_models(mocker: MockerFixture, rows: List[Any]) -> None:
    mocker.patch(
        "preloop.models.crud.ai_model.ai_model.get_all_for_account",
        return_value=rows,
    )


def test_hosted_classifier_model_is_an_error_naming_the_field(
    mocker: MockerFixture,
) -> None:
    """protects=AC1 locality rejection; fails_when=a classifier on a hosted
    model is accepted or the error lacks the field path; no_claim=HTTP status
    (endpoint tests)."""
    _patch_models(mocker, [_model("local-classifier")])
    policy = PolicyDocument.model_validate(_document())
    check = check_policy_classifiers(MagicMock(), uuid.uuid4(), policy)
    assert [error.path for error in check.errors] == [
        "$.sensitive_data.detectors.classifiers[0].model"
    ]
    assert "not a local model" in check.errors[0].message


def test_local_classifier_model_passes_with_a_phase_warning(
    mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """protects=AC1 accept path and the fail-closed notice; fails_when=a
    local model is rejected, or apply is silent that rules fail closed;
    no_claim=none."""
    _patch_models(mocker, [_model("local-classifier", endpoint_type="runner")])
    policy = PolicyDocument.model_validate(_document())
    monkeypatch.delenv("PRELOOP_CLASSIFIER_DETECTOR", raising=False)
    check = check_policy_classifiers(MagicMock(), uuid.uuid4(), policy)
    assert check.errors == []
    assert "PRELOOP_CLASSIFIER_DETECTOR is off" in check.warnings[0]
    monkeypatch.setenv("PRELOOP_CLASSIFIER_DETECTOR", "true")
    check = check_policy_classifiers(MagicMock(), uuid.uuid4(), policy)
    # Enforcement ships (#2760 Phases B and C): with the flag on there is
    # nothing to warn about.
    assert check.warnings == []


def test_model_io_only_document_resolves_against_the_stored_block(
    mocker: MockerFixture,
) -> None:
    """protects=AC1 unknown name when the classifier lives in the stored
    block; fails_when=a model_io-only upload naming a missing classifier is
    accepted; no_claim=none."""
    doc = _document()
    del doc["sensitive_data"]
    policy = PolicyDocument.model_validate(doc)
    mocker.patch(
        "preloop.services.sensitive_data.policy_store.load_sensitive_data_config",
        return_value=SensitiveDataConfig(),
    )
    check = check_policy_classifiers(MagicMock(), uuid.uuid4(), policy)
    assert [error.path for error in check.errors] == [
        "$.model_io[0].detectors.classifier.name"
    ]


def test_new_block_cannot_drop_a_classifier_stored_rules_use(
    mocker: MockerFixture,
) -> None:
    """protects=stored rules keep resolving; fails_when=a sensitive_data-only
    upload removes a classifier a stored model_io rule still binds;
    no_claim=none."""
    _patch_models(mocker, [_model("local-classifier", endpoint_type="runner")])
    stored = ModelIORule.model_validate(
        {
            "id": "stored",
            "target": "model.request",
            "detectors": {"classifier": {"name": "gone"}},
            "conditions": [
                {"expression": "classifier.flagged == true", "action": "deny"}
            ],
        }
    )
    mocker.patch(
        "preloop.services.model_content_policy.load_model_io_rules",
        return_value=[stored],
    )
    doc = _document()
    del doc["model_io"]
    policy = PolicyDocument.model_validate(doc)
    check = check_policy_classifiers(MagicMock(), uuid.uuid4(), policy)
    assert len(check.errors) == 1
    assert "Stored model_io rule 'stored'" in check.errors[0].message


def test_policy_applier_uses_the_same_check(mocker: MockerFixture) -> None:
    """protects=AC1 apply == validate == upload; fails_when=PolicyApplier
    accepts what the shared check rejects; no_claim=other reference checks."""
    _patch_models(mocker, [_model("local-classifier")])
    for name in (
        "preloop.models.crud.crud_mcp_server.get_active_by_account",
        "preloop.models.crud.crud_approval_workflow.get_names_by_account",
    ):
        mocker.patch(name, return_value=[] if "server" in name else set())
    mocker.patch(
        "preloop.services.model_content_policy.load_model_io_rules", return_value=[]
    )
    applier = PolicyApplier(MagicMock(), uuid.uuid4())
    result = applier.apply(PolicyDocument.model_validate(_document()), dry_run=True)
    assert not result.success
    assert any(
        error.startswith("$.sensitive_data.detectors.classifiers[0].model")
        for error in result.errors
    ), result.errors


def test_transport_rechecks_locality(mocker: MockerFixture) -> None:
    """protects=section 2 (re-check at evaluation time); fails_when=a model
    edited to a hosted endpoint after apply is still called; no_claim=none."""
    from preloop.services.classifier_detector.transport import build_local_transport

    _patch_models(mocker, [_model("local-classifier")])
    with pytest.raises(ClassifierUnavailableError) as info:
        build_local_transport(MagicMock(), uuid.uuid4(), "local-classifier")
    assert info.value.reason == "model_not_local"
    _patch_models(mocker, [])
    with pytest.raises(ClassifierUnavailableError) as info:
        build_local_transport(MagicMock(), uuid.uuid4(), "local-classifier")
    assert info.value.reason == "model_missing"


def test_runner_transport_sends_a_schema_call_without_tools(
    mocker: MockerFixture,
) -> None:
    """protects=section 2 provider path; fails_when=the runner body lacks
    temperature 0, the schema, or carries tools; no_claim=runner behaviour."""
    from preloop.services.classifier_detector.client import ClassifierCall
    from preloop.services.classifier_detector.transport import build_local_transport

    model = _model("local-classifier", endpoint_type="runner")
    _patch_models(mocker, [model])
    reply = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=3),
    )
    completion = mocker.patch(
        "preloop.services.runner_model_proxy.runner_completion", return_value=reply
    )
    transport = build_local_transport(MagicMock(), model.account_id, "local-classifier")
    out = transport(
        ClassifierCall(
            model_alias="local-classifier",
            messages=[{"role": "user", "content": "x"}],
            response_format={"type": "json_schema"},
            max_tokens=72,
            timeout_s=5.0,
            metadata={"purpose": "policy_classifier"},
        )
    )
    body = completion.call_args.args[1]
    assert body["temperature"] == 0
    assert body["response_format"] == {"type": "json_schema"}
    assert body["stream"] is False
    assert "tools" not in body
    assert completion.call_args.kwargs["total_seconds"] == 5.0
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert (out.content, out.prompt_tokens, out.completion_tokens) == ("{}", 12, 3)


def test_runner_transport_keeps_operator_template_kwargs_but_disables_thinking(
    mocker: MockerFixture,
) -> None:
    """protects=thinking off for classifier calls on a runner model;
    fails_when=an operator's enable_thinking=true reaches the classifier
    call, or their other template keys are dropped; no_claim=server
    behaviour."""
    from preloop.services.classifier_detector.client import ClassifierCall
    from preloop.services.classifier_detector.transport import _runner_transport

    model = _model("local-classifier", endpoint_type="runner")
    model.model_parameters = {
        "chat_template_kwargs": {"enable_thinking": True, "custom": "kept"}
    }
    reply = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="", reasoning_content="hmm")
            )
        ],
        usage=None,
    )
    completion = mocker.patch(
        "preloop.services.runner_model_proxy.runner_completion", return_value=reply
    )
    out = _runner_transport(model)(
        ClassifierCall(
            model_alias="local-classifier",
            messages=[{"role": "user", "content": "x"}],
            response_format={"type": "json_schema"},
            max_tokens=72,
            timeout_s=5.0,
            metadata={},
        )
    )
    body = completion.call_args.args[1]
    assert body["chat_template_kwargs"] == {
        "enable_thinking": False,
        "custom": "kept",
    }
    assert out.content == ""
    assert out.reasoning is True


@pytest.mark.parametrize(
    ("litellm_model", "expect_kwargs"),
    [("openai/qwen", True), ("anthropic/claude", False)],
)
def test_endpoint_transport_disables_thinking_on_openai_compatible_routes(
    mocker: MockerFixture, litellm_model: str, expect_kwargs: bool
) -> None:
    """protects=thinking off through litellm for llama.cpp/vLLM endpoints;
    fails_when=extra_body lacks enable_thinking=false on an OpenAI-compatible
    route, or a top-level copy is left beside it; no_claim=other routes."""
    import litellm

    from preloop.services.classifier_detector.client import ClassifierCall
    from preloop.services.classifier_detector.transport import _endpoint_transport

    model = _model("local-classifier")
    mocker.patch(
        "preloop.services.model_credentials.resolve_model_call_credentials",
        return_value=MagicMock(),
    )
    mocker.patch(
        "preloop.services.model_credentials.build_aux_kwargs",
        return_value={"chat_template_kwargs": {"enable_thinking": True}},
    )
    mocker.patch(
        "preloop.services.litellm_routing.to_litellm_model",
        return_value=litellm_model,
    )
    reply = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
        usage=None,
    )
    completion = mocker.patch.object(litellm, "completion", return_value=reply)
    _endpoint_transport(MagicMock(), model)(
        ClassifierCall(
            model_alias="local-classifier",
            messages=[{"role": "user", "content": "x"}],
            response_format={"type": "json_schema"},
            max_tokens=72,
            timeout_s=5.0,
            metadata={},
        )
    )
    kwargs = completion.call_args.kwargs
    if expect_kwargs:
        assert kwargs["extra_body"]["chat_template_kwargs"] == {
            "enable_thinking": False
        }
        assert "chat_template_kwargs" not in kwargs
    else:
        assert "chat_template_kwargs" not in kwargs.get("extra_body", {})
