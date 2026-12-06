// Remote-control parity: capability ids, model/mode catalog and switching,
// FIFO prompt queueing, attachments, approval scope and waiting_input.
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";

process.env.PRELOOP_DISABLE_TELEMETRY = "true";

import { PreloopOpenCodePlugin } from "../dist/index.js";
import { attachmentContentUrl, sanitizeFilename } from "../dist/attachments.js";

const baseConfig = {
  runtime: "opencode",
  control_ws_url: "wss://example.com/api/v1/agents/control/ws",
  bearer_token: "synthetic-token",
  runtime_principal_id: "principal-1",
};

function makeSocket() {
  return {
    frames: [],
    send(data) {
      this.frames.push(JSON.parse(data));
    },
  };
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 5));

function catalogClient(extra = {}) {
  const calls = [];
  const client = {
    config: {
      providers: async () => ({
        data: {
          providers: [
            {
              id: "example",
              name: "Example",
              models: {
                "model-a": { id: "model-a", name: "Model A" },
                "model-b": { id: "model-b", name: "Model B" },
              },
            },
          ],
          default: { example: "model-a" },
        },
      }),
    },
    app: {
      agents: async () => ({
        data: [
          { name: "build", mode: "primary" },
          { name: "plan", mode: "primary" },
          { name: "general", mode: "subagent" },
        ],
      }),
    },
    session: {
      chat: async (input) => {
        calls.push(input);
        return {};
      },
      abort: async () => ({}),
    },
    ...extra,
  };
  return { client, calls };
}

function makePlugin(client, fetchImpl, overrides = {}) {
  const plugin = new PreloopOpenCodePlugin(undefined, fetchImpl);
  plugin.configure({ ...baseConfig, ...overrides });
  plugin.setOpenCodeClient(client);
  const socket = makeSocket();
  plugin.attachSocketForTest(socket);
  return { plugin, socket };
}

const progress = (socket, kind) =>
  socket.frames.filter(
    (frame) => frame.name === "session_progress" && frame.payload.kind === kind,
  );

test("presence advertises only implemented capability ids plus models, modes and current model", async () => {
  const { client } = catalogClient();
  const { plugin } = makePlugin(client);
  assert.equal(await plugin.refreshCatalog(), true);
  const payload = plugin.presenceMessage(baseConfig).payload;
  assert.deepEqual(payload.capability_ids.sort(), [
    "approval_scope_always",
    "approval_scope_session",
    "attachments_file",
    "attachments_image",
    "interrupt",
    "queue_prompt",
    "send_text_prompt",
    "set_mode",
    "set_model",
    "target_existing_session",
  ]);
  assert.ok(!payload.capability_ids.includes("start_new_session"));
  assert.ok(!payload.capability_ids.includes("send_voice_transcript"));
  assert.deepEqual(payload.models, [
    { id: "example/model-a", label: "Example: Model A" },
    { id: "example/model-b", label: "Example: Model B" },
  ]);
  assert.deepEqual(payload.modes, [
    { id: "build", label: "Build" },
    { id: "plan", label: "Plan" },
  ]);
  assert.equal(payload.current_model, "example/model-a");
  assert.equal(payload.capabilities.tool_approval, true);
  assert.equal(payload.session_mode, "local");
});

test("sidecar mode with session.create advertises start_new_session", async () => {
  const { client } = catalogClient();
  client.session.create = async () => ({ data: { id: "ses_new" } });
  const { plugin } = makePlugin(client);
  plugin.setSidecarMode(true);
  const payload = plugin.presenceMessage(baseConfig).payload;
  assert.ok(payload.capability_ids.includes("start_new_session"));
  assert.equal(payload.capabilities.new_session, true);
  // No catalog loaded yet: set_model/set_mode are not advertised.
  assert.ok(!payload.capability_ids.includes("set_model"));
});

test("disabled remote control and approvals drop the matching ids", () => {
  const { client } = catalogClient();
  const { plugin } = makePlugin(client);
  const ids = plugin.capabilityIds({
    ...baseConfig,
    remote_control_enabled: false,
    tool_approval_enabled: false,
  });
  assert.deepEqual(ids, []);
});

