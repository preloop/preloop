// Remote-control parity: capability ids, set_model/set_mode, queued prompts,
// waiting_input and attachments. Everything runs against a fake Agent SDK.
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";

process.env.PRELOOP_DISABLE_TELEMETRY = "true";

import { PreloopClaudeSidecar, CAPABILITY_IDS } from "../dist/index.js";
import { SessionManager } from "../dist/sessions.js";
import {
  MAX_ATTACHMENT_BYTES,
  prepareAttachments,
  sanitizeFilename,
} from "../dist/attachments.js";

const baseConfig = {
  enabled: true,
  protocol: "preloop.agent_control.v1",
  runtime: "claude_code",
  control_ws_url: "wss://preloop.example.invalid/api/v1/agents/control/ws",
  bearer_token: "agt_secret",
  runtime_principal_id: "claude-code-1",
  workspace_root: os.tmpdir(),
  observer_enabled: false,
};

/**
 * Fake SDK with manual turn completion: each prompt waits until the test
 * calls `state.finish()`, so a second prompt can arrive mid-turn.
 */
function gatedFactory(state) {
  return async ({ prompt, options }) => {
    state.options = options;
    const handle = {
      async interrupt() {},
      async setModel(model) {
        state.calls.push(["setModel", model]);
      },
      async setPermissionMode(mode) {
        state.calls.push(["setPermissionMode", mode]);
      },
      async *[Symbol.asyncIterator]() {
        yield { type: "system", subtype: "init", session_id: "s-1" };
        for await (const message of prompt) {
          state.prompts.push(message.message.content);
          if (state.toolUse) {
            yield {
              type: "assistant",
              message: { content: [state.toolUse] },
            };
          }
          await new Promise((resolve) => state.gates.push(resolve));
          yield {
            type: "result",
            subtype: "success",
            user_message_uuids: [message.uuid],
            result: "done",
          };
        }
      },
    };
    return handle;
  };
}

function makeState() {
  return {
    prompts: [],
    calls: [],
    gates: [],
    finish() {
      this.gates.shift()?.();
    },
  };
}

const tick = () => new Promise((resolve) => setTimeout(resolve, 10));
async function until(predicate) {
  for (let i = 0; i < 200 && !predicate(); i++) await tick();
  assert.ok(predicate(), "condition not reached");
}

test("capabilities advertise capability ids, models, modes and current model", () => {
  const sidecar = new PreloopClaudeSidecar(undefined, gatedFactory(makeState()));
  sidecar.configure(baseConfig);
  const payload = sidecar.capabilitiesPayload();
  assert.deepEqual(payload.capability_ids, [...CAPABILITY_IDS]);
  assert.ok(payload.capability_ids.includes("set_model"));
  assert.ok(!payload.capability_ids.includes("approval_scope_session"));
  assert.deepEqual(
    payload.models.map((item) => item.id),
    ["default", "opus", "sonnet", "haiku"],
  );
  assert.deepEqual(
    payload.modes.map((item) => item.id),
    ["default", "acceptEdits", "plan"],
  );
  assert.equal(payload.current_model, null);
  assert.equal(payload.capabilities.prompt_delivery, "streaming");
  assert.ok("session_mode" in payload);
});

test("a prompt during a turn is queued, not rejected, and dequeued in order", async () => {
  const state = makeState();
  const events = [];
  const manager = new SessionManager(baseConfig, gatedFactory(state), {
    log: () => {},
    onLiveProgress: (_id, event) => events.push(event),
  });
  const first = manager.completeTurn({ text: "one", commandId: "c-1" });
  await until(() => state.prompts.length === 1);
  const second = manager.completeTurn({
    text: "two",
    commandId: "c-2",
    targetSessionId: "s-1",
  });
  await until(() => events.some((event) => event.kind === "prompt_queued"));
  assert.deepEqual(
    events.find((event) => event.kind === "prompt_queued"),
    { kind: "prompt_queued", command_id: "c-2", position: 1 },
  );
  state.finish();
  assert.equal((await first).text, "done");
  assert.ok(
    events.some((event) => event.kind === "prompt_dequeued" && event.command_id === "c-2"),
  );
  await until(() => state.prompts.length === 2);
  state.finish();
  assert.equal((await second).text, "done");
  manager.stop();
});

