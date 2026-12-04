"""Classifier detector endpoints (#2760 Phase A).

* ``POST /policies/classifiers/{name}/test`` classifies sample text with a
  configured classifier (or an inline draft definition) and returns the
  verdict. The text is not logged, stored or cached.
* ``POST /policies/classifiers/eval/report`` turns predictions collected by
  ``preloop policy classifier eval`` into the evaluation report. It receives
  ids, labels, tags and sizes, never text, and calls no model.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models.db.session import get_db_session
from preloop.models.models.account import Account
from preloop.models.models.user import User
from preloop.services.classifier_detector import (
    CLASSIFIER_FLAG_ENV,
    classifier_detector_enabled,
)
from preloop.services.classifier_detector.client import (
    ClassifierClient,
    ClassifierUnavailableError,
)
from preloop.services.classifier_detector.transport import build_local_transport
from preloop.services.classifier_eval import (
    MAX_CATEGORY_CHARS,
    MAX_DATASET_ITEMS,
    MAX_TAG_CHARS,
    MAX_TAGS_PER_ITEM,
    MAX_UNIQUE_CATEGORIES,
    MAX_UNIQUE_TAGS,
    EvalPrediction,
    build_report,
    render_markdown,
)
from preloop.services.policy.classifier_schema import (
    CLASSIFIER_CHUNK_CHARS_MAX,
    CLASSIFIER_CHUNK_CHARS_MIN,
    ClassifierDefinition,
)
from preloop.services.sensitive_data.policy_store import load_sensitive_data_config
from preloop.utils.permissions import require_permission

logger = logging.getLogger(__name__)

router = APIRouter()

#: Largest sample the test endpoint accepts, in characters.
MAX_TEST_TEXT_CHARS = 200_000


class ClassifierTestRequest(BaseModel):
    """Sample text to classify."""

    text: str = Field(
        ...,
        min_length=1,
        max_length=MAX_TEST_TEXT_CHARS,
        description="Text to classify; not logged, stored or cached",
    )
    timeout_ms: Optional[int] = Field(
        None,
        ge=1000,
        le=600_000,
        description="Override the classifier's timeout_ms (cold-start runs)",
    )
    classifier: Optional[ClassifierDefinition] = Field(
        None,
        description=(
            "Draft definition to test instead of the stored one. Its name "
            "must match the path; its model must still be local."
        ),
    )


class ClassifierTestResponse(BaseModel):
    """Verdict for the sample, or why there is none."""

    classifier: str
    model: str
    threshold: float
    max_chunk_chars: int
    verdict: Optional[Literal["sensitive", "clean"]] = None
    category: Optional[str] = None
    confidence: Optional[float] = None
    flagged: bool = False
    unavailable: Optional[str] = Field(
        default=None, description="Reason code when the classifier could not answer"
    )
    latency_ms: Optional[float] = None
    calls: int = 0
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None


class ClassifierEvalPredictionIn(BaseModel):
    """One prediction collected by the CLI. Holds no text."""

    id: str = Field(..., min_length=1, max_length=200)
    label: Literal["sensitive", "clean"]
    category: Optional[str] = Field(None, max_length=MAX_CATEGORY_CHARS)
    tags: List[Annotated[str, StringConstraints(max_length=MAX_TAG_CHARS)]] = Field(
        default_factory=list, max_length=MAX_TAGS_PER_ITEM
    )
    chars: int = Field(..., ge=0)
    verdict: Optional[Literal["sensitive", "clean"]] = None
    predicted_category: Optional[str] = Field(None, max_length=MAX_CATEGORY_CHARS)
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    latency_ms: Optional[float] = Field(None, ge=0.0)
    prompt_tokens: Optional[int] = Field(None, ge=0)
    completion_tokens: Optional[int] = Field(None, ge=0)
    calls: int = Field(0, ge=0)
    unavailable: Optional[str] = Field(None, max_length=64)


class ClassifierEvalReportRequest(BaseModel):
    """Predictions plus the classifier settings the report needs."""

    classifier: str = Field(..., min_length=1, max_length=64)
    model: str = Field(..., min_length=1, max_length=256)
    threshold: float = Field(..., ge=0.0, le=1.0)
    max_chunk_chars: int = Field(
        ..., ge=CLASSIFIER_CHUNK_CHARS_MIN, le=CLASSIFIER_CHUNK_CHARS_MAX
    )
    dataset: str = Field("", max_length=200)
    predictions: List[ClassifierEvalPredictionIn] = Field(
        ..., min_length=1, max_length=MAX_DATASET_ITEMS
    )

    @model_validator(mode="after")
    def bound_distinct_labels(self) -> "ClassifierEvalReportRequest":
        """Distinct tags and categories bound the report's size and cost."""
        tags = {tag for item in self.predictions for tag in item.tags}
        if len(tags) > MAX_UNIQUE_TAGS:
            raise ValueError(f"at most {MAX_UNIQUE_TAGS} distinct tags")
        categories = {
            value
            for item in self.predictions
            for value in (item.category, item.predicted_category)
            if value
        }
        if len(categories) > MAX_UNIQUE_CATEGORIES:
            raise ValueError(f"at most {MAX_UNIQUE_CATEGORIES} distinct categories")
        return self


