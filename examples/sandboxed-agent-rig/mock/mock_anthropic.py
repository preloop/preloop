"""A stand-in for the Anthropic API, for the sandboxed agent rig.

It answers the Messages API well enough for the Preloop gateway probe and for
Claude Code itself (JSON and server-sent events), lists models, and rejects
any credential containing the word "stale" with the 401 a dead login gets.
It never talks to a real provider and holds no real credential.

A run can script one tool call in two ways. The header ``x-rig-tool`` (sent
by Claude Code from ``ANTHROPIC_CUSTOM_HEADERS``) holds ``{"name": ...,
"input": ...}``. The first turn that offers that tool answers with the call;
later turns answer in text and name every ``RIG-MARKER-...`` string the
request carried, so a transcript shows which definition bodies reached the
model. With no such header, a prompt containing ``RIG_TOOL_CALL`` gets one
Bash tool call, and the following turn echoes the tool result, so a real
Claude Code runs its PreToolUse hooks.

Run: python mock_anthropic.py --port 8080
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_LOCK = threading.Lock()
_REQUESTS: list[dict[str, Any]] = []

MODELS = [
    "claude-sonnet-4-5",
    "claude-opus-4-5",
    "claude-haiku-4-5",
]


def _credential_kind(headers: Any) -> tuple[str, str]:
    """Return (kind, value) of the credential on a request, never logged."""
    authorization = headers.get("Authorization") or ""
    if authorization.lower().startswith("bearer "):
        return "bearer", authorization[7:].strip()
    api_key = headers.get("x-api-key") or ""
    if api_key:
        return "api_key", api_key.strip()
    return "none", ""


TOOL_TRIGGER = "RIG_TOOL_CALL"
TOOL_COMMAND = "echo governed-tool-ran"


def _message(model: str, text: str) -> dict[str, Any]:
    return {
        "id": "msg_rig_0001",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 12, "output_tokens": 3},
    }


def _texts(content: Any) -> list[str]:
    """Text of a message's content, including tool results."""
    if isinstance(content, str):
        return [content]
    texts: list[str] = []
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            texts.append(str(block.get("text") or ""))
        elif block.get("type") == "tool_result":
            texts.extend(_texts(block.get("content")))
    return texts


def _reply(model: str, body: dict[str, Any]) -> dict[str, Any]:
    """ACK, or one Bash tool call when the prompt asks for it.

    A prompt containing RIG_TOOL_CALL gets a Bash tool_use, so a real Claude
    Code runs its PreToolUse hooks; the next turn echoes the tool result (or
    the refusal Claude Code returned instead) as text.
    """
    messages = body.get("messages") or []
    last = messages[-1] if messages and isinstance(messages[-1], dict) else {}
    content = last.get("content")
    if isinstance(content, list) and any(
        isinstance(block, dict) and block.get("type") == "tool_result"
        for block in content
    ):
        result = " ".join(_texts(content)).strip().splitlines() or [""]
        return _message(model, "TOOL_RESULT: " + result[0][:300])
    if any(TOOL_TRIGGER in text for text in _texts(content)):
        message = _message(model, "")
        message["content"] = [
            {
                "type": "tool_use",
                "id": "toolu_rig_0001",
                "name": "Bash",
                "input": {"command": TOOL_COMMAND, "description": "Rig tool call"},
            }
        ]
        message["stop_reason"] = "tool_use"
        return message
    return _message(model, "ACK")


def _stream_chunks(message: dict[str, Any]) -> list[bytes]:
    """The server-sent events for one complete message."""
    start = dict(message, content=[], stop_reason=None)
    start["usage"] = {"input_tokens": 12, "output_tokens": 0}
    chunks = [_sse("message_start", {"type": "message_start", "message": start})]
    for index, block in enumerate(message["content"]):
        if block["type"] == "tool_use":
            opening = dict(block, input={})
            delta = {
                "type": "input_json_delta",
                "partial_json": json.dumps(block["input"]),
            }
        else:
            opening = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": block["text"]}
        chunks += [
            _sse(
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": index,
                    "content_block": opening,
                },
            ),
            _sse(
                "content_block_delta",
                {"type": "content_block_delta", "index": index, "delta": delta},
            ),
            _sse("content_block_stop", {"type": "content_block_stop", "index": index}),
        ]
    chunks += [
        _sse(
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None},
                "usage": {"output_tokens": 3},
            },
        ),
        _sse("message_stop", {"type": "message_stop"}),
    ]
    return chunks


