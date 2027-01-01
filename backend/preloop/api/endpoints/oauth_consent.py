"""OAuth consent page handler for MCP OAuth authorization flow.

This module provides the login/consent endpoints that are displayed to the user
during the OAuth authorization code flow. The MCP OAuth AS redirects the user
here, they log in with their Preloop credentials, and are redirected back to
the MCP client with an authorization code.

Routes:
    GET  /mcp/authorize/consent  - Renders the login/consent form
    POST /mcp/authorize/consent  - Authenticates user and issues auth code
"""

import html
import logging
import os
from pathlib import Path
from string import ascii_letters, ascii_lowercase, digits
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from mcp.server.auth.provider import construct_redirect_uri
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from preloop.api.auth.jwt import get_current_active_user
from preloop.api.auth.observation import mark_auth_success
from preloop.api.auth.permissions import has_permission
from preloop.api.endpoints.effective_access import (
    DraftCall,
    DraftView,
    draft_call,
    draft_view,
)
from preloop.models import models
from preloop.models.crud import key_governance, tool_sets
from preloop.models.crud.oauth_mcp_client import CLI_CLIENT_ID
from preloop.models.db.session import get_db_session
from preloop.services import key_reveal
from preloop.services.draft_access import consent_examples
from preloop.services.oauth_provider import pkce_error

logger = logging.getLogger(__name__)

router = APIRouter(tags=["OAuth Consent"], include_in_schema=False)

# Template directory (read at render time so tests can patch the path)
_TEMPLATE_DIR = Path(__file__).resolve().parent.parent.parent / "templates"


# Only the released CLI callbacks are accepted for this client_id:
# http://<loopback>:<port>/callback and the out-of-band redirect.
_CLI_CLIENT_ID = CLI_CLIENT_ID
_CLI_CALLBACK_PATH = "/callback"
_CLI_MANUAL_REDIRECT_URI = "urn:ietf:wg:oauth:2.0:oob"
_CLI_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
# OAuth authorization codes retain the exact registered URI in a VARCHAR(2048).
_MAX_REDIRECT_LENGTH = 2048
_SCHEME_CHARS = frozenset(ascii_lowercase + digits + "-")
_PKCE_CHARS = frozenset(ascii_letters + digits + "_-")
_CALLBACK_PATH_CHARS = _PKCE_CHARS | {"/"}


def _jinja_env() -> Environment:
    """Build a Jinja2 environment with HTML autoescaping enabled."""
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml")),
    )


def _render_template(template_name: str, context: dict) -> str:
    """Render an HTML template with Jinja2 autoescaping enabled."""
    # Normalize None to empty string so optional fields stay blank in HTML.
    safe_context = {
        key: ("" if value is None else value) for key, value in context.items()
    }
    return _jinja_env().get_template(template_name).render(**safe_context)


def _validate_client_and_redirect(client_id: str, redirect_uri: str) -> dict:
    """Validate that client_id exists and redirect_uri is registered.

    Returns dict with 'error' (str or None) and 'client_name'.
    """
    from preloop.models.crud.oauth_mcp_client import crud_oauth_mcp_client

    if len(redirect_uri) > _MAX_REDIRECT_LENGTH:
        return {"error": "Invalid redirect_uri", "client_name": ""}
    if client_id == _CLI_CLIENT_ID and redirect_uri == _CLI_MANUAL_REDIRECT_URI:
        return {"error": None, "client_name": "Preloop CLI"}
    try:
        parsed = urlparse(redirect_uri)
        port = parsed.port
    except ValueError:
        return {"error": "Invalid redirect_uri", "client_name": ""}
    if (
        parsed.scheme in {"javascript", "data", "file", "about", "blob"}
        or not parsed.scheme
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or "\\" in redirect_uri
        or any(c.isspace() for c in redirect_uri)
    ):
        return {"error": "Invalid redirect_uri", "client_name": ""}
    if client_id == _CLI_CLIENT_ID:
        if (
            parsed.scheme != "http"
            or parsed.hostname not in _CLI_LOOPBACK_HOSTS
            or not port
            or parsed.path != _CLI_CALLBACK_PATH
            or parsed.params
            or parsed.query
        ):
            return {
                "error": (
                    "Invalid redirect_uri for CLI client (must be "
                    "http://127.0.0.1:<port>/callback or the CLI out-of-band "
                    "redirect)"
                ),
                "client_name": "CLI",
            }
        return {"error": None, "client_name": "Preloop CLI"}

    # Look up registered client
    db = next(get_db_session())
    try:
        db_client = crud_oauth_mcp_client.get_by_client_id(db, client_id=client_id)
        if not db_client:
            logger.warning("OAuth consent: unknown client_id")
            return {"error": "Unknown client_id", "client_name": ""}

        client_name = db_client.client_name or "MCP Client"

        # Verify redirect_uri is registered for this client
        registered_uris = db_client.redirect_uris or []
        if redirect_uri not in registered_uris:
            logger.warning("OAuth consent: unregistered redirect_uri")
            return {
                "error": "redirect_uri is not registered for this client",
                "client_name": client_name,
            }

        return {"error": None, "client_name": client_name}
    except Exception as e:
        logger.error(f"OAuth consent validation error: {type(e).__name__}")
        return {"error": "Internal error validating client", "client_name": ""}
    finally:
        db.close()


