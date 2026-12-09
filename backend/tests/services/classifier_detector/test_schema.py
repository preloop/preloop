"""Classifier configuration schema (#2760 sections 1 and 8)."""

from __future__ import annotations

import copy
from typing import Any, Dict

import pytest
from pydantic import ValidationError

from preloop.services.policy import PolicyDocument
from preloop.services.policy.loader import load_policy_from_string

CLASSIFIER: Dict[str, Any] = {
    "name": "program_secrets",
    "model": "local-classifier",
    "policy": "Flag internal programs, network layouts and unreleased designs.",
    "categories": [
        {"name": "program_name", "description": "An internal program"},
        {"name": "network_description", "description": "Internal networks"},
        {"name": "unreleased_design", "description": "A design not yet public"},
    ],
    "examples": [
        {
            "text": "the Tidewater antenna rework is slipping to March",
            "verdict": "sensitive",
            "category": "program_name",
        },
        {"text": "antenna gain falls off with distance", "verdict": "clean"},
    ],
    "threshold": 0.7,
    "timeout_ms": 10000,
    "max_chunk_chars": 8000,
    "scan_roles": ["user", "tool", "system"],
    "skip_local_destinations": True,
    "approver_view": "redacted",
}


def _document(**overrides: Any) -> Dict[str, Any]:
    """The spec's section-1 document, with top-level overrides."""
    doc: Dict[str, Any] = {
        "version": "1.0",
        "metadata": {"name": "classifier"},
        "sensitive_data": {
            "detectors": {"classifiers": [copy.deepcopy(CLASSIFIER)]},
            "rules": [
                {
                    "id": "hold-program-secrets",
                    "on": ["model.request", "tool.args", "tool.result"],
                    "classifiers": ["program_secrets"],
                    "action": "require_approval",
                }
            ],
        },
        "model_io": [
            {
                "id": "deny-program-secrets",
                "target": "model.request",
                "detectors": {
                    "classifier": {"name": "program_secrets"},
                    "injection": True,
                },
                "conditions": [
                    {
                        "expression": (
                            "classifier.flagged == true && classifier.confidence >= 0.9"
                        ),
                        "action": "deny",
                    },
                    {
                        "expression": (
                            "classifier.flagged == true || injection.score > 0.7"
                        ),
                        "action": "require_approval",
                    },
                ],
            }
        ],
    }
    doc.update(overrides)
    return doc


def _classifier(**overrides: Any) -> Dict[str, Any]:
    raw = copy.deepcopy(CLASSIFIER)
    raw.update(overrides)
    return raw


def _with_classifier(classifier: Dict[str, Any]) -> Dict[str, Any]:
    doc = _document()
    doc["sensitive_data"]["detectors"]["classifiers"] = [classifier]
    return doc


def test_spec_section_one_document_is_accepted() -> None:
    """protects=AC1 accept path; fails_when=the spec's YAML is rejected or a
    field is dropped; no_claim=account-aware checks (locality) run here."""
    policy = PolicyDocument.model_validate(_document())
    assert policy.sensitive_data is not None
    classifier = policy.sensitive_data.classifier("program_secrets")
    assert classifier is not None
    assert classifier.threshold == 0.7
    assert classifier.scan_roles == ["user", "tool", "system"]
    assert classifier.category_names()[-1] == "classifier_manipulation"
    assert policy.model_io is not None
    assert policy.model_io[0].classifier_name() == "program_secrets"
    assert policy.sensitive_data.rules[0].scans_types() is False


