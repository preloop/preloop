#!/usr/bin/env python3
"""Daily canary for the ask_user bridge ("Needs you").

Starts a real ``claude`` TUI in a pseudo-terminal with the built bridge
(``preloop mcp-bridge``, registered as ``preloop-ask``) next to the machine's
normal MCP set, makes the model ask one question, answers that question
through the Preloop API with a second credential while the terminal dialog is
open, and fails loudly unless:

* the bridge loads and its handshake negotiates protocol 2025-11-25,
* the dialog appears,
* the dialog closes with no keypress, and
* the tool result the model receives carries the remote answer.

The model traffic goes through the gateway the machine was onboarded with;
this script never calls a model provider itself. Telemetry is disabled for
every process it starts.

Not scheduled here, and never pointed at staging or production by this
repository: the operator chooses the instance.

Environment:
    PRELOOP_TEST_URL        Preloop instance base URL (https://...)
    PRELOOP_ANSWER_TOKEN    a second credential (user API key) that may decide
                            the canary user's questions
    PRELOOP_BIN             the built CLI (default: cli/build/preloop)
    CLAUDE_BIN              the claude executable (default: claude)
    CANARY_TIMEOUT          seconds to wait for each phase (default: 180)

Exit codes: 0 pass, 1 fail.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

PROTOCOL_VERSION = "2025-11-25"
SERVER_NAME = "preloop-ask"
REPO_ROOT = Path(__file__).resolve().parents[2]


def fail(message: str) -> None:
    """Print a loud failure and exit 1.

    Args:
        message: What went wrong.
    """
    print(f"\n*** ASK BRIDGE CANARY FAILED: {message} ***\n", flush=True)
    sys.exit(1)


# Variables a child process may inherit. The answering credential
# (PRELOOP_ANSWER_TOKEN) and the test URL stay in this process only: the
# agent under test must not be able to decide its own question.
CHILD_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "TMPDIR",
    "LANG",
    "CLAUDE_CONFIG_DIR",
    "ANTHROPIC_API_KEY",
    "PRELOOP_CONFIG",
    "PRELOOP_PROFILE",
)


def canary_env() -> Dict[str, str]:
    """Return the environment for every child process.

    Built from an allowlist so the answering credential never reaches the
    bridge or the agent under test.

    Returns:
        The allowlisted variables plus locale settings, telemetry disabled.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if key in CHILD_ENV_ALLOWLIST or key.startswith("LC_")
    }
    env["PRELOOP_DISABLE_TELEMETRY"] = "true"
    if "PRELOOP_ANSWER_TOKEN" in env or "PRELOOP_TEST_URL" in env:
        fail("the answering credential leaked into the child environment")
    return env