test("set_model and set_mode emit changes and apply to the next prompt", async () => {
  const { client, calls } = catalogClient();
  const { plugin, socket } = makePlugin(client);
  await plugin.refreshCatalog();
  await plugin.handleFrame(
    socket,
    JSON.stringify({
      type: "command",
      name: "set_model",
      message_id: "m-1",
      payload: { runtime_session_id: "ses_a", model: "example/model-b" },
    }),
  );
  await plugin.handleFrame(
    socket,
    JSON.stringify({
      type: "command",
      name: "set_mode",
      message_id: "m-2",
      payload: { runtime_session_id: "ses_a", mode: "plan" },
    }),
  );
  await flush();
  assert.deepEqual(progress(socket, "model_changed")[0].payload.model, "example/model-b");
  assert.equal(progress(socket, "mode_changed")[0].payload.mode, "plan");
  assert.equal(progress(socket, "model_changed")[0].payload.session_source_id, "ses_a");
  const modeFrame = socket.frames.find((f) => f.name === "session_mode");
  assert.equal(modeFrame.payload.current_model, "example/model-b");
  const lastModeFrame = socket.frames.filter((f) => f.name === "session_mode").at(-1);
  assert.equal(lastModeFrame.payload.current_mode, "plan");
  const results = socket.frames.filter((f) => f.name === "command_result");
  assert.deepEqual(results.map((f) => f.message_id), ["m-1", "m-2"]);

  await plugin.dispatch({
    type: "command",
    name: "send_message",
    payload: { runtime_session_id: "ses_a", text: "next turn" },
  });
  assert.deepEqual(calls[0].body.model, {
    providerID: "example",
    modelID: "model-b",
  });
  assert.equal(calls[0].body.agent, "plan");
});

test("set_model rejects unknown models", async () => {
  const { client } = catalogClient();
  const { plugin } = makePlugin(client);
  await plugin.refreshCatalog();
  await assert.rejects(
    plugin.dispatch({
      type: "command",
      name: "set_model",
      payload: { runtime_session_id: "ses_a", model: "example/missing" },
    }),
    /unknown model/,
  );
  await assert.rejects(
    plugin.dispatch({
      type: "command",
      name: "set_model",
      payload: { runtime_session_id: "ses_a", model: "nomodel" },
    }),
    /provider\/model/,
  );
});

test("a prompt during a running turn is queued FIFO, never rejected", async () => {
  const { client, calls } = catalogClient();
  const { plugin, socket } = makePlugin(client);
  await plugin.handleOpenCodeEvent({
    type: "session.status",
    properties: { sessionID: "ses_a", status: { type: "busy" } },
  });
  for (const id of ["q-1", "q-2"]) {
    await plugin.handleFrame(
      socket,
      JSON.stringify({
        type: "command",
        name: "send_message",
        message_id: id,
        payload: { runtime_session_id: "ses_a", text: `follow-up ${id}` },
      }),
    );
  }
  await flush();
  assert.equal(calls.length, 0);
  assert.deepEqual(
    progress(socket, "prompt_queued").map((f) => [f.payload.command_id, f.payload.position]),
    [
      ["q-1", 1],
      ["q-2", 2],
    ],
  );
  assert.equal(socket.frames.filter((f) => f.name === "command_error").length, 0);
  assert.equal(socket.frames.filter((f) => f.name === "command_result").length, 0);

  // The legacy event for this same turn must not complete q-1.
  await plugin.handleOpenCodeEvent({
    type: "session.status", properties: { sessionID: "ses_a", status: { type: "idle" } },
  });
  await plugin.handleOpenCodeEvent({ type: "session.idle", properties: { sessionID: "ses_a" } });
  await flush();
  assert.equal(progress(socket, "turn_completed").length, 1);
  assert.deepEqual(progress(socket, "prompt_dequeued").map((f) => f.payload.command_id), ["q-1"]);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].body.parts[0].text, "follow-up q-1");
  assert.equal(socket.frames.filter((f) => f.name === "command_result").length, 0);
  assert.equal(plugin.queuedPrompts("ses_a"), 1);

  await plugin.handleOpenCodeEvent({
    type: "message.updated",
    properties: { info: { id: "msg_1", role: "assistant", sessionID: "ses_a" } },
  });
  await plugin.handleOpenCodeEvent({
    type: "message.part.updated",
    properties: { part: { type: "text", text: "done one", sessionID: "ses_a", messageID: "msg_1" } },
  });
  await plugin.handleOpenCodeEvent({ type: "session.idle", properties: { sessionID: "ses_a" } });
  await flush();
  const q1 = socket.frames.find((f) => f.name === "command_result" && f.message_id === "q-1");
  assert.equal(q1.payload.reply_text, "done one");
  assert.equal(progress(socket, "turn_completed")[1].payload.final_text, "done one");
  assert.deepEqual(progress(socket, "prompt_dequeued").map((f) => f.payload.command_id), ["q-1", "q-2"]);
  assert.equal(calls[1].body.parts[0].text, "follow-up q-2");

  await plugin.handleOpenCodeEvent({ type: "session.idle", properties: { sessionID: "ses_a" } });
  await flush();
  assert.ok(socket.frames.find((f) => f.name === "command_result" && f.message_id === "q-2"));
  assert.equal(plugin.queuedPrompts("ses_a"), 0);
});