@pytest.mark.parametrize(
    "overrides,field",
    [
        ({"policy": "x" * 4001}, "policy"),
        (
            {
                "examples": [{"text": "t", "verdict": "clean"}] * 21,
            },
            "examples",
        ),
        ({"examples": [{"text": "x" * 1001, "verdict": "clean"}]}, "text"),
        (
            {"categories": [{"name": f"c{i}", "description": "d"} for i in range(17)]},
            "categories",
        ),
        ({"timeout_ms": 999}, "timeout_ms"),
        ({"timeout_ms": 120_001}, "timeout_ms"),
        ({"threshold": 1.5}, "threshold"),
    ],
)
def test_limits_are_rejected_naming_the_field(
    overrides: Dict[str, Any], field: str
) -> None:
    """protects=AC1 limits; fails_when=a limit from section 1 is not enforced
    or the error does not name the field; no_claim=exact wording."""
    policy, result = load_policy_from_string(
        __import__("json").dumps(_with_classifier(_classifier(**overrides))),
        format="json",
    )
    assert policy is None
    assert not result.is_valid
    assert any(field in (error.path or "") for error in result.errors), result.errors


def test_at_most_ten_classifiers() -> None:
    """protects=AC1 per-account limit; fails_when=an 11th classifier is
    accepted; no_claim=none."""
    doc = _document()
    doc["sensitive_data"]["detectors"]["classifiers"] = [
        _classifier(name=f"c{i}") for i in range(11)
    ]
    doc["sensitive_data"]["rules"][0]["classifiers"] = ["c0"]
    doc["model_io"][0]["detectors"]["classifier"]["name"] = "c0"
    with pytest.raises(ValidationError, match="classifiers"):
        PolicyDocument.model_validate(doc)


def test_unknown_classifier_in_sensitive_data_rule() -> None:
    """protects=AC1 unknown reference; fails_when=a rule names a classifier
    nobody defines; no_claim=none."""
    doc = _document()
    doc["sensitive_data"]["rules"][0]["classifiers"] = ["missing"]
    with pytest.raises(ValidationError, match="unknown classifiers"):
        PolicyDocument.model_validate(doc)


def test_unknown_classifier_in_model_io_rule() -> None:
    """protects=AC1 unknown reference in model_io; fails_when=the binding is
    not checked against the document's block; no_claim=the stored-block case
    (covered by the account-aware check)."""
    doc = _document()
    doc["model_io"][0]["detectors"]["classifier"]["name"] = "missing"
    with pytest.raises(ValidationError, match="detectors.classifier.name"):
        PolicyDocument.model_validate(doc)


def test_redact_on_classifier_rules_needs_redact_upstream() -> None:
    """protects=section 8 (segment redaction only rewrites the upstream copy);
    fails_when=redact without redact_upstream is accepted on a classifier
    rule, or the error does not name the field; no_claim=runtime redaction."""
    doc = _document()
    doc["sensitive_data"]["rules"][0]["on"] = ["model.request", "tool.result"]
    doc["sensitive_data"]["rules"][0]["action"] = "redact"
    with pytest.raises(ValidationError, match="redact_upstream"):
        PolicyDocument.model_validate(doc)
    doc = _document()
    doc["model_io"][0]["conditions"][0]["action"] = "redact"
    with pytest.raises(ValidationError, match="redact_upstream"):
        PolicyDocument.model_validate(doc)


def test_segment_redaction_is_accepted_with_redact_upstream() -> None:
    """protects=section 8 lifted in Phase C; fails_when=apply still rejects
    redact + redact_upstream on a classifier rule; no_claim=runtime."""
    doc = _document()
    rule = doc["sensitive_data"]["rules"][0]
    rule.update(
        on=["model.request", "tool.result"], action="redact", redact_upstream=True
    )
    doc["model_io"][0]["conditions"][0]["action"] = "redact"
    doc["model_io"][0]["redact_upstream"] = True
    PolicyDocument.model_validate(doc)


def test_segment_redaction_does_not_apply_to_tool_args() -> None:
    """protects=tool-call structure (arguments are not segments);
    fails_when=redact on a classifier rule watching tool.args is accepted;
    no_claim=none."""
    doc = _document()
    doc["sensitive_data"]["rules"][0].update(action="redact", redact_upstream=True)
    with pytest.raises(ValidationError, match="tool.args"):
        PolicyDocument.model_validate(doc)