def _validate_consent(client_id: str, redirect_uri: str, code_challenge: str) -> dict:
    """Validate the client, its redirect address and its PKCE challenge.

    Returns:
        The result of :func:`_validate_client_and_redirect`, with ``error`` set
        when a client that must use PKCE sent no challenge.
    """
    validation = _validate_client_and_redirect(client_id, redirect_uri)
    if validation["error"] is None:
        validation = {**validation, "error": pkce_error(client_id, code_challenge)}
    return validation


def _manual_code_note(redirect_uri: str) -> str:
    if redirect_uri == _CLI_MANUAL_REDIRECT_URI:
        return (
            "After signing in, Preloop will show a one-time code for you to "
            "paste back into the CLI."
        )
    return ""


@router.get("/mcp/authorize/consent")
async def consent_page(
    client_id: str,
    redirect_uri: str,
    code_challenge: str = "",
    state: str = "",
    scopes: str = "",
    redirect_uri_provided_explicitly: str = "true",
    resource: str = "",
):
    """Render the OAuth login/consent page.

    This page is shown to the user when an MCP client initiates an OAuth
    authorization flow. The user must enter their Preloop credentials to
    approve the authorization.
    """
    validation = _validate_consent(client_id, redirect_uri, code_challenge)
    if validation["error"]:
        return HTMLResponse(
            content=f"<h1>OAuth Error</h1><p>{html.escape(validation['error'])}</p>",
            status_code=400,
        )

    query_params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "state": state,
        "scopes": scopes,
        "redirect_uri_provided_explicitly": redirect_uri_provided_explicitly,
        "resource": resource,
        "client_name": validation["client_name"],
    }
    encoded = urlencode({k: v for k, v in query_params.items() if v})
    return RedirectResponse(url=f"/console/authorize?{encoded}")


class OAuthConsentRequest(BaseModel):
    client_id: str
    redirect_uri: str
    code_challenge: str = ""
    state: str = ""
    scopes: str = ""
    redirect_uri_provided_explicitly: str = "true"
    resource: str = ""


def _reviewed_destination(payload: OAuthConsentRequest) -> bool:
    """Limit native returns to registered RFC 8252 private-use paths with PKCE."""
    uri = payload.redirect_uri
    if len(uri) > _MAX_REDIRECT_LENGTH:
        return False
    if uri == _CLI_MANUAL_REDIRECT_URI:
        return payload.client_id == _CLI_CLIENT_ID
    parsed = urlparse(uri)
    if parsed.scheme in {"http", "https"}:
        return bool(parsed.hostname)
    # Check the original spelling. URL parsing normalizes scheme case and
    # separates query and fragment text that a native callback must reject.
    scheme, separator, path = uri.partition(":/")
    if not separator or not path or path.startswith("/") or parsed.netloc:
        return False
    labels = scheme.split(".")
    return (
        payload.client_id != _CLI_CLIENT_ID
        and len(labels) >= 2
        and all(
            label and label[0] in ascii_lowercase and _SCHEME_CHARS.issuperset(label)
            for label in labels
        )
        and _CALLBACK_PATH_CHARS.issuperset(path)
        and len(payload.code_challenge) == 43
        and _PKCE_CHARS.issuperset(payload.code_challenge)
        and bool(payload.state)
    )


