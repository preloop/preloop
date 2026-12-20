"""Classifier detector endpoints (#2760 Phase A).

* ``POST /policies/classifiers/{name}/test`` classifies sample text with a
  configured classifier (or an inline draft definition) and returns the
  verdict. The text is not logged, stored or cached.
* ``POST /policies/classifiers/eval/report`` turns predictions collected by
  ``preloop policy classifier eval`` into the evaluation report. It receives
  ids, labels, tags and sizes, never text, and calls no model.
* ``GET /policies/classifiers/status`` reports, per configured classifier,
  whether its model is local, the latest latency seen in policy decisions
  and how many decisions failed closed as unavailable in the last hour
  (Phase C console and Attention card).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.common import get_account_for_user
from preloop.models.crud.audit_log import crud_audit_log
from preloop.models.db.session import get_db_session
from preloop.models.models.account import Account
from preloop.models.models.user import User
from preloop.services.classifier_detector import (
    CLASSIFIER_FLAG_ENV,
    classifier_detector_enabled,
)
from preloop.services.classifier_detector.client import (
    UNAVAILABLE_DISABLED,
    UNAVAILABLE_MODEL_MISSING,
    UNAVAILABLE_NOT_LOCAL,
    ClassifierClient,
    ClassifierUnavailableError,
)
from preloop.services.classifier_detector.locality import (
    MODEL_NOT_FOUND,
    check_classifier_model,
)
from preloop.services.classifier_detector.keep_warm import warm_classifier_names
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
from preloop.services.model_content_policy import load_model_io_rules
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


#: Detector-summary keys the model content policy writes on decision rows.
SUMMARY_NAME_KEY = "classifier.name"
SUMMARY_UNAVAILABLE_KEY = "classifier.unavailable"
SUMMARY_LATENCY_KEY = "classifier.latency_ms"

#: Window for ``blocked_unavailable_last_hour``.
UNAVAILABLE_WINDOW = timedelta(hours=1)
#: Window searched for the latest latency and last-seen time.
ACTIVITY_WINDOW = timedelta(days=1)


class ClassifierStatus(BaseModel):
    """Health of one configured classifier."""

    name: str = Field(..., description="Classifier name")
    model: str = Field(..., description="Model alias")
    local: bool = Field(..., description="The alias resolves to a local model")
    problem: Optional[str] = Field(
        None,
        description=(
            "Why the classifier cannot run: disabled, model_missing or "
            "model_not_local; null when usable"
        ),
    )
    last_latency_ms: Optional[int] = Field(
        None, description="Latency on the newest decision row of the last day"
    )
    last_seen_at: Optional[datetime] = Field(
        None, description="Newest decision row of the last day with a verdict"
    )
    blocked_unavailable_last_hour: int = Field(
        0, description="Decisions in the last hour that failed closed as unavailable"
    )
    keep_warm: bool = Field(
        False,
        description=(
            "The model is pinged to stay loaded: keep_warm is set or an "
            "enabled rule uses the classifier"
        ),
    )
    keep_warm_last_success_at: Optional[datetime] = Field(
        None, description="Last keep-warm ping of the model that succeeded"
    )
    keep_warm_last_failure_at: Optional[datetime] = Field(
        None, description="Last keep-warm ping of the model that failed"
    )
    keep_warm_last_failure_reason: Optional[str] = Field(
        None, description="Reason code of the last failed keep-warm ping"
    )


class ClassifierStatusResponse(BaseModel):
    """Status of every classifier in the account's sensitive_data block."""

    enabled: bool = Field(..., description="PRELOOP_CLASSIFIER_DETECTOR is on")
    classifiers: List[ClassifierStatus]
    local_models: List[str] = Field(
        default_factory=list,
        description="Gateway aliases of local models a classifier may use",
    )


def _naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def summarize_activity(
    rows: List[Tuple[datetime, Dict[str, Any]]], now: datetime
) -> Dict[str, Dict[str, Any]]:
    """Fold decision rows (newest first) into per-classifier activity.

    Args:
        rows: ``(timestamp, detector_summary)`` pairs, newest first.
        now: Current time, naive UTC or aware.

    Returns:
        By classifier name: ``last_latency_ms``, ``last_seen_at`` and
        ``blocked_unavailable_last_hour``.
    """
    cutoff = _naive_utc(now) - UNAVAILABLE_WINDOW
    activity: Dict[str, Dict[str, Any]] = {}
    for timestamp, summary in rows:
        name = summary.get(SUMMARY_NAME_KEY)
        if not isinstance(name, str):
            continue
        entry = activity.setdefault(
            name,
            {
                "last_latency_ms": None,
                "last_seen_at": None,
                "blocked_unavailable_last_hour": 0,
            },
        )
        if summary.get(SUMMARY_UNAVAILABLE_KEY):
            if _naive_utc(timestamp) >= cutoff:
                entry["blocked_unavailable_last_hour"] += 1
            continue
        latency = summary.get(SUMMARY_LATENCY_KEY)
        if entry["last_seen_at"] is None and isinstance(latency, (int, float)):
            entry["last_latency_ms"] = int(latency)
            entry["last_seen_at"] = _naive_utc(timestamp).replace(tzinfo=timezone.utc)
    return activity


