"""API endpoints for notification preferences."""

import asyncio
import html as html_module
import logging
import os
from datetime import datetime, UTC
from typing import Any, Optional, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from preloop.models import models
from preloop.api.auth.approval_credentials import DECISION_SCOPE
from preloop.models.crud import (
    crud_api_key,
    crud_registration_token,
    notification_preferences,
)
from preloop.models.db.session import get_db_session
from preloop.api.auth import get_current_active_user
from preloop.services.rate_limit import NOTIFICATIONS_TEST_PUSH, enforce_async
from preloop.schemas.notification_preferences import (
    NotificationPreferencesUpdate,
    NotificationPreferencesResponse,
    MobileDeviceRegistration,
    MobileDeviceTokenRegistration,
    MobileDeviceRegistrationResponse,
    QRCodeResponse,
    TestPushRequest,
    TestPushResponse,
)
from preloop.services.push_notifications import (
    generate_registration_token,
    check_token_validity,
)
from preloop.services.push_notifications.token_validation import (
    validate_device_token,
)

router = APIRouter()

logger = logging.getLogger(__name__)

# Admin test sends are rate limited per user: a diagnostic button must not
# become a way to spam a device. The budget lives in the shared limiter (rule
# ``notifications.test_push``), so every API replica draws from one budget;
# ``RATE_LIMIT_NOTIFICATIONS_TEST_PUSH`` overrides it like any rule.
_TEST_PUSH_LIMIT_PER_MINUTE = 5
_TEST_PUSH_WINDOW_SECONDS = 60


async def _enforce_test_push_rate_limit(user_id: str) -> None:
    """Raise HTTP 429 if the user has exhausted their test-send budget.

    Args:
        user_id: Identifier of the user triggering the test send.

    Raises:
        HTTPException: 429 ``rate_limited`` with ``Retry-After`` when the
            per-minute limit is exceeded.
    """
    await enforce_async(
        NOTIFICATIONS_TEST_PUSH,
        user_id,
        default=(_TEST_PUSH_LIMIT_PER_MINUTE, _TEST_PUSH_WINDOW_SECONDS),
        detail=(
            f"Rate limit exceeded: {_TEST_PUSH_LIMIT_PER_MINUTE} test "
            "notifications per minute."
        ),
    )


