"""Harness-neutral hosted conversation transport and lifecycle.

This stdlib module is embedded next to each container driver. The capability
stays in the supervisor; same-UID process inspection is not an isolation boundary.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import time
import urllib.request
from collections.abc import Callable
from typing import Any


# A turn that waits for its first message, and the words that message replaces.
MESSAGE_SLOT = "{{conversation.message}}"

# How long each attempt at the control plane waits. It answers in milliseconds,
# so a first attempt that takes longer was most likely lost on the way, and a
# person's message would wait for it. The later ones allow for a slow server.
CONTROL_TIMEOUTS_SECONDS = (5.0, 30.0, 30.0)


def request(
    url: str,
    body: dict[str, Any] | None = None,
    token: str | None = None,
    timeout: float = 30,
) -> Any:
    """Exchange one bounded JSON request without exposing credentials in logs."""
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        data = response.read()
        return json.loads(data) if data else None


def child_environment() -> dict[str, str]:
    """Remove driver credentials from child environments, not same-UID /proc access."""
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("PRELOOP_CONVERSATION_")
    }


def control(body: dict[str, Any] | None = None) -> Any:
    """Retry snapshots safely; failure closes the runtime instead of losing input."""
    for attempt, wait in enumerate(CONTROL_TIMEOUTS_SECONDS, start=1):
        try:
            return request(
                os.environ["PRELOOP_CONVERSATION_URL"],
                body,
                os.environ["PRELOOP_CONVERSATION_TOKEN"],
                timeout=wait,
            )
        except (OSError, ValueError):
            if attempt == len(CONTROL_TIMEOUTS_SECONDS):
                raise
            time.sleep(1)
    raise RuntimeError("Conversation transport unavailable")


def drain(process: subprocess.Popen[str], lines: queue.Queue[str | None]) -> None:
    """Read CLI events without blocking lifecycle polling during a slow model call."""
    assert process.stdout is not None
    try:
        for line in process.stdout:
            lines.put(line)
    finally:
        lines.put(None)


class ConversationRuntime:
    """Drive admitted turns until the control plane requests a checkpoint/stop."""

    def __init__(self, transport: Callable[..., Any] = control) -> None:
        self.control = transport

    def run(self, prompt: str, submit: Callable[[str, int], None]) -> None:
        """Share lifecycle admission while each harness owns its native session.

        Turn 0 is a workspace started before the person sent anything. Its
        prompt still has the slot for their words, which arrive as turn 1.
        """
        if self.control()["stop"]:
            return
        turn = int(os.environ["PRELOOP_CONVERSATION_TURN"])
        if turn:
            submit(prompt, turn)
        while True:
            state = self.control()
            if state["stop"]:
                return
            if state.get("message") is not None and state["turn"] > turn:
                message = state["message"]
                if turn == 0:
                    message = prompt.replace(MESSAGE_SLOT, message)
                turn = state["turn"]
                submit(message, turn)
            else:
                time.sleep(0.5)
