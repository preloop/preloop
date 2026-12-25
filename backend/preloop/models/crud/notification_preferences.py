"""CRUD operations for notification preferences."""

import uuid
from typing import Optional, List, Dict

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..models.notification_preferences import NotificationPreferences


def get_by_user(db: Session, user_id: uuid.UUID) -> Optional[NotificationPreferences]:
    """Get notification preferences by user ID.

    Args:
        db: Database session.
        user_id: User ID.

    Returns:
        NotificationPreferences if found, None otherwise.
    """
    return (
        db.query(NotificationPreferences)
        .filter(NotificationPreferences.user_id == user_id)
        .first()
    )


def create(
    db: Session,
    user_id: uuid.UUID,
    preferred_channel: str = "email",
    enable_email: bool = True,
    enable_mobile_push: bool = False,
    stagger_email: bool = True,
    mobile_device_tokens: Optional[List[Dict]] = None,
) -> NotificationPreferences:
    """Create notification preferences for a user.

    Args:
        db: Database session.
        user_id: User ID.
        preferred_channel: Preferred notification channel.
        enable_email: Whether email notifications are enabled.
        enable_mobile_push: Whether mobile push notifications are enabled.
        stagger_email: Whether to delay email when push is also enabled.
        mobile_device_tokens: List of mobile device tokens.

    Returns:
        Created NotificationPreferences.
    """
    prefs = NotificationPreferences(
        user_id=user_id,
        preferred_channel=preferred_channel,
        enable_email=enable_email,
        enable_mobile_push=enable_mobile_push,
        stagger_email=stagger_email,
        mobile_device_tokens=mobile_device_tokens or [],
    )
    db.add(prefs)
    db.flush()
    return prefs


def update(
    db: Session,
    prefs: NotificationPreferences,
    preferred_channel: Optional[str] = None,
    enable_email: Optional[bool] = None,
    enable_mobile_push: Optional[bool] = None,
    stagger_email: Optional[bool] = None,
    mobile_device_tokens: Optional[List[Dict]] = None,
    notify_when_needed: Optional[bool] = None,
    notify_talk_turn_finished: Optional[bool] = None,
    notify_worker_questions: Optional[bool] = None,
    notify_worker_failures: Optional[bool] = None,
    notify_flow_failures: Optional[bool] = None,
    notify_budgets: Optional[bool] = None,
    notify_reports: Optional[bool] = None,
    show_worker_text: Optional[bool] = None,
) -> NotificationPreferences:
    """Update notification preferences. None leaves a value unchanged.

    Args:
        db: Database session.
        prefs: Preferences to update.
        preferred_channel: Preferred notification channel.
        enable_email: Whether email notifications are enabled.
        enable_mobile_push: Whether mobile push notifications are enabled.
        stagger_email: Whether to delay email when push is also enabled.
        mobile_device_tokens: List of mobile device tokens.
        notify_when_needed: Whether to push when an agent needs the operator.
        notify_talk_turn_finished: Whether to push when a Talk turn finishes.
        notify_worker_questions: Whether to push a worker's question.
        notify_worker_failures: Whether to push a worker's failure.
        notify_flow_failures: Whether to push when a flow keeps failing.
        notify_budgets: Whether to push budget warnings and limits.
        notify_reports: Whether to push delivery reports.
        show_worker_text: Whether a push may show worker names and questions.

    Returns:
        Updated NotificationPreferences.
    """
    if preferred_channel is not None:
        prefs.preferred_channel = preferred_channel
    if enable_email is not None:
        prefs.enable_email = enable_email
    if enable_mobile_push is not None:
        prefs.enable_mobile_push = enable_mobile_push
    if stagger_email is not None:
        prefs.stagger_email = stagger_email
    if mobile_device_tokens is not None:
        prefs.mobile_device_tokens = mobile_device_tokens
    if notify_when_needed is not None:
        prefs.notify_when_needed = notify_when_needed
    if notify_talk_turn_finished is not None:
        prefs.notify_talk_turn_finished = notify_talk_turn_finished
    if notify_worker_questions is not None:
        prefs.notify_worker_questions = notify_worker_questions
    if notify_worker_failures is not None:
        prefs.notify_worker_failures = notify_worker_failures
    if notify_flow_failures is not None:
        prefs.notify_flow_failures = notify_flow_failures
    if notify_budgets is not None:
        prefs.notify_budgets = notify_budgets
    if notify_reports is not None:
        prefs.notify_reports = notify_reports
    if show_worker_text is not None:
        prefs.show_worker_text = show_worker_text

    db.flush()
    return prefs