@router.get("/me", response_model=NotificationPreferencesResponse)
def get_my_notification_preferences(
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> models.NotificationPreferences:
    """Get current user's notification preferences.

    Returns:
        Notification preferences.
    """
    prefs = notification_preferences.get_or_create(db, current_user.id)
    db.commit()
    db.refresh(prefs)

    return prefs


@router.put("/me", response_model=NotificationPreferencesResponse)
async def update_my_notification_preferences(
    prefs_in: NotificationPreferencesUpdate,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> models.NotificationPreferences:
    """Update current user's notification preferences.

    Args:
        prefs_in: Preferences update data.

    Returns:
        Updated notification preferences.
    """
    prefs = notification_preferences.get_or_create(db, current_user.id)

    updated_prefs = notification_preferences.update(
        db,
        prefs,
        preferred_channel=prefs_in.preferred_channel,
        enable_email=prefs_in.enable_email,
        enable_mobile_push=prefs_in.enable_mobile_push,
        stagger_email=prefs_in.stagger_email,
        notify_when_needed=prefs_in.notify_when_needed,
        notify_talk_turn_finished=prefs_in.notify_talk_turn_finished,
        notify_worker_questions=prefs_in.notify_worker_questions,
        notify_worker_failures=prefs_in.notify_worker_failures,
        notify_flow_failures=prefs_in.notify_flow_failures,
        notify_budgets=prefs_in.notify_budgets,
        notify_reports=prefs_in.notify_reports,
        show_worker_text=prefs_in.show_worker_text,
    )

    db.commit()
    db.refresh(updated_prefs)

    return updated_prefs


@router.post("/me/register-device", response_model=NotificationPreferencesResponse)
async def register_mobile_device(
    device_in: MobileDeviceTokenRegistration,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> models.NotificationPreferences:
    """Register a mobile device for push notifications.

    A person can register several devices. A device that signed in by pairing
    is known by its key, so a new token replaces the one it had. After a
    password sign-in only the token identifies the device; its previous token
    is removed when the push service reports it dead.

    Args:
        device_in: Device registration data.

    Returns:
        Updated notification preferences.
    """
    # Reject structurally impossible tokens here rather than storing them and
    # failing every later send: a stored placeholder makes the account look
    # push-enabled while silently delivering nothing.
    is_valid, validation_error = validate_device_token(
        device_in.platform, device_in.token
    )
    if not is_valid:
        logger.warning(
            "Device registration rejected: user_id=%s platform=%s",
            current_user.id,
            device_in.platform,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=validation_error,
        )

    pairing_scopes = _pairing_scopes(current_user)
    prefs = notification_preferences.add_device_token(
        db,
        current_user.id,
        device_in.platform,
        device_in.token,
        apns_environment=device_in.apns_environment,
        replaces=pairing_scopes[-1]["device_token"] if pairing_scopes else None,
    )
    _link_pairing_key_to_device_token(db, current_user, device_in.token)

    db.commit()
    db.refresh(prefs)

    return prefs


def _pairing_scopes(current_user: models.User) -> Optional[list[Any]]:
    """Return the scopes of the QR pairing key that made this request.

    Args:
        current_user: Authenticated user; carries the API key used, if any.

    Returns:
        The key's scopes, the last one naming the device's push token (None
        while it has none), or None when another credential was used.
    """
    scopes = getattr(getattr(current_user, "_auth_api_key", None), "scopes", None)
    if (
        isinstance(scopes, list)
        and scopes
        and isinstance(scopes[-1], dict)
        and set(scopes[-1]) == {"device_token"}
        and scopes[:-1] in ([], [DECISION_SCOPE])
    ):
        return scopes
    return None


def _link_pairing_key_to_device_token(
    db: Session, current_user: models.User, device_token: str
) -> None:
    """Make the QR pairing key of this request name the token just registered.

    The key is the device's identity. It must name the device's current token,
    so that unregistering that token also revokes the key. A phone that was
    paired twice has an older key with the same token; that one follows too.

    Args:
        db: Database session.
        current_user: Authenticated user; carries the API key used, if any.
        device_token: The push token just registered.
    """
    scopes = _pairing_scopes(current_user)
    if scopes is None or scopes[-1]["device_token"] == device_token:
        return
    previous = scopes[-1]["device_token"]
    api_key = current_user._auth_api_key  # type: ignore[attr-defined]
    keys = {api_key.id: api_key}
    if previous is not None:
        for key in crud_api_key.list_for_device_token(
            db,
            user_id=current_user.id,
            account_id=current_user.account_id,
            device_token=previous,
        ):
            keys.setdefault(key.id, key)
    for key in keys.values():
        crud_api_key.update(
            db,
            db_obj=key,
            obj_in={
                "scopes": [
                    {"device_token": device_token}
                    if scope == {"device_token": previous}
                    else scope
                    for scope in key.scopes
                ]
            },
            commit=False,
        )


@router.delete("/me/device/{token}", response_model=NotificationPreferencesResponse)
async def unregister_mobile_device(
    token: str,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> Optional[models.NotificationPreferences]:
    """Unregister a mobile device and delete associated API key.

    Args:
        token: Device token to remove.

    Returns:
        Updated notification preferences.

    Raises:
        HTTPException: If preferences not found.
    """
    # Preferences before keys, the order registration locks them in.
    prefs = notification_preferences.remove_device_token(db, current_user.id, token)

    if not prefs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Notification preferences not found",
        )

    for api_key in crud_api_key.list_for_device_token(
        db,
        user_id=current_user.id,
        account_id=current_user.account_id,
        device_token=token,
    ):
        db.delete(api_key)

    db.commit()
    db.refresh(prefs)

    return prefs


@router.post("/me/test-channel")
async def test_my_channel(
    channel: Literal["email", "mobile_push"],
    current_user: models.User = Depends(get_current_active_user),
) -> dict[str, bool]:
    """Send only to the caller. Never return addresses or provider diagnostics."""
    from preloop.models.db.session import get_async_db_session
    from preloop.services.push_notifications.test_send import send_test_push
    from preloop.utils.email import send_email, EmailError

    if vars(current_user).get("_auth_api_key") is not None:
        raise HTTPException(403, "Sign in to test personal notifications.")
    await _enforce_test_push_rate_limit(str(current_user.id))
    if channel == "email":
        if not current_user.email or not current_user.email_verified:
            raise HTTPException(409, "Verify your email address first.")
        address = current_user.email
        try:
            sent = await asyncio.to_thread(
                send_email,
                address,
                "Preloop notification test",
                "This is a test. No action is needed.",
                timeout=10,
            )
        except (EmailError, OSError):
            sent = False
        return {"sent": sent}
    uid = current_user.id
    async with get_async_db_session() as db:
        prefs = await db.run_sync(
            lambda sync: notification_preferences.get_by_user(sync, uid)
        )
        devices = list(prefs.mobile_device_tokens or []) if prefs else []
    if not devices:
        raise HTTPException(409, "Connect a mobile device first.")
    account_id = str(current_user.account_id)
    report = await send_test_push(
        devices=devices, kind="approval", account_id=account_id
    )
    return {"sent": bool(report.sent)}


@router.post("/me/test-push", response_model=TestPushResponse)
async def send_test_push_notification(
    request_in: TestPushRequest,
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict:
    """Send a clearly-labelled TEST notification to the caller's devices.

    Admin-only diagnostic. Exercises the real APNs/FCM/proxy delivery path and
    returns the provider's verbatim result per device, so an otherwise silent
    push failure becomes visible.

    The test is fully isolated from governance: no ApprovalRequest row is
    created, so nothing waits on it, it appears in no approval list, and
    approving or declining it changes no state.

    Args:
        request_in: Which kind of test to send ('approval' or 'question').

    Returns:
        Per-device send results.

    Raises:
        HTTPException: 403 if the caller is not an admin, 404 if no devices are
            registered, 429 if the rate limit is exceeded.
    """
    from preloop.services.push_notifications.test_send import send_test_push

    if not current_user.is_superuser:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )

    await _enforce_test_push_rate_limit(str(current_user.id))

    prefs = notification_preferences.get_by_user(db, current_user.id)
    devices = list(prefs.mobile_device_tokens or []) if prefs else []

    if request_in.platform:
        devices = [d for d in devices if d.get("platform") == request_in.platform]

    if not devices:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No registered devices to send a test notification to",
        )

    logger.info(
        "Admin test push (%s) requested by user %s for %d device(s)",
        request_in.kind,
        current_user.id,
        len(devices),
    )

    report = await send_test_push(
        devices=devices,
        kind=request_in.kind,
        account_id=str(current_user.account_id),
    )
    return report.as_dict()


@router.get("/me/qr-code", response_model=QRCodeResponse)
def get_registration_qr_code(
    db: Session = Depends(get_db_session),
    current_user: models.User = Depends(get_current_active_user),
) -> dict:
    """Generate a QR code for mobile device registration.

    Returns:
        QR code data with registration token.
    """
    if vars(current_user).get("_auth_api_key") is not None:
        raise HTTPException(403, "Sign in to pair a mobile device")
    api_url = os.getenv("PRELOOP_URL", "http://localhost:8000")

    qr_data = generate_registration_token(
        db=db,
        user_id=current_user.id,
        api_url=api_url,
        expiry_minutes=15,
        grants_decision_scope=True,
    )

    return qr_data


@router.post("/register-via-token", response_model=MobileDeviceRegistrationResponse)
async def register_device_via_token(
    token: str,
    device_in: MobileDeviceRegistration,
    db: Session = Depends(get_db_session),
) -> dict:
    """Register a mobile device using a QR code token and create an API key.

    This endpoint is called by the mobile app after scanning the QR code.
    It registers the device for push notifications AND creates an API key
    for the mobile app to authenticate API requests.

    Args:
        token: Registration token from QR code.
        device_in: Device registration data.

    Returns:
        Updated notification preferences with API key.

    Raises:
        HTTPException: If token is invalid or expired.
    """
    import secrets
    import string
    from datetime import timedelta
    from preloop.models.crud import crud_user

    # Validate token
    registration = crud_registration_token.validate_and_consume(db, token=token)

    if registration is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired registration token",
        )

    # Get user
    user_id = registration.user_id
    user = crud_user.get(db, id=user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    # Check if this is the first device being registered
    existing_prefs = notification_preferences.get_by_user(db, user_id)
    is_first_device = (
        not existing_prefs
        or not existing_prefs.mobile_device_tokens
        or len(existing_prefs.mobile_device_tokens) == 0
    )

    # Validate the push token, but never fail pairing over it: pairing also
    # issues the API key the app needs to function at all. A bad token is
    # skipped (not stored) so it cannot poison every future send, and the
    # caller is told push was not enabled. A missing token (fresh install
    # without notification permission yet) is the same: pair without push.
    push_registered: bool
    push_error: Optional[str]
    if device_in.token is None:
        push_registered = False
        push_error = (
            "No push token supplied; pairing succeeded without push notifications"
        )
    else:
        push_registered, push_error = validate_device_token(
            device_in.platform, device_in.token
        )

    if push_registered and device_in.token is not None:
        prefs = notification_preferences.add_device_token(
            db,
            user_id,
            device_in.platform,
            device_in.token,
            apns_environment=device_in.apns_environment,
        )
        # Enable push notifications by default when adding the first device
        if is_first_device and not prefs.enable_mobile_push:
            prefs.enable_mobile_push = True
            db.flush()
    else:
        logger.warning(
            "QR pairing completed without push: user_id=%s platform=%s",
            user_id,
            device_in.platform,
        )
        prefs = notification_preferences.get_or_create(db, user_id)

    # Generate API key for mobile app
    alphabet = string.ascii_letters + string.digits
    api_key_value = "".join(secrets.choice(alphabet) for _ in range(40))

    # Create device name with timestamp to avoid conflicts
    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    base_name = device_in.device_name or f"{device_in.platform.title()} Device"
    device_name = f"{base_name} ({timestamp})"

    # Set expiration to 1 year
    expires_at = datetime.now(UTC) + timedelta(days=365)

    # Create API key with device_token reference for later cleanup
    # Store the device token in scopes metadata so we can delete this key
    # when the device is unregistered
    scopes: list[str | dict[str, str | None]] = [{"device_token": device_in.token}]
    if registration.grants_decision_scope:
        scopes.insert(0, DECISION_SCOPE)
    new_api_key, api_key_value = crud_api_key.issue(
        db,
        key_value=api_key_value,
        obj_in={
            "name": device_name,
            # A None device_token marks a pairing key with no push token yet;
            # register-device fills it in so unregistering revokes the key.
            "scopes": scopes,
            "account_id": user.account_id,
            "user_id": user_id,
            "expires_at": expires_at,
        },
    )
    db.refresh(prefs)

    # Send WebSocket notification to user about device registration
    from preloop.services.websocket_manager import manager

    await manager.broadcast_json(
        {
            "type": "device_registered",
            "user_id": str(user_id),
            "account_id": str(user.account_id),
            "platform": device_in.platform,
            "device_name": device_name,
            "registered_at": prefs.mobile_device_tokens[-1]["registered_at"]
            if prefs.mobile_device_tokens
            else None,
        },
        account_id=str(user.account_id),
    )

    return {
        "preferences": prefs,
        "api_key": api_key_value,
        "api_key_id": new_api_key.id,
        "api_key_expires_at": new_api_key.expires_at,
        "push_registered": push_registered,
        "push_error": push_error,
    }


@router.get("/register-device", response_class=HTMLResponse, include_in_schema=False)
def register_device_landing_page(
    request: Request, token: str, db: Session = Depends(get_db_session)
) -> str:
    """Landing page for device registration deep link.

    This endpoint serves as the universal link target for QR code scanning.
    It will:
    1. Attempt to open the Preloop.AI app if installed (via custom URL scheme)
    2. If app doesn't open within 2 seconds, redirect to appropriate app store

    Args:
        request: FastAPI request object (for user agent detection).
        token: Registration token from QR code.

    Returns:
        HTML page with app launch logic and store fallbacks.

    Note:
        For this to work as a universal link:
        - iOS: Configure Apple App Site Association (AASA) file at /.well-known/apple-app-site-association
        - Android: Configure Digital Asset Links at /.well-known/assetlinks.json
    """
    # Get environment variables for app store URLs
    app_store_url = os.getenv(
        "IOS_APP_STORE_URL", "https://apps.apple.com/app/preloop/id6757803021"
    )
    play_store_url = os.getenv(
        "ANDROID_PLAY_STORE_URL",
        "https://play.google.com/store/apps/details?id=ai.spacecode.preloop&pli=1",
    )

    # Get user agent to determine device type
    user_agent = request.headers.get("user-agent", "").lower()
    is_ios = "iphone" in user_agent or "ipad" in user_agent
    is_android = "android" in user_agent

    # Check if token is valid (just for messaging - don't consume it yet)
    # The app will consume it when it registers
    is_valid_token = check_token_validity(db, token)

    if not is_valid_token:
        # Token expired or invalid
        return """
        <!DOCTYPE html>
        <html lang="en">
        <head>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <title>Registration Link Expired - Preloop.AI</title>
            <style>
                body {
                    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, Cantarell, sans-serif;
                    display: flex;
                    justify-content: center;
                    align-items: center;
                    min-height: 100vh;
                    margin: 0;
                    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                    padding: 20px;
                }
                .container {
                    background: white;
                    padding: 40px;
                    border-radius: 12px;
                    box-shadow: 0 10px 40px rgba(0, 0, 0, 0.2);
                    max-width: 400px;
                    text-align: center;
                }
                h1 {
                    color: #333;
                    margin-bottom: 16px;
                    font-size: 24px;
                }
                p {
                    color: #666;
                    line-height: 1.6;
                    margin-bottom: 24px;
                }
                .error-icon {
                    font-size: 64px;
                    margin-bottom: 20px;
                }
            </style>
        </head>
        <body>
            <div class="container">
                <div class="error-icon">⏰</div>
                <h1>Registration Link Expired</h1>
                <p>This device registration link has expired or is invalid. Please generate a new QR code from your Preloop.AI settings.</p>
            </div>
        </body>
        </html>
        """

    # Valid token - serve the deep link page.
    #
    # The deep link below carries the token in its query string, which can
    # surface in OS diagnostic logs on some platforms. Accepted deliberately:
    # the token is single-use (validate_and_consume burns it on the first
    # registration) and expires after 15 minutes, so a logged copy is dead
    # the moment pairing completes — and the shipped mobile apps parse
    # exactly this URL shape, so changing the format breaks pairing for
    # every installed version.
    escaped_app_store_url = html_module.escape(app_store_url, quote=True)
    escaped_play_store_url = html_module.escape(play_store_url, quote=True)
    # Escape before HTML embedding so XSS scanners see a recognized sanitizer.
    escaped_token = html_module.escape(token, quote=True)
    return f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Opening Preloop.AI...</title>
        <style>
            body {{
                font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, Cantarell, sans-serif;
                display: flex;
                justify-content: center;
                align-items: center;
                min-height: 100vh;
                margin: 0;
                background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                padding: 20px;
            }}
            .container {{
                background: white;
                padding: 40px;
                border-radius: 12px;
                box-shadow: 0 10px 40px rgba(0, 0, 0, 0.2);
                max-width: 400px;
                text-align: center;
            }}
            h1 {{
                color: #333;
                margin-bottom: 16px;
                font-size: 24px;
            }}
            p {{
                color: #666;
                line-height: 1.6;
                margin-bottom: 24px;
            }}
            .spinner {{
                border: 4px solid #f3f3f3;
                border-top: 4px solid #667eea;
                border-radius: 50%;
                width: 50px;
                height: 50px;
                animation: spin 1s linear infinite;
                margin: 20px auto;
            }}
            @keyframes spin {{
                0% {{ transform: rotate(0deg); }}
                100% {{ transform: rotate(360deg); }}
            }}
            .store-links {{
                display: flex;
                flex-direction: column;
                gap: 12px;
                margin-top: 24px;
            }}
            .store-button {{
                display: inline-flex;
                align-items: center;
                justify-content: center;
                gap: 8px;
                padding: 12px 24px;
                background: #000;
                color: white;
                text-decoration: none;
                border-radius: 8px;
                font-weight: 500;
                transition: background 0.2s;
            }}
            .store-button:hover {{
                background: #333;
            }}
            .hidden {{
                display: none;
            }}
        </style>
    </head>
    <body>
        <div class="container">
            <div id="loading">
                <div class="spinner"></div>
                <h1>Opening Preloop.AI...</h1>
                <p>If the app doesn't open automatically, use the buttons below to download it.</p>
            </div>

            <div id="fallback" class="hidden">
                <h1>Get Preloop.AI</h1>
                <p>Install the Preloop.AI app to complete device registration.</p>
                <div class="store-links">
                    <a href="{escaped_app_store_url}" class="store-button" {'style="display: none;"' if not is_ios else ""}>
                        <span>📱</span>
                        Download on App Store
                    </a>
                    <a href="{escaped_play_store_url}" class="store-button" {'style="display: none;"' if not is_android else ""}>
                        <span>🤖</span>
                        Get it on Google Play
                    </a>
                </div>
            </div>
        </div>
        <div id="reg-cfg" data-token="{escaped_token}" hidden></div>

        <script>
            // Try to open the app with custom URL scheme
            const token = document.getElementById('reg-cfg').dataset.token || '';
            const appUrl = 'preloop://register?token=' + encodeURIComponent(token);

            // Attempt to open the app
            window.location.href = appUrl;

            // After 2 seconds, show the store download options
            // If the app opened successfully, the user won't see this
            setTimeout(() => {{
                document.getElementById('loading').classList.add('hidden');
                document.getElementById('fallback').classList.remove('hidden');
            }}, 2000);

            // Alternative approach: Use iframe for better detection (iOS)
            const iframe = document.createElement('iframe');
            iframe.style.display = 'none';
            iframe.src = appUrl;
            document.body.appendChild(iframe);
            setTimeout(() => {{
                document.body.removeChild(iframe);
            }}, 500);
        </script>
    </body>
    </html>
    """