test("the blocking prompt fallback queues behind its own running turn", async () => {
  let release;
  const prompts = [];
  const client = {
    session: {
      prompt: (input) => {
        prompts.push(input.body.parts[0].text);
        if (prompts.length === 1) {
          return new Promise((resolve) => {
            release = () => resolve({ parts: [{ type: "text", text: "first reply" }] });
          });
        }
        return Promise.resolve({ parts: [{ type: "text", text: "second reply" }] });
      },
    },
  };
  const { plugin, socket } = makePlugin(client);
  const first = plugin.dispatch({ type: "command", name: "send_message", message_id: "b-1",
    payload: { runtime_session_id: "ses_b", text: "one" } });
  await flush();
  const second = plugin.dispatch({ type: "command", name: "send_message", message_id: "b-2",
    payload: { runtime_session_id: "ses_b", text: "two" } });
  await flush();
  assert.deepEqual(prompts, ["one"]);
  assert.equal(progress(socket, "prompt_queued")[0].payload.command_id, "b-2");
  release();
  await first;
  const result = await second;
  assert.deepEqual(prompts, ["one", "two"]);
  assert.equal(result.reply_text, "second reply");
  assert.deepEqual(progress(socket, "turn_completed").map((f) => f.payload.final_text), [
    "first reply",
    "second reply",
  ]);
});

test("attachments: images become file parts, other files land in the workspace", async () => {
  const workspace = fs.mkdtempSync(path.join(os.tmpdir(), "preloop-opencode-att-"));
  const requests = [];
  const fetchImpl = async (url, init) => {
    requests.push({ url, auth: init?.headers?.authorization });
    const body = url.includes("/att1/") ? Buffer.from([1, 2, 3]) : Buffer.from("hello");
    return {
      ok: true,
      status: 200,
      json: async () => ({}),
      arrayBuffer: async () => body.buffer.slice(body.byteOffset, body.byteOffset + body.length),
    };
  };
  const { client, calls } = catalogClient();
  const { plugin } = makePlugin(client, fetchImpl);
  plugin.setWorkingDirectory(workspace);
  try {
    await plugin.dispatch({
      type: "command",
      name: "send_message",
      payload: {
        runtime_session_id: "ses_a",
        text: "look at these",
        attachments: [
          { attachment_id: "att1", filename: "photo.png", content_type: "image/png", size: 3,
            url: "/api/v1/agents/ag1/control/attachments/att1/content" },
          { attachment_id: "att2", filename: "../notes v1.txt", content_type: "text/plain", size: 5,
            url: "https://example.com/api/v1/agents/ag1/control/attachments/att2/content" },
        ],
      },
    });
    assert.deepEqual(requests.map((r) => r.auth), ["Bearer synthetic-token", "Bearer synthetic-token"]);
    assert.equal(requests[0].url, "https://example.com/api/v1/agents/ag1/control/attachments/att1/content");
    const parts = calls[0].body.parts;
    assert.equal(parts[0].type, "text");
    const saved = path.join(workspace, ".preloop", "attachments", "att2-notes_v1.txt");
    assert.match(parts[0].text, /^look at these\n\nAttached file \(text\/plain\): /);
    assert.ok(parts[0].text.includes(saved));
    assert.equal(fs.readFileSync(saved, "utf8"), "hello");
    assert.deepEqual(parts[1], {
      type: "file",
      mime: "image/png",
      filename: "photo.png",
      url: "data:image/png;base64,AQID",
    });
  } finally {
    fs.rmSync(workspace, { recursive: true, force: true });
  }
});

test("attachments over the limits are refused", async () => {
  const { client } = catalogClient();
  const { plugin } = makePlugin(client, async () => ({ ok: true, status: 200, json: async () => ({}) }));
  const many = Array.from({ length: 6 }, (_, i) => ({ attachment_id: `a${i}`, url: "/x" }));
  await assert.rejects(
    plugin.dispatch({ type: "command", name: "send_message",
      payload: { runtime_session_id: "ses_a", text: "hi", attachments: many } }),
    /too many attachments/,
  );
  await assert.rejects(
    plugin.dispatch({ type: "command", name: "send_message",
      payload: { runtime_session_id: "ses_a", text: "hi",
        attachments: [{ attachment_id: "big", url: "/x", size: 11 * 1024 * 1024 }] } }),
    /exceeds 10 MB/,
  );
  assert.equal(sanitizeFilename("../../etc/passwd"), "passwd");
  assert.equal(sanitizeFilename(".hidden"), "hidden");
});

