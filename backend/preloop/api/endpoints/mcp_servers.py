"""MCP Servers router for managing external MCP server connections."""

from preloop.schemas.resource_share import SharedResourceRead

import asyncio
import concurrent.futures
import logging
import os
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from functools import partial
from html import escape
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlencode
from uuid import UUID

from anyio import from_thread, to_thread
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from preloop.api.auth import get_current_active_user
from preloop.api.loop_safety import run_db_off_loop
from preloop.api.permission_dependencies import permission_checked
from preloop.models.crud import (
    crud_account,
    crud_mcp_server,
    crud_rest_api,
    server_access,
    tool_inventory,
    tool_sets,
    upstream_connections,
)
from preloop.models.db.session import get_db_session
from preloop.models import models
from preloop.models.crud.upstream_mcp_oauth import (
    INCOMPLETE_SIGN_IN,
    crud_upstream_mcp_oauth,
    OAuthContextError,
    OAuthSnapshot,
    digest,
)
from preloop.route_fields import RouteFields, tool_output
from preloop.services.event_webhooks.targets import (
    INTERNAL_ADDRESS_MESSAGE,
    is_internal_target,
)
from preloop.services.upstream_mcp_oauth import (
    CLIENT_REJECTION_ERRORS,
    OAuthClientRejectedError,
    OAuthDiscoveryError,
    OAuthError,
    OAuthPrivateAddressError,
    OAuthHTTP,
    OAuthRedirectRejectedError,
    OAuthTokenError,
    PROTOCOL_ERRORS,
    REGISTERED_CLIENT,
    client_metadata_url,
    discover,
    configure_client,
    authorization_url,
    request_tokens,
)
from preloop.services import tool_outcomes
from preloop.services.rest_api.errors import RestApiError
from preloop.utils.secret_scrubbing import scrub_secrets

from preloop.models.schemas.mcp_server import (
    ConnectionState,
    MCPServerCreate,
    MCPServerResponse,
    RestApiSummary,
    MCPServerUpdate,
    ReviewedMCPServerCreate,
    ReviewedMCPServerUpdate,
    merge_auth_config,
)
from preloop.models.crud.mcp_server import (
    unreachable_since,
    ConnectionReviewRequiredError,
    MCPServerAuthConfigError,
    check_rest_settings,
    is_rest,
)
from preloop.models.crud.mcp_tool_references import MCPReferenceConflictError
from preloop.models.schemas.mcp_tool import MCPToolResponse
from preloop.services.mcp_catalog import (
    CatalogServer,
    CatalogTool,
    StarterRuleResult,
    apply_starter_rules,
    load_catalog,
    match_catalog_server,
)
from preloop.plugins.account_hooks import (
    VISIBLE_MCP_SERVER,
    AuthorizationContext,
    authorize,
    filter_viewable,
)
from preloop.services.tool_access_intent import class_actions
from preloop.services.server_rule_suggestions import (
    NO_SUGGESTIONS,
    DraftRule,
    ExpectedPolicy,
    ExpectedRule,
    PresetReview,
    ShadowedPresetError,
    RuleSuggestions,
    RuleSuggestionService,
    SavedRule,
    SuggestionError,
    approval_class,
    save_rules,
)
from preloop.services.mcp_tool_discovery import (
    get_cached_tools_for_server,
    scan_mcp_server_tools,
)
from preloop.services.mcp_tool_collisions import (
    exposed_tool_name,
    recompute_and_audit,
    server_warnings,
    server_warnings_map,
    tool_warnings_by_id,
)
from preloop.utils.audit import log_config_change
from preloop.services import runner_mcp
from preloop.services.mcp_client_pool import MCPDiscoveryUnavailableError
from preloop.utils.mcp_oauth_privacy import install_mcp_oauth_privacy
from preloop.services.member_scope import ensure_rules_preserved
from preloop.utils.permissions import (
    _rbac_checks_enabled,
    ensure_permission_in_oss,
    require_permission,
    user_holds_permission,
)

MCPServer = models.MCPServer
User = models.User

logger = logging.getLogger(__name__)
router = APIRouter()

# Public router for OAuth callback (no auth required — user is redirected here)
oauth_callback_router = APIRouter(tags=["MCP Servers OAuth"])
install_mcp_oauth_privacy()


# Claim marking a short-lived token minted solely for the browser OAuth-authorize
# redirect. Scoped to one server; NOT a general access token.
MCP_OAUTH_AUTHORIZE_PURPOSE = "mcp_oauth_authorize"
MCP_OAUTH_AUTHORIZE_TTL_SECONDS = 120


