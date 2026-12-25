"""Pydantic schemas for notification preferences."""

import uuid
from typing import Optional, List, Dict, Literal
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class NotificationPreferencesBase(BaseModel):
    """Base schema for notification preferences."""

    preferred_channel: str = Field(
        "email", description="Preferred notification channel: 'email' or 'mobile_push'"
    )
    enable_email: bool = Field(
        True, description="Whether email notifications are enabled"
    )
    enable_mobile_push: bool = Field(
        False, description="Whether mobile push notifications are enabled"
    )
    stagger_email: bool = Field(
        True,
        description=(
            "When approval push is available, delay approval email and personal chat until the "
            "request is still pending after one minute"
        ),
    )
    notify_when_needed: bool = Field(
        True,
        description="Push when the agent needs the operator (approvals, ask_user)",
    )
    notify_talk_turn_finished: bool = Field(
        True,
        description="Push when a turn sent from a remote Talk client finishes",
    )
    notify_worker_questions: bool = Field(
        True, description="Push when a supervised worker has a question"
    )
    notify_worker_failures: bool = Field(
        True, description="Push when a supervised worker fails or ends without a report"
    )
    notify_flow_failures: bool = Field(
        True, description="Push when a flow keeps failing"
    )
    notify_budgets: bool = Field(
        True, description="Push when a budget reaches a warning or its limit"
    )
    notify_reports: bool = Field(
        True, description="Push when a delivery report is ready"
    )
    show_worker_text: bool = Field(
        True, description="Show worker names and questions in the push text"
    )


class NotificationPreferencesUpdate(NotificationPreferencesBase):
    """Schema for updating notification preferences."""

    preferred_channel: Optional[str] = Field(
        None, description="Preferred notification channel"
    )
    enable_email: Optional[bool] = Field(None, description="Enable email notifications")
    enable_mobile_push: Optional[bool] = Field(
        None, description="Enable mobile push notifications"
    )
    stagger_email: Optional[bool] = Field(
        None,
        description=(
            "Delay approval email and personal chat when push is available and the request "
            "is still pending"
        ),
    )
    notify_when_needed: Optional[bool] = Field(
        None,
        description="Push when the agent needs the operator (approvals, ask_user)",
    )
    notify_talk_turn_finished: Optional[bool] = Field(
        None,
        description="Push when a turn sent from a remote Talk client finishes",
    )
    notify_worker_questions: Optional[bool] = Field(
        None, description="Push when a supervised worker has a question"
    )
    notify_worker_failures: Optional[bool] = Field(
        None, description="Push when a supervised worker fails or ends without a report"
    )
    notify_flow_failures: Optional[bool] = Field(
        None, description="Push when a flow keeps failing"
    )
    notify_budgets: Optional[bool] = Field(
        None, description="Push when a budget reaches a warning or its limit"
    )
    notify_reports: Optional[bool] = Field(
        None, description="Push when a delivery report is ready"
    )
    show_worker_text: Optional[bool] = Field(
        None, description="Show worker names and questions in the push text"
    )


class NotificationPreferencesResponse(NotificationPreferencesBase):
    """Schema for notification preferences response."""

    id: uuid.UUID
    user_id: uuid.UUID
    mobile_device_tokens: Optional[List[Dict]] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class MobileDeviceRegistration(BaseModel):
    """Schema for registering a mobile device."""

    platform: str = Field(..., description="Device platform: 'ios' or 'android'")
    # A fresh app install may not have a push token yet (iOS only gets one
    # after the user grants notification permission). Missing, null and
    # blank tokens all normalise to None, meaning "no push token": QR pairing
    # still succeeds, but nothing is stored. A blank token must never be
    # stored: APNs accepts it at registration and then fails every send with
    # 400 MissingDeviceToken.
    token: Optional[str] = Field(
        None,
        description="Device push notification token. Omit, null or empty when "
        "the app has no push token yet.",
    )
    device_name: Optional[str] = Field(
        None, description="Optional device name for API key"
    )
    apns_environment: Optional[Literal["sandbox", "production"]] = Field(
        None,
        description=(
            "iOS only: APNs environment that issued the token. Xcode "
            "development builds get 'sandbox' tokens, App Store and TestFlight "
            "builds get 'production' tokens. 'development' is accepted as an "
            "alias for 'sandbox'. Omitted means the server default."
        ),
    )

    @field_validator("apns_environment", mode="before")
    @classmethod
    def normalize_apns_environment(cls, value: object) -> object:
        """Map the entitlement spelling 'development' to 'sandbox'."""
        if isinstance(value, str):
            cleaned = value.strip().lower()
            if not cleaned:
                return None
            return "sandbox" if cleaned == "development" else cleaned
        return value

    @field_validator("token")
    @classmethod
    def validate_token(cls, value: Optional[str]) -> Optional[str]:
        """Normalise blank/whitespace-only push tokens to None."""
        if value is None:
            return None
        token = value.strip()
        return token or None