def check_handshake(preloop_bin: str) -> None:
    """Run initialize and tools/list against the bridge binary.

    Args:
        preloop_bin: Path to the built CLI.
    """
    lines = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2026-07-28",
                "capabilities": {"elicitation": {}},
                "clientInfo": {"name": "canary", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    stdin = "".join(json.dumps(line) + "\n" for line in lines)
    try:
        proc = subprocess.run(
            [preloop_bin, "mcp-bridge"],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=15,
            env=canary_env(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        fail(f"bridge did not start: {exc}")
    responses = {}
    for raw in proc.stdout.splitlines():
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            fail(f"bridge wrote a non-JSON line on stdout: {raw[:120]!r}")
        if "id" in msg:
            responses[msg["id"]] = msg
    version = responses.get(1, {}).get("result", {}).get("protocolVersion")
    if version != PROTOCOL_VERSION:
        fail(f"handshake negotiated {version!r}, want {PROTOCOL_VERSION}")
    tools = responses.get(2, {}).get("result", {}).get("tools", [])
    if not any(t.get("name") == "ask_user" for t in tools):
        fail("bridge does not list ask_user")
    print(f"handshake ok: protocol {version}, ask_user listed", flush=True)


def api(
    base_url: str, token: str, method: str, path: str, body: Optional[Any] = None
) -> Any:
    """Call the Preloop REST API with the answering credential.

    Args:
        base_url: Instance base URL.
        token: Bearer credential.
        method: HTTP method.
        path: Path under /api/v1.
        body: Optional JSON body.

    Returns:
        The decoded JSON response.
    """
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/v1{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as exc:
        fail(f"{method} {path} returned {exc.code}")
    return None


def find_question(base_url: str, token: str, nonce: str) -> Optional[str]:
    """Return the id of the pending question that carries the nonce.

    Args:
        base_url: Instance base URL.
        token: Answering credential.
        nonce: Marker the prompt put into the question.

    Returns:
        The approval request id, or None when it is not filed yet.
    """
    found = api(base_url, token, "GET", "/approval-requests?status=pending&limit=50")
    rows: List[Dict[str, Any]] = (
        found if isinstance(found, list) else (found or {}).get("items", [])
    )
    for row in rows:
        question = str((row.get("tool_args") or {}).get("question", ""))
        if nonce in question:
            return str(row["id"])
    return None


def main() -> None:
    """Run the canary."""
    import pexpect  # the rig's pty driver; imported late for a clear error

    base_url = os.environ.get("PRELOOP_TEST_URL", "").strip()
    token = os.environ.get("PRELOOP_ANSWER_TOKEN", "").strip()
    if not base_url or not token:
        fail("set PRELOOP_TEST_URL and PRELOOP_ANSWER_TOKEN")
    preloop_bin = os.environ.get(
        "PRELOOP_BIN", str(REPO_ROOT / "cli" / "build" / "preloop")
    )
    claude_bin = os.environ.get("CLAUDE_BIN", "claude")
    timeout = int(os.environ.get("CANARY_TIMEOUT", "180"))

    check_handshake(preloop_bin)

    work = Path(tempfile.mkdtemp(prefix="ask-bridge-canary-"))
    debug_log = work / "bridge.log"
    mcp_config = work / "mcp.json"
    mcp_config.write_text(
        json.dumps(
            {
                "mcpServers": {
                    SERVER_NAME: {
                        "type": "stdio",
                        "command": preloop_bin,
                        "args": ["mcp-bridge", "--debug-log", str(debug_log)],
                        "env": {"PRELOOP_DISABLE_TELEMETRY": "true"},
                    }
                }
            }
        )
    )
    nonce = f"canary-{secrets.token_hex(4)}"
    prompt = (
        f"Call the ask_user tool of the {SERVER_NAME} MCP server exactly once with "
        f'question "{nonce}: pick a colour" and options ["red", "blue"]. '
        "Then reply with one line: ANSWER=<the answer text you received>."
    )
    child = pexpect.spawn(
        claude_bin,
        ["--mcp-config", str(mcp_config), prompt],
        cwd=str(work),
        env=canary_env(),
        encoding="utf-8",
        dimensions=(50, 160),
        timeout=timeout,
    )
    try:
        try:
            child.expect(nonce, timeout=timeout)
        except pexpect.TIMEOUT:
            log = debug_log.read_text() if debug_log.exists() else ""
            if "initialize" not in log:
                fail("the bridge did not load in claude (no initialize in its log)")
            fail("the dialog never appeared")
        print("dialog open; answering through the API", flush=True)

        deadline = time.time() + timeout
        item_id = None
        while item_id is None and time.time() < deadline:
            item_id = find_question(base_url, token, nonce)
            if item_id is None:
                time.sleep(2)
        if item_id is None:
            fail("the question never reached Preloop")
        api(
            base_url,
            token,
            "POST",
            f"/approval-requests/{item_id}/decide",
            {"approved": True, "selected_option": "blue"},
        )

        # No keypress from here on: the dialog must close by itself.
        try:
            child.expect(r"ANSWER=\s*blue", timeout=timeout)
        except pexpect.TIMEOUT:
            fail("the dialog did not close by itself or the result lacks the answer")
        log = debug_log.read_text() if debug_log.exists() else ""
        if "send notifications/cancelled" not in log:
            fail("the bridge never withdrew the dialog")
        print("PASS: remote answer closed the dialog and reached the model", flush=True)
    finally:
        child.terminate(force=True)


if __name__ == "__main__":
    main()
