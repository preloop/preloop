"""Account-aware classifier checks shared by validate, upload and apply.

The policy schema checks shapes, limits and in-document references. What
needs the account lives here, so ``POST /policies/validate``,
``POST /policies/upload`` (and with it ``preloop policy apply``) and
:class:`~preloop.services.policy.loader.PolicyApplier` give the same verdict
for the same document:

* every classifier's ``model`` resolves to a local model;
* a ``model_io`` rule's ``detectors.classifier.name`` exists when the
  document does not carry its own ``sensitive_data`` block (the stored one
  stays in force);
* a new ``sensitive_data`` block does not drop a classifier that a stored
  ``model_io`` rule still uses when the document leaves ``model_io`` alone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional

from sqlalchemy.orm import Session

from preloop.services.classifier_detector import (
    CLASSIFIER_FLAG_ENV,
    classifier_detector_enabled,
)
from preloop.services.classifier_detector.locality import check_classifier_model
from preloop.services.policy.schema import (
    ModelIORule,
    PolicyDocument,
    PolicyValidationError,
    SensitiveDataConfig,
)


@dataclass
class ClassifierPolicyCheck:
    """Errors and warnings from :func:`check_policy_classifiers`."""

    errors: List[PolicyValidationError] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def _document_uses_classifiers(policy: PolicyDocument) -> bool:
    block = policy.sensitive_data
    if block is not None and block.classifier_names():
        return True
    return any(rule.uses_classifier() for rule in policy.model_io or [])


def check_policy_classifiers(
    db: Session, account_id: Any, policy: PolicyDocument
) -> ClassifierPolicyCheck:
    """Run the account-aware classifier checks for ``policy``.

    Args:
        db: Database session.
        account_id: Account the policy targets.
        policy: Schema-valid policy document.

    Returns:
        Errors (each naming its field path) and warnings.
    """
    from preloop.services.model_content_policy import load_model_io_rules
    from preloop.services.sensitive_data.policy_store import (
        load_sensitive_data_config,
    )

    result = ClassifierPolicyCheck()
    block = policy.sensitive_data

    if block is not None and block.detectors is not None:
        for index, classifier in enumerate(block.detectors.classifiers):
            path = f"$.sensitive_data.detectors.classifiers[{index}].model"
            check = check_classifier_model(db, account_id, classifier.model)
            if not check.ok:
                result.errors.append(
                    PolicyValidationError(
                        path=path,
                        message=check.message(f"classifier '{classifier.name}'"),
                        value=classifier.model,
                    )
                )

    stored_block: Optional[SensitiveDataConfig] = None
    if block is None and any(rule.uses_classifier() for rule in policy.model_io or []):
        stored_block = load_sensitive_data_config(db, account_id)
        known = set(stored_block.classifier_names())
        for index, rule in enumerate(policy.model_io or []):
            name = rule.classifier_name()
            if name is not None and name not in known:
                result.errors.append(_unknown_classifier(index, rule, name))

    if block is not None and policy.model_io is None:
        known = set(block.classifier_names())
        for rule in load_model_io_rules(db, account_id):
            name = rule.classifier_name()
            if name is not None and name not in known:
                result.errors.append(
                    PolicyValidationError(
                        path="$.sensitive_data.detectors.classifiers",
                        message=(
                            f"Stored model_io rule '{rule.id}' uses classifier "
                            f"'{name}', which the new sensitive_data block does "
                            "not declare. Keep the classifier, or import the "
                            "model_io rules in the same policy."
                        ),
                        value=name,
                    )
                )

    if _document_uses_classifiers(policy) and not classifier_detector_enabled():
        result.warnings.append(
            f"{CLASSIFIER_FLAG_ENV} is off: rules that use a classifier treat "
            "it as unavailable and follow on_detector_timeout (deny by default)."
        )
    elif _document_uses_classifiers(policy):
        result.warnings.append(
            "Classifier enforcement is not available yet (#2760 Phase A): rules "
            "that use a classifier treat it as unavailable and follow "
            "on_detector_timeout (deny by default). Use "
            "'preloop policy classifier eval' to measure a classifier first."
        )
    return result


def _unknown_classifier(index: int, rule: ModelIORule, name: str) -> Any:
    return PolicyValidationError(
        path=f"$.model_io[{index}].detectors.classifier.name",
        message=(
            f"model_io rule '{rule.id}': classifier '{name}' is not defined "
            "under sensitive_data.detectors.classifiers"
        ),
        value=name,
    )