class MobileDeviceTokenRegistration(MobileDeviceRegistration):
    """Schema for the authenticated push-only device registration.

    Unlike QR pairing, this endpoint exists only to store a push token, so a
    non-blank token is required.
    """

    token: str = Field(  # type: ignore[assignment]
        ..., min_length=1, description="Device push notification token"
    )

    @field_validator("token")
    @classmethod
    def validate_token(cls, value: Optional[str]) -> Optional[str]:
        """Reject blank/whitespace-only push tokens."""
        token = (value or "").strip()
        if not token:
            raise ValueError("Device push token must not be empty")
        return token


class TestPushRequest(BaseModel):
    """Schema for triggering an admin diagnostic test push."""

    kind: Literal["approval", "question"] = Field(
        "approval",
        description="'approval' for a test approval request, 'question' for a "
        "test ask_user question",
    )
    platform: Optional[Literal["ios", "android"]] = Field(
        None, description="Restrict the test to one platform; default is all devices"
    )


class TestPushDeviceResult(BaseModel):
    """Per-device outcome of a test push send."""

    platform: str = Field(..., description="Device platform")
    token: str = Field(..., description="Masked device token")
    transport: str = Field(..., description="Delivery path used: apns/fcm/proxy/none")
    success: bool = Field(..., description="Whether the provider accepted the send")
    error: Optional[str] = Field(None, description="Verbatim provider error")
    error_reason: Optional[str] = Field(
        None, description="Machine-readable reason code"
    )
    remediation: Optional[str] = Field(None, description="Operator-facing fix hint")
    project_id: Optional[str] = Field(
        None, description="Firebase project of the server credentials (FCM only)"
    )
    status_code: Optional[int] = Field(None, description="Provider HTTP status (APNs)")
    pruned: bool = Field(False, description="Whether the dead token was removed")


class TestPushResponse(BaseModel):
    """Schema for the result of an admin diagnostic test push."""

    kind: str = Field(..., description="Kind of test sent")
    request_id: str = Field(
        ..., description="Synthetic request id; intentionally not persisted"
    )
    sent: int = Field(..., description="Number of devices that accepted the send")
    failed: int = Field(..., description="Number of devices that failed")
    results: List[TestPushDeviceResult] = Field(
        default_factory=list, description="Per-device results"
    )


class QRCodeResponse(BaseModel):
    """Schema for QR code registration response."""

    token: str = Field(..., description="Registration token")
    qr_data: str = Field(..., description="QR code data (URL)")
    expires_at: str = Field(..., description="Token expiry timestamp")
    expires_in_seconds: int = Field(..., description="Seconds until expiry")


class MobileDeviceRegistrationResponse(BaseModel):
    """Schema for mobile device registration response with API key."""

    preferences: NotificationPreferencesResponse
    api_key: str = Field(..., description="API key for mobile app authentication")
    api_key_id: uuid.UUID = Field(..., description="API key ID")
    api_key_expires_at: Optional[datetime] = Field(
        None, description="API key expiration"
    )
    push_registered: bool = Field(
        True,
        description="Whether the supplied push token was accepted and stored. "
        "False means pairing succeeded but push is not enabled for this device.",
    )
    push_error: Optional[str] = Field(
        None, description="Why the push token was rejected, if it was"
    )
