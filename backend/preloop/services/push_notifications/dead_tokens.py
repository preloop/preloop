"""Recognise and remove push tokens that the push service reports as dead."""

import logging
import uuid
from typing import Iterable, Optional, Tuple

from sqlalchemy.exc import SQLAlchemyError

from preloop.models.crud import notification_preferences
from preloop.models.db.session import get_session_factory

logger = logging.getLogger(__name__)

#: Also what a token gets from the wrong APNs environment or app.
_REJECTED = frozenset({"BadDeviceToken", "DeviceTokenNotForTopic"})
_GONE = frozenset({"MissingDeviceToken", "Unregistered"})


def is_dead_apns_token(
    status_code: Optional[int],
    reason: Optional[str],
    apns_environment: Optional[str] = None,
) -> bool:
    """Whether APNs says that this token will never work again.

    Args:
        status_code: APNs HTTP status, or None when a proxy sent the push.
        reason: APNs error reason.
        apns_environment: Environment the app reported for the token. With it,
            a rejected token points at the server's environment or topic, not
            at a dead token, so it is kept.

    Returns:
        True when the stored token should be removed.
    """
    cleaned = (reason or "").strip()
    if cleaned in _REJECTED:
        return not apns_environment
    return status_code == 410 or cleaned in _GONE


def remove_dead_tokens(dead: Iterable[Tuple[uuid.UUID, str]]) -> None:
    """Remove dead tokens. Never raises: a later push meets them again.

    Uses its own session, because senders may hold locks or unsaved work in
    theirs, and commits per token so one failure does not keep the others.

    Args:
        dead: User id and token pairs.
    """
    pairs = list(dead)
    if not pairs:
        return
    try:
        with get_session_factory()() as db:
            for user_id, token in pairs:
                try:
                    notification_preferences.remove_device_token(db, user_id, token)
                    db.commit()
                except SQLAlchemyError:
                    db.rollback()
                    logger.warning("Dead push token was not removed")
    except SQLAlchemyError:
        logger.warning("Dead push tokens were not removed")