@router.post("/api/v1/auth/oauth-consent/review")
def review_consent(
    payload: OAuthConsentRequest,
    request: Request,
    response: Response,
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, str]:
    """Resolve the registered client without minting an authorization code."""
    session = key_reveal.require_person(request, current_user)
    client = _validate_consent(
        payload.client_id, payload.redirect_uri, payload.code_challenge
    )
    if client["error"] or not _reviewed_destination(payload):
        raise HTTPException(400, "Invalid sign-in request")
    response.headers["Cache-Control"] = "no-store"
    return {
        "client_name": client["client_name"],
        "handle": key_reveal.review("consent", current_user, session, payload),
    }


class ReviewedRequest(OAuthConsentRequest):
    """Only fields covered by the browser's review are accepted."""

    model_config = ConfigDict(extra="forbid")


class ConsentPreview(BaseModel):
    """An exact authorization request and an optional tool example."""

    model_config = ConfigDict(extra="forbid")
    request: ReviewedRequest
    call: DraftCall | None = None


@router.post("/api/v1/auth/oauth-consent/preview")
def preview_consent(
    payload: ConsentPreview,
    request: Request,
    response: Response,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> DraftView:
    """Evaluate the reviewed client without consuming the review or a grant."""
    session = key_reveal.require_person(request, current_user)
    draft = payload.request
    nonce = key_reveal.verify(
        "consent",
        current_user,
        session,
        draft,
        request.headers.get("X-Console-Review", ""),
    )
    client = _validate_consent(
        draft.client_id, draft.redirect_uri, draft.code_challenge
    )
    if (
        client["error"]
        or not _reviewed_destination(draft)
        or key_governance.consent_consumed(db, user=current_user, nonce=nonce)
    ):
        raise HTTPException(409, "Review the change again.")
    response.headers["Cache-Control"] = "no-store"
    can_test = tool_sets.can_manage(db, current_user)
    custom = draft_call(db, current_user, payload.call, can_test)
    try:
        rows = consent_examples(
            db,
            current_user,
            client_id=draft.client_id,
            scopes=set(draft.scopes.split()),
            can_test_tools=can_test,
            include_client_history=can_test
            and has_permission(current_user, "view_approvals", db),
            custom=custom,
        )
    except LookupError as exc:
        raise HTTPException(404, "Example unavailable") from exc
    return draft_view(db, current_user, rows, can_test)


@router.post("/api/v1/auth/oauth-consent/allow")
def allow_consent(
    payload: OAuthConsentRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, str]:
    """Match the displayed request including its PKCE challenge and callback."""
    session = key_reveal.require_person(request, current_user)
    nonce = key_reveal.verify(
        "consent",
        current_user,
        session,
        payload,
        request.headers.get("X-Console-Review", ""),
    )
    client = _validate_consent(
        payload.client_id, payload.redirect_uri, payload.code_challenge
    )
    if client["error"] or not _reviewed_destination(payload):
        raise HTTPException(400, "Invalid sign-in request")
    if not key_governance.claim_consent(db, user=current_user, nonce=nonce):
        raise HTTPException(409, "Review the change again.")
    response.headers["Cache-Control"] = "no-store"
    if request.headers.get("X-Console-Decision") == "decline":
        if payload.redirect_uri == _CLI_MANUAL_REDIRECT_URI:
            return {"action": "cancelled"}
        return {
            "action": "redirect",
            "redirect_url": construct_redirect_uri(
                payload.redirect_uri, error="access_denied", state=payload.state or None
            ),
        }
    return api_oauth_authorize(payload, request, current_user)


@router.post("/api/v1/auth/oauth-consent")
def api_oauth_authorize(
    payload: OAuthConsentRequest,
    request: Request,
    current_user=Depends(get_current_active_user),
):
    """Handle OAuth consent from the authenticated frontend SPA."""
    validation = _validate_consent(
        payload.client_id, payload.redirect_uri, payload.code_challenge
    )
    if validation["error"]:
        raise HTTPException(status_code=400, detail=validation["error"])

    provider = _get_oauth_provider()
    if not provider:
        raise HTTPException(status_code=500, detail="OAuth not configured")

    from preloop.services.authentication_policy import request_authentication_context

    auth_context = request_authentication_context(request, current_user)
    scope_list = payload.scopes.split() if payload.scopes else []
    code = provider.create_authorization_code_for_user(
        client_id=payload.client_id,
        user_id=current_user.id,
        account_id=current_user.account_id,
        redirect_uri=payload.redirect_uri,
        redirect_uri_provided_explicitly=(
            payload.redirect_uri_provided_explicitly == "true"
        ),
        code_challenge=payload.code_challenge,
        scopes=scope_list,
        resource=payload.resource or None,
        auth_context=auth_context,
    )

    logger.info(
        f"OAuth consent granted via SPA: user={current_user.username}, client={payload.client_id}"
    )

    if payload.redirect_uri == _CLI_MANUAL_REDIRECT_URI:
        return {"action": "manual", "code": code}

    from mcp.server.auth.provider import construct_redirect_uri

    redirect_url = construct_redirect_uri(
        payload.redirect_uri,
        code=code,
        state=payload.state if payload.state else None,
    )
    return {"action": "redirect", "redirect_url": redirect_url}


@router.post("/mcp/authorize/consent")
async def consent_submit(
    request: Request,
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    code_challenge: str = Form(""),
    state: str = Form(""),
    scopes: str = Form(""),
    redirect_uri_provided_explicitly: str = Form("true"),
    resource: str = Form(""),
    username: str = Form(...),
    password: str = Form(...),
):
    """Handle login form submission and issue an authorization code.

    Authenticates the user with their Preloop credentials, creates an
    authorization code, and redirects back to the MCP client.
    """
    from preloop.api.auth.jwt import verify_password
    from preloop.models.crud import crud_user

    # Re-validate client_id + redirect_uri on POST (defense in depth)
    validation = _validate_consent(client_id, redirect_uri, code_challenge)
    if validation["error"]:
        return HTMLResponse(
            content=f"<h1>OAuth Error</h1><p>{html.escape(validation['error'])}</p>",
            status_code=400,
        )

    db = next(get_db_session())
    try:
        # Authenticate user — try username first, then email
        user = crud_user.get_by_username(db, username=username)
        if not user:
            # An address can hold a row in several accounts, each with its
            # own password. The password picks the row; if it opens none, or
            # more than one, nobody is signed in rather than a guessed row.
            matches = [
                candidate
                for candidate in crud_user.list_by_email(db, email=username)
                if candidate.hashed_password
                and verify_password(password, candidate.hashed_password)
            ]
            user = matches[0] if len(matches) == 1 else None
        if not user or not user.hashed_password:
            return _render_error_response(
                "Invalid username or password",
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge,
                state=state,
                scopes=scopes,
                redirect_uri_provided_explicitly=redirect_uri_provided_explicitly,
                resource=resource,
            )

        if not verify_password(password, user.hashed_password):
            return _render_error_response(
                "Invalid username or password",
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge,
                state=state,
                scopes=scopes,
                redirect_uri_provided_explicitly=redirect_uri_provided_explicitly,
                resource=resource,
            )

        if not user.is_active:
            return _render_error_response(
                "Account is deactivated",
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge,
                state=state,
                scopes=scopes,
                redirect_uri_provided_explicitly=redirect_uri_provided_explicitly,
                resource=resource,
            )

        # Get the OAuth provider instance
        provider = _get_oauth_provider()
        if not provider:
            return _render_error_response(
                "OAuth not configured",
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge,
                state=state,
                scopes=scopes,
                redirect_uri_provided_explicitly=redirect_uri_provided_explicitly,
                resource=resource,
            )

        from preloop.api.auth.email_verification import enforce_verified_email
        from preloop.api.auth.identity import require_active_identity
        from preloop.services.authentication_policy import new_authentication

        require_active_identity(db, user)
        enforce_verified_email(user, db)
        try:
            auth_context = new_authentication(db, user, method="password")
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            if detail.get("code") == "mfa_required":
                # The console preserves the authorization request and can
                # complete password + MFA before consent. Never put the
                # challenge or password in this redirect.
                return await consent_page(
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                    code_challenge=code_challenge,
                    state=state,
                    scopes=scopes,
                    redirect_uri_provided_explicitly=redirect_uri_provided_explicitly,
                    resource=resource,
                )
            if detail.get("code") != "password_login_disabled":
                raise
            # Passkey-only account: the console consent page (passkey
            # session) is the way in; this form never issues a code.
            return _render_error_response(
                "This account signs in with a passkey. Sign in to the "
                "console with your passkey and authorize from there.",
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge,
                state=state,
                scopes=scopes,
                redirect_uri_provided_explicitly=redirect_uri_provided_explicitly,
                resource=resource,
            )

        # Create authorization code
        scope_list = scopes.split() if scopes else []
        code = provider.create_authorization_code_for_user(
            client_id=client_id,
            user_id=user.id,
            account_id=user.account_id,
            redirect_uri=redirect_uri,
            redirect_uri_provided_explicitly=(
                redirect_uri_provided_explicitly == "true"
            ),
            code_challenge=code_challenge,
            scopes=scope_list,
            resource=resource or None,
            auth_context=auth_context,
        )

        mark_auth_success(request, user.id, auth_context)
        # Redirect back to client with authorization code
        logger.info(f"OAuth consent granted: user={user.username}, client={client_id}")

        if redirect_uri == _CLI_MANUAL_REDIRECT_URI:
            return _render_manual_code_response(code, validation["client_name"])

        redirect_url = construct_redirect_uri(
            redirect_uri,
            code=code,
            state=state if state else None,
        )
        return RedirectResponse(url=redirect_url, status_code=302)

    finally:
        db.close()


def _render_error_response(
    error: str,
    *,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    state: str,
    scopes: str,
    redirect_uri_provided_explicitly: str,
    resource: str,
) -> HTMLResponse:
    """Re-render the consent page with an error message."""
    context = {
        "client_id": client_id,
        "client_name": "MCP Client",
        "redirect_uri": redirect_uri,
        "code_challenge": code_challenge,
        "state": state,
        "scopes": scopes,
        "redirect_uri_provided_explicitly": redirect_uri_provided_explicitly,
        "resource": resource,
        "error": error,
        "next_step_note": _manual_code_note(redirect_uri),
    }
    html_content = _render_template("oauth_authorize.html", context)
    return HTMLResponse(content=html_content)


def _render_manual_code_response(code: str, client_name: str) -> HTMLResponse:
    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Preloop - Authorization Code</title>
    <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif;
            background: linear-gradient(135deg, #0f172a 0%, #1e293b 50%, #0f172a 100%);
            min-height: 100vh;
            display: flex;
            justify-content: center;
            align-items: center;
            color: #e2e8f0;
            padding: 24px;
        }}
        .container {{
            background: #1e293b;
            border: 1px solid #334155;
            border-radius: 16px;
            padding: 40px;
            width: 100%;
            max-width: 520px;
            box-shadow: 0 25px 50px -12px rgba(0, 0, 0, 0.5);
            text-align: center;
        }}
        h1 {{
            font-size: 28px;
            margin-bottom: 10px;
            color: #f8fafc;
        }}
        p {{
            color: #94a3b8;
            line-height: 1.5;
        }}
        .code {{
            margin: 24px 0;
            padding: 18px 20px;
            border-radius: 12px;
            background: #0f172a;
            border: 1px solid #334155;
            font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
            font-size: 20px;
            color: #f8fafc;
            word-break: break-all;
        }}
    </style>
</head>
<body>
    <div class="container">
        <h1>Authorization Code</h1>
        <p>{html.escape(client_name)} is ready to continue.</p>
        <p>Copy this one-time code and paste it back into the CLI.</p>
        <div class="code">{html.escape(code)}</div>
        <p>You can close this window after pasting the code.</p>
    </div>
</body>
</html>"""
    return HTMLResponse(content=html_content)


# Singleton provider instance
_oauth_provider_instance = None


def _get_oauth_provider():
    """Get the shared PreloopOAuthProvider instance."""
    global _oauth_provider_instance
    if _oauth_provider_instance is None:
        from preloop.services.oauth_provider import PreloopOAuthProvider

        base_url = os.getenv("PRELOOP_URL", "http://localhost:8000")
        _oauth_provider_instance = PreloopOAuthProvider(
            base_url=f"{base_url.rstrip('/')}/mcp",
            issuer_url=f"{base_url.rstrip('/')}/mcp",
        )
    return _oauth_provider_instance


def get_oauth_provider():
    """Public accessor for the shared OAuth provider instance."""
    return _get_oauth_provider()