test("set_model during a turn applies after it and emits model_changed", async () => {
  const state = makeState();
  const events = [];
  const manager = new SessionManager(baseConfig, gatedFactory(state), {
    log: () => {},
    onLiveProgress: (_id, event) => events.push(event),
  });
  const turn = manager.completeTurn({ text: "work" });
  await until(() => state.prompts.length === 1);
  const outcome = await manager.updateSettings("s-1", { model: "opus", mode: "plan" });
  assert.equal(outcome.status, "deferred");
  assert.deepEqual(state.calls, []);
  state.finish();
  await turn;
  await until(() => state.calls.length === 2);
  assert.deepEqual(state.calls, [
    ["setModel", "opus"],
    ["setPermissionMode", "plan"],
  ]);
  assert.ok(events.some((event) => event.kind === "model_changed" && event.model === "opus"));
  assert.ok(events.some((event) => event.kind === "mode_changed" && event.mode === "plan"));
  assert.equal(manager.currentModel, "opus");
  manager.stop();
});

test("settings stored before a session opens apply to its SDK options", async () => {
  const state = makeState();
  const manager = new SessionManager(baseConfig, gatedFactory(state), { log: () => {} });
  assert.equal((await manager.updateSettings(undefined, { model: "haiku", mode: "acceptEdits" })).status, "stored");
  const turn = manager.completeTurn({ text: "hi" });
  await until(() => state.prompts.length === 1);
  assert.equal(state.options.model, "haiku");
  assert.equal(state.options.permissionMode, "acceptEdits");
  state.finish();
  await turn;
  manager.stop();
});

test("set_mode dispatch validates the mode and acks idle sessions", async () => {
  const state = makeState();
  const sidecar = new PreloopClaudeSidecar(undefined, gatedFactory(state));
  sidecar.configure(baseConfig);
  await assert.rejects(
    sidecar.dispatch({
      type: "command",
      name: "set_mode",
      message_id: "m-x",
      payload: { mode: "bypassPermissions" },
    }),
    /unsupported mode/,
  );
  const result = await sidecar.dispatch({
    type: "command",
    name: "set_model",
    message_id: "m-1",
    payload: { model: "sonnet" },
  });
  assert.equal(result, "model:sonnet:stored");
  assert.equal(sidecar.capabilitiesPayload().current_model, "sonnet");
  assert.equal(sidecar.capabilitiesPayload().current_mode, null);
  await sidecar.dispatch({ type: "command", name: "set_mode", message_id: "m-2", payload: { mode: "plan" } });
  assert.equal(sidecar.capabilitiesPayload().current_mode, "plan");
  sidecar.stop();
});

test("AskUserQuestion and ExitPlanMode emit waiting_input", async () => {
  for (const [name, input, reason, text] of [
    ["AskUserQuestion", { questions: [{ question: "Which branch?" }] }, "question", "Which branch?"],
    ["ExitPlanMode", { plan: "1. Edit file" }, "plan_approval", "1. Edit file"],
  ]) {
    const state = makeState();
    state.toolUse = { type: "tool_use", id: "t-1", name, input };
    const events = [];
    const manager = new SessionManager(baseConfig, gatedFactory(state), {
      log: () => {},
      onLiveProgress: (_id, event) => events.push(event),
    });
    const turn = manager.completeTurn({ text: "go", commandId: "c-1" });
    await until(() => events.some((event) => event.kind === "waiting_input"));
    const waiting = events.find((event) => event.kind === "waiting_input");
    assert.equal(waiting.reason, reason);
    assert.equal(waiting.text, text);
    state.finish();
    await turn;
    manager.stop();
  }
});

function fakeFetch(files, seen = []) {
  return async (url, init) => {
    seen.push({ url, init });
    const body = files[url];
    if (!body) return { ok: false, status: 404, arrayBuffer: async () => new ArrayBuffer(0) };
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      arrayBuffer: async () => Uint8Array.from(body).buffer,
    };
  };
}