def _model_problem(
    db: Session, account_id: Any, alias: str
) -> Tuple[Optional[str], Optional[Any]]:
    """Why the alias cannot be used, and the resolved local model's id."""
    try:
        check = check_classifier_model(db, account_id, alias)
    except Exception as exc:  # noqa: BLE001 - report, do not fail the page
        logger.warning("Classifier model lookup failed: %s", type(exc).__name__)
        return UNAVAILABLE_MODEL_MISSING, None
    if check.ok and check.model is not None:
        return None, check.model.id
    if check.problem == MODEL_NOT_FOUND:
        return UNAVAILABLE_MODEL_MISSING, None
    return UNAVAILABLE_NOT_LOCAL, None


def _keep_warm_fields(
    db: Session, account_id: Any, model_ids: List[Any]
) -> Dict[Any, Dict[str, Any]]:
    """Keep-warm outcome columns per model id; empty when the read fails."""
    from preloop.models.crud import crud_local_model_keep_warm

    try:
        rows = crud_local_model_keep_warm.get_for_models(
            db, account_id=account_id, ai_model_ids=model_ids
        )
    except Exception as exc:  # noqa: BLE001 - report, do not fail the page
        logger.warning("Keep-warm state read failed: %s", type(exc).__name__)
        return {}
    return {
        model_id: {
            "keep_warm_last_success_at": row.last_success_at,
            "keep_warm_last_failure_at": row.last_failure_at,
            "keep_warm_last_failure_reason": row.last_failure_reason,
        }
        for model_id, row in rows.items()
    }


def local_model_aliases(db: Session, account_id: Any) -> List[str]:
    """Gateway aliases in the account that pass the classifier locality check.

    Args:
        db: Database session.
        account_id: Account.

    Returns:
        Sorted, de-duplicated aliases; empty when the lookup fails.
    """
    from preloop.models.crud.ai_model import ai_model as crud_ai_model
    from preloop.services.local_model_pricing import uses_local_inference
    from preloop.services.model_runtime_resolver import effective_gateway_alias

    try:
        inventory = crud_ai_model.get_all_for_account(db, account_id=account_id)
    except Exception as exc:  # noqa: BLE001 - the picker degrades to free text
        logger.warning("Classifier model inventory failed: %s", type(exc).__name__)
        return []
    aliases = {
        str(alias)
        for model in inventory
        if (alias := effective_gateway_alias(model)) and uses_local_inference(model)
    }
    return sorted(aliases)


@router.get(
    "/policies/classifiers/status",
    response_model=ClassifierStatusResponse,
    summary="Status of the configured classifiers",
)
@require_permission("view_policies")
def get_classifier_status(
    account: Account = Depends(get_account_for_user),
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
    attention: Annotated[
        bool,
        Query(description="Limit activity and latency to the last hour for Attention."),
    ] = False,
) -> ClassifierStatusResponse:
    """Locality, latest latency and recent unavailable blocks per classifier.

    Reads decision audit rows' detector summaries (metadata only) from the
    last day by default. Attention needs only the last hour. Calls no model.
    """
    enabled = classifier_detector_enabled()
    sensitive = load_sensitive_data_config(db, account.id)
    names = sensitive.classifier_names()
    activity: Dict[str, Dict[str, Any]] = {}
    if names:
        now = datetime.now(timezone.utc)
        # Keep the same newest-first cap and cutoff as summarize_activity.
        # Older verdicts affect Policies' last latency but never the block count.
        window = UNAVAILABLE_WINDOW if attention else ACTIVITY_WINDOW
        rows = crud_audit_log.classifier_decision_summaries(
            db, account_id=account.id, since=now - window
        )
        activity = summarize_activity(rows, now)
    warm = (
        set(warm_classifier_names(sensitive, load_model_io_rules(db, account.id)))
        if names
        else set()
    )
    resolved: List[Tuple[ClassifierDefinition, Optional[str], Optional[Any]]] = []
    for name in names:
        config = sensitive.classifier(name)
        if config is None:
            continue
        problem, model_id = _model_problem(db, account.id, config.model)
        resolved.append((config, problem, model_id))
    keep_warm_state = _keep_warm_fields(
        db, account.id, [model_id for _, _, model_id in resolved if model_id]
    )
    statuses: List[ClassifierStatus] = []
    for config, problem, model_id in resolved:
        local = problem is None
        if local and not enabled:
            problem = UNAVAILABLE_DISABLED
        statuses.append(
            ClassifierStatus(
                name=config.name,
                model=config.model,
                local=local,
                problem=problem,
                keep_warm=config.name in warm,
                **activity.get(config.name, {}),
                **keep_warm_state.get(model_id, {}),
            )
        )
    return ClassifierStatusResponse(
        enabled=enabled,
        classifiers=statuses,
        local_models=local_model_aliases(db, account.id),
    )
