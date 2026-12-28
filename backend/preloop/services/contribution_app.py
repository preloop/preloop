"""The Preloop Contributions GitHub App and one person's one-time authorisation.

The app is public and has no secret. A person authorises it with GitHub's
device flow at the moment they publish: the console shows a short code, the
person enters it on GitHub. The access token that comes back is held in
memory for one publication and then dropped. The refresh token GitHub sends
with it is discarded on receipt. Neither is stored, logged or returned.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn

import httpx

from preloop.services.contribution_publisher import destination
from preloop.utils.encryption import encrypt_value, try_decrypt_value

SWITCH = "PRELOOP_AGENT_PUBLISH"
CLIENT_ID = "PRELOOP_CONTRIBUTIONS_CLIENT_ID"
APP_ID = "PRELOOP_CONTRIBUTIONS_APP_ID"
APP_SLUG = "PRELOOP_CONTRIBUTIONS_APP_SLUG"

# The public registration of Preloop Contributions. None of these is secret.
DEFAULT_CLIENT_ID = "Iv23liyw5jHnDSo9d9oz"
DEFAULT_APP_ID = 6427161
DEFAULT_APP_SLUG = "preloop-contributions"

DEVICE_URL = "https://github.com/login/device/code"
TOKEN_URL = "https://github.com/login/oauth/access_token"
VERIFY_URL = "https://github.com/login/device"
GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
# GitHub's own lifetime for a device code. A longer answer is not believed.
MAX_SECONDS = 900
TIMEOUT = httpx.Timeout(15.0)


@dataclass(frozen=True)
class App:
    """The contributions app as this installation knows it."""

    client_id: str
    app_id: int
    slug: str
    repository: str

    @property
    def install_url(self) -> str:
        """Where a person installs the app on their fork."""
        return f"https://github.com/apps/{self.slug}/installations/new"


class Grant:
    """A person's access token, for one publication and never for storage.

    It cannot be printed, copied or pickled. ``drop`` forgets the token.
    """

    __slots__ = ("_token", "client_id")

    def __init__(self, token: str, client_id: str) -> None:
        """Keep the token away from every representation of this object."""
        self._token = token
        self.client_id = client_id

    def __repr__(self) -> str:
        """Never show the token."""
        return "Grant(…)"

    __str__ = __repr__

    def __reduce__(self) -> NoReturn:
        """Refuse to be serialized."""
        raise TypeError("A grant is never stored.")

    def headers(self) -> dict[str, str]:
        """Authorise one request to GitHub's API.

        Raises:
            PermissionError: The grant was already dropped.
        """
        if not self._token:
            raise PermissionError("The authorisation was already used.")
        return {
            "Authorization": "Bearer " + self._token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "preloop-contributions",
        }

    def drop(self) -> None:
        """Forget the token. Called whatever the outcome."""
        self._token = ""


class DeniedError(PermissionError):
    """The person declined on GitHub, or the code was used up or expired."""


def enabled() -> bool:
    """Whether the operator let this installation publish for a person."""
    from preloop.services.builtin_conversation import instance_enabled

    return instance_enabled() and os.getenv(SWITCH, "").strip().lower() in {
        "true",
        "1",
        "on",
        "yes",
    }


def app() -> App | None:
    """Return the app this installation publishes with, or None when off."""
    return reader() if enabled() else None


def reader() -> App | None:
    """Return the configured app and destination, whatever the switch says.

    Reading the public state of what was already published needs no
    permission to publish more, so it goes on after publishing is turned off.
    A setting that does not look like GitHub's own values turns publishing
    off rather than sending a person's authorisation somewhere unexpected.
    """
    client_id = os.getenv(CLIENT_ID, "").strip() or DEFAULT_CLIENT_ID
    slug = os.getenv(APP_SLUG, "").strip() or DEFAULT_APP_SLUG
    number = os.getenv(APP_ID, "").strip() or str(DEFAULT_APP_ID)
    if (
        not re.fullmatch(r"Iv[A-Za-z0-9.]{8,40}", client_id)
        or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", slug)
        or not re.fullmatch(r"[1-9][0-9]{0,11}", number)
    ):
        return None
    return App(client_id, int(number), slug, destination())


def client() -> httpx.Client:
    """Open the connection every request to GitHub goes through."""
    return httpx.Client(timeout=TIMEOUT, follow_redirects=False)


def begin(known: App, http: httpx.Client, now: datetime) -> dict[str, Any]:
    """Ask GitHub for a code the person enters, and keep what polls for it.

    Args:
        known: The contributions app.
        http: The connection to GitHub.
        now: The time of the request.

    Returns:
        What the console shows (the code, where to enter it, until when) and,
        encrypted, the device code this server polls with.

    Raises:
        OSError: GitHub did not answer with a usable code.
    """
    try:
        response = http.post(
            DEVICE_URL,
            data={"client_id": known.client_id},
            headers={"Accept": "application/json"},
        )
        data = response.json() if response.status_code == 200 else {}
    except (httpx.HTTPError, ValueError) as exc:
        raise OSError("GitHub did not answer.") from exc
    device, code = data.get("device_code"), data.get("user_code")
    if (
        not isinstance(device, str)
        or not isinstance(code, str)
        or not re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", code)
    ):
        raise OSError("GitHub did not answer with a code.")
    seconds = data.get("expires_in")
    interval = data.get("interval")
    seconds = seconds if type(seconds) is int and 0 < seconds <= MAX_SECONDS else 600
    interval = interval if type(interval) is int and 1 <= interval <= 60 else 5
    return {
        "device": encrypt_value(device),
        "user_code": code,
        # Never an address GitHub's answer chose.
        "verification_uri": VERIFY_URL,
        "expires_at": (now + timedelta(seconds=seconds)).isoformat(),
        "interval": interval,
        "next_at": (now + timedelta(seconds=interval)).isoformat(),
    }


def pending(pending_grant: dict[str, Any], now: datetime) -> bool:
    """Whether a stored code can still be answered."""
    try:
        return datetime.fromisoformat(pending_grant["expires_at"]) > now
    except (KeyError, TypeError, ValueError):
        return False


def poll(
    known: App, pending_grant: dict[str, Any], http: httpx.Client, now: datetime
) -> Grant | None:
    """Ask GitHub once whether the person entered the code.

    The refresh token GitHub returns is never bound to a name here. Only the
    access token leaves this function, inside a ``Grant``.

    Args:
        known: The contributions app.
        pending_grant: What ``begin`` returned. Its poll time is advanced.
        http: The connection to GitHub.
        now: The time of the request.

    Returns:
        The grant, or None while GitHub is still waiting for the person.

    Raises:
        DeniedError: The person declined, or the code can no longer be used.
    """
    if not pending(pending_grant, now):
        raise DeniedError("expired")
    device = try_decrypt_value(str(pending_grant.get("device") or ""))
    if not device:
        raise DeniedError("expired")
    interval = int(pending_grant.get("interval") or 5)
    try:
        if datetime.fromisoformat(pending_grant["next_at"]) > now:
            return None
    except (KeyError, TypeError, ValueError):
        pass
    pending_grant["next_at"] = (now + timedelta(seconds=interval)).isoformat()
    try:
        response = http.post(
            TOKEN_URL,
            data={
                "client_id": known.client_id,
                "device_code": device,
                "grant_type": GRANT_TYPE,
            },
            headers={"Accept": "application/json"},
        )
        answer = _answer(response, known.client_id)
    except (httpx.HTTPError, ValueError):
        # GitHub may answer the next time. Nothing was received.
        return None
    if isinstance(answer, str):
        if answer == "slow_down":
            interval = min(60, interval + 5)
            pending_grant["interval"] = interval
            pending_grant["next_at"] = (now + timedelta(seconds=interval)).isoformat()
        if answer in {"authorization_pending", "slow_down"}:
            return None
        raise DeniedError("declined" if answer == "access_denied" else "expired")
    return answer


def _answer(response: httpx.Response, client_id: str) -> Grant | str:
    """Take the access token out of GitHub's answer and nothing else.

    The body also carries a refresh token. It is not read, kept or returned,
    and the body does not outlive this call.
    """
    body = response.json()
    if not isinstance(body, dict):
        return "authorization_pending"
    token = body.get("access_token")
    kind = str(body.get("token_type") or "").lower()
    error = body.get("error")
    del body
    if isinstance(token, str) and token and kind == "bearer":
        return Grant(token, client_id)
    return str(error or "authorization_pending")


def shown(pending_grant: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the part of a pending authorisation a person may see."""
    if not pending_grant or not pending(pending_grant, datetime.now(UTC)):
        return None
    return {
        "user_code": pending_grant["user_code"],
        "verification_uri": VERIFY_URL,
        "expires_at": pending_grant["expires_at"],
        "interval": pending_grant["interval"],
    }
