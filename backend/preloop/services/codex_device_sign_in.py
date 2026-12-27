"""Sign a stored Codex login in again with OpenAI's device code.

This is the flow behind ``codex login --device-auth``: OpenAI hands out a short
code, a person enters it on OpenAI's own page, and the client that asked for
the code collects the login. Preloop asks with the client id of Codex, which
its stored Codex logins already belong to. Nobody types a password here.

The state between the two steps is an encrypted handle held by the browser or
CLI, so any replica can answer the next question.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from typing import Any
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request
from uuid import UUID

from preloop.services.secret_service import (
    OPENAI_CODEX_CLIENT_ID,
    OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE,
    get_secret_service,
)
from preloop.utils.encryption import decrypt_value, encrypt_value

logger = logging.getLogger(__name__)

OPENAI_AUTH_ISSUER = "https://auth.openai.com"
#: OpenAI's own limit for one code.
CODE_LIFETIME = timedelta(minutes=15)
TIMEOUT_SECONDS = 15


class DeviceSignInError(ValueError):
    """The sign-in cannot continue; the message is safe to show."""


@dataclass(frozen=True)
class DeviceSignIn:
    """One code for a person, and the handle that asks about it."""

    verification_url: str
    user_code: str
    interval: int
    expires_at: datetime
    handle: str


def _post(path: str, body: bytes, content_type: str) -> tuple[int, dict[str, Any]]:
    """Post to OpenAI's sign-in service without ever logging a body."""
    request = urllib_request.Request(
        f"{OPENAI_AUTH_ISSUER}{path}",
        data=body,
        headers={"Content-Type": content_type, "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib_request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            answer = json.loads(response.read().decode("utf-8"))
            return response.status, answer if isinstance(answer, dict) else {}
    except urllib_error.HTTPError as exc:
        exc.close()
        return exc.code, {}
    except (OSError, HTTPException, ValueError) as exc:
        logger.warning("Codex device sign-in got no answer: %s", type(exc).__name__)
        raise DeviceSignInError("OpenAI did not answer. Try again.") from exc


def start(secret_id: UUID, user_id: UUID) -> DeviceSignIn:
    """Ask OpenAI for a code.

    Args:
        secret_id: The stored login to replace.
        user_id: Who signs in; only they can finish it.

    Returns:
        The code, where to enter it, and the handle.

    Raises:
        DeviceSignInError: OpenAI refused or did not answer.
    """
    status, answer = _post(
        "/api/accounts/deviceauth/usercode",
        json.dumps({"client_id": OPENAI_CODEX_CLIENT_ID}).encode(),
        "application/json",
    )
    if status == 404:
        raise DeviceSignInError(
            "OpenAI does not offer sign-in with a code here. "
            "Run `codex login` on the enrolled machine instead."
        )
    code = str(answer.get("user_code") or answer.get("usercode") or "")
    device = str(answer.get("device_auth_id") or "")
    if status >= 400 or not code or not device:
        raise DeviceSignInError(f"OpenAI refused to start a sign-in (HTTP {status}).")
    try:
        interval = max(int(answer.get("interval") or 5), 1)
    except (TypeError, ValueError):
        interval = 5
    expires_at = datetime.now(timezone.utc) + CODE_LIFETIME
    return DeviceSignIn(
        verification_url=f"{OPENAI_AUTH_ISSUER}/codex/device",
        user_code=code,
        interval=interval,
        expires_at=expires_at,
        handle=encrypt_value(
            json.dumps(
                {
                    "purpose": "codex_device_sign_in",
                    "secret": str(secret_id),
                    "user": str(user_id),
                    "device": device,
                    "code": code,
                    "expires": expires_at.isoformat(),
                }
            )
        ),
    )


def check(handle: str, secret_id: UUID, user_id: UUID) -> dict[str, Any] | None:
    """Collect the login once the person entered the code.

    Args:
        handle: The handle from :func:`start`.
        secret_id: The stored login the caller named.
        user_id: The caller.

    Returns:
        The new login in the shape Preloop stores, or None while OpenAI waits.

    Raises:
        DeviceSignInError: The handle is not theirs, the code expired, or
            OpenAI refused.
    """
    try:
        state = json.loads(decrypt_value(handle))
        expires = datetime.fromisoformat(state["expires"])
        valid = (
            state["purpose"] == "codex_device_sign_in"
            and state["secret"] == str(secret_id)
            and state["user"] == str(user_id)
        )
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise DeviceSignInError("This sign-in was started elsewhere. Start again.")
    if datetime.now(timezone.utc) >= expires:
        raise DeviceSignInError("The code expired. Start again.")
    status, grant = _post(
        "/api/accounts/deviceauth/token",
        json.dumps(
            {"device_auth_id": state["device"], "user_code": state["code"]}
        ).encode(),
        "application/json",
    )
    if status in {403, 404}:
        return None
    if status >= 400 or not grant.get("authorization_code"):
        raise DeviceSignInError(f"OpenAI refused the sign-in (HTTP {status}).")
    status, tokens = _post(
        "/oauth/token",
        urllib_parse.urlencode(
            {
                "grant_type": "authorization_code",
                "code": str(grant["authorization_code"]),
                "redirect_uri": f"{OPENAI_AUTH_ISSUER}/deviceauth/callback",
                "client_id": OPENAI_CODEX_CLIENT_ID,
                "code_verifier": str(grant.get("code_verifier") or ""),
            }
        ).encode(),
        "application/x-www-form-urlencoded",
    )
    login = get_secret_service().openai_codex_login(tokens) if status < 400 else None
    if login is None or not login["refresh"]:
        raise DeviceSignInError(f"OpenAI refused the sign-in (HTTP {status}).")
    return {"type": OPENAI_CODEX_OAUTH_CREDENTIAL_TYPE, **login}