_MARKER = re.compile(rb"RIG-MARKER-[A-Z0-9-]+")


def _scripted_tool(headers: Any, body: dict[str, Any]) -> dict[str, Any] | None:
    """Return the scripted tool call for a first turn that offers the tool."""
    raw = headers.get("x-rig-tool") or ""
    if not raw:
        return None
    try:
        tool = json.loads(raw)
    except json.JSONDecodeError:
        return None
    offered = {t.get("name") for t in body.get("tools") or []}
    answered = any(
        isinstance(m.get("content"), list)
        and any(b.get("type") == "tool_result" for b in m["content"])
        for m in body.get("messages") or []
    )
    if answered or tool.get("name") not in offered:
        return None
    return {
        "type": "tool_use",
        "id": "toolu_rig_0001",
        "name": tool["name"],
        "input": tool.get("input") or {},
    }


def _reply_text(raw: bytes, scripted: bool) -> str:
    """ACK, plus the markers the request carried when a run asks for them."""
    seen = sorted({m.decode() for m in _MARKER.findall(raw)})
    if not scripted and not seen:
        return "ACK"
    return "ACK seen=" + (",".join(seen) or "none")


def _sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


class Handler(BaseHTTPRequestHandler):
    """Request handler for the mock."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *_args: Any) -> None:
        """Silence the default access log; requests are kept in memory."""

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("request-id", "req_rig_0001")
        self.end_headers()
        self.wfile.write(payload)

    def _record(self, kind: str, stale: bool, model: str | None) -> None:
        with _LOCK:
            _REQUESTS.append(
                {
                    "method": self.command,
                    "path": self.path.split("?")[0],
                    "credential": kind,
                    "rejected": stale,
                    "model": model,
                }
            )

    def _reject_if_stale(self, model: str | None = None) -> bool:
        kind, value = _credential_kind(self.headers)
        stale = "stale" in value
        self._record(kind, stale, model)
        if kind == "none":
            self._send_json(
                401,
                {
                    "type": "error",
                    "error": {
                        "type": "authentication_error",
                        "message": "missing credential",
                    },
                },
            )
            return True
        if stale:
            self._send_json(
                401,
                {
                    "type": "error",
                    "error": {
                        "type": "authentication_error",
                        "message": "OAuth token has been revoked. "
                        "Please obtain a new token.",
                    },
                },
            )
            return True
        return False

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        """Serve health, the request log and the model list."""
        path = self.path.split("?")[0].rstrip("/")
        if path == "/health":
            self._send_json(200, {"status": "ok"})
            return
        if path == "/_rig/requests":
            with _LOCK:
                self._send_json(200, {"requests": list(_REQUESTS)})
            return
        if path == "/v1/models":
            if self._reject_if_stale():
                return
            self._send_json(
                200,
                {
                    "data": [
                        {"id": model, "type": "model", "display_name": model}
                        for model in MODELS
                    ],
                    "has_more": False,
                },
            )
            return
        self._send_json(404, {"type": "error", "error": {"type": "not_found_error"}})

    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        """Serve the Messages API."""
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}
        path = self.path.split("?")[0].rstrip("/")
        if path == "/_rig/reset":
            with _LOCK:
                _REQUESTS.clear()
            self._send_json(200, {"status": "reset"})
            return
        if self._reject_if_stale(body.get("model")):
            return
        if path == "/v1/messages/count_tokens":
            self._send_json(200, {"input_tokens": 12})
            return
        if path != "/v1/messages":
            self._send_json(
                404, {"type": "error", "error": {"type": "not_found_error"}}
            )
            return
        model = str(body.get("model") or MODELS[0])
        if self.headers.get("x-rig-tool"):
            tool = _scripted_tool(self.headers, body)
            text = _reply_text(raw, True)
            message = _message(model, text)
            if tool is not None:
                message["content"] = [tool]
                message["stop_reason"] = "tool_use"
        else:
            message = _reply(model, body)
        if not body.get("stream"):
            self._send_json(200, message)
            return
        chunks = _stream_chunks(message)
        payload = b"".join(chunks)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("request-id", "req_rig_0001")
        self.end_headers()
        self.wfile.write(payload)


def main() -> None:
    """Start the mock server."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