@router.post(
    "/mcp-servers/reviewed/create",
    status_code=status.HTTP_201_CREATED,
    response_model=MCPServerResponse,
    responses={
        403: {"description": "Interactive session or creation permission required."},
        409: {"description": "Server name or tool prefix is already in use."},
    },
)
@require_permission("create_mcp_servers")
def create_reviewed_mcp_server(
    server_data: ReviewedMCPServerCreate,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> MCPServerResponse:
    """Create after review and only auto-discover with manage_mcp_servers."""
    from .upstream_connections import interactive

    interactive(current_user)
    return _create_mcp_server(server_data, current_user, db, reviewed=True)


@router.post("/mcp-servers", status_code=status.HTTP_201_CREATED)
@require_permission("create_mcp_servers")
def create_mcp_server(
    server_data: MCPServerCreate,
    reviewed: bool = False,
    refuse_internal: bool = False,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> MCPServerResponse:
    """Create a new external MCP server configuration.

    Args:
        server_data: MCP server configuration data
        reviewed: Recheck the name and prefix under a lock.
        refuse_internal: Answer 422 for an internal address the operator blocks.
            Without it the server is saved with that error, so an import of
            several servers can go on.
        current_user: Current authenticated user
        db: Database session

    Returns:
        Created MCP server

    Raises:
        HTTPException: If creation fails or validation fails
    """
    return _create_mcp_server(
        server_data,
        current_user,
        db,
        reviewed=reviewed,
        refuse_internal=refuse_internal,
    )


def _internal_address_refusal() -> HTTPException:
    """The answer for a blocked address; the code lets a console add the link."""
    return HTTPException(
        422, {"code": "internal_address", "message": INTERNAL_ADDRESS_MESSAGE}
    )


def require_private(db: Session, user: User) -> None:
    """Check current membership and account policy before making a private grant."""
    from preloop.models.crud.server_access import check_creation

    if not check_creation(db, user):
        raise HTTPException(403, "Private servers are disabled for members.")


def _create_mcp_server(
    server_data: MCPServerCreate,
    current_user: User,
    db: Session,
    *,
    reviewed: bool,
    refuse_internal: bool = False,
) -> MCPServerResponse:
    """Check local constraints before sending credentials, then recheck under lock."""
    ensure_permission_in_oss(db, current_user, "create_mcp_servers")
    if server_data.transport == "runner":
        raise HTTPException(422, "Use preloop runner mcp add on the machine.")
    if is_rest(server_data.transport):
        raise HTTPException(
            422, "Add a REST API with POST /api/v1/mcp-servers/rest-api."
        )
    try:
        check_rest_settings(
            server_data.transport, server_data.auth_type, server_data.auth_config
        )
    except MCPServerAuthConfigError as invalid:
        raise HTTPException(422, str(invalid)) from None
    logger.info(
        f"Account {current_user.account_id} creating MCP server: {server_data.name} "
        f"(auth_type={server_data.auth_type!r})"
    )

    if server_data.connection_mode == "per_member":
        from .upstream_connections import require_admin

        require_admin(db, current_user)
        if server_data.auth_type not in {"oauth", "api_key", "bearer"}:
            raise HTTPException(
                422, "Each member signs in requires an authentication method."
            )
    if reviewed or server_data.only_me:
        _impact(db, current_user, server_data.name, server_data.tool_prefix)
    elif crud_mcp_server.get_by_name(
        db,
        account_id=str(current_user.account_id),
        name=server_data.name,
        owner_id=current_user.id,
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"MCP server with name '{server_data.name}' already exists",
        )

    # Resolved once: two answers could disagree.
    internal = is_internal_target(server_data.url)
    if internal and (reviewed or refuse_internal):
        raise _internal_address_refusal()

    # Redaction markers carry no secret on create; drop them.
    auth_config = merge_auth_config(server_data.auth_config, None)

    validation_error = None
    if internal:
        # A client that imports a list of servers goes on with the next one.
        validation_error = INTERNAL_ADDRESS_MESSAGE
    elif server_data.auth_type == "oauth":
        logger.info(
            "Skipping connection validation for OAuth MCP server until credentials are available"
        )
    else:
        validation_error = from_thread.run(
            _validate_server_connection, server_data, auth_config
        )

    if reviewed or server_data.only_me:
        _impact(db, current_user, server_data.name, server_data.tool_prefix, lock=True)

    if server_data.only_me:
        require_private(db, current_user)
    # Create new MCP server
    try:
        new_server = MCPServer(
            account_id=str(current_user.account_id),
            name=server_data.name,
            url=server_data.url,
            transport=server_data.transport or "http-streaming",
            auth_type=server_data.auth_type or "none",
            auth_config=auth_config,
            status="error" if validation_error else "active",
            last_error=validation_error if validation_error else None,
            tool_prefix=server_data.tool_prefix,
        )

        new_server = crud_mcp_server.create(
            db,
            obj_in={
                "account_id": current_user.account_id,
                "owner_user_id": current_user.id,
                "only_me": server_data.only_me,
                "name": new_server.name,
                "url": new_server.url,
                "transport": new_server.transport,
                "connection_mode": server_data.connection_mode,
                "agent_key_header": server_data.agent_key_header,
                "auth_type": new_server.auth_type,
                "auth_config": new_server.auth_config,
                "tool_prefix": new_server.tool_prefix,
                "status": new_server.status,
                "last_error": new_server.last_error,
            },
        )

        log_config_change(
            db,
            user=current_user,
            config_type="mcp_server",
            action="created",
            new_value={
                "id": str(new_server.id),
                "name": new_server.name,
                "url": new_server.url,
                "transport": new_server.transport,
                "tool_prefix": new_server.tool_prefix,
            },
        )

        if validation_error:
            logger.warning("Created MCP server with error status: id=%s", new_server.id)
        else:
            logger.info(
                f"Created MCP server {new_server.id} for account {current_user.account_id}"
            )

            # Automatically scan for tools on successful creation
            # Skip for OAuth — no credentials until the OAuth flow completes
            context = AuthorizationContext(
                db=db, user=current_user, account_id=current_user.account_id
            )
            if reviewed and not (
                user_holds_permission(db, current_user, "manage_mcp_servers")
                and authorize(context, "manage_mcp_servers").allowed
            ):
                logger.info("Discovery requires an authorized operator")
            elif server_data.auth_type == "oauth":
                logger.info(
                    f"Skipping auto-scan for OAuth MCP server {new_server.id} "
                    "(connect OAuth account first)"
                )
            else:
                try:
                    logger.info(f"Auto-scanning MCP server {new_server.id} for tools")
                    tools = from_thread.run(
                        scan_mcp_server_tools, new_server.id, db, current_user
                    )
                    logger.info(
                        f"Auto-scan complete: discovered {len(tools)} tools for {new_server.name}"
                    )
                except Exception as e:
                    logger.warning(
                        f"Auto-scan failed for {new_server.id}: {type(e).__name__}"
                    )
                    # Don't fail the creation if scan fails - user can manually rescan

        return _server_response(db, new_server, current_user)

    except Exception as e:
        db.rollback()
        logger.error(f"Error creating MCP server: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error creating MCP server: {str(e)}",
        )


async def _validate_server_connection(
    server_data: MCPServerCreate, auth_config: dict[str, Any] | None
) -> str | None:
    """Return a connection error so the saved server can be repaired in place."""
    from preloop.services.mcp_client_pool import (
        MCPClient,
        describe_mcp_connection_error,
    )

    try:
        client = MCPClient(
            url=server_data.url,
            auth_type=server_data.auth_type or "none",
            auth_config=auth_config,
            transport=server_data.transport or "http-streaming",
        )
        await client.connect()
        await client.close()
    except Exception as exc:
        logger.warning("MCP server validation failed")
        return describe_mcp_connection_error(exc)
    return None


class CatalogStarterRuleRead(BaseModel):
    """A starter rule offered as a checkbox after adding a catalog server."""

    id: str
    label: str
    tool: str
    action: str
    default: bool


class CatalogHintRead(BaseModel):
    """Argument values on one of the server's tools that mean an intent."""

    intent: str
    label: str
    tool: str = Field(..., description="Tool name agents see on this server")
    argument: str
    values: Optional[List[Any]] = None
    equals: Optional[Any] = None
    condition: str = Field(..., description="Rule condition for the intent")


class CatalogAmountRead(BaseModel):
    """A money argument in the smallest currency unit."""

    tool: str = Field(..., description="Tool name agents see on this server")
    argument: str
    minor_units: int
    units_label: str


class CatalogServerRead(BaseModel):
    """A well-known remote MCP server that can be added in one click."""

    id: str
    name: str
    description: str
    url: str
    transport: str
    auth_type: str
    code_mode: bool = False
    suggested_prefix: Optional[str] = None
    prefix_note: Optional[str] = None
    auth_note: Optional[str] = None
    bearer_auth_note: Optional[str] = None
    docs_url: str
    publisher: Optional[str] = None
    category: Optional[str] = None
    sample: bool = False
    tools: List[CatalogTool] = Field(default_factory=list)
    tools_as_of: Optional[date] = Field(
        None, description="Day the tool list was compared with the vendor's docs"
    )
    endpoint_options: dict[str, str] = Field(default_factory=dict)
    starter_rules: List[CatalogStarterRuleRead]
    hints: Optional[List[CatalogHintRead]] = Field(
        None, description="Only on an account server's catalog entry"
    )
    amounts: Optional[List[CatalogAmountRead]] = Field(
        None, description="Only on an account server's catalog entry"
    )


class StarterRulesRequest(RouteFields):
    """Starter rules the user ticked."""

    rule_ids: List[str] = Field(..., min_length=1)
    approval_workflow_id: Optional[UUID] = Field(
        None, description="Workflow for approval rules; the default when omitted"
    )


class StarterRulesResponse(BaseModel):
    """What each requested starter rule did."""

    results: List[StarterRuleResult]


def _catalog_read(entry: CatalogServer) -> CatalogServerRead:
    """API shape of a catalog entry (hints stay server-side)."""
    return CatalogServerRead(
        **entry.model_dump(
            include={
                "id",
                "name",
                "description",
                "url",
                "transport",
                "auth_type",
                "code_mode",
                "suggested_prefix",
                "prefix_note",
                "auth_note",
                "bearer_auth_note",
                "docs_url",
                "publisher",
                "category",
                "sample",
                "tools",
                "tools_as_of",
                "endpoint_options",
            }
        ),
        starter_rules=[
            CatalogStarterRuleRead(
                **rule.model_dump(include={"id", "label", "tool", "action", "default"})
            )
            for rule in entry.starter_rules
        ],
    )


class AuthProbe(BaseModel):
    """Custom MCP resource to check before saving a connection."""

    url: str = Field(max_length=2048)


@require_permission("create_mcp_servers")
def require_probe_permission(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Authorize discovery on the worker pool before opening a network connection."""
    ensure_permission_in_oss(db, current_user, "create_mcp_servers")


@router.post(
    "/mcp-servers/probe-auth", dependencies=[Depends(require_probe_permission)]
)
async def probe_auth(probe: AuthProbe) -> dict[str, bool]:
    """Check compatible OAuth metadata using the same pinned client as sign-in."""
    try:
        await discover(probe.url, {}, OAuthHTTP())
    except OAuthError:
        return {"oauth": False}
    return {"oauth": True}


@router.get(
    "/mcp-servers/catalog",
    response_model=List[CatalogServerRead],
    responses={
        200: {
            "headers": {
                "X-Preloop-Agent-Key-Header": {
                    "description": "Set to 1 when the server accepts dedicated key headers.",
                    "schema": {"type": "string"},
                }
            }
        }
    },
)
@require_permission("view_mcp_servers")
def list_mcp_server_catalog(
    response: Response,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[CatalogServerRead]:
    """List well-known remote MCP servers that can be added in one click.

    Args:
        current_user: The signed-in user.
        db: Database session for the permission check.
        response: Advertises support for dedicated key headers before creation.

    Returns:
        Catalog entries with URL, transport, auth type, suggested prefix and
        starter rules.
    """
    response.headers["X-Preloop-Agent-Key-Header"] = "1"
    return [_catalog_read(entry) for entry in load_catalog().servers]


@router.get(
    "/mcp-servers/{server_id}/catalog-entry",
    response_model=Optional[CatalogServerRead],
)
@require_permission("view_mcp_servers")
def get_mcp_server_catalog_entry(
    server_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Optional[CatalogServerRead]:
    """Return the catalog entry an account server is recognised as, if any.

    Args:
        server_id: The account's MCP server id.
        current_user: The signed-in user.
        db: Database session.

    Returns:
        The catalog entry, or null for a server the catalog does not know.

    Raises:
        HTTPException: 404 if the server is not the account's.
    """
    server = crud_mcp_server.get(
        db, id=server_id, account_id=str(current_user.account_id)
    )
    if not server or not runner_mcp.can_use(server, current_user):
        raise HTTPException(status_code=404, detail="MCP server not found")
    entry = match_catalog_server(server.url, [t.name for t in server.tools])
    if entry is None:
        return None
    read = _catalog_read(entry)
    read.hints = [
        CatalogHintRead(
            intent=hint.intent,
            label=hint.label,
            tool=exposed_tool_name(server.tool_prefix, hint.tool),
            argument=hint.argument,
            values=hint.values,
            equals=hint.equals,
            condition=hint.condition(),
        )
        for hint in entry.hints
    ]
    read.amounts = [
        CatalogAmountRead(
            tool=exposed_tool_name(server.tool_prefix, amount.tool),
            argument=amount.argument,
            minor_units=amount.minor_units,
            units_label=amount.units_label,
        )
        for amount in entry.amounts
    ]
    return read


@router.post(
    "/mcp-servers/{server_id}/starter-rules",
    response_model=StarterRulesResponse,
)
@require_permission("create_mcp_servers")
def apply_mcp_server_starter_rules(
    server_id: UUID,
    request: StarterRulesRequest,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> StarterRulesResponse:
    """Create the starter rules a user ticked after adding a catalog server.

    Args:
        server_id: The account's MCP server id.
        request: Rule ids and an optional approval route.
        current_user: The signed-in user.
        db: Database session.

    Returns:
        One result per rule: created, already there, or tool missing.

    Raises:
        HTTPException: 404 for an unknown server, 400 for a server without
            starter rules.
    """
    # Sync route: FastAPI runs it in a worker thread, so the blocking
    # session never sits on the event loop.
    ensure_permission_in_oss(db, current_user, "create_mcp_servers")
    ensure_permission_in_oss(db, current_user, "manage_policies")
    account_id = str(current_user.account_id)
    server = crud_mcp_server.get(db, id=server_id, account_id=account_id)
    if not server or not runner_mcp.can_use(server, current_user):
        raise HTTPException(status_code=404, detail="MCP server not found")
    try:
        results = apply_starter_rules(
            db,
            account_id=account_id,
            server=server,
            rule_ids=request.rule_ids,
            approval_workflow_id=str(request.approval_workflow_id)
            if request.approval_workflow_id
            else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    created = [r for r in results if r.status == "created"]
    if created:
        log_config_change(
            db,
            user=current_user,
            config_type="tool_rule",
            action="created",
            new_value={
                "server": server.name,
                "starter_rules": [r.id for r in created],
            },
        )
    return StarterRulesResponse(results=results)


class RuleSuggestionsRequest(BaseModel):
    """Ask for suggested rules, or revise a draft in plain words."""

    instruction: Optional[str] = Field(
        None,
        max_length=2000,
        description="A change to the draft in the user's words",
    )
    draft: List[DraftRule] = Field(
        default_factory=list, description="The rules the user is looking at"
    )
    code_tool: Optional[str] = None
    paged: bool = False
    start_tool: Optional[str] = None
    wait_seconds: float = Field(
        8.0,
        ge=1.0,
        le=60.0,
        description=(
            "How long to wait for the model; past it there are no suggestions"
        ),
    )


class SaveSuggestedRulesRequest(RouteFields):
    """The suggested rules the user kept ticked."""

    rules: List[DraftRule] = Field(..., min_length=1, max_length=5000)
    read_only_preset: bool = Field(
        False,
        description="Verify the reviewed actions against current read-only hints.",
    )
    preset_review: dict[str, PresetReview] | None = None
    remove_every_call: dict[str, list[ExpectedRule]] | None = None
    expected_rules: dict[str, ExpectedPolicy] | None = Field(
        None,
        description="Reviewed blanket rule, ordered script pair or null for each tool.",
    )
    approval_workflow_id: Optional[UUID] = Field(
        None, description="Workflow for approval rules; the default when omitted"
    )


class SaveSuggestedRulesResponse(BaseModel):
    """What each saved rule did."""

    results: List[SavedRule]


@router.post(
    "/mcp-servers/{server_id}/rule-suggestions",
    response_model=RuleSuggestions,
    summary="Suggested rules for a server, checked before they are shown",
)
@require_permission("view_tools")
def suggest_mcp_server_rules(
    server_id: UUID,
    request: RuleSuggestionsRequest,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> RuleSuggestions:
    """Suggest rules for one server, or revise a draft in plain words.

    A catalog server gets its curated starter rules. Any other server gets
    rules the account's model proposes from the server's tools. Every rule
    is checked first: the tool and its arguments exist, the condition
    type-checks against the tool's input schema, and example calls through
    the policy evaluator come out as proposed. A rule that fails is left
    out. When the model is missing, fails or takes longer than
    ``wait_seconds``, the answer has no rules and a message.

    Args:
        server_id: The account's MCP server id.
        request: An optional plain-words change and the current draft.
        current_user: The signed-in user.
        db: Database session.

    Returns:
        The checked suggestions in plain words.

    Raises:
        HTTPException: 404 for an unknown server.
    """
    account_id = str(current_user.account_id)
    # Sync route: FastAPI runs it in a worker thread, so neither the session
    # nor the model call sits on the event loop.
    server = crud_mcp_server.get(db, id=server_id, account_id=account_id)
    if not server or not runner_mcp.can_use(server, current_user):
        raise HTTPException(status_code=404, detail="MCP server not found")
    service = RuleSuggestionService(db, account_id)
    plan = service.plan(
        server,
        draft=request.draft,
        instruction=request.instruction,
        wait_seconds=request.wait_seconds,
    )
    if plan.server is None or not plan.server.tools:
        return service.empty(plan, None)
    if not plan.instruction:
        presets = service.code_presets(plan, request.code_tool)
        plan.code_presets = presets
        covered = {p.tool for p in presets}
        if request.code_tool or (
            presets
            and all(
                t.name in covered or t.upstream_name == "search"
                for t in plan.server.tools.values()
            )
        ):
            return service.empty(plan, None)
    if plan.catalog is not None and plan.instruction is None:
        return service.curated(plan)
    category = approval_class(plan.instruction)
    actions = class_actions(plan.instruction or "", plan.server.name)
    if actions and category != "writes":
        return service.class_suggestions(plan, actions)
    if category:
        try:
            return service.classify_tools(
                plan, category, paged=request.paged, start_tool=request.start_tool
            )
        except SuggestionError as exc:
            return service.empty(plan, str(exc))
    if plan.model is None:
        return service.empty(
            plan,
            "No AI model is configured to revise the suggestions."
            if plan.instruction
            else NO_SUGGESTIONS,
        )
    # The model call carries its own timeout (``wait_seconds``); the future's
    # deadline is only the outer guard, and the worker is not waited for.
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        answer = executor.submit(service.ask_model, plan).result(
            timeout=request.wait_seconds
        )
        result = service.from_model(plan, answer, revision=plan.instruction is not None)
    except concurrent.futures.TimeoutError:
        return service.empty(
            plan,
            "The rule author did not respond in time."
            if plan.instruction
            else NO_SUGGESTIONS,
        )
    except SuggestionError as exc:
        logger.info("No rule suggestions for a server: %s: %s", type(exc).__name__, exc)
        return service.empty(
            plan,
            f"That change could not be made. {exc}"
            if plan.instruction
            else NO_SUGGESTIONS,
        )
    finally:
        executor.shutdown(wait=False)
    return result


def _check_read_preset(
    db: Session, server: MCPServer, expected: dict[str, ExpectedPolicy]
) -> None:
    """Verify the reviewed inventory before the batch checks individual rules.

    Args:
        db: Session holding the server lock shared with discovery.
        server: Account-owned discovery server.
        expected: Every enabled tool and the policy reviewed for it.

    Raises:
        ValueError: Discovery, enablement or a protected rule prevents Apply.
    """
    from preloop.models.crud import crud_mcp_tool, crud_tool_configuration

    if server.status != "active" or (
        server.auth_type == "oauth"
        and crud_upstream_mcp_oauth.state(db, server) != "connected"
    ):
        raise ValueError("Check the server connection before applying the preset.")

    configs = crud_tool_configuration.lock_server_rule_configs(
        db, account_id=server.account_id, server_id=server.id
    )
    disabled = {row.tool_name for row in configs if not row.is_enabled}
    discovered = {
        exposed_tool_name(server.tool_prefix, tool.name): tool
        for tool in crud_mcp_tool.get_by_server(db, server.id)
        if not tool.shadowed
    }
    if discovered.keys() - disabled != expected.keys():
        raise ValueError("The enabled tools changed. Review the preset again.")
    # save_rules checks the original hints independently of approved exceptions.
    if any(
        isinstance(rule, ExpectedRule) and rule.action == "deny"
        for rule in expected.values()
    ) or any(
        row.tool_name in expected
        and expected[row.tool_name] is None
        and row.approval_workflow_id
        for row in configs
    ):
        raise ValueError("Review conflicting rules before applying this preset.")


@router.post(
    "/mcp-servers/{server_id}/rule-suggestions/save",
    response_model=SaveSuggestedRulesResponse,
    summary="Save the suggested rules the user kept",
)
@require_permission("manage_tools")
def save_mcp_server_suggested_rules(
    server_id: UUID,
    request: SaveSuggestedRulesRequest,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SaveSuggestedRulesResponse:
    """Save the ticked suggestions as access rules, after checking them again.

    Args:
        server_id: The account's MCP server id.
        request: The rules and an optional approval route.
        current_user: The signed-in user.
        db: Database session.

    Returns:
        One result per rule: created or already there.

    Raises:
        HTTPException: 404 for an unknown server, 400 for a rule that names
            something the server does not have or does not type-check.
    """
    ensure_permission_in_oss(db, current_user, "manage_tools")
    ensure_permission_in_oss(db, current_user, "manage_policies")
    account_id = str(current_user.account_id)
    reviewed = request.expected_rules if request.read_only_preset else None
    server = crud_mcp_server.get(
        db,
        id=server_id,
        account_id=account_id,
        for_update=reviewed is not None or bool(request.remove_every_call),
    )
    if not server or not runner_mcp.can_use(server, current_user):
        raise HTTPException(status_code=404, detail="MCP server not found")
    try:
        if reviewed is not None:
            _check_read_preset(db, server, reviewed)
        results = save_rules(
            db,
            account_id=account_id,
            server_row=server,
            rules=request.rules,
            expected_rules=request.expected_rules,
            read_only_preset=request.read_only_preset,
            preset_review=request.preset_review,
            remove_every_call=request.remove_every_call,
            approval_workflow_id=str(request.approval_workflow_id)
            if request.approval_workflow_id
            else None,
        )
    except ShadowedPresetError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={
                "message": str(exc),
                "remove_every_call": {
                    name: [rule.model_dump(mode="json") for rule in rows]
                    for name, rows in exc.blockers.items()
                },
            },
        ) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    if request.remove_every_call:
        log_config_change(
            db,
            user=current_user,
            config_type="tool_rule",
            action="deleted",
            old_value={
                "server": server.name,
                "every_call": request.model_dump(mode="json")["remove_every_call"],
            },
        )
    for operation in ("created", "updated"):
        changed = [r for r in results if r.status == operation]
        if not changed:
            continue
        log_config_change(
            db,
            user=current_user,
            config_type="tool_rule",
            action=operation,
            new_value={
                "server": server.name,
                "suggested_rules": [r.summary for r in changed],
            },
        )
    return SaveSuggestedRulesResponse(results=results)


class InventoryFilter(RouteFields):
    """The same predicate for a directory page and its independent count."""

    audience: Literal["", "team", "mine", "hidden", "visible"] = ""
    tools: bool = False
    server_id: UUID | None = None
    query: str = Field("", max_length=255)
    state: Literal["", "active", "disabled", "error"] = ""
    mode: Literal["", "shared", "per_member"] = ""
    coverage: Literal[
        "", "with_rules", "no_rules", "disabled", "unknown", "require_approval"
    ] = ""
    hint: Literal["", "read", "other"] = ""
    workflow: UUID | None = None
    status: Literal["", "enabled", "disabled", "unavailable"] = ""
    sort: str = Field("name", max_length=32)
    cursor: str | None = Field(None, max_length=4096)
    limit: int = Field(50, ge=1, le=50)
    count: bool = False
    # Comma-separated alternatives from multi-select bookmarks: a row matches
    # any value of one list, and every list (and single filter) must match.
    servers: str = Field("", max_length=4096)
    coverages: str = Field("", max_length=256)
    statuses: str = Field("", max_length=256)
    workflows: str = Field("", max_length=4096)
    # What happens when an agent calls the tool. Only tool pages carry it.
    outcomes: bool = False
    outcome: str = Field("", max_length=64)
    kind: Literal["", "read", "change", "unmarked"] = ""

    def crud_filters(self) -> dict[str, Any]:
        """Return CRUD keyword arguments with the lists parsed and checked.

        Returns:
            The filters for ``tool_inventory.inventory``.

        Raises:
            ValueError: When a list holds an unknown value or a malformed id.
        """
        allowed = {
            "coverages": {
                "with_rules",
                "no_rules",
                "disabled",
                "unknown",
                "require_approval",
            },
            "statuses": {"enabled", "disabled", "unavailable"},
        }
        data = self.model_dump(exclude={"outcomes", "outcome"})
        for key in ("servers", "coverages", "statuses", "workflows"):
            values = [v for v in data[key].split(",") if v]
            if key in allowed:
                if not set(values) <= allowed[key]:
                    raise ValueError(key)
                data[key] = values
            else:
                data[key] = [UUID(v) for v in values]
        return data


def _with_outcomes(
    db: Session,
    user: models.User,
    filters: InventoryFilter,
    params: dict[str, Any],
    *,
    rules: bool,
    caller_rules: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Add what a call would do to a page, a filter and the counts per group.

    A page decides only its own rows. An outcome filter and the counts decide
    every matching tool once, from rows read in bulk.
    """
    from preloop.api.endpoints import console_rules

    chosen = {value for value in filters.outcome.split(",") if value}
    if not chosen <= set(tool_outcomes.OUTCOMES):
        raise ValueError("outcome")

    def decide(rows: list[dict[str, Any]]) -> dict[UUID, tool_outcomes.ToolOutcome]:
        if not rules:
            return {
                row["id"]: tool_outcomes.ToolOutcome(
                    "unknown", "The rules could not be read. Try again."
                )
                for row in rows
            }
        return tool_outcomes.account_outcomes(
            db,
            user.account_id,
            rows,
            caller_rules=caller_rules,
            show_conditions=console_rules.may(db, user, "view_policies"),
            show_routes=console_rules.may(db, user, "view_approvals"),
        )

    def read(**changes: Any) -> dict[str, Any]:
        return tool_inventory.inventory(
            db, user, rules=rules, caller_rules=caller_rules, **{**params, **changes}
        )

    decided: dict[UUID, tool_outcomes.ToolOutcome] = {}
    groups = None
    if chosen or filters.count:
        rows = read(kind="", everything=True)["items"]
        decided = decide(rows)
        groups = tool_outcomes.count_groups(rows, lambda key: decided[key].outcome)
    ids = (
        [key for key, found in decided.items() if found.outcome in chosen]
        if chosen
        else None
    )
    result = read(ids=ids)
    if filters.count:
        result["groups"] = groups
        result["rule_access"] = console_rules.rule_access(db, user)
        return result
    decided = decided or decide(result["items"])
    for row in result["items"]:
        row.update(decided[row["id"]].view())
        if not row["shared"] and not row["shadowed"] and row["name"] in caller_rules:
            row["caller_rules"] = caller_rules[row["name"]]
    return result


def _caller_rules(db: Session, user: models.User) -> dict[str, list[dict[str, Any]]]:
    """Share the same visible MCP restrictions across counts, filters and detail."""
    from preloop.api.endpoints import console_rules

    account = console_rules.account_for(db, user)
    return {
        name: rows
        for (source, name), rows in console_rules.caller_rules(
            db, user, account
        ).items()
        if source == "mcp"
    }


@router.get("/mcp-servers/inventory")
@require_permission("view_mcp_servers")
@require_permission("view_tools")
def read_inventory(
    filters: InventoryFilter = Depends(),
    route: UUID | None = None,
    routes: str | None = None,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Return bounded summaries, keeping unknown coverage out of No rule."""
    try:
        if route is not None:
            if filters.workflow is not None and filters.workflow != route:
                raise HTTPException(422, "Conflicting approval route filters")
            filters.workflow = route
        if routes is not None:
            if filters.workflows and filters.workflows != routes:
                raise HTTPException(422, "Conflicting approval route filters")
            if len(routes) > 4096:
                raise HTTPException(422, "Invalid approval route filters")
            filters.workflows = routes
        params = filters.crud_filters()
    except ValueError as exc:
        raise HTTPException(422, "Invalid inventory filter") from exc

    def read(
        rules: bool, caller_rules: dict[str, list[dict[str, Any]]]
    ) -> dict[str, Any]:
        if filters.tools and (filters.outcomes or filters.outcome):
            return _with_outcomes(
                db,
                current_user,
                filters,
                params,
                rules=rules,
                caller_rules=caller_rules,
            )
        return tool_inventory.inventory(
            db, current_user, rules=rules, caller_rules=caller_rules, **params
        )

    try:
        try:
            with db.begin_nested():
                result = read(True, _caller_rules(db, current_user))
        except DBAPIError:
            logger.warning(
                "Rule coverage unavailable, retrying inventory without rules"
            )
            result = read(False, {})
        if filters.count:
            result["can_manage"] = tool_sets.can_manage(db, current_user)
        else:
            result["items"] = [tool_output(item) for item in result["items"]]
        return result
    except ValueError as exc:
        raise HTTPException(422, "Invalid inventory filter, cursor or sort") from exc


@router.get("/mcp-servers/inventory/{tool_id}")
@require_permission("view_mcp_servers")
@require_permission("view_tools")
def read_tool_detail(
    tool_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Expand one authorized route without loading other tools' schemas."""
    result = tool_inventory.tool_detail(db, current_user, tool_id)
    if result is None:
        raise HTTPException(404, "Tool unavailable")
    result["caller_rules"] = []
    if not result["shared"] and not result["shadowed"]:
        result["caller_rules"] = _caller_rules(db, current_user).get(result["name"], [])
    return tool_output(result)


@router.get("/mcp-servers/{server_id}/cases")
@require_permission("view_audit_logs")
@require_permission("view_mcp_servers")
def read_server_cases(
    server_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> list[dict[str, Any]]:
    """Read recent case links, without call arguments or credentials."""
    return tool_inventory.recent_calls(db, current_user, server_id)


def _impact(
    db: Session,
    user: User,
    name: str,
    prefix: str | None,
    server_id: UUID | None = None,
    *,
    lock: bool = False,
) -> dict[str, Any]:
    """Translate conflicts without naming inaccessible resources."""
    try:
        return tool_inventory.server_impact(
            db, user, name, prefix, server_id, lock=lock
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/mcp-servers/check")
@require_permission("create_mcp_servers")
def check_server(
    proposal: MCPServerCreate,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Probe a public resource before requesting credentials. Never forward secrets."""
    if proposal.transport == "runner":
        raise HTTPException(422, "Register this server on the runner.")
    impact = _impact(db, current_user, proposal.name, proposal.tool_prefix)
    return from_thread.run(_check_sign_in, proposal.url, impact)


async def _check_sign_in(url: str, impact: dict[str, Any]) -> dict[str, Any]:
    """Use the same address validation and sign-in discovery on create and edit."""
    if await to_thread.run_sync(is_internal_target, url):
        raise _internal_address_refusal()
    http = OAuthHTTP()
    try:
        response = await http.get(url, probe=True)
        if response.status_code in {404, 410} or response.status_code >= 500:
            raise OAuthError("Missing server")
    except OAuthPrivateAddressError as exc:
        # Nothing was sent to the address. The code lets the console offer to
        # connect unchecked through the ordinary create or update route, with the
        # impact this route returns anyway.
        raise HTTPException(
            422,
            {
                "code": "private_address",
                "message": "This address is on a private network and was not "
                "checked. An operator can allow a network with "
                "MCP_OAUTH_ALLOWED_CIDRS.",
                "impact": jsonable_encoder(impact),
            },
        ) from exc
    except OAuthError as exc:
        raise HTTPException(
            422, "Could not reach this server. Check its address and try again."
        ) from exc
    required = response.status_code in {401, 403}
    if not required and _listed_open(url):
        # Discovery would ask seven well-known addresses for a sign-in that the
        # vendor documents as absent, and the person waits for every answer.
        return {**impact, "oauth": False, "required": False}
    try:
        await discover(url, {}, http)
        oauth = True
    except OAuthError:
        oauth = False
    return {**impact, "oauth": oauth, "required": required}


def _listed_open(url: str) -> bool:
    """Whether the catalog lists exactly this address as needing no sign-in."""
    return any(
        entry.auth_type == "none" and entry.url == url
        for entry in load_catalog().servers
    )


@router.post("/mcp-servers/{server_id}/impact")
@require_permission("edit_mcp_servers")
def preview_server_change(
    server_id: UUID,
    proposal: MCPServerCreate,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Preview a prefix or sign-in change without reading stored credentials."""
    server = crud_mcp_server.get(
        db, id=server_id, account_id=str(current_user.account_id)
    )
    if not server or not runner_mcp.can_use(server, current_user):
        raise HTTPException(404, "Server unavailable")
    if server.transport == "runner" or proposal.transport == "runner":
        raise HTTPException(422, "Manage local connection settings on the runner.")
    impact = _impact(db, current_user, proposal.name, proposal.tool_prefix, server_id)
    return from_thread.run(_check_sign_in, proposal.url, impact)


class AudienceChange(BaseModel, extra="forbid"):
    """Confirmation must refer to the current impact review."""

    only_me: bool
    revision: str


@router.get("/mcp-server-view")
@require_permission("view_mcp_servers")
def server_view(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """List personal display preferences without granting tool access."""
    from .upstream_connections import interactive

    interactive(current_user)
    rows = tool_inventory.visible_servers(db, current_user)
    return dict(
        servers=[
            dict(
                id=row["id"],
                name=row["name"],
                only_me=row["only_me"],
                owned=row["owned"],
                hidden=row["id"] in current_user.hidden_mcp_servers,
            )
            for row in rows
        ],
        admin=tool_sets.can_manage(db, current_user),
    )


@router.put("/mcp-servers/{server_id}/hidden")
@require_permission("view_mcp_servers")
def hide_server(
    server_id: UUID,
    hidden: bool,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, bool]:
    """Hide or restore a server in this member's directory only."""
    from .upstream_connections import interactive

    interactive(current_user)
    if not any(
        row["id"] == server_id
        for row in tool_inventory.visible_servers(db, current_user)
    ):
        raise HTTPException(404, "Server unavailable")
    server_access.set_hidden(db, current_user, server_id, hidden)
    return {"hidden": hidden}


@router.get("/mcp-servers/{server_id}/audience")
@require_permission("edit_mcp_servers")
def audience_review(
    server_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Review the account access that will change, without exporting credentials."""
    from .upstream_connections import interactive

    interactive(current_user)
    server = _lock_server_for_edit(db, current_user, server_id, impact_revision=None)
    if server.owner_user_id != current_user.id and server.transport != "runner":
        raise HTTPException(404, "Server unavailable")
    return server_access.dependencies(db, server, current_user)


@router.put("/mcp-servers/{server_id}/audience")
@require_permission("edit_mcp_servers")
def change_audience(
    server_id: UUID,
    body: AudienceChange,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, bool]:
    """Preserve all server-bound rules and invalidate stale call snapshots."""
    from .upstream_connections import interactive

    interactive(current_user)
    crud_account.lock_for_update(db, account_id=current_user.account_id)
    if body.only_me:
        require_private(db, current_user)
    server = _lock_server_for_edit(db, current_user, server_id, impact_revision=None)
    if server.owner_user_id != current_user.id or server.transport == "runner":
        raise HTTPException(404, "Server unavailable")
    review = server_access.dependencies(db, server, current_user)
    if review["revision"] != body.revision or review["only_me"] == body.only_me:
        raise HTTPException(409, "Access changed. Review the server again.")
    if body.only_me and server_access.shared_externally(db, server_id):
        raise HTTPException(
            409, "Remove shares with other accounts before making this server private."
        )
    if not body.only_me:
        _impact(db, current_user, server.name, server.tool_prefix, server.id)
    server_access.change(db, server, body.only_me)
    log_config_change(
        db,
        user=current_user,
        config_type="mcp_server",
        action="updated",
        new_value={"id": str(server_id), "only_me": body.only_me},
    )
    recompute_and_audit(db, str(current_user.account_id), current_user)
    return {"only_me": body.only_me}


@router.get("/private-mcp-servers")
def private_server_overview(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """Expose oversight separately from the usable catalogue."""
    from .upstream_connections import require_admin

    require_admin(db, current_user)
    account = crud_account.get(db, id=current_user.account_id)
    return dict(
        enabled=account.member_private_servers,
        servers=server_access.admin_rows(db, current_user.account_id),
    )


@router.put("/private-mcp-servers")
def private_server_policy(
    enabled: bool,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, bool]:
    """Control private creation and dispatch for non-administrators."""
    from .upstream_connections import require_admin

    require_admin(db, current_user)
    server_access.set_policy(db, current_user.account_id, enabled)
    log_config_change(
        db,
        user=current_user,
        config_type="mcp_server",
        action="updated",
        new_value={"member_private_servers": enabled},
    )
    return {"enabled": enabled}


@router.delete("/private-mcp-servers/{server_id}")
def remove_private_server(
    server_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, bool]:
    """Remove a private registration without exposing its configuration."""
    from .upstream_connections import require_admin

    require_admin(db, current_user)
    if not server_access.lock_private(db, current_user.account_id, server_id):
        raise HTTPException(404, "Server unavailable")
    ensure_rules_preserved(db, current_user, server_id=server_id)
    crud_mcp_server.remove(db, id=server_id, account_id=str(current_user.account_id))
    log_config_change(
        db,
        user=current_user,
        config_type="mcp_server",
        action="deleted",
        old_value={"id": str(server_id)},
    )
    recompute_and_audit(db, str(current_user.account_id), current_user)
    return {"removed": True}


class RunnerAccess(BaseModel, extra="forbid"):
    """Sharing requires an explicit machine-access acknowledgement."""

    shared: bool
    acknowledge_machine_access: bool = False
    revision: str | None = None


@router.put("/mcp-servers/{server_id}/runner-access")
@require_permission("manage_mcp_servers")
def set_runner_access(
    server_id: UUID,
    body: RunnerAccess,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict[str, bool]:
    """Only the sharing member with tool management may widen access."""
    from .upstream_connections import interactive

    interactive(current_user)
    ensure_permission_in_oss(db, current_user, "manage_mcp_servers")
    if not body.shared:
        require_private(db, current_user)
    server = crud_mcp_server.get(
        db, id=server_id, account_id=str(current_user.account_id), for_update=True
    )
    if (
        not server
        or server.transport != "runner"
        or not runner_mcp.can_use(server, current_user)
    ):
        raise HTTPException(404, "Runner server not found")
    if (
        body.revision
        and server_access.dependencies(db, server, current_user)["revision"]
        != body.revision
    ):
        raise HTTPException(409, "Access changed. Review the server again.")
    if body.shared and (
        server.owner_user_id != current_user.id or not body.acknowledge_machine_access
    ):
        raise HTTPException(
            403, "Confirm account calls will run on your machine with your access."
        )
    server_access.change(db, server, not body.shared)
    recompute_and_audit(db, str(current_user.account_id), current_user)
    log_config_change(
        db,
        user=current_user,
        config_type="mcp_server",
        action="updated",
        new_value={"id": str(server_id), "runner_shared": body.shared},
    )
    return {"shared": body.shared}


@router.get("/mcp-servers", response_model=List[SharedResourceRead | MCPServerResponse])
@require_permission("view_mcp_servers")
def list_mcp_servers(
    response: Response,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[SharedResourceRead | MCPServerResponse]:
    """List all MCP servers for the current user.

    Every visible server is returned (the route has no paging), and the
    ``X-Total-Count`` header carries the number of rows in the body.

    Args:
        response: Receives the ``X-Total-Count`` header.
        current_user: Current authenticated user
        db: Database session

    Returns:
        List of MCP servers
    """
    try:
        logger.info(f"Listing MCP servers for account {current_user.account_id}")
        servers = crud_mcp_server.get_multi_by_account(
            db, account_id=str(current_user.account_id), limit=None
        )
        servers = [
            server
            for server in filter_viewable(db, current_user, VISIBLE_MCP_SERVER, servers)
            if runner_mcp.can_use(server, current_user)
        ]
        logger.info(f"Found {len(servers)} MCP servers")

        try:
            warnings_by_server = server_warnings_map(db, str(current_user.account_id))
        except Exception:
            logger.warning("Could not compute MCP tool warnings")
            warnings_by_server = {}
        from preloop.models.crud.resource_share import crud_resource_share

        shared = crud_resource_share.public_list(
            db, account_id=current_user.account_id, resource_type="mcp_server"
        )
        states = crud_upstream_mcp_oauth.states_for_servers(db, servers)
        member_states = _member_states(db, servers, current_user)
        creators = crud_mcp_server.creators(
            db, account_id=current_user.account_id, server_ids=[s.id for s in servers]
        )
        rest_apis = crud_rest_api.summaries(
            db, server_ids=[s.id for s in servers if is_rest(s.transport)]
        )
        machines = crud_mcp_server.runner_machines(
            db,
            account_id=current_user.account_id,
            server_ids=[s.id for s in servers if s.transport == "runner"],
        )
        rows: List[SharedResourceRead | MCPServerResponse] = [
            *[
                _server_response(
                    db,
                    server,
                    current_user,
                    warnings_by_server=warnings_by_server,
                    states=states,
                    added_by=creators.get(str(server.id)),
                    member_states=member_states,
                    rest_apis=rest_apis,
                    machines=machines,
                )
                for server in servers
            ],
            *filter_viewable(db, current_user, VISIBLE_MCP_SERVER, shared),
        ]
        response.headers["X-Total-Count"] = str(len(rows))
        return rows
    except Exception as e:
        logger.error(f"Error listing MCP servers: {type(e).__name__}")
        raise


@router.get(
    "/mcp-servers/{server_id}", response_model=SharedResourceRead | MCPServerResponse
)
@require_permission("view_mcp_servers")
def get_mcp_server(
    server_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> SharedResourceRead | MCPServerResponse:
    """Get a specific MCP server by ID.

    Args:
        server_id: MCP server ID
        current_user: Current authenticated user
        db: Database session

    Returns:
        MCP server details

    Raises:
        HTTPException: If server not found or access denied
    """
    from preloop.models.crud.resource_share import crud_resource_share

    shared = crud_resource_share.public_read(
        db,
        account_id=current_user.account_id,
        resource_type="mcp_server",
        resource_id=server_id,
    )
    if shared is not None:
        if not filter_viewable(db, current_user, VISIBLE_MCP_SERVER, [shared]):
            raise HTTPException(404, "Resource not found")
        return shared
    server = crud_mcp_server.get(
        db, id=server_id, account_id=str(current_user.account_id)
    )

    if not server:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP server not found or access denied",
        )

    if not runner_mcp.can_use(server, current_user) or not filter_viewable(
        db, current_user, VISIBLE_MCP_SERVER, [server]
    ):
        raise HTTPException(404, "MCP server not found or access denied")
    creators = crud_mcp_server.creators(
        db, account_id=current_user.account_id, server_ids=[server.id]
    )
    return _server_response(
        db, server, current_user, added_by=creators.get(str(server.id))
    )


def _member_states(
    db: Session, servers: list[MCPServer], current_user: User
) -> dict[UUID, upstream_connections.SignIn]:
    """Never present a machine credential's owner as the signed-in member."""
    return upstream_connections.member_states(
        db,
        current_user,
        [
            server.id
            for server in servers
            if server.connection_mode == "per_member"
            and server.status != "disabled"
            and server.account_id == current_user.account_id
        ],
    )


def _server_response(
    db: Session,
    server: MCPServer,
    current_user: User,
    warnings_by_server: Dict[str, List[str]] | None = None,
    states: dict[UUID, ConnectionState | None] | None = None,
    added_by: str | None = None,
    member_states: dict[UUID, upstream_connections.SignIn] | None = None,
    rest_apis: dict[UUID, tuple[bool, int]] | None = None,
    machines: dict[UUID, Any] | None = None,
) -> MCPServerResponse:
    """Server response with its tool-collision warnings (#1135).

    Lists batch warnings and states and use the stored public OAuth config.
    Only individual reads load encrypted config to provide redacted edit markers.
    """
    response = MCPServerResponse.model_validate(server)
    response.added_by = added_by
    response.only_me = runner_mcp.private(server)
    response.hidden = server.id in (
        getattr(current_user, "hidden_mcp_servers", None) or []
    )
    if server.transport == "runner":
        runner = (
            machines.get(server.id)
            if machines is not None
            else runner_mcp.binding(
                db,
                server,
                current_user.account_id,
                runner_mcp.personal_id(current_user),
            )
        )
        response.runner_owner = server.owner_user_id == current_user.id
        response.runner_name = runner.name if runner else "Unavailable runner"
        response.runner_online = bool(runner and runner_mcp.online(runner))
    if is_rest(server.transport):
        summary = (
            rest_apis
            if rest_apis is not None
            else crud_rest_api.summaries(db, server_ids=[server.id])
        ).get(server.id)
        if summary:
            response.rest_api = RestApiSummary(
                read_only=summary[0], pending_review=summary[1]
            )
    if member_states is None:
        member_states = _member_states(db, [server], current_user)
    if personal := member_states.get(server.id):
        response.member_connection_state = personal.state
        response.member_sign_in_error = personal.sign_in_error
    response.connection_state = (
        states[server.id]
        if states is not None
        else crud_upstream_mcp_oauth.state(db, server)
    )
    # Older abandoned first attempts have no saved registration. Avoid
    # mislabelling a refresh failure on a previously registered client.
    if (
        response.status == "active"
        and not response.last_error
        and (
            response.connection_state == "connecting"
            or (
                response.connection_state == "reconnect_required"
                and not (server.auth_config or {}).get("client_id")
                and not (server.auth_config or {}).get("cimd_client_id")
            )
        )
    ):
        response.status = "error"
        response.last_error = f"{INCOMPLETE_SIGN_IN} Registration method unavailable."
    if server.auth_type == "oauth" and states is None:
        response.auth_config = crud_upstream_mcp_oauth.config_for_edit(db, server)
    try:
        if warnings_by_server is not None:
            response.warnings = warnings_by_server.get(str(server.id), [])
        else:
            response.warnings = server_warnings(db, server)
    except Exception:
        logger.warning("Could not compute MCP tool warnings")
    return response


async def _evict_mcp_client(server_id: UUID) -> None:
    """Drop this process's pooled client so the next call uses the new row.

    Other pods rebuild on their next call because the pool compares the
    connection config it is handed with the cached one.
    """
    from preloop.services.mcp_client_pool import get_mcp_client_pool

    try:
        await get_mcp_client_pool().close_client(str(server_id))
    except Exception:
        logger.warning("Could not evict pooled MCP client")


def _unregister_proxied_tools(
    account_id: str, server_id: UUID, tool_names: List[str]
) -> None:
    """Remove this process's MCP wrappers for a deleted server's tools."""
    if not tool_names:
        return
    from preloop.services import mcp_http

    # The DynamicFastMCP serving /mcp, not the legacy JSON-RPC server.
    mcp = getattr(mcp_http, "_dynamic_fastmcp_instance", None)
    if mcp is None or not hasattr(mcp, "unregister_proxied_tools"):
        return
    try:
        mcp.unregister_proxied_tools(account_id, str(server_id), tool_names)
    except Exception:
        logger.warning("Could not unregister proxied MCP tools")


@router.put(
    "/mcp-servers/{server_id}/reviewed",
    response_model=MCPServerResponse,
    responses={
        409: {"description": "Stale settings, missing review or update conflict."}
    },
)
@permission_checked
def update_reviewed_mcp_server(
    server_id: UUID,
    server_update: ReviewedMCPServerUpdate,
    impact_revision: str | None = None,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> MCPServerResponse:
    """Save only against the reviewed configuration and affected callers."""
    # Keep the stricter body intact and enter the same decorated operation.
    updated: MCPServerResponse = update_mcp_server(
        server_id=server_id,
        server_update=server_update,
        impact_revision=impact_revision,
        current_user=current_user,
        db=db,
    )
    return updated


def _lock_server_for_edit(
    db: Session, current_user: User, server_id: UUID, *, impact_revision: str | None
) -> MCPServer:
    """Recheck membership and edit authority against the current locked owner."""
    permission = "edit_mcp_servers"
    ensure_permission_in_oss(db, current_user, permission, server_id=server_id)
    if impact_revision is not None:
        crud_account.lock_for_update(db, account_id=current_user.account_id)
    server = crud_mcp_server.get(
        db, id=server_id, account_id=str(current_user.account_id), for_update=True
    )
    if server is None or not runner_mcp.can_use(server, current_user):
        raise HTTPException(404, "MCP server not found or access denied")
    try:
        upstream_connections.member(db, server, current_user.id)
    except upstream_connections.ConnectionUnavailableError:
        raise HTTPException(403, "Member unavailable.") from None

    # The initial permission check can precede a concurrent reassignment.
    owned = server.owner_user_id == current_user.id
    if not _rbac_checks_enabled():
        ensure_permission_in_oss(
            db, current_user, permission, server_id=server_id if owned else None
        )
    elif not user_holds_permission(db, current_user, permission) and not (
        owned and user_holds_permission(db, current_user, "manage_own_mcp_servers")
    ):
        raise HTTPException(403, "Server edit permission required")
    return server


@router.put("/mcp-servers/{server_id}", response_model=MCPServerResponse)
@require_permission("edit_mcp_servers")
def update_mcp_server(
    server_id: UUID,
    server_update: MCPServerUpdate,
    impact_revision: str | None = None,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> MCPServerResponse:
    """Update an existing MCP server configuration.

    Args:
        server_id: MCP server ID
        server_update: Updated server data
        current_user: Current authenticated user
        db: Database session

    Returns:
        Updated MCP server

    Raises:
        HTTPException: If server not found or update fails
    """
    reviewed = isinstance(server_update, ReviewedMCPServerUpdate)
    if reviewed:
        from .upstream_connections import interactive

        interactive(current_user)
    # A slow name must not hold the row, so it is resolved before the lock.
    new_url = server_update.url
    internal = is_internal_target(new_url) if new_url else False
    server = _lock_server_for_edit(
        db, current_user, server_id, impact_revision=impact_revision
    )
    if reviewed and not filter_viewable(db, current_user, VISIBLE_MCP_SERVER, [server]):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP server not found or access denied",
        )

    if (
        getattr(server, "connection_mode", None) == "per_member"
        or server_update.connection_mode == "per_member"
    ):
        from .upstream_connections import require_admin

        require_admin(db, current_user)
    # Update fields
    update_data = server_update.model_dump(exclude_unset=True)
    if impact_revision is not None:
        impact = _impact(
            db,
            current_user,
            update_data.get("name", server.name),
            update_data.get("tool_prefix", server.tool_prefix),
            server_id,
        )
        if impact_revision != impact["revision"]:
            raise HTTPException(
                409, "Server settings or assignments changed. Check the server again."
            )
    if internal and update_data["url"] != server.url:
        raise _internal_address_refusal()
    revision = update_data.pop("expected_grant_revision", None)
    # Older forms echo the header even on a rename. Without a revision,
    # a changed echo is ambiguous. Keep targeted header-only edits available.
    ambiguous_header = (
        revision is None
        and update_data.get("connection_mode") == "per_member"
        and update_data.get("auth_type") == "oauth"
        and "agent_key_header" in update_data
        and update_data["agent_key_header"] != server.agent_key_header
    )
    if ambiguous_header:
        raise HTTPException(
            409,
            "Your edits were not saved. Keep this form open for comparison. "
            "When ready, open the latest Classic console in another tab to "
            "review the header and affected callers.",
        )
    if revision is not None and revision != server.grant_revision:
        raise HTTPException(409, "Server settings changed. Review them again.")
    review = update_data.pop("expected_connection_review", None)
    if review is not None:
        from .upstream_connections import preview_mode_change

        current = preview_mode_change(server_id, current_user, db)
        if current["review"] != review:
            raise HTTPException(409, "Affected callers changed. Review them again.")
    try:
        old_snapshot = {
            "id": str(server.id),
            "name": server.name,
            "url": server.url,
            "transport": server.transport,
            "tool_prefix": server.tool_prefix,
        }
        old_exposed = [
            exposed_tool_name(server.tool_prefix, tool.name) for tool in server.tools
        ]

        try:
            server = crud_mcp_server.update(
                db,
                db_obj=server,
                obj_in=update_data,
                allow_connection_reset=not reviewed or review is not None,
            )
        except (ConnectionReviewRequiredError, MCPReferenceConflictError) as conflict:
            db.rollback()
            raise HTTPException(status_code=409, detail=str(conflict)) from None
        except MCPServerAuthConfigError as invalid:
            # Checked on the merged, locked row: a token-only edit needs no
            # auth_type, and an auth_type change cannot strand introspection.
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(invalid),
            ) from None
        # Both PUTs keep the session on one worker. The client pool and tool
        # registry belong to the request loop and need only detached values.
        from_thread.run(_evict_mcp_client, server_id)

        log_config_change(
            db,
            user=current_user,
            config_type="mcp_server",
            action="updated",
            old_value=old_snapshot,
            new_value={
                "id": str(server.id),
                "name": server.name,
                "url": server.url,
                "transport": server.transport,
                "tool_prefix": server.tool_prefix,
            },
        )

        # A new prefix or status changes which names this server exposes or
        # owns: recompute shadowing and drop wrappers for retired names.
        recompute_and_audit(db, str(current_user.account_id), current_user)
        if old_snapshot["tool_prefix"] != server.tool_prefix:
            from_thread.run_sync(
                _unregister_proxied_tools,
                str(current_user.account_id),
                server_id,
                old_exposed,
            )

        logger.info(
            f"Updated MCP server {server_id} for account {current_user.account_id}"
        )

        return _server_response(db, server, current_user)

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error updating MCP server {server_id}: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error updating MCP server: {str(e)}",
        )


@router.delete("/mcp-servers/{server_id}", status_code=status.HTTP_200_OK)
@require_permission("delete_mcp_servers")
async def delete_mcp_server(
    server_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Dict[str, str]:
    """Delete an MCP server.

    Args:
        server_id: MCP server ID
        current_user: Current authenticated user
        db: Database session

    Returns:
        Success message

    Raises:
        HTTPException: If server not found or deletion fails
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(
            db, current_user, "delete_mcp_servers", server_id=server_id
        )
    )
    server = crud_mcp_server.get(
        db, id=server_id, account_id=str(current_user.account_id)
    )

    if not server or not runner_mcp.can_use(server, current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP server not found or access denied",
        )

    await run_db_off_loop(
        lambda: ensure_rules_preserved(db, current_user, server_id=server_id)
    )
    try:
        # Delete associated tool configurations first (CASCADE should handle this,
        # but we do it explicitly for better logging and to avoid orphaned configs)
        from preloop.models.crud import crud_tool_configuration

        tool_configs = crud_tool_configuration.get_by_mcp_server(
            db, mcp_server_id=str(server_id)
        )
        if tool_configs:
            logger.info(
                f"Deleting {len(tool_configs)} tool configurations for MCP server {server_id}"
            )

        server_name = server.name  # capture before delete
        from preloop.models.crud import crud_mcp_tool

        tool_names = [
            exposed_tool_name(server.tool_prefix, tool.name)
            for tool in crud_mcp_tool.get_by_server(db, server_id=server_id)
        ]

        # Delete the MCP server
        crud_mcp_server.remove(
            db, id=server_id, account_id=str(current_user.account_id)
        )
        await _evict_mcp_client(server_id)
        _unregister_proxied_tools(str(current_user.account_id), server_id, tool_names)

        log_config_change(
            db,
            user=current_user,
            config_type="mcp_server",
            action="deleted",
            old_value={"id": str(server_id), "name": server_name},
        )
        # The next oldest server takes over names this server owned.
        recompute_and_audit(db, str(current_user.account_id), current_user)

        logger.info(
            f"Deleted MCP server {server_id} and {len(tool_configs) if tool_configs else 0} "
            f"tool configurations for account {current_user.account_id}"
        )

        return {"message": "MCP server deleted successfully"}

    except Exception as e:
        db.rollback()
        logger.error(f"Error deleting MCP server {server_id}: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error deleting MCP server: {str(e)}",
        )


@router.post("/mcp-servers/{server_id}/scan", status_code=status.HTTP_200_OK)
@require_permission("manage_mcp_servers")
async def scan_mcp_server(
    server_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> Dict[str, Any]:
    """Trigger a tool discovery scan for an MCP server.

    Args:
        server_id: MCP server ID
        current_user: Current authenticated user
        db: Database session

    Returns:
        Success message with tool count; failed scans return HTTP 502.

    Raises:
        HTTPException: If server not found or scan fails
    """
    await run_db_off_loop(
        lambda: ensure_permission_in_oss(
            db, current_user, "manage_mcp_servers", server_id=server_id
        )
    )
    server = crud_mcp_server.get(
        db, id=server_id, account_id=str(current_user.account_id)
    )

    if not server or not runner_mcp.can_use(server, current_user):
        raise HTTPException(404, "MCP server not found or access denied")
    if runner_mcp.private(server) and not await run_db_off_loop(
        lambda: server_access.allowed(db, current_user)
    ):
        raise HTTPException(403, "Private servers are disabled for members.")
    if getattr(server, "connection_mode", None) == "per_member":
        from .upstream_connections import require_admin

        await run_db_off_loop(lambda: require_admin(db, current_user))

    try:
        logger.info(
            f"Account {current_user.account_id} triggering scan for MCP server {server_id}"
        )

        # Guard: OAuth servers without tokens can't be scanned
        if (
            server.auth_type == "oauth"
            and crud_upstream_mcp_oauth.state(db, server) != "connected"
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="OAuth account not connected yet. Click 'Connect OAuth Account' to authorize first.",
            )

        tools = await scan_mcp_server_tools(server_id, db, user=current_user)

        if unreachable_since(server.last_error)[0]:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    f"{server.name} still cannot be reached. Its tools stay "
                    "listed and work again as soon as it answers."
                ),
            )
        if server.status == "error":
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "Scan failed. Cached tools were retained. "
                    + (server.last_error or "Check the server connection and rescan.")
                ),
            )

        logger.info(
            f"Scan complete for MCP server {server_id}: {len(tools)} tools discovered"
        )

        message = f"Scan completed successfully. Discovered {len(tools)} tools."
        if is_rest(server.transport):
            pending = crud_rest_api.summaries(db, server_ids=[server.id])
            waiting = pending.get(server.id, (True, 0))[1]
            message = (
                f"Read the OpenAPI document. {len(tools)} operations are published."
                + (
                    f" {waiting} new, changed or removed operations wait for a review."
                    if waiting
                    else ""
                )
            )
        return {
            "message": message,
            "tool_count": str(len(tools)),
            "server_id": str(server_id),
            "scanned_at": server.last_scan_at,
            "warnings": server_warnings(db, server),
        }

    except HTTPException:
        raise
    except MCPDiscoveryUnavailableError as error:
        raise HTTPException(502, detail=str(error)) from None
    except RestApiError as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"{error} The published operations stay as they are.",
        ) from None
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(e),
        )
    except Exception as e:
        logger.error(f"Error scanning MCP server {server_id}: {type(e).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error scanning MCP server: {str(e)}",
        )


@router.get("/mcp-servers/{server_id}/tools", response_model=List[MCPToolResponse])
@require_permission("view_mcp_servers")
async def list_mcp_server_tools(
    server_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> List[MCPToolResponse]:
    """List discovered tools for an MCP server.

    Args:
        server_id: MCP server ID
        current_user: Current authenticated user
        db: Database session

    Returns:
        List of discovered tools

    Raises:
        HTTPException: If server not found or access denied
    """
    server = crud_mcp_server.get_visible(
        db, id=server_id, account_id=str(current_user.account_id)
    )

    if (
        not server
        or not runner_mcp.can_use(server, current_user)
        or not filter_viewable(db, current_user, VISIBLE_MCP_SERVER, [server])
    ):
        raise HTTPException(404, "MCP server not found or access denied")

    try:
        tools = await get_cached_tools_for_server(server_id, db)
        warnings = tool_warnings_by_id(db, server)

        responses = []
        for tool in tools:
            item = MCPToolResponse.model_validate(tool)
            item.exposed_name = exposed_tool_name(server.tool_prefix, tool.name)
            item.warnings = warnings.get(str(tool.id), [])
            responses.append(item)
        return responses

    except Exception as e:
        logger.error(
            f"Error listing tools for MCP server {server_id}: {type(e).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error listing tools: {str(e)}",
        )


# ---------------------------------------------------------------------------
# OAuth flow endpoints for external MCP servers
# ---------------------------------------------------------------------------


def _oauth_server(db: Session, server_id: str, current_user: User) -> MCPServer:
    """Resolve the request's server within the authenticated account."""
    try:
        target = UUID(server_id)
    except ValueError:
        raise HTTPException(404, "MCP server not found or access denied") from None
    server = crud_mcp_server.get(db, id=target, account_id=str(current_user.account_id))
    if (
        not server
        or not runner_mcp.can_use(server, current_user)
        or getattr(server, "transport", None) == "runner"
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP server not found or access denied",
        )
    return server


async def _register_client_again(
    db: Session,
    snapshot: OAuthSnapshot,
    metadata: dict[str, Any],
    http: OAuthHTTP,
    claim: datetime,
    user_id: UUID,
    *,
    automatic: bool,
) -> None:
    """Register a client with the provider and use it for later sign-ins.

    Args:
        db: Database session.
        snapshot: Server configuration holding the client to replace.
        metadata: Verified provider metadata.
        http: Bounded client for the registration request.
        claim: Reservation from ``claim_client``.
        user_id: Person whose request registers the client.
        automatic: Whether the provider's refusal triggered this.

    Raises:
        OAuthError: If the provider does not register a client.
        OAuthContextError: If the server changed in the meantime.
    """
    config = {
        key: value
        for key, value in snapshot.config.items()
        if key
        not in {
            "client_id",
            "client_secret",
            "token_endpoint_auth_method",
            REGISTERED_CLIENT,
        }
    }
    registered: dict[str, Any] | None = None
    saved = False
    try:
        registered = await configure_client(
            config, metadata, _oauth_callback_uri(), http
        )
    finally:
        saved = await run_db_off_loop(
            lambda: crud_upstream_mcp_oauth.replace_client(
                db,
                snapshot.server_id,
                snapshot.account_id,
                claim,
                registered,
                user_id=user_id,
                automatic=automatic,
            ),
            # Callers may hold a shared worker slot while they wait for this.
            releasing_connection=True,
        )
    if not saved:
        raise OAuthContextError("Server settings changed. Start sign-in again.")


async def _with_accepted_client(
    db: Session,
    snapshot: OAuthSnapshot,
    metadata: dict[str, Any],
    http: OAuthHTTP,
    user_id: UUID,
    read: Callable[[], Awaitable[OAuthSnapshot]],
) -> OAuthSnapshot:
    """Replace a client the provider refused before sending anyone there.

    Several people can start at once, on any worker. One registers; the others
    wait for its client.
    """
    deadline = time.monotonic() + 30
    while snapshot.client_rejected:
        claim = await run_db_off_loop(
            partial(
                crud_upstream_mcp_oauth.claim_client,
                db,
                snapshot.server_id,
                snapshot.account_id,
            )
        )
        if claim is not None:
            await _register_client_again(
                db, snapshot, metadata, http, claim, user_id, automatic=True
            )
        elif time.monotonic() >= deadline:
            raise OAuthError("OAuth registration is in progress. Try again later.")
        else:
            await asyncio.sleep(0.25)
        snapshot = await read()
    return snapshot


@router.post(
    "/mcp-servers/{server_id}/oauth/register-client",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        404: {"description": "OAuth server not found or unavailable"},
        409: {"description": "Nothing to replace, or a registration is in progress"},
        502: {"description": "The provider did not register a client"},
    },
)
@require_permission("edit_mcp_servers")
def register_mcp_oauth_client(
    server_id: str,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> None:
    """Register Preloop with the provider again and use the new client.

    For a provider that no longer recognises the registered client. Its sign-in
    page may only show an error, so Preloop cannot detect it. People who are
    signed in stay signed in. A client ID an administrator entered is never
    replaced.
    """
    ensure_permission_in_oss(db, current_user, "edit_mcp_servers", server_id=server_id)
    server = _oauth_server(db, server_id, current_user)
    if runner_mcp.private(server) and not server_access.allowed(db, current_user):
        raise HTTPException(403, "Private servers are disabled for members.")
    if getattr(server, "connection_mode", None) == "per_member":
        from .upstream_connections import require_admin

        require_admin(db, current_user)
    target, account_id, user_id = server.id, current_user.account_id, current_user.id
    try:
        snapshot = crud_upstream_mcp_oauth.setup(db, target, account_id)
    except OAuthContextError:
        raise HTTPException(404, "OAuth server not found or unavailable") from None
    try:
        http = OAuthHTTP()
        metadata = from_thread.run(discover, snapshot.url, snapshot.config, http)
        claim = crud_upstream_mcp_oauth.claim_client(
            db, target, account_id, forced=True
        )
        if claim is None:
            raise HTTPException(409, "A registration is already in progress.")
        from_thread.run(
            partial(
                _register_client_again,
                db,
                snapshot,
                metadata,
                http,
                claim,
                user_id,
                automatic=False,
            )
        )
    except OAuthContextError as error:
        raise HTTPException(409, str(error)) from None
    except OAuthError as error:
        # These messages are fixed and carry no provider text.
        raise HTTPException(502, str(error)) from None


@router.post("/mcp-servers/{server_id}/oauth/authorize-token")
@require_permission("edit_mcp_servers")
async def create_mcp_oauth_authorize_token(
    server_id: str,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> dict:
    """Mint a short-lived, single-purpose token for the browser OAuth redirect.

    The browser navigates to the authorize endpoint via a full-page redirect
    and cannot attach an Authorization header, so the token must ride in the
    URL. Rather than exposing the reusable access token there (where it would
    land in browser history, server access logs, and the Referer sent onward
    to the external OAuth provider), this endpoint — authenticated normally via
    the Authorization header — returns a token scoped to this one server and
    purpose and expiring in ~2 minutes.
    """
    from preloop.api.loop_safety import run_db_off_loop

    await run_db_off_loop(
        lambda: ensure_permission_in_oss(
            db, current_user, "edit_mcp_servers", server_id=server_id
        )
    )
    server = _oauth_server(db, server_id, current_user)

    if getattr(server, "connection_mode", None) == "per_member":
        from .upstream_connections import require_admin

        await run_db_off_loop(lambda: require_admin(db, current_user))
    return mint_authorize_token(request, current_user, server_id, "edit_mcp_servers")


def mint_authorize_token(
    request: Request,
    current_user: User,
    server_id: str,
    permission: str,
    connection_id: UUID | None = None,
    assignment_id: UUID | None = None,
    *,
    grant_revision: UUID | None = None,
) -> dict[str, str]:
    """Bind the browser exchange to the authorized credential scope."""
    from datetime import timedelta

    from preloop.api.auth.jwt import create_access_token, user_auth_generation

    from preloop.services.authentication_policy import request_authentication_context

    auth_context = request_authentication_context(request, current_user)
    authorize_token = create_access_token(
        {
            "sub": str(current_user.id),
            "purpose": MCP_OAUTH_AUTHORIZE_PURPOSE,
            "jti": secrets.token_urlsafe(16),
            "server_id": server_id,
            "permission": permission,
            **({"connection_id": str(connection_id)} if connection_id else {}),
            **({"assignment_id": str(assignment_id)} if assignment_id else {}),
            **({"grant_revision": str(grant_revision)} if grant_revision else {}),
        },
        expires_delta=timedelta(seconds=MCP_OAUTH_AUTHORIZE_TTL_SECONDS),
        auth_generation=user_auth_generation(current_user),
        auth_context=auth_context,
    )
    return {"authorize_token": authorize_token}


@oauth_callback_router.get("/api/v1/mcp-servers/oauth/client.json")
def mcp_oauth_client_metadata() -> dict[str, str | list[str]]:
    """Publish the public client identity and its one configured callback."""
    callback = _oauth_callback_uri()
    if not callback.startswith("https://"):
        raise HTTPException(404, "Client metadata requires an HTTPS console URL.")
    site = callback.removesuffix("/api/v1/mcp-servers/oauth/callback")
    return {
        "client_id": client_metadata_url(callback),
        "client_name": "Preloop",
        "client_uri": site,
        "logo_uri": site + "/images/mcp-client.png",
        "redirect_uris": [callback],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "token_endpoint_auth_methods_supported": ["none"],
    }


def _oauth_failure_location(
    server_id: str, url: str, stage: str, reason: str | None = None
) -> str:
    """Return a console recovery link containing only fixed diagnostic codes."""
    params = {"server": server_id}
    if any(
        entry.url == url and entry.bearer_auth_note for entry in load_catalog().servers
    ):
        params["api_key"] = "1"
    params.update(setup_mcp="error", stage=stage)
    if stage == "discovery" and reason:
        params["reason"] = reason
    return "/console/tools#" + urlencode(params)


@oauth_callback_router.get("/api/v1/mcp-servers/{server_id}/oauth/authorize")
async def mcp_server_oauth_authorize(
    request: Request,
    server_id: str,
    code: str = Query(
        ..., description="Short-lived authorize token from /oauth/authorize-token"
    ),
    db: Session = Depends(get_db_session),
) -> Response:
    """Initiate the MCP OAuth client flow for an external MCP server.

    This endpoint is on the public router because the browser navigates
    to it directly (302 redirect flow). Auth is via the short-lived,
    server-scoped ``code`` minted by ``POST .../oauth/authorize-token`` —
    never the reusable access token.

    Discovers the protected resource and selected issuer, configures a public
    or pre-registered client, and stores a durable browser-bound PKCE
    transaction before redirecting to provider consent.
    """
    # Validate the short-lived, purpose- and server-scoped authorize token.
    import jwt
    from jwt import PyJWTError

    from preloop.api.auth.jwt import ALGORITHM, SECRET_KEY
    from preloop.models.crud import crud_user

    try:
        payload = jwt.decode(code, SECRET_KEY, algorithms=[ALGORITHM])
    except PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authorization code",
        )
    if (
        payload.get("purpose") != MCP_OAUTH_AUTHORIZE_PURPOSE
        or payload.get("server_id") != server_id
        or payload.get("permission")
        not in {
            "member",
            "edit_mcp_servers",
            "service",
            "reviewed_service",
            "switch_shared",
        }
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization code is not valid for this request",
        )
    current_user = crud_user.get(db, id=payload.get("sub"))
    if not current_user or not getattr(current_user, "is_active", True):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authorization code",
        )

    server = _oauth_server(db, server_id, current_user)

    if server.auth_type != "oauth":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Server auth_type is not 'oauth'",
        )

    from preloop.api.auth.jwt import user_auth_generation

    if payload.get("gen", 0) != user_auth_generation(current_user):
        raise HTTPException(401, "Authorization session is no longer valid")
    from preloop.api.auth.identity import require_active_identity
    from preloop.services.authentication_policy import authorize_authentication

    require_active_identity(db, current_user)
    authorize_authentication(db, current_user, claims=payload, purpose="exchange")
    purpose = payload.get("permission")
    # Older authorize handlers reject this permission before starting OAuth.
    # Their service path checks the connection but loses the assignment ID.
    grant_revision = None
    if purpose == "reviewed_service":
        grant_revision = payload.get("grant_revision")
        if not grant_revision:
            raise HTTPException(401, "Server revision missing. Start sign-in again.")
        purpose = "service"
    member_sign_in = purpose in {"member", "service"}
    if purpose in {"service", "switch_shared"}:
        from .upstream_connections import require_admin

        await run_db_off_loop(lambda: require_admin(db, current_user))
        if server.connection_mode != "per_member":
            raise HTTPException(404, "Member connection unavailable")
    service_id = None
    if purpose == "service":
        # An older ticket can name a row reused by a different assignment.
        if not payload.get("assignment_id"):
            raise HTTPException(401, "Service assignment missing. Start sign-in again.")
        try:
            service_id = UUID(str(payload.get("connection_id")))
        except ValueError:
            raise HTTPException(401, "Service connection unavailable.") from None
    if member_sign_in:
        if server.connection_mode != "per_member" or not filter_viewable(
            db, current_user, VISIBLE_MCP_SERVER, [server]
        ):
            raise HTTPException(404, "Member connection unavailable")
    else:

        def check_edit_access() -> None:
            """Recheck the issuing member when redeeming the short-lived token."""
            if user_holds_permission(db, current_user, "edit_mcp_servers"):
                return
            if server.owner_user_id != current_user.id or not user_holds_permission(
                db, current_user, "manage_own_mcp_servers"
            ):
                raise HTTPException(403, "Server edit permission required")

        await run_db_off_loop(check_edit_access)
        if getattr(server, "connection_mode", None) == "per_member":
            from .upstream_connections import require_admin

            await run_db_off_loop(lambda: require_admin(db, current_user))
    initiating_user_id = current_user.id
    account_id = current_user.account_id

    async def read_snapshot() -> OAuthSnapshot:
        """Read the grant to replace and the client to use for it."""
        if member_sign_in:
            return await run_db_off_loop(
                lambda: crud_upstream_mcp_oauth.member_setup(
                    db,
                    UUID(server_id),
                    account_id,
                    initiating_user_id,
                    service_id,
                    assignment_id=payload.get("assignment_id"),
                    expected_grant_revision=grant_revision,
                )
            )
        return await run_db_off_loop(
            lambda: crud_upstream_mcp_oauth.setup(db, UUID(server_id), account_id)
        )

    stage = "setup"
    try:
        snapshot = await read_snapshot()
        http = OAuthHTTP()
        stage = "discovery"
        metadata = await discover(snapshot.url, snapshot.config, http)
        stage = "registration"
        snapshot = await _with_accepted_client(
            db, snapshot, metadata, http, initiating_user_id, read_snapshot
        )
        config = await configure_client(
            snapshot.config, metadata, _oauth_callback_uri(), http
        )
        stage = "authorization"
        fallback_metadata: dict[str, Any] | None = None
        if (
            not snapshot.config.get("client_id")
            and metadata.get("client_id_metadata_document_supported") is True
            and config["token_endpoint_auth_method"] == "none"
            and config["client_id"] == client_metadata_url(config["redirect_uri"])
            and metadata.get("registration_endpoint")
        ):
            # Keep the verified registration details in the encrypted transaction,
            # separate from editable configuration and the final grant.
            fallback_metadata = {
                key: metadata[key]
                for key in (
                    "registration_endpoint",
                    "token_endpoint_auth_methods_supported",
                )
                if key in metadata
            }
        # The link opens one sign-in. It is used up only here, so a provider
        # failure above leaves it usable for another try.
        if not await run_db_off_loop(lambda: _consume_start_link(db, code, payload)):
            raise HTTPException(401, "This link was already used. Start sign-in again.")
        return await _start_authorization(
            db,
            snapshot,
            initiating_user_id,
            config,
            switch_shared=purpose == "switch_shared",
            server_url=metadata.get("server_url"),
            fallback_metadata=fallback_metadata,
            auth_generation=payload.get("gen", 0),
        )
    except (OAuthError, OAuthContextError) as error:
        if isinstance(error, OAuthRedirectRejectedError):
            stage = "callback_rejected"
        if isinstance(error, OAuthError) and stage != "setup":
            reason = {
                "discovery": "Could not read the provider’s sign-in settings.",
                "registration": "Client registration failed.",
                "callback_rejected": "Dynamic registration (DCR) rejected the callback URL.",
                "authorization": "Could not create the authorization request.",
            }[stage]
            try:
                await run_db_off_loop(
                    lambda: crud_upstream_mcp_oauth.setup_failed(db, snapshot, reason)
                )
            except OAuthContextError:
                pass  # The server was deleted or replaced during discovery.
        failed_reason = (
            error.reason
            if isinstance(error, OAuthDiscoveryError)
            else "connection_changed"
            if isinstance(error, OAuthContextError)
            else "failed"
        )
        await run_db_off_loop(
            lambda: crud_upstream_mcp_oauth.record_failure(
                db,
                UUID(server_id),
                account_id,
                initiating_user_id,
                stage=stage,
                reason=failed_reason,
                purpose=str(purpose) if member_sign_in else "server",
            )
        )
        if "text/html" in request.headers.get("accept", ""):
            return RedirectResponse(
                _oauth_failure_location(
                    server_id,
                    server.url,
                    stage,
                    error.reason if isinstance(error, OAuthDiscoveryError) else None,
                ),
                status_code=302,
                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
            )
        raise HTTPException(400, str(error)) from None


def _consume_start_link(db: Session, code: str, payload: dict[str, Any]) -> bool:
    """Use up a sign-in link; False when it was used before.

    A link issued before links carried an id is known by its signed content.
    """
    from preloop.services import rate_limit

    identity = payload.get("jti") or code.rpartition(".")[0]
    return rate_limit.consume_once(
        db,
        f"mcp_oauth_start:{identity}",
        started_at=int(payload["exp"]) - MCP_OAUTH_AUTHORIZE_TTL_SECONDS,
    )


async def _start_authorization(
    db: Session,
    snapshot: OAuthSnapshot,
    user_id: UUID,
    config: dict[str, Any],
    *,
    switch_shared: bool,
    server_url: str | None,
    fallback_metadata: dict[str, Any] | None = None,
    auth_generation: int | None = None,
) -> RedirectResponse:
    """Bind each trip to consent to its own state, browser cookie and S256 verifier."""
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    destination = authorization_url(config, state, verifier)
    await run_db_off_loop(
        lambda: crud_upstream_mcp_oauth.begin(
            db,
            snapshot,
            user_id=user_id,
            state=state,
            browser_nonce=nonce,
            verifier=verifier,
            config=config,
            switch_shared=switch_shared,
            server_url=server_url,
            fallback_metadata=fallback_metadata,
            auth_generation=auth_generation,
        )
    )
    response = RedirectResponse(destination, status_code=302)
    response.set_cookie(
        _oauth_cookie(state),
        nonce,
        max_age=600,
        httponly=True,
        secure=_oauth_callback_uri().startswith("https:"),
        samesite="lax",
        path="/api/v1/mcp-servers/oauth",
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _oauth_callback_uri() -> str:
    return (
        os.getenv("PRELOOP_URL", "http://localhost:8000").rstrip("/")
        + "/api/v1/mcp-servers/oauth/callback"
    )


def _oauth_cookie(state: str) -> str:
    return "mcp_oauth_" + digest(state)[:16]


@oauth_callback_router.get(
    "/api/v1/mcp-servers/oauth/callback",
    response_class=RedirectResponse,
    status_code=302,
    responses={
        400: {
            "description": "Provider error, expired authorization or browser mismatch",
            "content": {"text/html": {}},
        }
    },
)
async def mcp_server_oauth_callback(
    request: Request,
    state: str = Query(..., max_length=512),
    code: str | None = Query(None),
    error: str | None = Query(None, max_length=256),
    error_description: str | None = Query(None),
    iss: str | None = Query(None, max_length=2048),
    db: Session = Depends(get_db_session),
) -> Response:
    """Consume a durable browser-bound transaction before any token exchange."""
    try:
        # A second error must not turn a denial into a client rejection.
        if any(
            len(request.query_params.getlist(key)) > 1
            for key in ("state", "code", "iss", "error")
        ):
            raise OAuthContextError("Ambiguous OAuth response.")
        snapshot = await run_db_off_loop(
            lambda: crud_upstream_mcp_oauth.consume(
                db,
                state=state,
                browser_nonce=request.cookies.get(_oauth_cookie(state), ""),
                redirect_uri=_oauth_callback_uri(),
                issuer=iss,
            )
        )
    except OAuthContextError:
        await run_db_off_loop(
            lambda: crud_upstream_mcp_oauth.record_refused_callback(db, state)
        )
        return HTMLResponse(
            """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="color-scheme" content="dark light"><title>Could not finish sign-in</title>
<main>
<h1>Could not finish sign-in</h1>
<p>Open this link in the browser where you started. If the link has expired,
return to Tools and start sign-in again.</p>
<p><a href="/console/tools">Back to Tools</a></p>
</main></html>""",
            status_code=400,
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
                "Referrer-Policy": "no-referrer",
            },
        )
    success = False
    stage = "authorization"
    provider_error = error
    try:
        try:
            if code is None and error in CLIENT_REJECTION_ERRORS:
                raise OAuthClientRejectedError(
                    "OAuth client rejected.", provider_error=error
                )
            if error is not None or not code:
                raise OAuthError("OAuth authorization was not completed.")
            stage = "token_exchange"
            config = await request_tokens(
                snapshot.config, OAuthHTTP(), code=code, verifier=snapshot.verifier
            )
        except OAuthClientRejectedError:
            if not snapshot.fallback_metadata or snapshot.initiator_id is None:
                raise
            if code is not None:
                await run_db_off_loop(
                    lambda: crud_upstream_mcp_oauth.check_registration_retry(
                        db, snapshot
                    )
                )
            stage = "registration"
            registration = dict(snapshot.config)
            del registration["client_id"]
            registered = await configure_client(
                registration,
                snapshot.fallback_metadata,
                snapshot.config["redirect_uri"],
                OAuthHTTP(),
            )
            retry = await _start_authorization(
                db,
                snapshot,
                snapshot.initiator_id,
                registered,
                switch_shared=snapshot.switch_shared,
                server_url=snapshot.url,
            )
            retry.delete_cookie(_oauth_cookie(state), path="/api/v1/mcp-servers/oauth")
            return retry
        stage = "saving"
        success = await run_db_off_loop(
            lambda: crud_upstream_mcp_oauth.complete(db, snapshot, config)
        )
    except (OAuthError, OAuthContextError) as failure:
        if isinstance(failure, OAuthTokenError):
            provider_error = failure.provider_error
        try:
            await run_db_off_loop(
                lambda: crud_upstream_mcp_oauth.fail(
                    db, snapshot, provider_error=provider_error
                )
            )
        except OAuthContextError:
            pass  # Deletion/replacement already invalidated this transaction.
    if not success:
        await run_db_off_loop(
            lambda: crud_upstream_mcp_oauth.record_failure(
                db,
                snapshot.server_id,
                snapshot.account_id,
                snapshot.initiator_id,
                stage=stage,
                reason=provider_error
                if provider_error in PROTOCOL_ERRORS
                else "connection_changed"
                if stage == "saving"
                else "failed",
                purpose="server"
                if snapshot.connection_id is None
                else "service"
                if snapshot.agent_id or snapshot.api_key_id
                else "member",
            )
        )
    await _evict_mcp_client(snapshot.server_id)
    if success and snapshot.connection_id is None:
        try:
            await scan_mcp_server_tools(snapshot.server_id, db)
        except Exception:
            logger.warning(
                "Post-OAuth scan failed; credentials saved. Rescan from Tools setup."
            )
    frontend = os.getenv("PRELOOP_URL", "http://localhost:8000").rstrip("/")
    result = "discovery" if snapshot.discovery_only else "success"
    location = (
        f"/console/tools#setup_mcp={result}"
        if success
        else _oauth_failure_location(str(snapshot.server_id), snapshot.url, stage)
    )
    back_label = "Back to Tools"
    if snapshot.agent_id:
        location = (
            f"/console/agents/{snapshot.agent_id}"
            f"?tab=credentials&assign={snapshot.server_id}"
        )
        back_label = "Back to agent"
    elif snapshot.api_key_id:
        location = f"/console/settings/api-keys/{snapshot.api_key_id}?assign={snapshot.server_id}"
        back_label = "Back to API key"
    elif snapshot.connection_id is not None:
        location = f"/console/tools?connect={snapshot.server_id}&result={'connected' if success else 'failed'}"
    response: Response
    if error is not None:
        # Provider text belongs only to the browser that proved the binding.
        # Keep it out of redirect URLs, shared diagnostics and application logs.
        message = (
            " ".join(f"{error} — {error_description[:2048]}".split())
            if error_description
            else error
        )
        for value in (state, code):
            if value:
                message = message.replace(value, "[redacted]")
        detail = escape((scrub_secrets(message) or "Authorization failed")[:512])
        response = HTMLResponse(
            f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="color-scheme" content="dark light"><title>Sign-in not completed</title>
<main>
<h1>Sign-in not completed</h1>
<p>The provider returned this error</p>
<blockquote><bdi>{detail}</bdi></blockquote>
<p><a href="{escape(location)}">{back_label}</a> to retry sign-in.</p>
</main></html>""",
            status_code=400,
            headers={
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            },
        )
    else:
        response = RedirectResponse(frontend + location, status_code=302)
    response.delete_cookie(_oauth_cookie(state), path="/api/v1/mcp-servers/oauth")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.post(
    "/mcp-servers/{server_id}/oauth/disconnect", response_model=MCPServerResponse
)
@require_permission("edit_mcp_servers")
def disconnect_mcp_oauth(
    server_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db_session),
) -> MCPServerResponse:
    """Remove local grants and pending transactions. No upstream revocation."""
    # A sync handler, so the session is only used on the worker thread.
    ensure_permission_in_oss(db, current_user, "edit_mcp_servers", server_id=server_id)
    existing = crud_mcp_server.get(
        db, id=server_id, account_id=str(current_user.account_id)
    )
    if getattr(existing, "transport", None) == "runner":
        raise HTTPException(404, "OAuth server not found or unavailable")
    if getattr(existing, "connection_mode", None) == "per_member":
        from .upstream_connections import require_admin

        require_admin(db, current_user)
    try:
        crud_upstream_mcp_oauth.disconnect(db, server_id, current_user.account_id)
    except OAuthContextError:
        raise HTTPException(404, "OAuth server not found or unavailable") from None
    from_thread.run(_evict_mcp_client, server_id)
    server = crud_mcp_server.get(
        db, id=server_id, account_id=str(current_user.account_id)
    )
    if server is None:
        raise HTTPException(404, "OAuth server not found or unavailable")
    return _server_response(db, server, current_user)