function decisionFetch(decision) {
  return async () => ({ ok: true, status: 200, json: async () => decision });
}

test("approval scope session/always maps to OpenCode's always reply; once stays once", async () => {
  for (const [scope, expected] of [
    ["session", "always"],
    ["always", "always"],
    ["once", "once"],
    [undefined, "once"],
  ]) {
    const replies = [];
    const client = {
      permission: {
        reply: async (input) => {
          replies.push(input);
          return {};
        },
      },
    };
    const { plugin, socket } = makePlugin(client, decisionFetch({ decision: "allow", scope }));
    await plugin.handleOpenCodeEvent({
      type: "permission.asked",
      properties: { id: `perm-${scope}`, sessionID: "ses_a", permission: "bash", patterns: ["git push"] },
    });
    assert.equal(replies[0].body.response, expected, `scope ${scope}`);
    assert.equal(replies[0].path.sessionID, "ses_a");
    const waiting = progress(socket, "waiting_input")[0];
    assert.equal(waiting.payload.reason, "permission");
    assert.equal(waiting.payload.text, "bash git push");
  }
});

test("a denied request with session scope still rejects", async () => {
  const replies = [];
  const client = { permission: { reply: async (input) => replies.push(input) } };
  const { plugin } = makePlugin(client, decisionFetch({ decision: "deny", scope: "session" }));
  await plugin.handleOpenCodeEvent({
    type: "permission.asked",
    properties: { id: "perm-deny", sessionID: "ses_a", permission: "bash" },
  });
  assert.equal(replies[0].body.response, "reject");
});

test("question.asked reports waiting_input with reason question; bridging can be turned off", async () => {
  const replies = [];
  const client = { permission: { reply: async (input) => replies.push(input) } };
  const { plugin, socket } = makePlugin(client, decisionFetch({ decision: "allow" }));
  plugin.bridgePermissions = false;
  await plugin.handleOpenCodeEvent({
    type: "question.asked",
    properties: { id: "q1", sessionID: "ses_a", questions: [{ question: "Which branch?" }] },
  });
  await plugin.handleOpenCodeEvent({
    type: "permission.asked",
    properties: { id: "perm-x", sessionID: "ses_a", title: "Run tests" },
  });
  const waiting = progress(socket, "waiting_input");
  assert.deepEqual(waiting.map((f) => [f.payload.reason, f.payload.text]), [
    ["question", "Which branch?"],
    ["permission", "Run tests"],
  ]);
  assert.equal(replies.length, 0);
});

test("session routing: own session id first, never a config path or Preloop UUID", async () => {
  const preloopId = "11111111-2222-4333-8444-555555555555";
  const plugin = new PreloopOpenCodePlugin(undefined, async () => ({ ok: true, json: async () => ({}) }));
  plugin.configure({ ...baseConfig, session_reference: "/home/example/.config/opencode/opencode.json" });
  assert.equal(plugin.resolveSessionId({ target_session_id: preloopId, session_source_id: "ses_own" }), "ses_own");
  assert.equal(plugin.resolveSessionId({ target_session_id: preloopId, metadata: { session_source_id: "ses_meta" } }), "ses_meta");
  assert.throws(() => plugin.resolveSessionId({ target_session_id: preloopId }), /no target session/);
  assert.throws(() => plugin.resolveSessionId({}), /no target session/);
});

test("sidecar: start_new_session creates a session even when a target is configured", async () => {
  const { client, calls } = catalogClient();
  let created = 0;
  const titles = [];
  client.session.create = async ({ body }) => {
    titles.push(body.title);
    return { data: { id: `ses_new${++created}` } };
  };
  client.session.prompt = client.session.chat;
  const { plugin } = makePlugin(client, undefined, {
    session_reference: "/home/example/.config/opencode/opencode.json",
    workspace_root: fs.realpathSync(os.tmpdir()),
  });
  plugin.setSidecarMode(true);
  await plugin.dispatch({ type: "command", name: "send_message", payload: { text: "hi", start_new_session: true, session_source_id: "ses_old" } });
  assert.equal(created, 1);
  assert.equal(calls[0].path.id, "ses_new1");
  await plugin.dispatch({ type: "command", name: "send_message", payload: { text: "again" } });
  assert.equal(created, 2);
  assert.equal(calls[1].path.id, "ses_new2");
  assert.deepEqual(titles, ["hi", "again"]);
});

