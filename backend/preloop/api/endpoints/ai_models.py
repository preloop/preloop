import base64
import os
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    status,
    Query,
    Request,
    Response,
)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.auth.permissions import has_permission
from preloop.plugins.account_hooks import AuthorizationContext, authorize
from preloop.utils.audit import log_config_change
from preloop.models import models
from preloop.models.crud.ai_model import (
    DefaultModelConflictError,
    SubscriptionCredentialConflictError,
)
from preloop.models.crud.api_usage import ModelSessionScope
from preloop.models.crud.attention_dismissal import crud_attention_dismissal
from preloop.models.crud import (
    crud_account,
    crud_flow,
    crud_managed_agent,
    crud_secret_reference,
)
from preloop.schemas.resource_share import SharedResourceRead
from preloop.schemas.ai_model import (
    SubscriptionHandbackBundle,
    SubscriptionHandbackDelivery,
    SubscriptionHandbackEnvelope,
    SubscriptionHandbackReceipt,
    SubscriptionHandbackResult,
    AIModelCatalogSyncProviderResult,
    AIModelCatalogSyncRequest,
    AIModelCatalogSyncResponse,
    AIModelCreate,
    AIModelCredentialExportResponse,
    AIModelCredentialMarkerResponse,
    AIModelCredentialRotateRequest,
    AIModelCredentialRotateResponse,
    AIModelGatewayUsageSummaryResponse,
    AIModelGatewayUsageSearchResponse,
    AIModelOverviewItem,
    AIModelOwnerFlowUsage,
    AIModelOwnerFlowUseRead,
    AIModelOwnerFlowUseUpdate,
    AIModelRead,
    AIModelsOverviewResponse,
    AIModelsUsageOverviewResponse,
    AIModelUsageOverviewItem,
    AIModelUpdate,
    AIModelInUseDetail,
    AIModelInUseResponse,
    AIModelUsedByResponse,
    AvailableModelsRequest,
    AvailableModelsResponse,
    ClaudeSubscriptionSyncBundle,
)
from preloop.services.secret_service import (
    ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
    PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES,
    CredentialRefreshError,
    get_secret_service,
)
from preloop.models.crud import crud_ai_model, crud_api_usage, crud_runtime_session
from preloop.models.db.session import get_db_session
from preloop.models.models.account import Account
from preloop.models.models.user import User
from preloop.models.models.ai_model import AIModel
from preloop.schemas.gateway_usage import (
    AccountRuntimeSessionListResponse,
    GatewayTokenUsage,
)
from preloop.schemas.ai_model_pricing import (
    AIModelPriceQuote,
    AIModelPricingResponse,
)
from preloop.services.shared_read import InFlight
from preloop.services.ai_model_pricing import (
    PriceFetchUnavailableError,
    PriceFetchUnsupportedError,
    fetch_provider_pricing,
    get_effective_pricing,
    get_effective_pricing_bulk,
)
from preloop.services.model_directory import (
    USAGE_SORTS,
    DirectoryCount,
    DirectoryPage,
    acknowledged,
    directory,
    registration,
    shared_registration,
)
from preloop.services.model_gateway_usage import (
    ModelGatewayUsageService,
    _alias_failures,
    model_detail_window,
    normalize_usage_period,
)
from preloop.services.runtime_session_explorer import RuntimeSessionExplorerService
from preloop.services.runtime_session_visibility import (
    include_opening_prompts,
    project_session_list,
    require_session_reader,
)
from preloop.utils.permissions import ensure_permission_in_oss, require_permission
from preloop.services.hosted_spend_guard import hosted_model_selectable
from preloop.services.ai_model_provider import (
    ERROR_SUBSCRIPTION_OAUTH,
    ProviderAuthError,
    ProviderValidationError,
    get_available_models_for_provider,
)
from preloop.services.ai_model_catalog_sync import sync_account_model_catalog

from preloop.services.built_in_models import (
    built_in_models_enabled,
    is_available_built_in_model,
    public_built_in_model,
)
from preloop.api.heavy_routes import heavy_route
from preloop.api.loop_safety import run_db_off_loop

logger = logging.getLogger(__name__)
router = APIRouter()


def _get_account_ai_model(
    *,
    db: Session,
    model_id: uuid.UUID,
    current_user: User,
    view: bool = False,
) -> AIModel:
    """Return an account-owned model; gate read-only credential access too."""
    db_model = crud_ai_model.get(db=db, id=model_id)
    if not db_model or db_model.account_id != current_user.account_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="AI Model not found"
        )
    if view:
        from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, filter_viewable

        if not filter_viewable(db, current_user, VISIBLE_AI_MODEL, [db_model]):
            raise HTTPException(404, "AI Model not found")
    return db_model


def _get_readable_ai_model(
    *, db: Session, model_id: uuid.UUID, current_user: User
) -> AIModel:
    """Permit built-in reads while keeping all mutations account-owned."""
    model = crud_ai_model.get(db=db, id=model_id)
    if model and (
        model.account_id == current_user.account_id
        or (
            built_in_models_enabled()
            and is_available_built_in_model(model)
            and (
                hosted_model_selectable(model)
                or getattr(current_user, "is_superuser", False) is True
            )
        )
    ):
        from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, filter_viewable

        if model.account_id is not None and not filter_viewable(
            db, current_user, VISIBLE_AI_MODEL, [model]
        ):
            raise HTTPException(404, "AI Model not found")
        return model
    raise HTTPException(404, "AI Model not found")


def _gateway_alias(ai_model: AIModel) -> Optional[str]:
    """Return the gateway alias clients call this model by, if configured."""
    meta_data = ai_model.meta_data if isinstance(ai_model.meta_data, dict) else {}
    gateway = meta_data.get("gateway")
    if isinstance(gateway, dict):
        alias = gateway.get("model_alias")
        if isinstance(alias, str) and alias.strip():
            return alias.strip()
    return None


#: Upper bound on ``failed_since`` pairs. One pair per model on the page is
#: the shape the console sends, and each pair is one more OR branch in the
#: aggregate, so an unbounded list is an unbounded query.
MAX_FAILED_SINCE_PAIRS = 200


def _parse_failed_since(pairs: Optional[List[str]]) -> Dict[str, datetime]:
    """Parse ``<ai_model_id>:<timestamp>`` pairs into a mapping.

    The id is a UUID and carries no colon, so the pair splits on the first
    one and the rest is the timestamp (which has several).

    Args:
        pairs: Raw query values, or None.

    Returns:
        Mapping of model id to the moment its failures should be counted from.

    Raises:
        HTTPException: 422 when a pair is malformed or there are too many.
    """
    if not pairs:
        return {}
    if len(pairs) > MAX_FAILED_SINCE_PAIRS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"At most {MAX_FAILED_SINCE_PAIRS} failed_since pairs",
        )
    parsed: Dict[str, datetime] = {}
    for pair in pairs:
        model_id, separator, raw_moment = pair.partition(":")
        if not separator or not model_id.strip() or not raw_moment.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="failed_since must be '<ai_model_id>:<timestamp>'",
            )
        try:
            moment = datetime.fromisoformat(raw_moment.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"failed_since timestamp is not ISO-8601: {raw_moment}",
            ) from exc
        if moment.tzinfo is None:
            # Same reading as the window bounds: a naive timestamp is UTC.
            moment = moment.replace(tzinfo=timezone.utc)
        parsed[model_id.strip()] = moment
    return parsed


def _require_model_reader(db: Session, user: models.User) -> None:
    """Verify the membership before any model usage read, including built-ins."""
    if not user.account_id or not user.id or not user.is_active:
        raise HTTPException(403, "Active membership required")
    if not crud_managed_agent.active_reader(db, user=user):
        raise HTTPException(403, "Active membership required")
    ensure_permission_in_oss(db, user, "view_ai_models")


def _check_model_order(request: Request, can_view_cost: bool) -> None:
    """Reject explicit spend ordering before reading any model pages."""
    if (
        not can_view_cost
        and request.query_params.get("sort", "").removeprefix("-") == "cost"
    ):
        raise HTTPException(403, "Cost ordering requires access to spend")


def _can_view_model_cost(db: Session, user: models.User) -> bool:
    """Apply the independent spend decision to an authorized model read."""
    _require_model_reader(db, user)
    from preloop.services.model_directory import can_view_directory_cost

    return can_view_directory_cost(db, user)


def _model_session_scope(db: Session, user: models.User) -> ModelSessionScope:
    """Resolve linked session access independently of model totals and spend."""
    from preloop.services.member_scope import own_work_user_id

    context = AuthorizationContext(account_id=user.account_id, db=db, user=user)
    allowed = (
        has_permission(user, "view_runtime_sessions", db)
        and authorize(context, "view_runtime_sessions").allowed
    )
    return ModelSessionScope(
        allowed=allowed, owner_user_id=own_work_user_id(db, user) if allowed else None
    )


def _collapse_usage_by_model(usage_rows: List[Dict]) -> Dict[str, Dict]:
    """Sum the per-alias usage groups into one total per model.

    ``get_gateway_usage_by_model`` groups by (model, alias, provider), so a
    model renamed at the gateway comes back as several rows. The Models page
    shows one row per configured model, so the aliases are added together.

    Args:
        usage_rows: Grouped rows as returned by the usage CRUD.

    Returns:
        Mapping of model id to summed counters, with the latest
        ``last_request_at`` and ``last_success_at`` across that model's
        aliases, the latest ``last_failure_at`` and the alias that failure was
        recorded under, plus the raw per-alias rows ``_alias_failures`` folds.
    """
    totals: Dict[str, Dict] = {}
    for row in usage_rows:
        model_id = row.get("ai_model_id")
        if not model_id:
            continue
        total = totals.setdefault(
            model_id,
            {
                "request_count": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "estimated_cost": 0.0,
                "priced_cost": 0.0,
                "unpriced_request_count": 0,
                "failed_request_count": 0,
                "failed_request_count_since": 0,
                "last_request_at": None,
                "last_success_at": None,
                "last_failure_at": None,
                "last_failure_alias": None,
                "failure_groups": [],
            },
        )
        for key in (
            "request_count",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "unpriced_request_count",
            "failed_request_count",
            "failed_request_count_since",
        ):
            total[key] += row.get(key) or 0
        total["priced_cost"] += row.get("priced_cost") or 0.0
        # A renamed model can have both priced and unpriced alias groups.
        if row.get("estimated_cost") is None or total["estimated_cost"] is None:
            total["estimated_cost"] = None
        else:
            total["estimated_cost"] += row["estimated_cost"]
        for key in ("last_request_at", "last_success_at"):
            moment = row.get(key)
            if moment is not None and (total[key] is None or moment > total[key]):
                total[key] = moment
        last_failure_at = row.get("last_failure_at")
        if last_failure_at is not None and (
            total["last_failure_at"] is None
            or last_failure_at > total["last_failure_at"]
        ):
            # The alias travels with the timestamp: the console groups gateway
            # failures by the alias the request carried, so a model renamed at
            # the gateway is named on the console the way the failing calls
            # named it, not the way it is configured today.
            total["last_failure_at"] = last_failure_at
            total["last_failure_alias"] = row.get("model_alias") or row.get(
                "provider_name"
            )
        # Same groups the detail summary folds: one inbox key per alias.
        total["failure_groups"].append(row)
    return totals


def _get_current_account(*, db: Session, current_user: User) -> Account:
    """Return the current user's account."""
    account = crud_account.get(db=db, id=current_user.account_id)
    if account is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Account not found"
        )
    return account


