"""Fake Preloop instance for the plugin hook tests.

Serves the recorded contract fixtures and records every request. Tests change
``routes`` to script outages, delays, 404s and policy changes.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from collections.abc import Callable
from typing import Any

FIXTURES = Path(__file__).parent / "fixtures" / "contract"


@dataclass
class Route:
    """One scripted response."""

    status: int = 200
    body: bytes = b""
    content_type: str = "application/json"
    delay_s: float = 0.0


@dataclass
class Recorded:
    """One request the fake server received."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass
class FakePreloop:
    """A threaded HTTP server with scripted routes."""

    routes: dict[str, Route] = field(default_factory=dict)
    #: Body-dependent answers ("METHOD /path" -> function of the request body);
    #: checked before ``routes``.
    responders: dict[str, Callable[[bytes], Route]] = field(default_factory=dict)
    requests: list[Recorded] = field(default_factory=list)
    server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        """Base URL of the running server."""
        assert self.server is not None
        host, port = self.server.server_address[:2]
        return f"http://127.0.0.1:{port}"

    def defaults(self) -> None:
        """Load the recorded fixtures as the default responses."""
        self.routes = {
            "POST /api/v1/claude-org/devices/claim": Route(
                body=(FIXTURES / "claim.json").read_bytes()
            ),
            "POST /api/v1/claude-org/devices/report": Route(
                body=(FIXTURES / "report.json").read_bytes()
            ),
            "GET /api/v1/claude-org/devices/decisions": Route(
                body=(FIXTURES / "decisions.tsv").read_bytes(),
                content_type="text/tab-separated-values",
            ),
            "POST /api/v1/claude-org/devices/status": Route(body=b"{}"),
            "GET /api/v1/claude-org/devices/cli-manifest": Route(status=404),
        }

    def set_json(self, key: str, payload: Any, status: int = 200) -> None:
        """Script a JSON response for ``key`` ("METHOD /path")."""
        self.routes[key] = Route(status=status, body=json.dumps(payload).encode())

    def calls(self, key: str) -> list[Recorded]:
        """Return the recorded requests for ``key``."""
        method, path = key.split(" ", 1)
        return [r for r in self.requests if r.method == method and r.path == path]

    def start(self, port: int = 0) -> None:
        """Start serving on loopback, on ``port`` or a free port when 0."""
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _serve(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                path = self.path.split("?", 1)[0]
                fake.requests.append(
                    Recorded(self.command, path, dict(self.headers.items()), body)
                )
                key = f"{self.command} {path}"
                responder = fake.responders.get(key)
                route = (
                    responder(body)
                    if responder
                    else fake.routes.get(key, Route(status=404))
                )
                if route.delay_s:
                    time.sleep(route.delay_s)
                self.send_response(route.status)
                self.send_header("Content-Type", route.content_type)
                self.send_header("Content-Length", str(len(route.body)))
                self.end_headers()
                self.wfile.write(route.body)

            do_GET = _serve  # noqa: N815
            do_POST = _serve  # noqa: N815

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        """Stop the server."""
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