test("attachments: images become blocks, files are written to the workspace", async () => {
  const workspace = fs.mkdtempSync(path.join(os.tmpdir(), "att-"));
  const seen = [];
  const prepared = await prepareAttachments(
    [
      { attachment_id: "a1", filename: "shot.png", content_type: "image/png", url: "/api/v1/agents/ag1/control/attachments/a1/content" },
      { attachment_id: "a2", filename: "../../notes.txt", content_type: "text/plain", url: "https://preloop.example.invalid/api/v1/agents/ag1/control/attachments/a2/content" },
    ],
    {
      controlWsUrl: baseConfig.control_ws_url,
      bearerToken: "agt_secret",
      workspace,
      fetch: fakeFetch(
        {
          "https://preloop.example.invalid/api/v1/agents/ag1/control/attachments/a1/content": Buffer.from("png"),
          "https://preloop.example.invalid/api/v1/agents/ag1/control/attachments/a2/content": Buffer.from("hello"),
        },
        seen,
      ),
    },
  );
  assert.equal(seen[0].init.headers.Authorization, "Bearer agt_secret");
  assert.deepEqual(prepared.images, [
    { type: "image", source: { type: "base64", media_type: "image/png", data: Buffer.from("png").toString("base64") } },
  ]);
  assert.equal(prepared.files.length, 1);
  assert.equal(prepared.files[0], path.join(workspace, ".preloop", "attachments", "a2-notes.txt"));
  assert.equal(fs.readFileSync(prepared.files[0], "utf8"), "hello");
});

test("attachments: limits and foreign hosts are refused", async () => {
  const options = { controlWsUrl: baseConfig.control_ws_url, bearerToken: "t", workspace: os.tmpdir(), fetch: fakeFetch({}) };
  await assert.rejects(prepareAttachments(Array(6).fill({ url: "/x" }), options), /too many/);
  await assert.rejects(
    prepareAttachments([{ url: "/x", size: MAX_ATTACHMENT_BYTES + 1 }], options),
    /exceeds/,
  );
  await assert.rejects(
    prepareAttachments([{ url: "https://other.example.org/x" }], options),
    /not a Preloop attachment/,
  );
  assert.equal(sanitizeFilename("../a b?.txt"), "a_b_.txt");
  assert.equal(sanitizeFilename(".."), "attachment");
});

test("send_message with attachments sends image blocks and file paths", async () => {
  const workspace = fs.mkdtempSync(path.join(os.tmpdir(), "att-"));
  const state = makeState();
  const sidecar = new PreloopClaudeSidecar(undefined, gatedFactory(state));
  sidecar.configure({ ...baseConfig, workspace_root: workspace });
  sidecar.attachmentFetch = fakeFetch({
    "https://preloop.example.invalid/api/v1/agents/ag1/control/attachments/1/content": Buffer.from("img"),
    "https://preloop.example.invalid/api/v1/agents/ag1/control/attachments/2/content": Buffer.from("csv"),
  });
  const pending = sidecar.dispatch({
    type: "command",
    name: "send_message",
    message_id: "m-1",
    payload: {
      text: "look",
      attachments: [
        { attachment_id: "1", filename: "a.jpg", content_type: "image/jpeg", url: "/api/v1/agents/ag1/control/attachments/1/content" },
        { attachment_id: "2", filename: "d.csv", content_type: "text/csv", url: "/api/v1/agents/ag1/control/attachments/2/content" },
      ],
    },
  });
  await until(() => state.prompts.length === 1);
  const content = state.prompts[0];
  assert.ok(Array.isArray(content));
  assert.equal(content[0].type, "text");
  assert.match(content[0].text, /^look\n\nAttached files:\n- .*2-d\.csv$/);
  assert.equal(content[1].type, "image");
  assert.equal(content[1].source.media_type, "image/jpeg");
  state.finish();
  assert.equal(await pending, "done");
  sidecar.stop();
});

test("Talk settings address the native session when the target is a Preloop UUID", async () => {
  const state = makeState();
  const sidecar = new PreloopClaudeSidecar(undefined, gatedFactory(state));
  sidecar.configure(baseConfig);
  try {
    const turn = sidecar.dispatch({
      type: "command", name: "send_message", payload: { text: "hello" },
    });
    await until(() => state.prompts.length === 1);
    state.finish();
    await turn;
    const target = { target_session_id: "preloop-uuid", session_source_id: "s-1" };
    await sidecar.dispatch({ type: "command", name: "set_model", payload: { ...target, model: "sonnet" } });
    await sidecar.dispatch({ type: "command", name: "set_mode", payload: { ...target, mode: "plan" } });
    assert.deepEqual(state.calls, [["setModel", "sonnet"], ["setPermissionMode", "plan"]]);
  } finally { sidecar.stop(); }
});
