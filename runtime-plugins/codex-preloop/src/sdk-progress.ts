// session_progress for headless turns the sidecar runs through the SDK
// (`codex exec --json`). The app-server path streams per-token deltas; exec
// reports item snapshots, which the session adapter turns into deltas. The events use the same shapes as app-server-client.ts so
// the server and the apps treat both paths alike.

import type { AppServerEvent } from "./app-server-client.js";
import type { CodexUsage } from "./sessions.js";

/** The subset of `@openai/codex-sdk` ThreadEvent read here. */
export type SdkThreadEvent = {
  type: string;
  thread_id?: string;
  usage?: CodexUsage | null;
  error?: { message?: string };
  item?: {
    id?: string;
    type: string;
    text?: string;
    command?: string;
    exit_code?: number | null;
    status?: string;
    server?: string;
    tool?: string;
    changes?: { path?: string }[];
  };
};

/** Map one SDK event of the turn `turnId` to zero or more progress events. */
export function sdkProgressEvents(event: SdkThreadEvent, turnId: string): AppServerEvent[] {
  const item = event.item;
  switch (event.type) {
    case "turn.started":
      return [{ kind: "turn_started", turn_id: turnId }];
    case "turn.completed": {
      const done: AppServerEvent = { kind: "turn_completed", turn_id: turnId, status: "completed", duration_ms: null };
      return event.usage ? [{ kind: "usage", turn_id: turnId, usage: event.usage }, done] : [done];
    }
    case "turn.failed":
      return [{ kind: "turn_completed", turn_id: turnId, status: "failed", duration_ms: null }];
  }
  if (!item) return [];
  const callId = item.id ?? "";
  if (event.type === "item.started") {
    if (item.type === "command_execution") {
      return [{ kind: "tool_start", turn_id: turnId, call_id: callId, tool_name: "shell", command: item.command ?? "" }];
    }
    if (item.type === "mcp_tool_call") {
      return [{ kind: "tool_start", turn_id: turnId, call_id: callId, tool_name: `${item.server ?? "mcp"}.${item.tool ?? "tool"}`, command: "" }];
    }
    return [];
  }
  if (item.type === "agent_message" && (event.type === "item.updated" || event.type === "item.completed")) {
    return item.text
      ? [{ kind: "assistant_delta", turn_id: turnId, item_id: callId, delta: item.text }]
      : [];
  }
  if (event.type !== "item.completed") return [];
  switch (item.type) {
    case "reasoning":
      return item.text ? [{ kind: "status_title", turn_id: turnId, delta: item.text }] : [];
    case "command_execution":
      return [{
        kind: "tool_end", turn_id: turnId, call_id: callId, tool_name: "shell",
        exit_code: item.exit_code ?? null, status: item.status ?? "completed", duration_ms: null,
      }];
    case "mcp_tool_call":
      return [{
        kind: "tool_end", turn_id: turnId, call_id: callId,
        tool_name: `${item.server ?? "mcp"}.${item.tool ?? "tool"}`,
        exit_code: null, status: item.status ?? "completed", duration_ms: null,
      }];
    case "file_change": {
      const paths = (item.changes ?? []).map((change) => change.path).filter(Boolean).join(", ");
      return [
        { kind: "tool_start", turn_id: turnId, call_id: callId, tool_name: "apply_patch", command: paths },
        { kind: "tool_end", turn_id: turnId, call_id: callId, tool_name: "apply_patch", exit_code: null, status: item.status ?? "completed", duration_ms: null },
      ];
    }
  }
  return [];
}