class ClassifierEvalReportResponse(BaseModel):
    """The report as JSON and as Markdown."""

    report: Dict[str, Any]
    markdown: str


def _resolve_definition(
    db: Session, account: Account, name: str, draft: Optional[ClassifierDefinition]
) -> ClassifierDefinition:
    if draft is not None:
        if draft.name != name:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="classifier.name must match the classifier in the path",
            )
        return draft
    stored = load_sensitive_data_config(db, account.id).classifier(name)
    if stored is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                f"Classifier '{name}' is not defined under "
                "sensitive_data.detectors.classifiers"
            ),
        )
    return stored


@router.post(
    "/policies/classifiers/{name}/test",
    response_model=ClassifierTestResponse,
    summary="Classify sample text with a classifier",
)
@require_permission("manage_policies")
def test_policy_classifier(
    name: str,
    request: ClassifierTestRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ClassifierTestResponse:
    """Return the classifier's verdict on ``request.text``.

    The call goes to the classifier's local model, never through the
    gateway endpoint. The text is not logged, stored or cached. An
    unavailable classifier (timeout, model offline or no longer local, an
    invalid reply after one retry) is reported in ``unavailable``, never as
    a clean verdict.

    Raises:
        HTTPException: 409 when ``PRELOOP_CLASSIFIER_DETECTOR`` is off, 404
            for an unknown classifier, 422 for a draft with another name.
    """
    if not classifier_detector_enabled():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"The classifier detector is off. Set {CLASSIFIER_FLAG_ENV}=true "
                "on the server to test or evaluate classifiers."
            ),
        )
    config = _resolve_definition(db, account, name, request.classifier)
    response = ClassifierTestResponse(
        classifier=config.name,
        model=config.model,
        threshold=config.threshold,
        max_chunk_chars=config.max_chunk_chars,
    )
    try:
        transport = build_local_transport(db, account.id, config.model)
        client = ClassifierClient(
            config, transport, pool_key=f"{account.id}:{config.name}"
        )
        result = client.classify([request.text], timeout_ms=request.timeout_ms)
    except ClassifierUnavailableError as exc:
        response.unavailable = exc.reason
        return response
    verdict = result.verdicts[0]
    response.verdict = verdict.verdict  # type: ignore[assignment]
    response.category = verdict.category
    response.confidence = verdict.confidence
    response.flagged = verdict.flagged(config.threshold)
    response.latency_ms = round(result.elapsed_ms, 1)
    response.calls = len(result.calls)
    response.prompt_tokens = result.prompt_tokens or None
    response.completion_tokens = result.completion_tokens or None
    return response


@router.post(
    "/policies/classifiers/eval/report",
    response_model=ClassifierEvalReportResponse,
    summary="Build a classifier evaluation report from predictions",
)
@require_permission("view_policies")
def classifier_eval_report(
    request: ClassifierEvalReportRequest,
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> ClassifierEvalReportResponse:
    """Confusion matrices, sweep, injection rate, latency and replay.

    Pure computation over the posted predictions: no model call, nothing
    stored.
    """
    predictions = [EvalPrediction(**item.model_dump()) for item in request.predictions]
    report = build_report(
        predictions,
        classifier=request.classifier,
        model=request.model,
        threshold=request.threshold,
        max_chunk_chars=request.max_chunk_chars,
        dataset=request.dataset,
    )
    return ClassifierEvalReportResponse(report=report, markdown=render_markdown(report))
