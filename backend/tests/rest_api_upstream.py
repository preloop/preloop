"""A small HTTP API for tests of REST API services. It listens on loopback."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SECRET = "synthetic-test-key-123456"

SPEC: dict[str, Any] = {
    "openapi": "3.0.3",
    "info": {"title": "Example CRM", "version": "2026-01-01"},
    "servers": [{"url": "/"}],
    "security": [{"key": []}],
    "components": {
        "securitySchemes": {"key": {"type": "http", "scheme": "bearer"}},
        "schemas": {
            "Profile": {
                "type": "object",
                "required": ["id", "name"],
                "properties": {
                    "id": {"type": "string", "readOnly": True},
                    "name": {"type": "string"},
                    "manager": {"$ref": "#/components/schemas/Profile"},
                },
            }
        },
    },
    "paths": {
        "/v1/profiles": {
            "get": {
                "operationId": "listProfiles",
                "summary": "List profiles",
                "parameters": [
                    {"name": "page[size]", "in": "query", "schema": {"type": "integer"}}
                ],
            },
            "post": {
                "operationId": "createProfile",
                "summary": "Create a profile",
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/Profile"}
                        }
                    },
                },
            },
        },
        "/v1/profiles/{id}": {
            "parameters": [
                {
                    "name": "id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                }
            ],
            "get": {"operationId": "getProfile", "summary": "Read a profile"},
            "delete": {"operationId": "deleteProfile", "summary": "Delete a profile"},
        },
    },
}


@dataclass
class Answer:
    """What the API returns for one path."""

    status: int = 200
    body: bytes = b"{}"
    headers: dict[str, str] = field(
        default_factory=lambda: {"Content-Type": "application/json"}
    )
    #: Close the connection instead of answering.
    drop: bool = False


@dataclass
class Upstream:
    """A running API: what it received and what it answers."""

    url: str
    requests: list[dict[str, Any]] = field(default_factory=list)
    answers: dict[str, Answer] = field(default_factory=dict)
    spec: dict[str, Any] = field(default_factory=lambda: json.loads(json.dumps(SPEC)))

    @property
    def calls(self) -> list[dict[str, Any]]:
        """Requests other than reads of the OpenAPI document."""
        return [item for item in self.requests if item["path"] != "/openapi.json"]


@contextmanager
def running_upstream() -> Iterator[Upstream]:
    """Serve the API until the block ends."""

    class Handler(BaseHTTPRequestHandler):
        def _serve(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            upstream.requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": self.rfile.read(length),
                }
            )
            route = self.path.split("?", 1)[0]
            if route == "/openapi.json":
                answer = Answer(body=json.dumps(upstream.spec).encode())
            else:
                echo = json.dumps({"path": self.path, "ok": True}).encode()
                answer = upstream.answers.get(route, Answer(body=echo))
            if answer.drop:
                self.close_connection = True
                return
            self.send_response(answer.status)
            for name, value in answer.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(answer.body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(answer.body)

        do_GET = do_HEAD = do_POST = _serve  # noqa: N815
        do_PUT = do_PATCH = do_DELETE = _serve  # noqa: N815

        def log_message(self, *_: Any) -> None:
            """Keep test output quiet."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    upstream = Upstream(url=f"http://127.0.0.1:{server.server_port}")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield upstream
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