def test_model_response_target_is_out_of_scope() -> None:
    """protects=v1 targets; fails_when=a classifier rule on model.response is
    accepted; no_claim=none."""
    doc = _document()
    doc["sensitive_data"]["rules"][0]["on"] = ["model.response"]
    with pytest.raises(ValidationError, match="model.response"):
        PolicyDocument.model_validate(doc)
    doc = _document()
    doc["model_io"][0]["target"] = "model.response"
    with pytest.raises(ValidationError, match="model.request"):
        PolicyDocument.model_validate(doc)


def test_condition_reading_classifier_needs_a_binding() -> None:
    """protects=unambiguous rules; fails_when=a condition reads classifier.*
    without naming which classifier; no_claim=none."""
    doc = _document()
    del doc["model_io"][0]["detectors"]["classifier"]
    with pytest.raises(ValidationError, match="detectors.classifier"):
        PolicyDocument.model_validate(doc)


def test_one_classifier_per_rule() -> None:
    """protects=v1 limit; fails_when=two classifiers on one rule pass;
    no_claim=none."""
    doc = _document()
    doc["sensitive_data"]["detectors"]["classifiers"].append(_classifier(name="two"))
    doc["sensitive_data"]["rules"][0]["classifiers"] = ["program_secrets", "two"]
    with pytest.raises(ValidationError, match="classifiers"):
        PolicyDocument.model_validate(doc)


def test_original_until_decided_is_default_and_redacted_is_opt_in() -> None:
    """Classifier holds expose their original content by default."""
    for choice in (None, "original_until_decided", "redacted"):
        classifier = _classifier()
        if choice is None:
            del classifier["approver_view"]
        else:
            classifier["approver_view"] = choice
        policy = PolicyDocument.model_validate(_with_classifier(classifier))
        assert policy.sensitive_data is not None
        definition = policy.sensitive_data.classifier("program_secrets")
        assert definition is not None
        assert definition.approver_view == (choice or "original_until_decided")


@pytest.mark.parametrize(
    "overrides,match",
    [
        (
            {"categories": [{"name": "classifier_manipulation", "description": "x"}]},
            "built in",
        ),
        (
            {
                "categories": [
                    {"name": "a", "description": "x"},
                    {"name": "a", "description": "y"},
                ]
            },
            "duplicate category",
        ),
        (
            {"examples": [{"text": "t", "verdict": "sensitive", "category": "zzz"}]},
            "examples",
        ),
        ({"examples": [{"text": "t", "verdict": "sensitive"}]}, "category"),
    ],
)
def test_categories_and_examples_are_consistent(
    overrides: Dict[str, Any], match: str
) -> None:
    """protects=strict category enum used by reply parsing; fails_when=an
    example or category the parser cannot accept is stored; no_claim=none."""
    with pytest.raises(ValidationError, match=match):
        PolicyDocument.model_validate(_with_classifier(_classifier(**overrides)))


def test_duplicate_classifier_names() -> None:
    """protects=unambiguous references; fails_when=two classifiers share a
    name; no_claim=none."""
    doc = _document()
    doc["sensitive_data"]["detectors"]["classifiers"].append(_classifier())
    with pytest.raises(ValidationError, match="Duplicate"):
        PolicyDocument.model_validate(doc)


def test_classifier_does_not_match_lookalike_identifiers() -> None:
    """protects=rules unrelated to classifiers stay valid; fails_when=a fact
    such as my_classifier.x is read as a classifier reference; no_claim=none."""
    from preloop.services.policy.classifier_schema import expression_uses_classifier

    assert expression_uses_classifier("classifier.flagged == true")
    assert expression_uses_classifier("x || classifier['flagged']")
    assert not expression_uses_classifier("my_classifier.flagged == true")
    assert not expression_uses_classifier("request.text.contains('classifier')")
    assert not expression_uses_classifier('request.text.contains("classifier.")')
    assert not expression_uses_classifier("request.text.contains('a classifier[x]')")
    assert expression_uses_classifier(
        "request.text.contains('x') && classifier.flagged == true"
    )