# Credential material and external references are deliberately absent. Metadata
# and model parameters are free-form; only their changed field names are audited.
_MODEL_AUDIT_FIELDS = (
    "name",
    "description",
    "provider_name",
    "model_identifier",
    "model_kind",
    "endpoint_type",
    "runner_id",
    "api_endpoint",
    "is_default",
)
_CREDENTIAL_INPUT_FIELDS = frozenset(
    {
        "api_key",
        "credential_type",
        "credential_payload",
        "credentials_secret_id",
        "credentials_backend_type",
        "credentials_external_ref",
        "credentials_meta_data",
    }
)


def _model_audit_state(model: AIModel) -> Dict[str, Any]:
    """Snapshot named non-secret model fields for a configuration audit."""
    from preloop.utils.secret_scrubbing import scrub_secrets

    values: Dict[str, Any] = {"id": str(model.id)}
    for field in _MODEL_AUDIT_FIELDS:
        value = getattr(model, field, None)
        if isinstance(value, uuid.UUID):
            value = str(value)
        if isinstance(value, str):
            value = scrub_secrets(value)
        values[field] = value
    values["reference_id"] = (
        str(model.credentials_secret_id) if model.credentials_secret_id else None
    )
    return values


def _credential_audit_state(db: Session, model: AIModel) -> Optional[Dict[str, Any]]:
    """Snapshot only secret identity, storage type, version and sharing count."""
    secret = getattr(model, "credentials_secret", None)
    if secret is None:
        return None
    return {
        "ai_model_id": str(model.id),
        "reference_id": str(secret.id),
        "backend_type": secret.backend_type,
        "version": secret.version,
        "shared_model_count": crud_ai_model.count_sharing_secret(
            db, secret_id=secret.id, account_id=model.account_id
        ),
    }


