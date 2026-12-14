"""Network equivalent of the Slack fake in test_slack_interactivity.py.

Run only on the disposable worker network with the service alias slack.com.
Expose the control endpoint on loopback only.
"""

from typing import Any

from fastapi import FastAPI, Request

app = FastAPI()
messages: dict[str, list[dict[str, Any]]] = {}


@app.post("/api/{method}")
async def deliver(method: str, request: Request) -> dict[str, Any]:
    """Record actual cards and supply the provider's message timestamp."""
    body = await request.json()
    if method == "conversations.open":
        return {"ok": True, "channel": {"id": "DEXAMPLE"}}
    channel = body["channel"]
    rows = messages.setdefault(channel, [])
    ts = body.get("ts", f"1720000000.{len(rows) + 1:06}")
    if method == "chat.postMessage":
        rows.append({"ts": ts, "blocks": body.get("blocks", [])})
    return {"ok": True, "channel": channel, "ts": ts}


@app.get("/cards/{channel}")
async def cards(channel: str) -> list[dict[str, Any]]:
    """Read the real outbound blocks without the bot credential."""
    return messages.get(channel, [])
