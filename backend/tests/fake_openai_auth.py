"""A local OpenAI sign-in server whose refresh tokens work exactly once."""

from __future__ import annotations

import json
import socket
import threading
from base64 import urlsafe_b64encode
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

DAY_MS = 86_400_000
#: The lifetime OpenAI gives an access token of a ChatGPT login.
LIFETIME = timedelta(days=10)


def now_ms() -> int:
    """The real time in epoch milliseconds."""
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def access_token(
    issued_ms: int, *, account: str = "example-account", serial: int = 0
) -> str:
    """Build an unsigned access token with the claims Preloop reads."""

    def part(value: dict[str, Any]) -> str:
        return urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    claims = {
        "iat": issued_ms // 1000,
        "exp": issued_ms // 1000 + int(LIFETIME.total_seconds()),
        "jti": f"synthetic-{serial}",
        "https://api.openai.com/auth": {"chatgpt_account_id": account},
    }
    return f"{part({'alg': 'none'})}.{part(claims)}.synthetic"


class FakeOpenAIAuth:
    """Issue logins and refuse every refresh token that was used before.

    Attributes:
        clock_ms: Time used for new tokens, so a test can move it.
        lose_replies: How many successful renewals lose their reply.
        fail_with: Status answered instead of a renewal, without using a token.
        requests: Refresh tokens received, in order.
    """

    def __init__(self) -> None:
        self.clock_ms = now_ms()
        self.lose_replies = 0
        self.fail_with: int | None = None
        self.requests: list[str] = []
        self.device_approved = False
        self.device_account = "example-account"
        self.device_enabled = True
        self.url = ""
        self._live: set[str] = set()
        self._used: set[str] = set()
        self._serial = 0
        self._lock = threading.Lock()

    def login(self, account: str = "example-account") -> dict[str, Any]:
        """Sign in: a new access token and a new single-use refresh token."""
        self._serial += 1
        refresh = f"synthetic-refresh-{self._serial}"
        self._live.add(refresh)
        return {
            "access_token": access_token(
                self.clock_ms, account=account, serial=self._serial
            ),
            "refresh_token": refresh,
            "expires_in": int(LIFETIME.total_seconds()),
        }

    def bundle(self, account: str = "example-account") -> dict[str, Any]:
        """Sign in and return the login in the shape Preloop stores."""
        issued = self.login(account)
        return {
            "type": "oauth_openai_codex",
            "access": issued["access_token"],
            "refresh": issued["refresh_token"],
            "expires": self.clock_ms + int(LIFETIME.total_seconds() * 1000),
            "account_id": account,
        }

    def renew(self, refresh: str) -> tuple[int, dict[str, Any]]:
        """Use one refresh token, as either side of a shared login would."""
        with self._lock:
            self.requests.append(refresh)
            if self.fail_with is not None:
                return self.fail_with, {"error": {"code": "server_error"}}
            if refresh in self._used:
                return 401, {"error": {"code": "refresh_token_reused"}}
            if refresh not in self._live:
                return 401, {"error": {"code": "refresh_token_invalidated"}}
            self._live.discard(refresh)
            self._used.add(refresh)
            return 200, self.login()


def _handler(fake: FakeOpenAIAuth) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            """Keep request lines out of the test output."""

        def _reply(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            if self.path == "/oauth/token":
                form = {key: value[0] for key, value in parse_qs(raw).items()}
                if form.get("grant_type") == "authorization_code":
                    self._reply(200, fake.login(fake.device_account))
                    return
                status, body = fake.renew(form.get("refresh_token", ""))
                if status == 200 and fake.lose_replies:
                    fake.lose_replies -= 1
                    # The token is used up, but the caller never hears back.
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.close_connection = True
                    return
                self._reply(status, body)
            elif self.path == "/api/accounts/deviceauth/usercode":
                if not fake.device_enabled:
                    self._reply(404, {})
                    return
                self._reply(
                    200,
                    {
                        "device_auth_id": "synthetic-device-id",
                        "user_code": "ABCD-12345",
                        "interval": "5",
                    },
                )
            elif self.path == "/api/accounts/deviceauth/token":
                if not fake.device_approved:
                    self._reply(403, {})
                    return
                self._reply(
                    200,
                    {
                        "authorization_code": "synthetic-code",
                        "code_challenge": "synthetic-challenge",
                        "code_verifier": "synthetic-verifier",
                    },
                )
            else:
                self._reply(404, {})

    return Handler


@contextmanager
def fake_openai_auth() -> Iterator[FakeOpenAIAuth]:
    """Serve one fake on a free local port."""
    fake = FakeOpenAIAuth()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(fake))
    fake.url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