@router.post(
    "/ai-models",
    response_model=AIModelRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create AI Model",
    tags=["AI Models"],
)
@require_permission("create_ai_models")
def create_ai_model(
    ai_model_in: AIModelCreate,
    connection_id: uuid.UUID | None = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModel:
    """Create a new AI Model for the authenticated user's account."""
    ensure_permission_in_oss(db, current_user, "create_ai_models")
    data = ai_model_in.model_dump()
    if connection_id is not None:
        source = _get_account_ai_model(
            db=db, model_id=connection_id, current_user=current_user, view=True
        )
        if (
            source.provider_name != ai_model_in.provider_name
            or not source.credentials_secret_id
            or source.provider_name in {"azure", "bedrock"}
            or source.credential_type != "api_key"
            or source.credentials_status != "active"
            or any(data.get(k) for k in _CREDENTIAL_INPUT_FIELDS)
        ):
            raise HTTPException(409, "Choose a usable provider connection again.")
        data.update(
            credentials_secret_id=source.credentials_secret_id,
            api_endpoint=source.api_endpoint,
        )
    try:
        created_model = crud_ai_model.create_with_account(
            db=db,
            obj_in=data,
            account_id=current_user.account_id,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    log_config_change(
        db,
        user=current_user,
        config_type="ai_model",
        action="created",
        new_value=_model_audit_state(created_model),
    )
    credential = _credential_audit_state(db, created_model)
    if credential is not None:
        log_config_change(
            db,
            user=current_user,
            config_type="secret_reference",
            action="set",
            new_value=credential,
        )
    return created_model


@router.get(
    "/ai-models",
    response_model=List[SharedResourceRead | AIModelRead],
    summary="List AI Models",
    tags=["AI Models"],
)
@require_permission("view_ai_models")
def list_ai_models(
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
    default_only: Annotated[
        bool,
        Query(
            description=(
                "Only the models marked default. Use this when a caller only "
                "needs to know whether a default model exists, rather than "
                "reading the whole catalog."
            ),
        ),
    ] = False,
    include_executor_eligibility: Annotated[
        bool, Query(description="Include executor-specific eligibility for pickers.")
    ] = True,
) -> List[SharedResourceRead | AIModelRead]:
    """List all AI Models associated with the authenticated user's account."""
    from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, filter_viewable

    models = crud_ai_model.get_selectable_for_account(
        db=db,
        account_id=current_user.account_id,
        include_built_in=built_in_models_enabled(),
    )
    from preloop.models.crud.resource_share import crud_resource_share

    shared = crud_resource_share.public_list(
        db, account_id=current_user.account_id, resource_type="ai_model"
    )
    own_models = [model for model in models if model.account_id is not None]
    built_in = [model for model in models if model.account_id is None]
    account_default_kinds = crud_ai_model.configured_account_default_kinds(own_models)
    visible = [
        *built_in,
        *filter_viewable(db, current_user, VISIBLE_AI_MODEL, [*own_models, *shared]),
    ]
    if include_executor_eligibility:
        from preloop.services.model_executor_eligibility import (
            model_executor_eligibilities,
        )

        registrations = [
            row for row in visible if not isinstance(row, SharedResourceRead)
        ]
        eligibility = model_executor_eligibilities(db, registrations, current_user)
        for row in registrations:
            row.executor_eligibility = eligibility[str(row.id)]
    priced = _apply_tariff_visibility(
        visible, is_admin=getattr(current_user, "is_superuser", False) is True
    )
    rows = [
        public_built_in_model(
            row, account_has_default=row.model_kind in account_default_kinds
        )
        if not isinstance(row, SharedResourceRead) and row.account_id is None
        else row
        for row in priced
    ]
    if default_only:
        rows = [row for row in rows if getattr(row, "is_default", False) is True]
    return rows


def _apply_tariff_visibility(
    rows: List, *, is_admin: bool
) -> List[SharedResourceRead | AIModelRead]:
    """Hide hosted models with no verified operator tariff from pickers.

    Non-admin callers never see them, so a model that would be refused at
    request time is not offered at selection time. Platform admins keep them,
    marked ``unpriced``, so an operator can find and fix the gap.
    """
    result: List = []
    for row in rows:
        if hosted_model_selectable(row):
            result.append(row)
        elif is_admin:
            result.append(
                AIModelRead.model_validate(row).model_copy(update={"unpriced": True})
            )
    return result


def _visible_overview_models(
    db: Session, current_user: User
) -> tuple[list[AIModel], set[str]]:
    """Apply the Models overview visibility and account-default rules."""
    selectable = crud_ai_model.get_selectable_for_account(
        db=db,
        account_id=current_user.account_id,
        include_built_in=built_in_models_enabled(),
    )
    account_default_kinds = crud_ai_model.configured_account_default_kinds(selectable)
    from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, filter_viewable

    models = [
        *[model for model in selectable if model.account_id is None],
        *filter_viewable(
            db,
            current_user,
            VISIBLE_AI_MODEL,
            [model for model in selectable if model.account_id is not None],
        ),
    ]
    models = [
        model
        for model in models
        if hosted_model_selectable(model)
        or getattr(current_user, "is_superuser", False) is True
    ]
    return models, account_default_kinds


def _shared_models(db: Session, current_user: User) -> list[Any]:
    """Public projections of the models other accounts share with this one."""
    from preloop.models.crud.resource_share import crud_resource_share
    from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, filter_viewable

    shared = crud_resource_share.public_list(
        db, account_id=current_user.account_id, resource_type="ai_model"
    )
    return list(filter_viewable(db, current_user, VISIBLE_AI_MODEL, shared))


def listed_model_ids(db: Session, current_user: User) -> list[uuid.UUID]:
    """Every model the Models page lists, so other pages can count the same."""
    registered, _ = _visible_overview_models(db, current_user)
    return [row.id for row in (*registered, *_shared_models(db, current_user))]


class CatalogDraft(BaseModel):
    """Non-secret identifiers for previewing a new model."""

    provider: str = Field(min_length=1, max_length=128)
    identifier: str = Field(min_length=1, max_length=512)
    endpoint: str | None = None
    connection_id: uuid.UUID | None = None


@router.post("/ai-models/catalog-price", tags=["AI Models"])
@require_permission("create_ai_models")
def preview_catalog_price(
    draft: CatalogDraft,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelPricingResponse:
    """Read published rates without creating a registration or sending a request."""
    from preloop.services.ai_model_pricing import catalog_pricing

    endpoint = draft.endpoint
    if draft.connection_id:
        connection = _get_account_ai_model(
            db=db, model_id=draft.connection_id, current_user=current_user, view=True
        )
        if connection.provider_name != draft.provider:
            raise HTTPException(409, "Choose a matching provider connection.")
        endpoint = connection.api_endpoint
    model = models.AIModel(
        id=uuid.UUID(int=0),
        account_id=current_user.account_id,
        name=draft.identifier,
        model_identifier=draft.identifier,
        provider_name=draft.provider,
        api_endpoint=endpoint,
        meta_data={},
    )
    return catalog_pricing(model)


_DIRECTORY_USAGE: InFlight[list[dict[str, Any]]] = InFlight()


@router.get("/ai-models/directory", tags=["AI Models"])
@heavy_route
@require_permission("view_ai_models")
def get_model_directory(
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    q: str = Query("", max_length=256),
    provider: str = "",
    connection: str = "",
    health: str = "",
    credential: str = "",
    gateway: Literal["enabled", "disabled", ""] = "",
    reusable: bool = False,
    unpriced: bool = False,
    default_only: bool = False,
    group: bool = False,
    sort: str = "name",
    cursor: str | None = Query(None, max_length=64),
    count_only: bool = False,
    limit: int = Query(50, ge=1, le=50),
    include_usage: Annotated[
        bool,
        Query(
            description=(
                "Measure usage, cost, sessions and health. Without them the rows "
                "return at once with those values empty."
            ),
        ),
    ] = True,
) -> DirectoryPage | DirectoryCount:
    """List visible models or provider contexts with a fixed set of bulk reads."""
    from sqlalchemy.exc import SQLAlchemyError
    from preloop.services.model_directory import can_view_directory_cost, is_zero_cost

    from preloop.services.analytics_history import (
        resolve_history_window,
        restrict_history_window,
    )

    account = _get_current_account(db=db, current_user=current_user)
    if not current_user.id or account.id != current_user.account_id:
        raise HTTPException(404, "Account not found")
    _require_model_reader(db, current_user)
    if not include_usage and (
        count_only
        or group
        or health
        or unpriced
        or sort.removeprefix("-") in USAGE_SORTS
    ):
        raise HTTPException(422, "This selection needs usage.")
    account_id = str(account.id)
    can_view_cost = can_view_directory_cost(db, current_user)
    if not can_view_cost and sort.removeprefix("-") == "cost":
        raise HTTPException(403, "Cost is unavailable")
    history = resolve_history_window(db, account=account)
    requested_start, requested_end = normalize_usage_period(start_date, end_date)
    start, end = restrict_history_window(
        db,
        account=account,
        start_date=requested_start,
        end_date=requested_end,
        history_window=history,
    )
    assert start is not None and end is not None
    registrations, kinds = _visible_overview_models(db, current_user)
    rows = [shared_registration(row) for row in _shared_models(db, current_user)]
    ids = [str(row.id) for row in registrations]
    rates = get_effective_pricing_bulk(
        db, account_id=current_user.account_id, ai_models=registrations
    )
    usage: dict[str, dict[str, Any]] = {}
    sessions: dict[str, int] = {}
    covered: dict[str, bool | None] = {}
    available = include_usage
    prior = None

    def usage_groups(
        since: datetime, until: datetime, *, failures: bool = True
    ) -> list[dict[str, Any]]:
        """Read the same visible model set and price coverage for either window."""
        return crud_api_usage.get_gateway_usage_by_model(
            db,
            account_id=account_id,
            start_date=since,
            end_date=until,
            ai_model_ids=ids,
            include_zero_priced_count=False,
            include_failures=failures,
            require_complete_cost=True,
            limit=None,
        )

    if ids and include_usage:
        try:
            # The page asks for its rows and their count together, over the
            # same models and window.
            usage = _collapse_usage_by_model(
                _DIRECTORY_USAGE.read(
                    (account_id, tuple(sorted(ids)), start, end),
                    lambda: usage_groups(start, end),
                )
            )
            if can_view_cost:
                covered = crud_api_usage.covered_models(
                    db,
                    account_id=account_id,
                    ai_model_ids=[k for k, v in usage.items() if is_zero_cost(v)],
                    start_date=start,
                    end_date=end,
                )
            if (
                can_view_cost
                and count_only
                and (history.cutoff is None or start - (end - start) >= history.cutoff)
            ):
                previous = usage_groups(start - (end - start), start, failures=False)
                if all(
                    not item.get("unpriced_request_count")
                    and item.get("estimated_cost") is not None
                    for item in previous
                ):
                    prior = sum(item["estimated_cost"] for item in previous)
            elif not count_only:
                sessions = crud_runtime_session.count_active_sessions_by_model(
                    db,
                    account_id=account_id,
                    start_date=start,
                    end_date=end,
                    ai_model_ids=ids,
                )
        except SQLAlchemyError:
            logger.warning("Model usage totals are unavailable")
            available = False
    for model in registrations:
        key = str(model.id)
        rows.append(
            registration(
                model,
                default_kinds=kinds,
                rate=rates[key],
                usage=usage.get(key, {}) if available else None,
                sessions=sessions.get(key, 0) if available else None,
                covered=covered.get(key, False),
            )
        )
    # A failure somebody answered is no open work: rows, counts and filters all
    # read this one status, so they cannot disagree.
    failing = {row.id: row for row in rows if row.health == "Failing"}
    if failing and available:
        dismissals = {
            row.item_id: row
            for row in crud_attention_dismissal.get_active_for_account(
                db, account_id=account.id
            )
            if row.item_id.startswith("model:")
        }
        for model in registrations:
            row = failing.get(str(model.id))
            # A broken sign-in is still broken, whoever has seen it.
            if row is not None and row.credentials != "Repair":
                groups = usage.get(row.id, {}).get("failure_groups", [])
                if acknowledged(_alias_failures(groups, asked_since=False), dismissals):
                    row.health = "Acknowledged"
    result = directory(
        rows,
        group=group,
        q=q,
        provider=provider,
        connection=connection,
        health=health,
        credential=credential,
        gateway=gateway,
        reusable=reusable,
        unpriced=unpriced,
        default_only=default_only,
        sort=sort,
        scope=f"{account_id}/{current_user.id}/{start_date}/{end_date}",
        cursor=cursor,
        count_only=count_only,
        limit=limit,
        period_start=start,
        period_end=end,
        usage_available=available,
        prior_cost=prior,
        can_view_cost=can_view_cost,
    )
    if not include_usage and isinstance(result, DirectoryPage):
        # Health follows from the requests nobody counted here. Say nothing
        # rather than "Pending", which is an answer.
        for row in result.items:
            if row.ownership != "Shared":
                row.health = ""
    # Only the returned registrations need inbox keys. Use the same restricted
    # window and grouped rows that supplied their totals, even after a rename.
    if isinstance(result, DirectoryPage) and available and not group:
        for row in result.items:
            if row.failures and row.ownership != "Shared":
                row.alias_failures = _alias_failures(
                    usage[row.id]["failure_groups"], asked_since=False
                )
    return result


@router.get(
    "/ai-models/overview",
    response_model=AIModelsOverviewResponse,
    summary="Get AI Models Overview",
    tags=["AI Models"],
)
@heavy_route
@require_permission("view_ai_models")
def get_ai_models_overview(
    request: Request,
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    failed_since: Optional[List[str]] = Query(
        None,
        description=(
            "Repeatable '<ai_model_id>:<ISO-8601 timestamp>' pair. Each pair "
            "asks for that model's failed_requests_since: how many of its "
            "failures in this window are newer than the timestamp. The "
            "console passes the moment an operator marked the model fixed, "
            "so a row can say '2 failed since fix' instead of repeating the "
            "whole window's total."
        ),
    ),
    include_prior_period: bool = Query(
        False,
        description=(
            "Also return prior_period_estimated_cost, the spend of the window "
            "of equal length just before this one, so the page needs one "
            "request instead of two."
        ),
    ),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelsOverviewResponse:
    """Return usage, active sessions and price source for every model."""
    # Declared before ``/ai-models/{model_id}`` so the literal path wins the
    # route match.
    #
    # Answers the whole page in a fixed number of queries: the models, one
    # grouped usage aggregate, one grouped active-session count and one read
    # of the account's price overrides. The per-model summary, runtime-session,
    # interaction and pricing endpoints stay for the detail page, where they
    # are asked for one model at a time.
    can_view_cost = _can_view_model_cost(db, current_user)
    _check_model_order(request, can_view_cost)
    period_start, period_end = normalize_usage_period(start_date, end_date)
    account_id = str(current_user.account_id)
    models, account_default_kinds = _visible_overview_models(db, current_user)
    if not models:
        return AIModelsOverviewResponse(
            period_start=period_start,
            period_end=period_end,
            models=[],
            cost_withheld=not can_view_cost,
            prior_period_estimated_cost=0.0
            if can_view_cost and include_prior_period
            else None,
        )

    model_ids = [str(model.id) for model in models]
    known_ids = set(model_ids)
    # Pairs for models this account does not have are dropped rather than
    # rejected: a stale console tab is not a bad request.
    failed_since_by_model = {
        model_id: moment
        for model_id, moment in _parse_failed_since(failed_since).items()
        if model_id in known_ids
    }
    # ``limit=None``: this is a total per model, and a request-count-ordered
    # truncation would silently zero the quietest models on the page.
    usage_rows = crud_api_usage.get_gateway_usage_by_model(
        db,
        account_id=account_id,
        start_date=period_start,
        end_date=period_end,
        ai_model_ids=model_ids,
        failed_since=failed_since_by_model or None,
        include_zero_priced_count=False,
        require_complete_cost=True,
        limit=None,
    )
    usage_by_model = _collapse_usage_by_model(usage_rows)
    active_sessions = crud_runtime_session.count_active_sessions_by_model(
        db,
        account_id=account_id,
        ai_model_ids=model_ids,
        start_date=period_start,
        end_date=period_end,
    )
    pricing = get_effective_pricing_bulk(
        db, account_id=current_user.account_id, ai_models=models
    )

    items: List[AIModelOverviewItem] = []
    for model in models:
        model_id = str(model.id)
        usage = usage_by_model.get(model_id)
        requests = usage["request_count"] if usage else 0
        failed = usage["failed_request_count"] if usage else 0
        asked_since = model_id in failed_since_by_model
        alias_failures = _alias_failures(
            usage["failure_groups"] if usage else [],
            asked_since=asked_since,
        )
        items.append(
            AIModelOverviewItem(
                ai_model_id=model_id,
                model_name=model.name,
                provider_name=model.provider_name,
                model_identifier=model.model_identifier,
                model_alias=_gateway_alias(model),
                is_default=bool(model.is_default)
                and (
                    model.account_id is not None
                    or model.model_kind not in account_default_kinds
                ),
                total_requests=requests,
                successful_requests=max(requests - failed, 0),
                failed_requests=failed,
                token_usage=GatewayTokenUsage.from_row(usage),
                estimated_cost=(usage.get("estimated_cost") if usage else 0.0)
                if can_view_cost
                else None,
                cost_withheld=not can_view_cost,
                unpriced_request_count=usage["unpriced_request_count"] if usage else 0,
                active_session_count=active_sessions.get(model_id, 0),
                last_request_at=usage["last_request_at"] if usage else None,
                last_failure_at=usage["last_failure_at"] if usage else None,
                last_failure_alias=usage["last_failure_alias"] if usage else None,
                failed_requests_since=(
                    usage["failed_request_count_since"]
                    if usage and asked_since
                    else None
                ),
                alias_failures=alias_failures,
                pricing_source=(
                    pricing[model_id].source if model_id in pricing else "none"
                ),
            )
        )

    prior_cost: Optional[float] = None
    if can_view_cost and include_prior_period:
        prior_cost = crud_api_usage.sum_gateway_model_cost(
            db,
            account_id=account_id,
            start_date=period_start - (period_end - period_start),
            end_date=period_start,
            ai_model_ids=model_ids,
        )

    return AIModelsOverviewResponse(
        period_start=period_start,
        period_end=period_end,
        models=items,
        cost_withheld=not can_view_cost,
        prior_period_estimated_cost=prior_cost,
    )


@router.get(
    "/ai-models/overview/usage",
    response_model=AIModelsUsageOverviewResponse,
    summary="Get AI Models Usage Overview",
)
@heavy_route
@require_permission("view_ai_models")
def get_ai_models_usage_overview(
    request: Request,
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelsUsageOverviewResponse:
    """Return recorded requests, tokens and cost for each visible model."""
    can_view_cost = _can_view_model_cost(db, current_user)
    _check_model_order(request, can_view_cost)
    period_start, period_end = normalize_usage_period(start_date, end_date)
    models, _ = _visible_overview_models(db, current_user)
    model_ids = [str(model.id) for model in models]
    usage_rows = crud_api_usage.get_gateway_usage_totals_for_models(
        db,
        account_id=str(current_user.account_id),
        start_date=period_start,
        end_date=period_end,
        ai_model_ids=model_ids,
    )
    items = []
    for model_id in model_ids:
        usage = usage_rows.get(model_id)
        items.append(
            AIModelUsageOverviewItem(
                ai_model_id=model_id,
                total_requests=usage["request_count"] if usage else 0,
                token_usage=GatewayTokenUsage.from_row(usage),
                estimated_cost=(usage.get("estimated_cost") if usage else 0.0)
                if can_view_cost
                else None,
                cost_withheld=not can_view_cost,
            )
        )
    return AIModelsUsageOverviewResponse(
        period_start=period_start,
        period_end=period_end,
        models=items,
        cost_withheld=not can_view_cost,
    )


@router.get(
    "/ai-models/overview/failure-counts",
    summary="Count AI Model Failures Since Acknowledgement",
    tags=["AI Models"],
)
@heavy_route
@require_permission("view_ai_models")
def get_ai_models_failure_counts(
    start_date: Optional[datetime] = Query(None),
    end_date: Optional[datetime] = Query(None),
    failed_since: Optional[List[str]] = Query(
        None, description="Repeatable '<ai_model_id>:<ISO-8601 timestamp>' pair."
    ),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> dict[str, int]:
    """Return post-marker failure counts for the requested visible models."""
    period_start, period_end = normalize_usage_period(start_date, end_date)
    markers = _parse_failed_since(failed_since)
    if not markers:
        return {}
    models, _ = _visible_overview_models(db, current_user)
    visible_markers = {
        str(model.id): markers[str(model.id)]
        for model in models
        if str(model.id) in markers
    }
    return crud_api_usage.count_gateway_model_failures_since(
        db,
        account_id=str(current_user.account_id),
        start_date=period_start,
        end_date=period_end,
        failed_since=visible_markers,
    )


@router.get(
    "/ai-models/{model_id}",
    response_model=SharedResourceRead | AIModelRead,
    summary="Get AI Model by ID",
    tags=["AI Models"],
)
@require_permission("view_ai_models")
def get_ai_model(
    model_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> SharedResourceRead | AIModelRead:
    """Retrieve a specific AI Model by its ID."""
    from preloop.models.crud.resource_share import crud_resource_share

    shared = crud_resource_share.public_read(
        db,
        account_id=current_user.account_id,
        resource_type="ai_model",
        resource_id=model_id,
    )
    if shared is not None:
        from preloop.plugins.account_hooks import VISIBLE_AI_MODEL, filter_viewable

        if not filter_viewable(db, current_user, VISIBLE_AI_MODEL, [shared]):
            raise HTTPException(404, "Resource not found")
        return shared
    model = _get_readable_ai_model(db=db, model_id=model_id, current_user=current_user)
    from preloop.services.model_executor_eligibility import model_executor_eligibility
    from preloop.services.model_route import model_route

    model.executor_eligibility = model_executor_eligibility(db, model, current_user)
    if model.account_id is None:
        public = public_built_in_model(
            model,
            account_has_default=crud_ai_model.account_default_model_exists(
                db, account_id=current_user.account_id, model_kind=model.model_kind
            ),
        )
        public.route = model_route(model)
        return public
    model.route = model_route(model)
    if not _can_see_credential_lifetime(db, current_user):
        return model
    expires_at, setup_token = _credential_lifetime(db, model)
    if expires_at is None and not setup_token:
        return model
    read = AIModelRead.model_validate(model)
    read.credentials_expires_at = expires_at
    read.credentials_setup_token = setup_token
    return read


def _can_see_credential_lifetime(db: Session, user: User) -> bool:
    """Account admins and the model's editors may see when a login expires."""
    from preloop.utils.permissions import user_holds_permission

    return bool(getattr(user, "is_superuser", False)) or user_holds_permission(
        db, user, "edit_ai_models"
    )


def _credential_lifetime(
    db: Session, model: AIModel
) -> tuple[Optional[datetime], bool]:
    """Read the expiry and custody of a subscription without exposing tokens."""
    if not getattr(model, "credentials_secret_id", None):
        return None, False
    try:
        resolved = get_secret_service().resolve_ai_model_credentials(
            model, db=db, allow_refresh=False
        )
    except (ValueError, LookupError, RuntimeError):
        return None, False
    if (
        resolved is None
        or resolved.credential_type not in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES
    ):
        return None, False
    payload = resolved.payload or {}
    expires_ms = _coerce_expires_ms(payload)
    expiry = (
        datetime.fromtimestamp(expires_ms / 1000, tz=timezone.utc)
        if expires_ms is not None
        else None
    )
    return expiry, (
        resolved.credential_type == ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE
        and payload.get("setup_token") is True
    )


@router.get(
    "/ai-models/{model_id}/used-by",
    response_model=AIModelUsedByResponse,
    tags=["AI Models"],
)
@require_permission("view_ai_models")
def get_ai_model_used_by(
    model_id: uuid.UUID,
    following_default: bool = False,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelUsedByResponse:
    """List visible, tenant-owned agents and flows configured to use a model."""
    from preloop.services.ai_model_usage_links import configured_model_consumers

    model = _get_readable_ai_model(db=db, model_id=model_id, current_user=current_user)
    if following_default:
        from preloop.services.ai_model_usage_links import (
            can_access_consumers,
            flow_links,
            MAX_CONSUMERS,
        )

        if model.model_kind != "llm" or not can_access_consumers(
            db, current_user, "view_flows"
        ):
            return AIModelUsedByResponse()
        unpinned = crud_flow.without_model(
            db, account_id=str(current_user.account_id), limit=MAX_CONSUMERS + 1
        )
        return AIModelUsedByResponse(
            flows=flow_links(db, user=current_user, flows=unpinned[:MAX_CONSUMERS]),
            truncated=len(unpinned) > MAX_CONSUMERS,
        )
    own_secret = (
        model.credentials_secret_id
        if model.account_id is not None
        and str(model.account_id) == str(current_user.account_id)
        else None
    )
    return configured_model_consumers(
        db,
        user=current_user,
        model_id=str(model_id),
        credentials_secret_id=own_secret,
    )


# Both dates omitted means the last 7 days (model_detail_window). One bound
# the caller sends is kept, so a 30-day request still covers 30 days.
_MODEL_DETAIL_WINDOW_NOTE = (
    "When both start_date and end_date are omitted, the server uses the "
    "last 7 days. A bound the caller sends is kept."
)


@router.get(
    "/ai-models/{model_id}/summary",
    response_model=AIModelGatewayUsageSummaryResponse,
    summary="Get AI Model Usage Summary",
    tags=["AI Models"],
)
@require_permission("view_ai_models")
def get_ai_model_usage_summary(
    model_id: uuid.UUID,
    include_reviews: bool = False,
    start_date: Optional[datetime] = Query(
        None,
        description="Lower bound of the summary window. " + _MODEL_DETAIL_WINDOW_NOTE,
    ),
    end_date: Optional[datetime] = Query(
        None,
        description="Upper bound of the summary window. " + _MODEL_DETAIL_WINDOW_NOTE,
    ),
    failed_since: Optional[datetime] = Query(
        None,
        description=(
            "Count this model's failures newer than this moment into "
            "failed_requests_since. The console passes the moment the model "
            "was marked fixed."
        ),
    ),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelGatewayUsageSummaryResponse:
    """Return model-scoped gateway usage totals for one AI model."""
    can_view_cost = _can_view_model_cost(db, current_user)
    db_model = _get_readable_ai_model(
        db=db, model_id=model_id, current_user=current_user
    )
    # Same omitted-date window as the two lists. All time sends no dates,
    # and the summary must not stay on 30 days while the lists cover 7.
    start_date, end_date = model_detail_window(start_date, end_date)
    summary = ModelGatewayUsageService(db).get_ai_model_summary(
        ai_model=db_model,
        can_view_cost=can_view_cost,
        session_scope=_model_session_scope(db, current_user),
        account_id=current_user.account_id,
        start_date=start_date,
        end_date=end_date,
        failed_since=failed_since,
    )
    from preloop.services.member_scope import own_work_user_id

    own = own_work_user_id(db, current_user)
    if own is not None or include_reviews:
        # Activity has its own permission-checked page. The aggregate cache
        # must not receive session names or excerpts.
        summary.usage_by_session = []
    if include_reviews:
        from preloop.services.ai_model_usage_links import can_access_consumers

        if own is None and can_access_consumers(db, current_user, "view_flows"):
            from preloop.plugins.account_hooks import (
                VISIBLE_FLOW,
                filter_viewable,
                get_authorizer,
            )

            visible_flow_ids = None
            if get_authorizer() is not None:
                flows = crud_flow.get_multi(
                    db,
                    account_id=str(current_user.account_id),
                    lightweight=True,
                    limit=None,
                )
                visible_flow_ids = [
                    flow.id
                    for flow in filter_viewable(db, current_user, VISIBLE_FLOW, flows)
                ]
            summary.review_runs, review_cost = crud_api_usage.model_review_cost(
                db,
                visible_flow_ids=visible_flow_ids,
                account_id=str(current_user.account_id),
                model_id=str(model_id),
                start=summary.period_start,
                end=summary.period_end,
            )
            summary.cost_per_review = review_cost if can_view_cost else None
    return summary


@router.get(
    "/ai-models/{model_id}/runtime-sessions",
    response_model=AccountRuntimeSessionListResponse,
    summary="List AI Model Runtime Sessions",
    tags=["AI Models"],
)
@heavy_route
@require_permission("view_ai_models")
@require_permission("view_runtime_sessions")
def list_ai_model_runtime_sessions(
    request: Request,
    response: Response,
    model_id: uuid.UUID,
    query: Optional[str] = Query(None, min_length=1),
    session_source_type: Optional[str] = Query(None),
    status: str = Query("all", pattern="^(all|active|ended)$"),
    start_date: Optional[datetime] = Query(
        None,
        description=("Lower bound of the session window. " + _MODEL_DETAIL_WINDOW_NOTE),
    ),
    end_date: Optional[datetime] = Query(
        None,
        description=("Upper bound of the session window. " + _MODEL_DETAIL_WINDOW_NOTE),
    ),
    limit: int = Query(20, ge=0, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AccountRuntimeSessionListResponse:
    """List runtime sessions that used one durable AI model."""
    _require_model_reader(db, current_user)
    db_model = _get_readable_ai_model(
        db=db, model_id=model_id, current_user=current_user
    )
    account = _get_current_account(db=db, current_user=current_user)
    # No dates means the last 7 days. The console sends the range it shows.
    start_date, end_date = model_detail_window(start_date, end_date)
    allowed = require_session_reader(db, current_user, response)
    _check_model_order(request, allowed)
    from preloop.services.member_scope import own_work_user_id, restrict_session_list

    own_only = own_work_user_id(db, current_user)
    listed = RuntimeSessionExplorerService(db).list_account_sessions(
        account=account,
        owner_user_id=str(own_only) if own_only else None,
        query=query,
        include_opening_prompts=include_opening_prompts(db, current_user, query),
        ai_model_id=str(db_model.id),
        session_source_type=session_source_type,
        status=status,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        offset=offset,
    )
    if own_only is not None:
        restrict_session_list(db, current_user, listed)
    return project_session_list(listed, can_view_cost=allowed)


@router.get(
    "/ai-models/{model_id}/interactions",
    response_model=AIModelGatewayUsageSearchResponse,
    summary="List AI Model Interactions",
    tags=["AI Models"],
)
@require_permission("view_ai_models")
def list_ai_model_interactions(
    model_id: uuid.UUID,
    query: Optional[str] = Query(None, min_length=1),
    runtime_session_id: Optional[str] = Query(None),
    session_source_type: Optional[str] = Query(None),
    start_date: Optional[datetime] = Query(
        None,
        description=(
            "Lower bound of the interaction window. " + _MODEL_DETAIL_WINDOW_NOTE
        ),
    ),
    end_date: Optional[datetime] = Query(
        None,
        description=(
            "Upper bound of the interaction window. " + _MODEL_DETAIL_WINDOW_NOTE
        ),
    ),
    limit: int = Query(20, ge=0, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelGatewayUsageSearchResponse:
    """List indexed gateway interactions scoped to one AI model."""
    can_view_cost = _can_view_model_cost(db, current_user)
    db_model = _get_readable_ai_model(
        db=db, model_id=model_id, current_user=current_user
    )
    account = _get_current_account(db=db, current_user=current_user)
    # No dates means the last 7 days. The console sends the range it shows.
    start_date, end_date = model_detail_window(start_date, end_date)
    # Unlinked captures can contain account work even after filtering sessions.
    from preloop.services.member_scope import own_work_user_id

    if own_work_user_id(db, current_user) is not None:
        raise HTTPException(403, "Captured requests require access to account work.")
    page = ModelGatewayUsageService(db).search_account_interactions(
        account=account,
        model_cost_visible=can_view_cost,
        session_scope=_model_session_scope(db, current_user),
        query=query,
        start_date=start_date,
        end_date=end_date,
        ai_model_id=str(db_model.id),
        runtime_session_id=runtime_session_id,
        session_source_type=session_source_type,
        limit=limit,
        offset=offset,
    )
    return AIModelGatewayUsageSearchResponse.model_validate(page)


# Same key the gateway reads (openai_gateway.CODEX_UPSTREAM_WS_ACCOUNT_SETTING).
CODEX_UPSTREAM_WS_SETTING = "codex_upstream_websocket"


def _apply_codex_ws_override(db_model: Any, obj_in: Dict[str, Any]) -> Dict[str, Any]:
    """Fold ``codex_upstream_websocket`` into ``meta_data`` (#1524).

    The flag merges into the meta_data being written (the request's, or the
    stored one when the request carries none), so setting it never drops
    other keys such as the gateway block. ``None`` removes the override.
    """
    obj_in = dict(obj_in)
    value = obj_in.pop("codex_upstream_websocket")
    provider = (
        str(obj_in.get("provider_name") or db_model.provider_name or "").strip().lower()
    )
    if provider != "openai-codex" and value is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="codex_upstream_websocket applies only to openai-codex models",
        )
    base = obj_in.get("meta_data")
    if not isinstance(base, dict):
        base = db_model.meta_data if isinstance(db_model.meta_data, dict) else {}
    meta = dict(base)
    if value is None:
        meta.pop(CODEX_UPSTREAM_WS_SETTING, None)
    else:
        meta[CODEX_UPSTREAM_WS_SETTING] = value
    obj_in["meta_data"] = meta
    return obj_in


@router.put(
    "/ai-models/{model_id}",
    response_model=AIModelRead,
    summary="Update AI Model",
    tags=["AI Models"],
)
@require_permission("edit_ai_models")
def update_ai_model(
    model_id: uuid.UUID,
    ai_model_in: AIModelUpdate,
    model_only: bool = False,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelRead:
    """Update an existing AI Model by its ID."""
    ensure_permission_in_oss(db, current_user, "edit_ai_models")
    db_model = _get_account_ai_model(
        db=db, model_id=model_id, current_user=current_user, view=model_only
    )

    previous = _model_audit_state(db_model)
    previous_credential = _credential_audit_state(db, db_model)
    obj_in = ai_model_in.dict(exclude_unset=True)
    if "codex_upstream_websocket" in obj_in:
        obj_in = _apply_codex_ws_override(db_model, obj_in)
    try:
        updated_model = crud_ai_model.update(
            db=db,
            db_obj=db_model,
            obj_in=obj_in,
            **({"model_only": True} if model_only else {}),
        )
    except (DefaultModelConflictError, SubscriptionCredentialConflictError) as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    current = _model_audit_state(updated_model)
    changed = [
        field
        for field in current
        if field != "reference_id" and current[field] != previous[field]
    ]
    freeform = sorted(set(obj_in) & {"meta_data", "model_parameters"})
    if changed or freeform:
        log_config_change(
            db,
            user=current_user,
            config_type="ai_model",
            action="updated",
            old_value={"id": str(model_id), **{k: previous[k] for k in changed}},
            new_value={
                "id": str(model_id),
                "changed_fields": changed + freeform,
                **{k: current[k] for k in changed},
            },
        )
    credential = _credential_audit_state(db, updated_model)
    material_supplied = any(obj_in.get(k) for k in _CREDENTIAL_INPUT_FIELDS)
    if credential != previous_credential or material_supplied:
        log_config_change(
            db,
            user=current_user,
            config_type="secret_reference",
            action="replaced" if previous_credential else "set",
            old_value=previous_credential,
            new_value=credential,
        )
    return updated_model


def _owner_flow_use_state(
    db: Session, db_model: AIModel, current_user: User
) -> AIModelOwnerFlowUseRead:
    """Describe the owner-flow opt-in from the current user's point of view."""
    from datetime import timedelta

    from preloop.services.subscription_flow_use import (
        owner_flow_use_enabled,
        subscription_owner_user_id,
    )

    applicable = bool(getattr(db_model, "is_principal_bound_oauth", False))
    if not applicable:
        return AIModelOwnerFlowUseRead(
            applicable=False, enabled=False, can_manage=False
        )
    owner = subscription_owner_user_id(db, db_model)
    can_manage = owner is not None and owner == str(current_user.id)
    usage = None
    if can_manage:
        end = datetime.now(timezone.utc)
        usage = AIModelOwnerFlowUsage(
            **crud_api_usage.owner_flow_subscription_usage(
                db,
                account_id=current_user.account_id,
                ai_model_id=db_model.id,
                start=end - timedelta(days=30),
                end=end,
            )
        )
    return AIModelOwnerFlowUseRead(
        applicable=True,
        enabled=owner_flow_use_enabled(db, db_model),
        can_manage=can_manage,
        usage=usage,
    )


@router.get(
    "/ai-models/{model_id}/owner-flow-use",
    response_model=AIModelOwnerFlowUseRead,
    summary="Get Owner Flow Subscription Use",
    tags=["AI Models"],
)
@require_permission("view_ai_models")
def get_ai_model_owner_flow_use(
    model_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelOwnerFlowUseRead:
    """Whether hosted flows owned by the subscription's owner may use it."""
    db_model = _get_account_ai_model(
        db=db, model_id=model_id, current_user=current_user, view=True
    )
    return _owner_flow_use_state(db, db_model, current_user)


@router.put(
    "/ai-models/{model_id}/owner-flow-use",
    response_model=AIModelOwnerFlowUseRead,
    summary="Set Owner Flow Subscription Use",
    tags=["AI Models"],
)
@require_permission("view_ai_models")
def set_ai_model_owner_flow_use(
    model_id: uuid.UUID,
    body: AIModelOwnerFlowUseUpdate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelOwnerFlowUseRead:
    """Let (or stop) the subscription owner's own flows use this model.

    Only the user who owns the subscription (the owner of the managed agent
    bound to it) may change this. Account admins cannot set it for another
    user: a flow may spend a subscription only with its owner's consent.
    """
    from preloop.services.subscription_flow_use import subscription_owner_user_id

    db_model = _get_account_ai_model(
        db=db, model_id=model_id, current_user=current_user, view=True
    )
    if not bool(getattr(db_model, "is_principal_bound_oauth", False)):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only subscription (OAuth) models have this setting",
        )
    if subscription_owner_user_id(db, db_model) != str(current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the subscription's owner can change this setting",
        )
    from preloop.utils.audit import log_config_change

    was_enabled = db_model.owner_flow_use_user_id is not None
    crud_ai_model.set_owner_flow_use(
        db, db_obj=db_model, user_id=current_user.id if body.enabled else None
    )
    log_config_change(
        db,
        user=current_user,
        config_type="ai_model_owner_flow_use",
        action="updated",
        old_value={"ai_model_id": str(db_model.id), "enabled": was_enabled},
        new_value={"ai_model_id": str(db_model.id), "enabled": body.enabled},
    )
    return _owner_flow_use_state(db, db_model, current_user)


@router.delete(
    "/ai-models/{model_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete AI Model",
    responses={
        409: {
            "model": AIModelInUseResponse,
            "description": "Flows still select the model; pass force=true",
        }
    },
    tags=["AI Models"],
)
@require_permission("delete_ai_models")
def delete_ai_model(
    model_id: uuid.UUID,
    force: Annotated[
        bool,
        Query(
            description=(
                "Delete even though flows select the model. Those flows are "
                "marked with missing model selections and named in the audit entry."
            )
        ),
    ] = False,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
    protect_references: Annotated[
        bool,
        Query(description="Keep models still selected by saved flows or other agents."),
    ] = False,
) -> Response:
    """Delete an AI Model by its ID.

    While any enabled flow of the account selects the model (its own model, a
    routing or label rule, or the retry model), the delete is refused with
    409 ``model_in_use`` and the enabled flows the caller can see. Disabled
    flows do not block it. ``force=true`` deletes anyway. Either way, each
    flow records which model it lost and reports missing health until its
    affected selections are repaired. Routing rules are retained to avoid
    silently substituting a different model. The audit entry names every
    orphaned flow, enabled or not. Protected cleanup also checks disabled
    flows and other agents' model bindings.
    """
    from preloop.models.crud import crud_flow, crud_managed_agent_ai_model_binding
    from preloop.services.agent_offboard_flows import blocks_model_removal
    from preloop.services.ai_model_usage_links import flow_links

    ensure_permission_in_oss(db, current_user, "delete_ai_models")
    model = _get_account_ai_model(db=db, model_id=model_id, current_user=current_user)
    if blocks_model_removal(db, account_id=current_user.account_id, model=model):
        raise HTTPException(409, detail={"message": "This model is still in use."})
    consumers = list(
        # Every match, not a page: a forced delete must mark and audit each
        # flow that loses its model.
        crud_flow.list_configured_for_model(
            db,
            account_id=str(current_user.account_id),
            model_id=str(model_id),
            limit=None,
            with_agent_config=True,
        )
    )
    # A disabled flow cannot fail now, so only enabled ones block. Disabled
    # ones still lose the model: they are marked and audited below.
    enabled = [flow for flow in consumers if flow.is_enabled]
    if protect_references:
        metadata = model.meta_data if isinstance(model.meta_data, dict) else {}
        try:
            owner = str(uuid.UUID(str(metadata.get("managed_agent_id"))))
        except ValueError:
            owner = None
        if crud_managed_agent_ai_model_binding.model_bound_to_other_agent(
            db,
            account_id=str(current_user.account_id),
            ai_model_id=str(model_id),
            agent_id=owner,
        ):
            raise HTTPException(
                409, detail={"message": "Another agent still uses this model."}
            )
    blocking_flows = consumers if protect_references else enabled
    if blocking_flows and (protect_references or not force):
        count = len(blocking_flows)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=AIModelInUseDetail(
                message=(
                    "Saved flows still use this model. Change their model first."
                    if protect_references
                    else (
                        f"{count} enabled flow{'' if count == 1 else 's'} still "
                        f"use{'s' if count == 1 else ''} this model. Point them at "
                        "another model, or delete with force=true to leave them "
                        "without one."
                    )
                ),
                flow_count=count,
                disabled_flow_count=len(consumers) - count,
                flows=flow_links(db, user=current_user, flows=blocking_flows),
            ).model_dump(mode="json"),
        )
    previous = _model_audit_state(model)
    if consumers:
        previous["orphaned_flows"] = [
            {"id": str(flow.id), "name": flow.name} for flow in consumers
        ]
        crud_flow.mark_model_orphaned(db, flows=consumers, model=model)
    try:
        crud_ai_model.remove(db=db, id=model_id)
    except SubscriptionCredentialConflictError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    log_config_change(
        db,
        user=current_user,
        config_type="ai_model",
        action="deleted",
        old_value=previous,
    )

    # No content returned for HTTP 204
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/ai-models/{model_id}/pricing",
    response_model=AIModelPricingResponse,
    summary="Get AI Model Pricing",
    tags=["AI Models"],
)
@require_permission("view_ai_models")
def get_ai_model_pricing(
    model_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelPricingResponse:
    """Return the effective price for one model and where it came from."""
    db_model = _get_readable_ai_model(
        db=db, model_id=model_id, current_user=current_user
    )
    return get_effective_pricing(
        db, account_id=current_user.account_id, ai_model=db_model
    )


@router.post(
    "/ai-models/{model_id}/pricing/fetch",
    response_model=AIModelPriceQuote,
    summary="Fetch AI Model Pricing From Provider",
    tags=["AI Models"],
)
@require_permission("edit_ai_models")
def fetch_ai_model_pricing(
    model_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelPriceQuote:
    """Read this model's published price from its provider, without saving it.

    A price decides what every past and future request cost, so it is never
    written by a fetch: the numbers come back for a person to confirm, and
    saving one stays with the price override endpoints.
    """
    ensure_permission_in_oss(db, current_user, "edit_ai_models")
    db_model = _get_account_ai_model(
        db=db, model_id=model_id, current_user=current_user
    )
    try:
        return fetch_provider_pricing(db_model)
    except PriceFetchUnsupportedError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except PriceFetchUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
        ) from exc


@router.post(
    "/ai-models/sync",
    response_model=AIModelCatalogSyncResponse,
    summary="Sync Provider Model Catalogs",
    tags=["AI Models"],
)
@require_permission("create_ai_models")
async def sync_ai_model_catalog(
    request: Request,
    request_in: Optional[AIModelCatalogSyncRequest] = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelCatalogSyncResponse:
    """Discover newly released provider models and add them to the catalog.

    Runs the existing live provider discovery against credentials the account
    already stores (the same discovery the console model-add flow uses) and
    creates one AI model per newly discovered identifier via the CRUD layer.
    New rows share the seed model's credential secret and inherit its gateway
    exposure, so authorization semantics are unchanged: API-key models stay
    account-wide, and principal-bound subscription-OAuth models (which cannot
    authenticate server-side discovery) are never created or widened here.

    Backing service: ``preloop.services.ai_model_catalog_sync``. Every added
    model is recorded in the audit trail. Use ``dry_run`` to preview.
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(db, current_user, "create_ai_models")
    )
    summary = await sync_account_model_catalog(
        db,
        user=current_user,
        provider=request_in.provider if request_in else None,
        dry_run=bool(request_in.dry_run) if request_in else False,
        request=request,
    )

    def audit_created_models() -> None:
        """Audit each imported model and shared credential using safe snapshots."""
        for result in summary.providers:
            for model_id in result.added_model_ids:
                model = crud_ai_model.get(
                    db, id=model_id, account_id=str(current_user.account_id)
                )
                if model is None:
                    continue
                log_config_change(
                    db,
                    user=current_user,
                    config_type="ai_model",
                    action="created",
                    new_value=_model_audit_state(model),
                    request=request,
                )
                credential = _credential_audit_state(db, model)
                if credential is not None:
                    log_config_change(
                        db,
                        user=current_user,
                        config_type="secret_reference",
                        action="set",
                        new_value=credential,
                        request=request,
                    )

    await run_db_off_loop(audit_created_models)
    return AIModelCatalogSyncResponse(
        providers=[
            AIModelCatalogSyncProviderResult(
                provider=result.provider,
                source=result.source,
                error=result.error,
                discovered=result.discovered,
                added=result.added,
                skipped_existing=result.skipped_existing,
                note=result.note,
            )
            for result in summary.providers
        ],
        dry_run=summary.dry_run,
    )


def _credential_last_refresh(ai_model: AIModel) -> Optional[datetime]:
    """Return when Preloop last wrote the model's credential bundle.

    The secret row's ``last_verified_at`` is set on import, on every CLI push,
    and on every server-side refresh. The column is stored without a zone and
    holds UTC, so a naive value is tagged as UTC.

    Args:
        ai_model: Account AI model whose credential secret is inspected.

    Returns:
        The timestamp in UTC, or None when the model has no secret row or the
        row was never written with a timestamp.
    """
    secret = getattr(ai_model, "credentials_secret", None)
    value = getattr(secret, "last_verified_at", None) if secret else None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _coerce_expires_ms(payload: Dict) -> Optional[int]:
    """Return the bundle's ``expires`` epoch milliseconds when it is usable.

    Args:
        payload: Decoded structured credential payload.

    Returns:
        A positive integer, or None when the field is absent or malformed.
    """
    expires_raw = payload.get("expires")
    if isinstance(expires_raw, bool):
        return None
    if isinstance(expires_raw, (int, float)) and expires_raw > 0:
        return int(expires_raw)
    return None


@router.post(
    "/ai-models/{model_id}/credentials/rotate",
    response_model=AIModelCredentialRotateResponse,
    summary="Rotate AI Model Credential",
    tags=["AI Models"],
)
@require_permission("edit_ai_models")
def rotate_ai_model_credential(
    model_id: uuid.UUID,
    body: AIModelCredentialRotateRequest,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelCredentialRotateResponse:
    """Replace a model's credential in place and record the rotation.

    The secret is replaced where it is stored, so every model sharing it
    resolves the new key on its next request. Locally encrypted API keys take
    ``api_key``; Vault/OpenBao references take ``external_ref``, which must
    resolve before it is saved. The secret's ``version`` increments and
    ``rotated_at`` is set. An audit event records the secret id, backend and
    versions, never the material. Subscription OAuth and structured
    credentials are refused with 400: they rotate through refresh or
    ``PUT /ai-models/{model_id}``.
    """
    ensure_permission_in_oss(db, current_user, "edit_ai_models")
    api_key = (body.api_key or "").strip() or None
    external_ref = (body.external_ref or "").strip() or None
    if (api_key is None) == (external_ref is None):
        # Fixed message: never echo the submitted material back.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide exactly one non-blank api_key or external_ref",
        )
    db_model = _get_account_ai_model(
        db=db, model_id=model_id, current_user=current_user
    )
    secret_id = db_model.credentials_secret_id
    if secret_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This model has no stored credential to rotate",
        )
    previous_version = db_model.credentials_version or 1
    try:
        secret = get_secret_service().rotate_secret_reference(
            db,
            secret_id=secret_id,
            account_id=current_user.account_id,
            secret_value=api_key,
            external_ref=external_ref,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Credential secret not found",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    from preloop.utils.audit import log_config_change

    from preloop.models.crud import crud_flow
    from preloop.services.ai_model_usage_links import (
        flow_links,
        shared_credential_links,
    )

    shared = crud_ai_model.count_sharing_secret(
        db, secret_id=secret.id, account_id=current_user.account_id
    )
    affected_models = shared_credential_links(
        db, user=current_user, secret_id=secret.id
    )
    affected_flows: dict[str, Any] = {}
    for affected in affected_models:
        for flow in crud_flow.list_configured_for_model(
            db, account_id=str(current_user.account_id), model_id=affected.id
        ):
            affected_flows.setdefault(str(flow.id), flow)
    log_config_change(
        db,
        user=current_user,
        config_type="secret_reference",
        action="rotated",
        old_value={"reference_id": str(secret.id), "version": previous_version},
        new_value={
            "reference_id": str(secret.id),
            "ai_model_id": str(db_model.id),
            "backend_type": secret.backend_type,
            "version": secret.version,
            "shared_model_count": shared,
        },
    )
    return AIModelCredentialRotateResponse(
        secret_id=secret.id,
        backend_type=secret.backend_type,
        version=secret.version,
        rotated_at=secret.rotated_at,
        shared_model_count=shared,
        affected_models=affected_models,
        affected_flows=flow_links(
            db, user=current_user, flows=list(affected_flows.values())
        ),
    )


@router.delete(
    "/ai-models/{model_id}/credentials",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove AI Model Credential",
    tags=["AI Models"],
)
@require_permission("edit_ai_models")
def remove_ai_model_credential(
    model_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> Response:
    """Detach this model's credential without rotating a shared secret."""
    ensure_permission_in_oss(db, current_user, "edit_ai_models")
    model = _get_account_ai_model(db=db, model_id=model_id, current_user=current_user)
    previous = _credential_audit_state(db, model)
    try:
        crud_ai_model.remove_credential(db, db_obj=model)
    except SubscriptionCredentialConflictError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    log_config_change(
        db,
        user=current_user,
        config_type="secret_reference",
        action="removed",
        old_value=previous,
        new_value={"ai_model_id": str(model_id)},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/ai-models/{model_id}/credentials/marker",
    response_model=AIModelCredentialMarkerResponse,
    summary="Read Subscription OAuth Rotation Marker",
    tags=["AI Models"],
)
@require_permission("view_ai_models")
def read_ai_model_credential_marker(
    model_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AIModelCredentialMarkerResponse:
    """Return the rotation marker of a stored subscription-OAuth bundle.

    Subscription OAuth grants (Claude Code, Codex) use single-use refresh
    tokens. When both the operator's laptop and Preloop hold a copy, the CLI
    keeps them on one lineage: it pushes a newer local bundle, and pulls
    Preloop's bundle through ``POST /ai-models/{model_id}/credentials/export``
    when Preloop's copy is newer. This read tells the CLI which side is newer
    without downloading tokens on every Codex permission-hook call.

    The response carries no token material: ``expires`` is the stored
    access-token expiry in epoch milliseconds and moves forward on every
    rotation, ``last_refresh`` is when Preloop last wrote the bundle (import,
    CLI push, or server-side refresh), ``credentials_status`` is ``error``
    when the last server-side refresh failed, and ``account_id`` names the
    provider account the bundle belongs to. This read never refreshes the
    bundle, so it cannot rotate the grant by itself. API-key credentials are
    refused with 400.
    """
    db_model = _get_account_ai_model(
        db=db, model_id=model_id, current_user=current_user, view=True
    )
    if db_model.credentials_status in {"return_pending", "handed_back"}:
        raise HTTPException(
            409, detail="Run offboard again to finish the subscription hand-back"
        )
    service = get_secret_service()
    resolved = service.resolve_ai_model_credentials(
        db_model, db=db, allow_refresh=False
    )
    if (
        resolved is None
        or resolved.credential_type not in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only subscription OAuth credentials have a rotation marker",
        )
    payload = resolved.payload or {}
    secret = getattr(db_model, "credentials_secret", None)
    status_raw = getattr(secret, "status", None) if secret else None
    merged = getattr(db_model, "merged_login_id", None)
    return AIModelCredentialMarkerResponse(
        merged_login_id=merged
        if isinstance(merged, uuid.UUID) and merged == db_model.credentials_secret_id
        else None,
        gateway_owned=payload.get("refresh_owner") == "gateway"
        or payload.get("setup_token") is True,
        has_refresh_token=bool(payload.get("refresh")),
        credential_type=resolved.credential_type,
        expires=_coerce_expires_ms(payload),
        last_refresh=_credential_last_refresh(db_model),
        credentials_status=status_raw if isinstance(status_raw, str) else None,
        account_id=str(payload.get("account_id") or "").strip() or None,
        login_id=secret.id if isinstance(secret, models.SecretReference) else None,
        sign_in_required_since=service.sign_in_required_since(secret)
        if isinstance(secret, models.SecretReference)
        else None,
    )


def _handback_family(
    db: Session,
    user: User,
    model_id: uuid.UUID,
    agent_id: uuid.UUID | None,
    disabled_flow_ids: set[uuid.UUID],
) -> tuple[models.SecretReference, list[AIModel], dict[uuid.UUID, list[models.Flow]]]:
    """Lock the subscription against rotation and check all affected flows."""
    from preloop.plugins.account_hooks import (
        VISIBLE_AI_MODEL,
        VISIBLE_FLOW,
        filter_viewable,
    )
    from preloop.services.ai_model_usage_links import can_access_consumers, flow_links

    model = _get_account_ai_model(
        db=db, current_user=user, model_id=model_id, view=True
    )
    if not model.is_principal_bound_oauth:
        raise HTTPException(400, detail="A subscription credential is required")
    secret = crud_secret_reference.get_for_update(
        db, account_id=user.account_id, secret_id=model.credentials_secret_id
    )
    if secret is None or secret.status == "handed_back":
        raise HTTPException(409, detail="The subscription credential is unavailable")
    family = crud_ai_model.list_sharing_secret(
        db, account_id=user.account_id, secret_id=secret.id, for_update=True
    )
    if model_id not in {row.id for row in family}:
        raise HTTPException(409, detail="The model credential changed; retry offboard")
    if len(filter_viewable(db, user, VISIBLE_AI_MODEL, family)) != len(family):
        raise HTTPException(403, detail="Permission is required for every shared model")
    from preloop.services.agent_offboard_flows import offboard_fallback_keys

    fallback_keys = offboard_fallback_keys(
        crud_ai_model.get_selectable_for_account(db, account_id=user.account_id),
        {str(row.id) for row in family},
    )
    if crud_flow.has_unsupported_dependency(
        db,
        account_id=user.account_id,
        model_ids={str(row.id) for row in family},
        fallback_keys=set().union(*fallback_keys.values()),
    ):
        raise HTTPException(409, detail="The subscription is still in use.")
    consumers = {
        row.id: crud_flow.list_configured_for_model(
            db,
            account_id=str(user.account_id),
            model_id=str(row.id),
            limit=None,
            for_update=True,
            offboard_fallback_keys=fallback_keys[str(row.id)],
        )
        for row in family
    }
    reviewed = {
        flow.id: flow
        for rows in consumers.values()
        for flow in rows
        if flow.id in disabled_flow_ids and not flow.is_enabled
    }
    if reviewed and (
        not can_access_consumers(db, user, "edit_flows")
        or not can_access_consumers(db, user, "view_flows")
        or len(filter_viewable(db, user, VISIBLE_FLOW, list(reviewed.values())))
        != len(reviewed)
    ):
        raise HTTPException(
            403, detail="Permission is required for every disabled flow"
        )
    flows = {
        flow.id: flow
        for rows in consumers.values()
        for flow in rows
        if flow.id not in reviewed
    }
    if flows:
        raise HTTPException(
            409,
            detail={
                "can_keep_credential": not secret.subscription_return_started,
                **AIModelInUseDetail(
                    message="These flows still select the subscription. Keep the login, disable the flows, or select a replacement.",
                    flow_count=len(flows),
                    disabled_flow_count=sum(
                        not flow.is_enabled for flow in flows.values()
                    ),
                    flows=flow_links(db, user=user, flows=list(flows.values())),
                ).model_dump(mode="json"),
            },
        )
    from preloop.models.crud import crud_managed_agent_ai_model_binding

    owner_tags = {
        row.id: {
            str(value)
            for key in ("managed_agent_id", "onboarding_subscription_owner")
            if (value := (row.meta_data or {}).get(key))
        }
        for row in family
    }
    if agent_id is not None:
        from preloop.models.crud import crud_managed_agent

        agent = crud_managed_agent.get_for_account(
            db, account_id=str(user.account_id), agent_id=str(agent_id)
        )
        if agent is None or (agent.owner_user_id and agent.owner_user_id != user.id):
            raise HTTPException(
                403, detail="Hand back this subscription as the enrolled agent's owner"
            )
        bindings = crud_managed_agent_ai_model_binding.list_for_agent(
            db,
            account_id=str(user.account_id),
            agent_id=str(agent_id),
            include_inactive=True,
        )
        if str(agent_id) not in owner_tags[model_id] and not any(
            binding.ai_model_id == model_id for binding in bindings
        ):
            raise HTTPException(
                409, detail="The specified agent does not use this model"
            )
    if any(
        owner_tags[row.id] - {str(agent_id)}
        or crud_managed_agent_ai_model_binding.model_bound_to_other_agent(
            db,
            account_id=str(user.account_id),
            ai_model_id=str(row.id),
            agent_id=str(agent_id) if agent_id else None,
        )
        for row in family
    ):
        raise HTTPException(
            409,
            detail={
                "code": "other_agent",
                "can_keep_credential": not secret.subscription_return_started,
                "message": "Another agent uses this subscription. Change its model before offboarding.",
            },
        )
    return secret, family, consumers


@router.post("/ai-models/{model_id}/credentials/prepare-hand-back", tags=["AI Models"])
@require_permission("delete_ai_models")
@require_permission("edit_ai_models")
def prepare_subscription_handback(
    model_id: uuid.UUID,
    delivery: SubscriptionHandbackDelivery,
    agent_id: uuid.UUID | None = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> SubscriptionHandbackEnvelope:
    """Replace the grant atomically with a single sealed delivery for this machine."""
    ensure_permission_in_oss(db, current_user, "edit_ai_models")
    ensure_permission_in_oss(db, current_user, "delete_ai_models")
    secret, _, _ = _handback_family(
        db, current_user, model_id, agent_id, delivery.disabled_flow_ids
    )
    if secret.status == "return_pending":
        # A retry obtains the original ciphertext. No refresh grant remains
        # decryptable with the server's at-rest key, even through an alias.
        return SubscriptionHandbackEnvelope(
            secret_id=secret.id, sealed=secret.encrypted_value
        )
    if get_secret_service().oauth_repair_required(secret):
        raise HTTPException(
            409, detail="Repair the subscription login before offboarding"
        )
    # Read the locked pair without consuming a refresh token. The client can
    # renew it after transfer even when its access token has already expired.
    payload = json.loads(get_secret_service().resolve_secret_reference(secret).value)
    bundle = SubscriptionHandbackBundle(
        secret_id=secret.id,
        credential_type=payload["type"],
        access=payload["access"],
        refresh=payload.get("refresh"),
        expires=_coerce_expires_ms(payload),
        account_id=payload.get("account_id"),
        last_refresh=secret.last_verified_at,
        gateway_owned=payload.get("refresh_owner") == "gateway",
    )
    nonce = os.urandom(12)
    encrypted = AESGCM(bytes.fromhex(delivery.delivery_key)).encrypt(
        nonce, bundle.model_dump_json().encode(), str(secret.id).encode()
    )
    sealed = base64.b64encode(nonce + encrypted).decode("ascii")
    crud_secret_reference.freeze_for_handback(
        db, secret=secret, user_id=current_user.id, sealed=sealed
    )
    return SubscriptionHandbackEnvelope(secret_id=secret.id, sealed=sealed)


@router.post("/ai-models/{model_id}/credentials/hand-back", tags=["AI Models"])
@require_permission("delete_ai_models")
@require_permission("edit_ai_models")
def confirm_subscription_handback(
    model_id: uuid.UUID,
    receipt: SubscriptionHandbackReceipt,
    agent_id: uuid.UUID | None = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> SubscriptionHandbackResult:
    """Remove the frozen credential and every family row after local delivery."""
    ensure_permission_in_oss(db, current_user, "edit_ai_models")
    ensure_permission_in_oss(db, current_user, "delete_ai_models")
    secret, family, consumers = _handback_family(
        db, current_user, model_id, agent_id, receipt.disabled_flow_ids
    )
    if secret.id != receipt.secret_id or (
        receipt.mode == "installed" and secret.status != "return_pending"
    ):
        raise HTTPException(
            409, detail="The subscription hand-back is no longer current"
        )
    if receipt.mode == "check":
        return SubscriptionHandbackResult(secret_id=secret.id, removed_models=[])
    if receipt.mode == "access_only":
        if secret.subscription_return_started:
            raise HTTPException(409, detail="Finish the pending subscription hand-back")
        payload = json.loads(
            get_secret_service().resolve_secret_reference(secret).value
        )
        if payload.get("refresh"):
            raise HTTPException(
                409,
                detail={
                    "code": "rotating_login",
                    "message": "A rotating subscription requires local recovery",
                },
            )
    result = SubscriptionHandbackResult(
        secret_id=secret.id, removed_models=[row.name for row in family]
    )
    for row in family:
        if consumers[row.id]:
            crud_flow.mark_model_orphaned(db, flows=consumers[row.id], model=row)
    crud_ai_model.remove_subscription_family(
        db,
        secret=secret,
        family=family,
        user_id=current_user.id,
        discarded=receipt.mode == "discard",
    )
    return result


@router.post(
    "/ai-models/{model_id}/credentials/export",
    response_model=AIModelCredentialExportResponse,
    summary="Export Subscription OAuth Credential",
    tags=["AI Models"],
)
@require_permission("edit_ai_models")
def export_ai_model_credentials(
    model_id: uuid.UUID,
    purpose: Literal["sync", "renew"] | None = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
    local_bundle: ClaudeSubscriptionSyncBundle | None = None,
) -> AIModelCredentialExportResponse:
    """Export a rotating login to an explicitly identified sync client."""
    ensure_permission_in_oss(db, current_user, "edit_ai_models")
    db_model = _get_account_ai_model(
        db=db, model_id=model_id, current_user=current_user, view=True
    )
    if db_model.credentials_status in {"return_pending", "handed_back"}:
        raise HTTPException(409, detail="Subscription login is being handed back")
    if purpose is None:
        raise HTTPException(
            409, detail="Update the Preloop CLI to sync or hand back a subscription"
        )
    if purpose == "renew" and local_bundle is None:
        raise HTTPException(400, detail="A local Claude login snapshot is required")
    # Serialize a sync export with final hand-back, even for an unexpired pair.
    locked = None
    if db_model.is_principal_bound_oauth:
        locked = crud_secret_reference.get_for_update(
            db,
            account_id=current_user.account_id,
            secret_id=db_model.credentials_secret_id,
        )
        if locked is None or locked.subscription_return_started is True:
            raise HTTPException(409, detail="Subscription login is being handed back")
    previous_credential = _credential_audit_state(db, db_model)
    previous_refresh = _credential_last_refresh(db_model)
    service = get_secret_service()
    try:
        resolved = service.resolve_ai_model_credentials(
            db_model,
            db=db,
            allow_refresh=purpose == "sync"
            and db_model.credential_type != ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE,
        )
    except CredentialRefreshError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Credential refresh failed: {exc.safe_summary()}",
        )
    if (
        resolved is None
        or resolved.credential_type not in PRINCIPAL_BOUND_OAUTH_CREDENTIAL_TYPES
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only subscription OAuth credentials can be exported",
        )
    payload = resolved.payload or {}
    if payload.get("refresh_owner") == "gateway" or payload.get("setup_token") is True:
        raise HTTPException(
            409, detail="A dedicated gateway login requires offboard for transfer"
        )
    if purpose == "renew" and local_bundle is not None:
        if resolved.credential_type != ANTHROPIC_CLAUDE_CODE_OAUTH_CREDENTIAL_TYPE:
            raise HTTPException(400, detail="A copied Claude Code login is required")
        stored_expiry = _coerce_expires_ms(payload) or 0
        if (
            stored_expiry == local_bundle.expires
            and payload.get("access") == local_bundle.access.get_secret_value()
        ):
            # Older CLIs treat an unchanged pair as a successful no-op. Use
            # their own local grant as needed without writing or redeeming it.
            refresh = payload.get("refresh")
            if not refresh and local_bundle.refresh is not None:
                refresh = local_bundle.refresh.get_secret_value()
            if refresh:
                return AIModelCredentialExportResponse(
                    credential_type=resolved.credential_type,
                    access=local_bundle.access.get_secret_value(),
                    refresh=refresh,
                    expires=stored_expiry,
                    last_refresh=_credential_last_refresh(db_model),
                )
        # An already-rotated legacy server grant is available for recovery.
        if stored_expiry <= local_bundle.expires or not payload.get("refresh"):
            raise HTTPException(
                503,
                detail="The Claude Code subscription login is being renewed.",
                headers={"Retry-After": "1"},
            )
    access = str(payload.get("access") or "").strip()
    if not access:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Stored credential has no access token",
        )
    expires = _coerce_expires_ms(payload)
    logger.info(
        "Exported subscription OAuth credential: model=%s type=%s account=%s user=%s",
        model_id,
        resolved.credential_type,
        current_user.account_id,
        current_user.id,
    )
    credential = _credential_audit_state(db, db_model)
    if (
        credential != previous_credential
        or _credential_last_refresh(db_model) != previous_refresh
    ):
        log_config_change(
            db,
            user=current_user,
            config_type="secret_reference",
            action="refreshed",
            old_value=previous_credential,
            new_value=credential,
        )
    log_config_change(
        db,
        user=current_user,
        config_type="secret_reference",
        action="exported",
        new_value=credential,
    )
    refresh = str(payload.get("refresh") or "").strip() or None
    account_id = str(payload.get("account_id") or "").strip() or None
    return AIModelCredentialExportResponse(
        credential_type=resolved.credential_type,
        access=access,
        refresh=refresh,
        expires=expires,
        account_id=account_id,
        last_refresh=_credential_last_refresh(db_model),
    )


@router.post(
    "/ai-models/providers/{provider}/available-models",
    response_model=AvailableModelsResponse,
    summary="Get Available Models for Provider",
    tags=["AI Models"],
)
async def list_provider_available_models(
    provider: str,
    request_in: Optional[AvailableModelsRequest] = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_active_user),
) -> AvailableModelsResponse:
    """
    Fetch available models from the specified AI provider, with provenance.

    Every provider lists live when a key (and endpoint where applicable) is
    present; the response reports ``source`` ("live" or "fallback") and a
    short safe ``error`` reason when a live attempt failed or credentials
    were missing. The reason comes from a fixed vocabulary and never contains
    raw provider error text, endpoint URLs, or key material.

    The provider API key travels in the request BODY, never the query string:
    as a query parameter it was written to access logs in plaintext.

    Edit-mode refresh should send ``ai_model_id`` instead of the stored key.
    The server decrypts the stored secret via CRUD. A typed ``api_key`` in
    the body always wins. Stored secrets are never returned to the client.
    """
    (
        api_key,
        api_endpoint,
        aws_auth,
        model_kind,
        stored_subscription_oauth,
    ) = _resolve_listing_inputs(
        provider=provider,
        request_in=request_in,
        db=db,
        current_user=current_user,
    )
    if stored_subscription_oauth and not api_key:
        # The stored credential is a principal-bound subscription-OAuth bundle
        # (e.g. Claude Code). HARD CONSTRAINT: the server never initiates its
        # own provider API calls with such a token; Anthropic fingerprints
        # Claude Code OAuth traffic and can invalidate the subscription (see
        # the error-code-1010 note in secret_service.py). Answer from the
        # account's own catalog instead of returning an API-key auth error.
        return AvailableModelsResponse(
            models=_account_catalog_identifiers(
                db=db, current_user=current_user, provider=provider
            ),
            source="fallback",
            error=ERROR_SUBSCRIPTION_OAUTH,
        )
    return await _fetch_provider_models(
        provider=provider,
        api_key=api_key,
        model_kind=model_kind,
        api_endpoint=api_endpoint,
        aws_auth=aws_auth,
    )


@router.get(
    "/ai-models/providers/{provider}/available-models",
    response_model=List[str],
    summary="Get Available Models for Provider (deprecated)",
    tags=["AI Models"],
    deprecated=True,
)
async def get_provider_available_models(
    provider: str,
    x_provider_api_key: Optional[str] = Header(
        None,
        alias="X-Provider-Api-Key",
        description="Provider API key. Headers are not written to access logs.",
    ),
    api_endpoint: Optional[str] = Query(
        None,
        description=(
            "Base URL of an OpenAI-compatible endpoint, required for the "
            "openai-compatible and custom providers."
        ),
    ),
    model_kind: Literal["llm", "stt", "tts"] = Query(
        "llm",
        pattern="^(llm|stt|tts)$",
        description="Model service kind to fetch",
    ),
) -> List[str]:
    """
    Deprecated GET form, kept for clients that have not moved to POST yet.

    Returns a BARE LIST of model ids, unlike the POST form, which reports
    provenance as ``{models, source, error}``. The bare-list shape is kept
    here on purpose so unknown external callers of the deprecated route do
    not break; new clients should use POST and read the provenance.

    The api_key query parameter this endpoint used to accept has been REMOVED,
    not merely deprecated: it wrote live provider keys into access logs in
    plaintext. Pass the key in the X-Provider-Api-Key header, or use the POST
    form. A key sent as a query parameter is ignored.
    """
    result = await _fetch_provider_models(
        provider=provider,
        api_key=x_provider_api_key,
        model_kind=model_kind,
        api_endpoint=api_endpoint,
    )
    return result.models


def _aws_auth_from_stored_bedrock_secret(
    secret_value: str,
    ai_model: AIModel,
) -> Optional[Dict[str, str]]:
    """Parse a stored Bedrock JSON blob plus routing region into aws_auth.

    The stored secret is the same JSON shape the add-model modal writes
    (``aws_bearer_token_bedrock`` or IAM access keys and optional session
    token). Region lives on ``meta_data.provider_runtime.region``.
    """
    try:
        payload = json.loads(secret_value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    auth: Dict[str, str] = {}
    for key in (
        "aws_bearer_token_bedrock",
        "aws_access_key_id",
        "aws_secret_access_key",
        "aws_session_token",
        "aws_region_name",
    ):
        value = payload.get(key)
        if value:
            auth[key] = str(value).strip()
    meta = ai_model.meta_data if isinstance(ai_model.meta_data, dict) else {}
    runtime_raw = meta.get("provider_runtime")
    runtime = runtime_raw if isinstance(runtime_raw, dict) else {}
    region = runtime.get("region") if isinstance(runtime, dict) else None
    if isinstance(region, str) and region.strip():
        auth["aws_region_name"] = region.strip()
    if not auth.get("aws_bearer_token_bedrock") and (
        not auth.get("aws_access_key_id") or not auth.get("aws_secret_access_key")
    ):
        return None
    return auth


def _resolve_listing_inputs(
    *,
    provider: str,
    request_in: Optional[AvailableModelsRequest],
    db: Optional[Session],
    current_user: Optional[User],
) -> Tuple[
    Optional[str],
    Optional[str],
    Optional[dict],
    Literal["llm", "stt", "tts"],
    bool,
]:
    """Typed credentials win; otherwise decrypt the stored model secret.

    The stored plaintext is used only for the live list call and is never
    copied into the response.

    The final tuple element reports whether the stored model carries a
    principal-bound subscription-OAuth credential (Claude Code / Codex). Such
    secrets are never decrypted here: the caller must not contact the
    provider with them at all, so there is nothing to resolve.

    A stored secret is only ever used for the provider it was stored for. The
    edit form leaves the provider dropdown enabled, so without that check a
    caller could pair one model's ``ai_model_id`` with a different ``provider``
    plus an attacker-chosen ``api_endpoint`` and have the server forward the
    decrypted key there. ``validate_discovery_endpoint`` blocks private hosts
    but not public ones, so the mismatch is rejected before decryption.
    """
    typed_key = (request_in.api_key or "").strip() if request_in else ""
    typed_endpoint = (request_in.api_endpoint or "").strip() if request_in else ""
    typed_aws = _aws_auth_from_request(request_in)
    model_kind: Literal["llm", "stt", "tts"] = (
        request_in.model_kind if request_in else "llm"
    )

    stored_key: Optional[str] = None
    stored_endpoint: Optional[str] = None
    stored_aws: Optional[Dict[str, str]] = None
    stored_subscription_oauth = False
    model_id = request_in.ai_model_id if request_in else None
    if model_id is not None:
        if (
            db is None
            or current_user is None
            or not getattr(current_user, "account_id", None)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required to list with a stored model",
            )
        db_model = crud_ai_model.get_for_account(
            db, id=model_id, account_id=current_user.account_id
        )
        if db_model is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="AI Model not found"
            )
        if (db_model.provider_name or "").strip().lower() != (
            provider or ""
        ).strip().lower():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Stored model provider does not match the requested provider",
            )
        if bool(getattr(db_model, "is_principal_bound_oauth", False)):
            # Never decrypt or use a principal-bound subscription-OAuth token
            # for server-initiated listing; the caller answers from the
            # catalog instead (see list_provider_available_models).
            return (
                (typed_key or None),
                typed_endpoint or (db_model.api_endpoint or "").strip() or None,
                typed_aws,
                model_kind,
                True,
            )
        try:
            stored_key = crud_ai_model.resolve_listing_secret(db_model)
        except ValueError:
            # Every expected failure below resolve_listing_secret normalizes to
            # ValueError: decrypt_value re-raises InvalidToken, the vault
            # backend re-raises transport/lookup errors, credential payload
            # parsing raises on bad JSON, and CredentialRefreshError subclasses
            # ValueError. Anything else is a real bug and must stay loud rather
            # than degrade to "missing_key".
            logger.warning(
                "Failed to decrypt stored listing credentials for model %s",
                model_id,
            )
            stored_key = None
        stored_endpoint = (db_model.api_endpoint or "").strip() or None
        if (db_model.provider_name or "").lower() == "bedrock" and stored_key:
            stored_aws = _aws_auth_from_stored_bedrock_secret(stored_key, db_model)
            stored_key = None

    api_key = typed_key or stored_key
    api_endpoint = typed_endpoint or stored_endpoint
    if typed_aws and set(typed_aws) <= {"aws_region_name"} and stored_aws:
        # Editing the discovery region must not discard the stored credentials.
        aws_auth = {**stored_aws, **typed_aws}
    else:
        aws_auth = typed_aws or stored_aws
    return api_key, api_endpoint, aws_auth, model_kind, stored_subscription_oauth


def _account_catalog_identifiers(
    *,
    db: Session,
    current_user: User,
    provider: str,
) -> List[str]:
    """The account's own model identifiers for one provider.

    Used as the honest picker fallback for subscription-OAuth credentials:
    there is no bundled provider catalog and no server-initiated listing, so
    what the account already knows (from onboarding imports, `models sync`,
    and gateway traffic-observed auto-registration) is the curated list.

    Sorted reverse-lexicographic. That is roughly newest-first for
    date-suffixed ids, but not a chronological sort: ``model-5-20260415``
    sorts ahead of ``model-5-1-20260901``. Display order only.
    """
    provider_name = (provider or "").strip().lower()
    identifiers = {
        (model.model_identifier or "").strip()
        for model in crud_ai_model.get_by_account(
            db=db, account_id=current_user.account_id
        )
        if (model.provider_name or "").strip().lower() == provider_name
        and (model.model_identifier or "").strip()
    }
    return sorted(identifiers, reverse=True)


def _aws_auth_from_request(
    request_in: Optional[AvailableModelsRequest],
) -> Optional[dict]:
    """Collect AWS credential fields into a service-layer mapping, or None.

    Only present fields are forwarded. A blank region is absent, so editing
    with stored credentials preserves the saved region until a value is supplied.
    """
    if request_in is None:
        return None
    auth = {
        key: getattr(request_in, key)
        for key in (
            "aws_bearer_token_bedrock",
            "aws_access_key_id",
            "aws_secret_access_key",
            "aws_session_token",
            "aws_region_name",
        )
        if getattr(request_in, key) is not None
    }
    region = auth.get("aws_region_name")
    if isinstance(region, str):
        if region.strip():
            auth["aws_region_name"] = region.strip()
        else:
            auth.pop("aws_region_name")
    return auth or None


async def _fetch_provider_models(
    *,
    provider: str,
    api_key: Optional[str],
    model_kind: Literal["llm", "stt", "tts"],
    api_endpoint: Optional[str],
    aws_auth: Optional[dict] = None,
) -> AvailableModelsResponse:
    """Shared body of the GET and POST available-models endpoints."""
    try:
        result = await get_available_models_for_provider(
            provider,
            api_key,
            model_kind,
            api_endpoint,
            aws_auth=aws_auth,
        )
        return AvailableModelsResponse(
            models=result.models,
            source=result.source,
            error=result.error,
            warnings=result.warnings,
        )
    except ProviderAuthError as e:
        # The provider rejected the caller's API key. The message is our own
        # fixed text, never the key. This is invalid provider configuration,
        # not an expired console session: reserve 401 for console authentication.
        logger.warning(
            "Cannot list models for provider %s: %s", provider, type(e).__name__
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except ProviderValidationError as e:
        # The request was invalid before any provider was contacted (bad
        # model_kind, rejected or SSRF-blocked endpoint).
        logger.warning(
            "Cannot list models for provider %s: %s", provider, type(e).__name__
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except ValueError as e:
        # An unexpected internal ValueError. Treat it as a bad request:
        # calling it "unauthorized" would mislabel non-auth failures.
        logger.warning(
            "Cannot list models for provider %s: %s", provider, type(e).__name__
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.error(
            "Failed to fetch models for provider %s: %s", provider, type(e).__name__
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to fetch available models. Check server logs for details.",
        )
