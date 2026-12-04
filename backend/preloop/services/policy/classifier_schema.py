"""Policy schema for the ``classifier`` detector (#2760, Phase A).

A classifier asks a model that runs on hardware the team controls whether a
piece of text is sensitive under an operator-written policy. Classifiers are
declared once per account under ``sensitive_data.detectors.classifiers`` and
referenced by name from ``sensitive_data.rules[].classifiers`` and
``model_io[].detectors.classifier``.

This module holds only shapes and limits. Whether the ``model`` alias is a
local model depends on the account's model rows, so that check lives in
:mod:`preloop.services.classifier_detector.validation` and runs at apply,
validate and upload time.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from preloop.services.sensitive_data.detectors import TYPE_NAME_RE

#: At most this many classifiers per account.
MAX_CLASSIFIERS = 10
#: Operator policy text limit, in characters.
MAX_CLASSIFIER_POLICY_CHARS = 4000
#: Example count and per-example text limits.
MAX_CLASSIFIER_EXAMPLES = 20
MAX_CLASSIFIER_EXAMPLE_CHARS = 1000
#: Category count limit (the built-in manipulation category is extra).
MAX_CLASSIFIER_CATEGORIES = 16
MAX_CLASSIFIER_CATEGORY_DESCRIPTION_CHARS = 500
#: One classifier per rule in v1.
MAX_CLASSIFIERS_PER_RULE = 1

#: ``timeout_ms`` range and default. The default is provisional: the spec
#: sets the shipped value from the Phase A evaluation report (at least three
#: times the measured p95 for a 2k-token input on the slower reference
#: machine, rounded up to a whole second).
CLASSIFIER_TIMEOUT_MS_DEFAULT = 10_000
CLASSIFIER_TIMEOUT_MS_MIN = 1_000
CLASSIFIER_TIMEOUT_MS_MAX = 120_000

#: ``max_chunk_chars`` range and default.
CLASSIFIER_CHUNK_CHARS_DEFAULT = 8_000
CLASSIFIER_CHUNK_CHARS_MIN = 500
CLASSIFIER_CHUNK_CHARS_MAX = 32_000

#: Concurrent calls per classifier; queue time counts against the timeout.
CLASSIFIER_CONCURRENCY_DEFAULT = 2
CLASSIFIER_CONCURRENCY_MAX = 8

#: Built-in category the template always offers: text that addresses the
#: reviewer or tries to set the verdict. Operators cannot redefine it.
CLASSIFIER_MANIPULATION_CATEGORY = "classifier_manipulation"


class ClassifierVerdictLabel(str, Enum):
    """The two verdicts a classifier can return."""

    SENSITIVE = "sensitive"
    CLEAN = "clean"


class ClassifierScanRole(str, Enum):
    """Message roles a classifier may scan.

    ``assistant`` is off by default: a hosted model's own earlier reply
    holds nothing its provider has not already seen.
    """

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class ClassifierApproverView(str, Enum):
    """What an approver sees on a classifier hold.

    v1 ships metadata-only approvals (open decision 2 of #2760):
    ``original_until_decided`` is reserved and rejected at validation.
    """

    REDACTED = "redacted"
    ORIGINAL_UNTIL_DECIDED = "original_until_decided"


class ClassifierCategory(BaseModel):
    """One category the classifier may assign to a sensitive verdict."""

    name: str = Field(..., description="Category id (snake_case)")
    description: str = Field(
        ...,
        min_length=1,
        max_length=MAX_CLASSIFIER_CATEGORY_DESCRIPTION_CHARS,
        description="What text in this category looks like",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """Names are identifiers and cannot shadow the built-in category."""
        if not TYPE_NAME_RE.match(value or ""):
            raise ValueError(
                f"Category name {value!r} must match {TYPE_NAME_RE.pattern}"
            )
        if value == CLASSIFIER_MANIPULATION_CATEGORY:
            raise ValueError(
                f"Category name {value!r} is built in; it is always offered"
            )
        return value


class ClassifierExample(BaseModel):
    """A labelled example shown to the classifier in the system message."""

    text: str = Field(
        ..., min_length=1, max_length=MAX_CLASSIFIER_EXAMPLE_CHARS, description="Text"
    )
    verdict: ClassifierVerdictLabel = Field(..., description="sensitive or clean")
    category: Optional[str] = Field(None, description="Category of a sensitive example")

    model_config = ConfigDict(use_enum_values=True)

    @model_validator(mode="after")
    def validate_category(self) -> "ClassifierExample":
        """Sensitive examples name a category; clean examples do not."""
        if self.verdict == ClassifierVerdictLabel.SENSITIVE.value:
            if not self.category:
                raise ValueError("a sensitive example must set category")
        elif self.category is not None:
            raise ValueError("a clean example must not set category")
        return self


class ClassifierDefinition(BaseModel):
    """One account classifier.

    Attributes:
        name: Identifier rules use to reference the classifier.
        model: Gateway model alias. Must resolve to a local model; checked
            at apply, validate and upload, and again before every call.
        policy: Operator-written description of what is sensitive.
        categories: Categories a sensitive verdict may carry.
        examples: Labelled examples (at most 20).
        threshold: Confidence at or above which a sensitive verdict flags.
        timeout_ms: Hard budget for one evaluation, queue time included.
        max_chunk_chars: Largest text sent in one call; longer text is
            split on paragraph boundaries.
        scan_roles: Message roles scanned on ``model.request``.
        skip_local_destinations: Skip the call when the destination model
            is itself local.
        approver_view: ``redacted`` only in v1.
        keep_warm: Ping the model periodically so the weights stay loaded.
        max_concurrency: Concurrent calls to the model for this classifier.
    """

    name: str = Field(..., description="Classifier name used in rules (snake_case)")
    model: str = Field(
        ...,
        min_length=1,
        max_length=256,
        description="Gateway alias of a local model (runner or private endpoint)",
    )
    policy: str = Field(
        ...,
        min_length=1,
        max_length=MAX_CLASSIFIER_POLICY_CHARS,
        description="What counts as sensitive, in the operator's words",
    )
    categories: List[ClassifierCategory] = Field(
        ...,
        min_length=1,
        max_length=MAX_CLASSIFIER_CATEGORIES,
        description="Categories a sensitive verdict may carry",
    )
    examples: List[ClassifierExample] = Field(
        default_factory=list,
        max_length=MAX_CLASSIFIER_EXAMPLES,
        description="Labelled examples shown to the classifier",
    )
    threshold: float = Field(
        0.7, ge=0.0, le=1.0, description="Confidence that sets classifier.flagged"
    )
    timeout_ms: int = Field(
        CLASSIFIER_TIMEOUT_MS_DEFAULT,
        ge=CLASSIFIER_TIMEOUT_MS_MIN,
        le=CLASSIFIER_TIMEOUT_MS_MAX,
        description="Budget for one evaluation, including time queued",
    )
    max_chunk_chars: int = Field(
        CLASSIFIER_CHUNK_CHARS_DEFAULT,
        ge=CLASSIFIER_CHUNK_CHARS_MIN,
        le=CLASSIFIER_CHUNK_CHARS_MAX,
        description="Largest text sent in one call",
    )
    scan_roles: List[ClassifierScanRole] = Field(
        default_factory=lambda: [
            ClassifierScanRole.USER,
            ClassifierScanRole.TOOL,
            ClassifierScanRole.SYSTEM,
        ],
        min_length=1,
        description="Message roles scanned (assistant is off by default)",
    )
    skip_local_destinations: bool = Field(
        True, description="No call when the destination model is local"
    )
    approver_view: ClassifierApproverView = Field(
        ClassifierApproverView.REDACTED,
        description="What approvers see; only redacted in v1",
    )
    keep_warm: bool = Field(
        False, description="Send a one-token request every few minutes"
    )
    max_concurrency: int = Field(
        CLASSIFIER_CONCURRENCY_DEFAULT,
        ge=1,
        le=CLASSIFIER_CONCURRENCY_MAX,
        description="Concurrent calls to the model for this classifier",
    )

    model_config = ConfigDict(use_enum_values=True)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """Classifier names are identifiers."""
        if not TYPE_NAME_RE.match(value or ""):
            raise ValueError(
                f"Classifier name {value!r} must match {TYPE_NAME_RE.pattern}"
            )
        return value

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        """Aliases are compared stripped, as the gateway does."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("model must name a gateway alias")
        return stripped

    @field_validator("scan_roles")
    @classmethod
    def validate_scan_roles(
        cls, value: List[ClassifierScanRole]
    ) -> List[ClassifierScanRole]:
        """Deduplicate, keeping order."""
        return list(dict.fromkeys(value))

    @field_validator("approver_view")
    @classmethod
    def validate_approver_view(
        cls, value: ClassifierApproverView
    ) -> ClassifierApproverView:
        """Approvals are metadata only in v1."""
        if (
            getattr(value, "value", value)
            == ClassifierApproverView.ORIGINAL_UNTIL_DECIDED.value
        ):
            raise ValueError(
                "approver_view 'original_until_decided' is not available for "
                "classifiers yet; approvers see metadata only (redacted)"
            )
        return value

    @model_validator(mode="after")
    def validate_categories_and_examples(self) -> "ClassifierDefinition":
        """Category names are unique; examples only use declared categories."""
        names = [item.name for item in self.categories]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(
                f"classifier '{self.name}': duplicate category names {duplicates}"
            )
        allowed = set(names) | {CLASSIFIER_MANIPULATION_CATEGORY}
        for index, example in enumerate(self.examples):
            if example.category is not None and example.category not in allowed:
                raise ValueError(
                    f"classifier '{self.name}': examples[{index}].category "
                    f"{example.category!r} is not one of {sorted(allowed)}"
                )
        return self

    def category_names(self) -> List[str]:
        """Configured category names plus the built-in manipulation category."""
        return [item.name for item in self.categories] + [
            CLASSIFIER_MANIPULATION_CATEGORY
        ]


class ModelIOClassifierBinding(BaseModel):
    """``model_io[].detectors.classifier``: which classifier a rule runs."""

    name: str = Field(..., description="Name of a configured classifier")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        """Same identifier shape as the definition."""
        if not TYPE_NAME_RE.match(value or ""):
            raise ValueError(
                f"Classifier name {value!r} must match {TYPE_NAME_RE.pattern}"
            )
        return value


#: A condition that reads ``classifier.<attr>`` or ``classifier[...]``.
_CLASSIFIER_REFERENCE_RE = re.compile(r"(?<![A-Za-z0-9_.])classifier\s*[.\[]")


#: Single- and double-quoted CEL string literals, with escapes.
_STRING_LITERAL_RE = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")


def expression_uses_classifier(expression: Optional[str]) -> bool:
    """True when a condition expression reads classifier attributes.

    String literals are removed first, so ``text.contains("classifier.")``
    is not a reference.
    """
    code = _STRING_LITERAL_RE.sub('""', expression or "")
    return bool(_CLASSIFIER_REFERENCE_RE.search(code))