def get_or_create(
    db: Session,
    user_id: uuid.UUID,
    preferred_channel: str = "email",
    enable_email: bool = True,
    enable_mobile_push: bool = False,
    stagger_email: bool = True,
) -> NotificationPreferences:
    """Get or create notification preferences for a user.

    Args:
        db: Database session.
        user_id: User ID.
        preferred_channel: Preferred notification channel (for creation).
        enable_email: Whether email is enabled (for creation).
        enable_mobile_push: Whether mobile push is enabled (for creation).
        stagger_email: Whether to delay email when push is also enabled.

    Returns:
        Existing or newly created NotificationPreferences.
    """
    prefs = get_by_user(db, user_id)
    if prefs:
        return prefs

    # Two first requests of one person can both get here. The second waits for
    # the first and then reads its row, instead of failing on the unique user.
    db.execute(
        insert(NotificationPreferences)
        .values(
            user_id=user_id,
            preferred_channel=preferred_channel,
            enable_email=enable_email,
            enable_mobile_push=enable_mobile_push,
            stagger_email=stagger_email,
            mobile_device_tokens=[],
        )
        .on_conflict_do_nothing(index_elements=["user_id"])
    )
    return (
        db.query(NotificationPreferences)
        .filter(NotificationPreferences.user_id == user_id)
        .one()
    )


def add_device_token(
    db: Session,
    user_id: uuid.UUID,
    platform: str,
    token: str,
    apns_environment: Optional[str] = None,
    replaces: Optional[str] = None,
) -> NotificationPreferences:
    """Add a mobile device token for a user.

    The row is locked until the caller commits: the tokens are one JSON list,
    so two devices registering at once would otherwise lose one of them.

    Args:
        db: Database session.
        user_id: User ID.
        platform: Device platform ('ios' or 'android').
        token: Device push notification token.
        apns_environment: iOS only: 'sandbox' or 'production', the APNs
            environment that issued the token. None if not reported.
        replaces: The token this same device used before, if known.

    Returns:
        Updated NotificationPreferences.
    """
    prefs = get_or_create(db, user_id)
    db.refresh(prefs, with_for_update=True)
    prefs.add_device_token(
        platform, token, apns_environment=apns_environment, replaces=replaces
    )
    db.flush()
    return prefs


def remove_device_token(
    db: Session,
    user_id: uuid.UUID,
    token: str,
) -> Optional[NotificationPreferences]:
    """Remove a mobile device token for a user.

    Args:
        db: Database session.
        user_id: User ID.
        token: Device push notification token to remove.

    Returns:
        Updated NotificationPreferences if found, None otherwise.
    """
    prefs = get_by_user(db, user_id)
    if not prefs:
        return None

    db.refresh(prefs, with_for_update=True)
    prefs.remove_device_token(token)
    db.flush()
    return prefs


def get_device_tokens(
    db: Session,
    user_id: uuid.UUID,
    platform: Optional[str] = None,
) -> List[str]:
    """Get all device tokens for a user.

    Args:
        db: Database session.
        user_id: User ID.
        platform: Optional platform filter ('ios' or 'android').

    Returns:
        List of device tokens.
    """
    prefs = get_by_user(db, user_id)
    if not prefs:
        return []

    return prefs.get_device_tokens(platform)
