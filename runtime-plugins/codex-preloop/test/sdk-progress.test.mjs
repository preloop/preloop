// Headless turns (SDK / codex exec) stream session_progress like TUI turns.
import assert from "node:assert/strict";
import os from "node:os";
import { test } from "node:test";

import { PreloopCodexSidecar } from "../dist/index.js";
import { sdkProgressEvents } from "../dist/sdk-progress.js";
import { wrapThread } from "../dist/sessions.js";

const EVENTS = [
  { type: "thread.started", thread_id: "thread-h1" },
  { type: "turn.started" },
  { type: "item.started", item: { id: "cmd_1", type: "command_execution", command: "ls", status: "in_progress" } },
  { type: "item.completed", item: { id: "cmd_1", type: "command_execution", command: "ls", exit_code: 0, status: "completed" } },
  { type: "item.completed", item: { id: "msg_1", type: "agent_message", text: "two files" } },
  { type: "turn.completed", usage: { input_tokens: 3, cached_input_tokens: 0, output_tokens: 2 } },
];

function streamedFactory(events, hold) {
  return () => ({
    startThread() {
      let id = null;
      return wrapThread({
        get id() { return id; },
        async run() { throw new Error("headless turns must stream"); },
        async runStreamed(_input, { signal } = {}) {
          return {
            events: (async function* () {
              for (const event of events) {
                if (event.type === "thread.started") id = event.thread_id;
                yield event;
              }
              if (hold) {
                await new Promise((_resolve, reject) => signal.addEventListener("abort", () => {
                  const error = new Error("aborted");
                  error.name = "AbortError";
                  reject(error);
                }));
              }
            })(),
          };
        },
      });
    },
    resumeThread() { throw new Error("unexpected resume"); },
  });
}

function sidecar(factory) {
  const plugin = new PreloopCodexSidecar(undefined, factory);
  plugin.configure({
    enabled: true,
    protocol: "preloop.agent_control.v1",
    runtime: "codex",
    control_ws_url: "wss://example.preloop.ai/api/v1/agents/control/ws",
    bearer_token: "agt_secret",
    runtime_principal_id: "codex-1",
    workspace_root: os.tmpdir(),
    observer_enabled: false,
    codex_app_server_enabled: false,
  });
  const sent = [];
  plugin.sendEnvelope = (envelope) => { sent.push(envelope); };
  return { plugin, sent };
}

const progress = (sent) => sent.filter((e) => e.name === "session_progress").map((e) => e.payload);

test("a headless Talk turn emits ordered session_progress for the thread", async () => {
  const { plugin, sent } = sidecar(streamedFactory(EVENTS, false));
  const outcome = await plugin.dispatch({
    type: "command", name: "send_message", message_id: "cmd-1",
    payload: { text: "list files", start_new_session: true, session_mode: "new" },
  });
  assert.equal(outcome.reply_text, "two files");
  await new Promise((resolve) => setTimeout(resolve, 600));
  const events = progress(sent);
  assert.deepEqual(events.map((e) => e.kind),
    ["turn_started", "tool_start", "tool_end", "assistant_delta", "usage", "turn_completed"]);
  assert.ok(events.every((e) => e.session_source_id === "thread-h1" && e.runtime === "codex"));
  // The server scopes a Talk turn's progress by its command.
  assert.ok(events.every((e) => e.command_id === "cmd-1"));
  assert.deepEqual(events.map((e) => e.seq), [1, 2, 3, 4, 5, 6]);
  assert.equal(new Set(events.map((e) => e.turn_id)).size, 1);
  assert.equal(events[1].command, "ls");
  assert.equal(events[3].delta, "two files");
  assert.equal(events[5].status, "completed");
});

test("an interrupted headless turn reports turn_completed interrupted", async () => {
  const { plugin, sent } = sidecar(streamedFactory(EVENTS.slice(0, 3), true));
  const running = plugin.dispatch({
    type: "command", name: "send_message", message_id: "cmd-2",
    payload: { text: "long job", start_new_session: true, session_mode: "new" },
  });
  await new Promise((resolve) => setTimeout(resolve, 50));
  await plugin.dispatch({
    type: "command", name: "send_message", message_id: "cmd-3",
    payload: { interrupt: true, session_mode: "existing", target_session_id: "thread-h1" },
  });
  const outcome = await running;
  assert.equal(outcome.stopped, true);
  const last = progress(sent).at(-1);
  assert.equal(last.kind, "turn_completed");
  assert.equal(last.status, "interrupted");
});

test("file changes and MCP calls map to tool events", () => {
  const file = sdkProgressEvents({ type: "item.completed", item: { id: "p1", type: "file_change", status: "completed", changes: [{ path: "a.txt" }] } }, "t");
  assert.deepEqual(file.map((e) => e.kind), ["tool_start", "tool_end"]);
  assert.equal(file[0].command, "a.txt");
  const mcp = sdkProgressEvents({ type: "item.started", item: { id: "m1", type: "mcp_tool_call", server: "preloop", tool: "get_issue" } }, "t");
  assert.equal(mcp[0].tool_name, "preloop.get_issue");
  assert.deepEqual(sdkProgressEvents({ type: "turn.failed", error: { message: "x" } }, "t")[0].status, "failed");
});

test("headless assistant updates emit each suffix once and keep partial text on Stop", async () => {
  const { plugin, sent } = sidecar(streamedFactory([
    ...EVENTS.slice(0, 2),
    { type: "item.updated", item: { id: "msg_1", type: "agent_message", text: "partial" } },
    { type: "item.updated", item: { id: "msg_1", type: "agent_message", text: "partial answer" } },
  ], true));
  const running = plugin.dispatch({
    type: "command", name: "send_message", message_id: "stream",
    payload: { text: "a long job", start_new_session: true },
  });
  await new Promise((resolve) => setTimeout(resolve, 600));
  assert.equal(progress(sent).filter((e) => e.kind === "assistant_delta").map((e) => e.delta).join(""), "partial answer");
  await plugin.dispatch({
    type: "command", name: "send_message", message_id: "stop",
    payload: { interrupt: true, session_source_id: "thread-h1", metadata: { target_command_id: "stale" } },
  });
  assert.equal((await running).reply_text, "partial answer");
});