test("attachment urls: foreign hosts and other paths are refused, accepted ones are rebuilt", () => {
  const origin = "https://example.com";
  assert.equal(
    attachmentContentUrl("/api/v1/agents/ag1/control/attachments/att1/content", origin),
    "https://example.com/api/v1/agents/ag1/control/attachments/att1/content",
  );
  assert.equal(
    attachmentContentUrl("https://example.com/api/v1/agents/ag1/control/attachments/att1/content?x=1#y", origin),
    "https://example.com/api/v1/agents/ag1/control/attachments/att1/content",
  );
  assert.throws(
    () => attachmentContentUrl("https://other.example.org/api/v1/agents/ag1/control/attachments/att1/content", origin),
    /not a Preloop attachment/,
  );
  assert.throws(() => attachmentContentUrl("/api/v1/agents/ag1/control/ws", origin), /not a Preloop attachment/);
  assert.throws(
    () => attachmentContentUrl("/api/v1/agents/ag1/control/attachments/att1/content/../../../ws", origin),
    /not a Preloop attachment/,
  );
});

test("the first remote turn stays pending and publishes the full reply after idle", async () => {
  const { client, calls } = catalogClient();
  const { plugin, socket } = makePlugin(client);
  plugin.setSidecarMode(true);
  const frame = JSON.stringify({
    type: "command", name: "send_message", message_id: "first",
    payload: { session_source_id: "ses_a", text: "first prompt" },
  });
  await plugin.handleFrame(socket, frame);
  await plugin.handleFrame(socket, frame);
  await flush();
  assert.equal(calls.length, 1);
  assert.equal(plugin.isSessionBusy("ses_a"), true);
  assert.equal(socket.frames.filter((f) => f.name === "command_result").length, 0);
  await plugin.handleOpenCodeEvent({
    type: "message.updated", properties: { info: { id: "msg_1", role: "assistant", sessionID: "ses_a" } },
  });
  for (const [partID, delta] of [["p1", "First "], ["p2", "reply"]]) {
    await plugin.handleOpenCodeEvent({
      type: "message.part.delta", properties: { sessionID: "ses_a", messageID: "msg_1", partID, field: "text", delta },
    });
  }
  await plugin.handleOpenCodeEvent({ type: "session.idle", properties: { sessionID: "ses_a" } });
  await flush();
  assert.deepEqual(progress(socket, "assistant_delta").map((f) => f.payload.delta), ["First ", "reply"]);
  const result = socket.frames.find((f) => f.name === "command_result" && f.message_id === "first");
  assert.equal(result?.payload.reply_text, "First reply");
});

test("configured and selected OpenCode providers stay visible before unrelated catalog entries", async () => {
  const { client } = catalogClient();
  client.config.get = async () => ({ data: { model: "configured/small" } });
  client.config.providers = async () => ({ data: { providers: [
    { id: "other", models: Object.fromEntries(Array.from({ length: 60 }, (_, i) => [`m${i}`, {}])) },
    { id: "configured", models: { small: {}, large: {} } },
  ] } });
  const { plugin } = makePlugin(client);
  await plugin.refreshCatalog();
  assert.deepEqual(plugin.presenceMessage(baseConfig).payload.models.slice(0, 2).map((m) => m.id),
    ["configured/small", "configured/large"]);
  await plugin.dispatch({ type: "command", name: "set_model", payload: { session_source_id: "ses_a", model: "configured/large" } });
  assert.equal(plugin.presenceMessage(baseConfig).payload.models[0].id, "configured/large");
});

test("native SDK methods keep the receiver when loading the catalog and stopping", async () => {
  const { client } = catalogClient();
  const providers = client.config.providers;
  client.config.providers = function () {
    assert.equal(this, client.config);
    return providers();
  };
  client.config.get = function () {
    assert.equal(this, client.config);
    return { data: { model: "example/model-b" } };
  };
  const agents = client.app.agents;
  client.app.agents = function () {
    assert.equal(this, client.app);
    return agents();
  };
  client.session.abort = function ({ path }) {
    assert.equal(this, client.session);
    assert.equal(path.id, "ses_a");
  };
  const { plugin } = makePlugin(client);
  await plugin.refreshCatalog();
  const presence = plugin.presenceMessage(baseConfig).payload;
  assert.equal(presence.current_model, "example/model-b");
  assert.ok(presence.models.some((model) => model.id === "example/model-a"));
  assert.ok(presence.modes.some((mode) => mode.id === "plan"));
  assert.equal(await plugin.dispatch({
    type: "command", name: "send_message", payload: { session_source_id: "ses_a", interrupt: true },
  }), "interrupted");
});
