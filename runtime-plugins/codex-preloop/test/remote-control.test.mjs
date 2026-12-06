import { realpathSync } from "node:fs";
// Remote-control parity: capabilities, set_model / set_mode, queued prompts,
// attachments and waiting_input. Fake Codex clients and a fake daemon only.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";

import { PreloopCodexSidecar } from "../dist/index.js";
import { AppServerDriver, mapServerRequest } from "../dist/app-server-client.js";
import { availableModes, appServerSandboxPolicy } from "../dist/mode.js";
import { attachmentUrl, prepareAttachments, sanitizeFilename } from "../dist/attachments.js";

process.env.PRELOOP_DISABLE_TELEMETRY = "true";

const baseConfig = {
  enabled: true,
  protocol: "preloop.agent_control.v1",
  runtime: "codex",
  control_ws_url: "wss://example.com/api/v1/agents/control/ws",
  bearer_token: "agt_example",
  runtime_principal_id: "codex-1",
  workspace_root: realpathSync(os.tmpdir()),
  observer_enabled: false,
};

const tick = () => new Promise((resolve) => setImmediate(resolve));
async function until(predicate) {
  for (let i = 0; i < 200; i += 1) {
    if (predicate()) return;
    await tick();
  }
  throw new Error("condition not reached");
}

function sdkFactory(state, { gate } = {}) {
  let next = 0;
  const thread = (id) => ({
    id,
    async run(input) {
      state.inputs.push(input);
      if (gate) await gate.promise;
      return { finalResponse: `ok ${state.inputs.length}`, usage: null };
    },
  });
  return () => ({
    startThread(options) {
      next += 1;
      state.starts.push(options);
      return thread(`thread-${next}`);
    },
    resumeThread(id, options) {
      state.resumes.push({ id, options });
      return thread(id);
    },
  });
}

function fakeAppServer({ reachable = ["tui-thread"], models } = {}) {
  const calls = { turns: [] };
  const driver = {
    calls,
    listeners: {},
    setListeners(listeners) { Object.assign(driver.listeners, listeners); },
    reachableThreadIds: () => [...reachable],
    isReachable: (id) => !!id && reachable.includes(id),
    threadCwd: () => undefined,
    async sendTurn(threadId, text, _signal, options) {
      calls.turns.push({ threadId, text, options });
      return { finalResponse: "done", usage: null, turnId: "turn-1", steered: false };
    },
    async interrupt() {},
    stop() {},
  };
  if (models) driver.listModels = async () => models;
  return driver;
}

function makeSidecar({ appServer, config = {}, gate } = {}) {
  const state = { inputs: [], starts: [], resumes: [] };
  const sidecar = new PreloopCodexSidecar(undefined, sdkFactory(state, { gate }), undefined, undefined, appServer);
  sidecar.configure({ ...baseConfig, ...config });
  const sent = [];
  sidecar.sendEnvelope = (envelope) => sent.push(envelope);
  sidecar.launcher.notifyStatus = () => {};
  return { sidecar, state, sent };
}

const progress = (sent, kind) =>
  sent.filter((e) => e.name === "session_progress" && e.payload.kind === kind);

test("modes are Codex sandbox modes; full access only when allowed", () => {
  assert.deepEqual(availableModes(false).map((m) => m.id), ["read-only", "workspace-write"]);
  assert.deepEqual(availableModes(true).map((m) => m.id), ["read-only", "workspace-write", "danger-full-access"]);
  assert.deepEqual(appServerSandboxPolicy("read-only"), { type: "readOnly" });
  assert.equal(appServerSandboxPolicy("other"), undefined);
});

test("capabilities list only what works: no set_model without a model list", async () => {
  const { sidecar } = makeSidecar();
  await sidecar.refreshModels(50);
  const payload = sidecar.capabilitiesPayload(baseConfig);
  assert.ok(!payload.capability_ids.includes("set_model"));
  for (const id of ["send_text_prompt", "queue_prompt", "set_mode", "attachments_image", "attachments_file", "approval_scope_session", "approval_scope_always", "interrupt"]) {
    assert.ok(payload.capability_ids.includes(id), id);
  }
  assert.deepEqual(payload.models, []);
  assert.equal(payload.current_model, null);
  assert.deepEqual(payload.modes.map((m) => m.id), ["read-only", "workspace-write"]);
  assert.equal(payload.capabilities.interrupt, true, "the legacy capabilities dict is kept");
  sidecar.stop();
});

test("capabilities take models from the daemon's model/list, else the config", async () => {
  const appServer = fakeAppServer({ models: { models: [{ id: "model-a", label: "Model A" }, { id: "model-b", label: "Model B" }], defaultModel: "model-b" } });
  const { sidecar } = makeSidecar({ appServer });
  await sidecar.refreshModels(50);
  const payload = sidecar.capabilitiesPayload(baseConfig);
  assert.ok(payload.capability_ids.includes("set_model"));
  assert.deepEqual(payload.models.map((m) => m.id), ["model-a", "model-b"]);
  assert.equal(payload.current_model, "model-b");
  sidecar.stop();

  const configured = makeSidecar({ config: { codex_model: "model-x" } });
  await configured.sidecar.refreshModels(50);
  const fromConfig = configured.sidecar.capabilitiesPayload(baseConfig);
  assert.deepEqual(fromConfig.models, [{ id: "model-x", label: "model-x" }]);
  assert.equal(fromConfig.current_model, "model-x");
  configured.sidecar.stop();
});

test("set_model and set_mode apply to the next TUI turn and emit *_changed", async () => {
  const appServer = fakeAppServer({ models: { models: [{ id: "model-a", label: "A" }] } });
  const { sidecar, sent } = makeSidecar({ appServer });
  await sidecar.refreshModels(50);
  assert.equal(await sidecar.dispatch({ type: "command", name: "set_model", message_id: "c-1", payload: { runtime_session_id: "tui-thread", model: "model-a" } }), "model-a");
  assert.equal(await sidecar.dispatch({ type: "command", name: "set_mode", message_id: "c-2", payload: { runtime_session_id: "tui-thread", mode: "read-only" } }), "read-only");
  assert.equal(progress(sent, "model_changed")[0].payload.model, "model-a");
  assert.equal(progress(sent, "mode_changed")[0].payload.mode, "read-only");
  assert.equal(progress(sent, "mode_changed")[0].payload.session_source_id, "tui-thread");
  const presence = sent.filter((e) => e.name === "session_mode").at(-1);
  assert.equal(presence.payload.current_model, "model-a");
  assert.equal(presence.payload.current_mode, "read-only");
  assert.ok(Array.isArray(presence.payload.modes));

  await sidecar.dispatch({ type: "command", name: "send_message", payload: { text: "go", session_source_id: "tui-thread" } });
  assert.deepEqual(appServer.calls.turns[0].options, { model: "model-a", sandboxMode: "read-only" });

  await assert.rejects(sidecar.dispatch({ type: "command", name: "set_mode", payload: { runtime_session_id: "tui-thread", mode: "danger-full-access" } }), /Unsupported mode/);
  await assert.rejects(sidecar.dispatch({ type: "command", name: "set_model", payload: { runtime_session_id: "tui-thread", model: "unknown" } }), /Unsupported model/);
  sidecar.stop();
});

test("set_model on an owned SDK thread resumes it with the new options before the next turn", async () => {
  const { sidecar, state } = makeSidecar({ config: { codex_model: "model-x" } });
  await sidecar.refreshModels(50);
  const first = await sidecar.dispatch({ type: "command", name: "send_message", payload: { text: "one", start_new_session: true } });
  await sidecar.dispatch({ type: "command", name: "set_mode", payload: { session_source_id: first.session_id, mode: "read-only" } });
  await sidecar.dispatch({ type: "command", name: "send_message", payload: { text: "two", session_source_id: first.session_id } });
  assert.equal(state.resumes.length, 1);
  assert.equal(state.resumes[0].id, "thread-1");
  assert.equal(state.resumes[0].options.sandboxMode, "read-only");
  assert.equal(state.resumes[0].options.model, "model-x");
  sidecar.stop();
});

test("a prompt sent while a turn runs is queued FIFO, never rejected", async () => {
  let release;
  const gate = { promise: new Promise((resolve) => { release = resolve; }) };
  const { sidecar, state, sent } = makeSidecar({ gate });
  release();
  const first = await sidecar.dispatch({ type: "command", name: "send_message", payload: { text: "one", start_new_session: true } });
  gate.promise = new Promise((resolve) => { release = resolve; });
  const running = sidecar.dispatch({ type: "command", name: "send_message", message_id: "p-1", payload: { text: "two", session_source_id: first.session_id } });
  const queued = sidecar.dispatch({ type: "command", name: "send_message", message_id: "p-2", payload: { text: "three", session_source_id: first.session_id } });
  await until(() => progress(sent, "prompt_queued").length === 1);
  assert.deepEqual(
    { command_id: progress(sent, "prompt_queued")[0].payload.command_id, position: progress(sent, "prompt_queued")[0].payload.position },
    { command_id: "p-2", position: 1 },
  );
  assert.equal(progress(sent, "prompt_dequeued").length, 0);
  release();
  const [second, third] = await Promise.all([running, queued]);
  assert.equal(progress(sent, "prompt_dequeued")[0].payload.command_id, "p-2");
  assert.deepEqual(state.inputs, ["one", "two", "three"]);
  assert.equal(second.reply_text, "ok 2");
  assert.equal(third.reply_text, "ok 3");
  sidecar.stop();
});

function fakeFetch(files, seen) {
  return async (url, init) => {
    seen.push({ url, init });
    const body = files[url];
    if (!body) return { ok: false, status: 404, headers: { get: () => null }, arrayBuffer: async () => new ArrayBuffer(0) };
    return { ok: true, status: 200, headers: { get: () => String(body.length) }, arrayBuffer: async () => Uint8Array.from(body).buffer };
  };
}

test("attachments: images become image input, files are written and referenced", async () => {
  const workspace = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), "preloop-attach-")));
  try {
    const { sidecar, state } = makeSidecar({ config: { workspace_root: workspace } });
    const seen = [];
    sidecar.attachmentFetch = fakeFetch({
      "https://example.com/api/v1/agents/ag1/control/attachments/a1/content": Buffer.from("png-bytes"),
      "https://example.com/api/v1/agents/ag1/control/attachments/a2/content": Buffer.from("notes"),
    }, seen);
    await sidecar.dispatch({
      type: "command",
      name: "send_message",
      payload: {
        text: "look",
        start_new_session: true,
        attachments: [
          { attachment_id: "a1", filename: "shot.png", content_type: "image/png", size: 9, url: "/api/v1/agents/ag1/control/attachments/a1/content" },
          { attachment_id: "a2", filename: "../notes v1.txt", content_type: "text/plain", size: 5, url: "https://example.com/api/v1/agents/ag1/control/attachments/a2/content" },
        ],
      },
    });
    assert.equal(seen[0].init.headers.Authorization, "Bearer agt_example");
    const imagePath = path.join(workspace, ".preloop", "attachments", "a1-shot.png");
    const filePath = path.join(workspace, ".preloop", "attachments", "a2-notes_v1.txt");
    assert.equal(await fs.readFile(filePath, "utf8"), "notes");
    const input = state.inputs[0];
    assert.ok(Array.isArray(input));
    assert.equal(input[0].type, "text");
    assert.match(input[0].text, /^look\n\nAttached files:/);
    assert.ok(input[0].text.includes(filePath));
    assert.deepEqual(input.slice(1), [{ type: "local_image", path: imagePath }]);
    sidecar.stop();
  } finally {
    await fs.rm(workspace, { recursive: true, force: true });
  }
});

test("attachments reach a TUI thread as localImage input", async () => {
  const workspace = await fs.mkdtemp(path.join(os.tmpdir(), "preloop-attach-"));
  try {
    const appServer = fakeAppServer();
    appServer.threadCwd = () => workspace;
    const { sidecar } = makeSidecar({ appServer });
    sidecar.attachmentFetch = fakeFetch({ "https://example.com/api/v1/agents/ag1/control/attachments/i1/content": Buffer.from("x") }, []);
    await sidecar.dispatch({ type: "command", name: "send_message", payload: { session_source_id: "tui-thread", text: "", attachments: [{ attachment_id: "i1", filename: "a.jpg", content_type: "image/jpeg", url: "https://example.com/api/v1/agents/ag1/control/attachments/i1/content" }] } });
    assert.deepEqual(appServer.calls.turns[0].options.images, [path.join(workspace, ".preloop", "attachments", "i1-a.jpg")]);
    sidecar.stop();
  } finally {
    await fs.rm(workspace, { recursive: true, force: true });
  }
});

test("attachment limits, names and urls", async () => {
  assert.equal(sanitizeFilename("../../etc/passwd"), "passwd");
  assert.equal(sanitizeFilename("..."), "file");
  assert.equal(attachmentUrl("/api/v1/agents/ag1/control/attachments/a/content", "ws://localhost:8000/ws"), "http://localhost:8000/api/v1/agents/ag1/control/attachments/a/content");
  assert.throws(() => attachmentUrl("https://other.example.org/api/v1/agents/ag1/control/attachments/a/content", "ws://localhost:8000/ws"), /not a Preloop attachment/);
  assert.throws(() => attachmentUrl("/a/b", "ws://localhost:8000/ws"), /not a Preloop attachment/);
  await assert.rejects(prepareAttachments(Array(6).fill({ url: "/api/v1/agents/ag1/control/attachments/x/content" }), "t", os.tmpdir(), "t", undefined, async () => { throw new Error("unused"); }), /at most 5/);
  await assert.rejects(prepareAttachments([{ url: "/api/v1/agents/ag1/control/attachments/x/content", size: 11 * 1024 * 1024 }], "t", os.tmpdir(), "t", undefined, async () => { throw new Error("unused"); }), /exceeds 10 MB/);
});

function fakeDaemon() {
  const calls = [];
  const replies = [];
  let onMessage = () => {};
  const reply = (id, result) => setImmediate(() => onMessage(JSON.stringify({ id, result })));
  const transport = {
    send(text) {
      const message = JSON.parse(text);
      if (message.method === undefined) { replies.push(message); return; }
      calls.push(message);
      const { id, method, params } = message;
      if (id === undefined) return;
      switch (method) {
        case "initialize": return reply(id, { userAgent: "codex-tui/0.163.0 (test)" });
        case "thread/loaded/list": return reply(id, { data: ["tui"], nextCursor: null });
        case "thread/read": return reply(id, { thread: { id: params.threadId, ephemeral: false, cwd: "/tmp/project" } });
        case "thread/resume": return reply(id, { thread: { id: params.threadId, status: { type: "idle" } } });
        case "turn/start": return reply(id, { turn: { id: "turn-1" } });
        case "model/list": return reply(id, { data: [{ id: "m1", model: "model-a", displayName: "Model A", isDefault: true }, { id: "m2", model: "model-h", hidden: true }], nextCursor: null });
        default: return reply(id, {});
      }
    },
    onMessage(listener) { onMessage = listener; },
    onClose() {},
    close() {},
  };
  return {
    calls, replies,
    notify(method, params) { onMessage(JSON.stringify({ method, params })); },
    request(id, method, params) { onMessage(JSON.stringify({ id, method, params })); },
    factory: async () => transport,
  };
}

test("driver: model/list, thread cwd, and turn/start overrides with images", async () => {
  const daemon = fakeDaemon();
  const driver = new AppServerDriver({ transportFactory: daemon.factory, socketExists: () => true });
  await driver.refresh();
  assert.equal(driver.threadCwd("tui"), "/tmp/project");
  assert.deepEqual(await driver.listModels(), { models: [{ id: "model-a", label: "Model A" }], defaultModel: "model-a" });
  const pending = driver.sendTurn("tui", "hi", undefined, { model: "model-a", sandboxMode: "workspace-write", images: ["/tmp/project/a.png"] });
  await until(() => daemon.calls.some((c) => c.method === "turn/start"));
  const start = daemon.calls.find((c) => c.method === "turn/start");
  assert.equal(start.params.model, "model-a");
  assert.deepEqual(start.params.sandboxPolicy, { type: "workspaceWrite" });
  assert.deepEqual(start.params.input[1], { type: "localImage", path: "/tmp/project/a.png" });
  daemon.notify("turn/completed", { threadId: "tui", turn: { id: "turn-1", status: "completed" } });
  await pending;
  driver.stop();
});

test("driver: approvals and questions surface as waiting_input and are never answered", async () => {
  const daemon = fakeDaemon();
  const events = [];
  const driver = new AppServerDriver({ transportFactory: daemon.factory, socketExists: () => true, onEvent: (threadId, event) => events.push({ threadId, event }) });
  await driver.refresh();
  await driver.subscribe("tui");
  daemon.request(7, "item/commandExecution/requestApproval", { threadId: "tui", turnId: "t1", itemId: "c1", command: "rm -rf build" });
  daemon.request(8, "item/tool/requestUserInput", { threadId: "tui", turnId: "t1", questions: [{ id: "q", question: "Which branch?" }] });
  daemon.request(9, "item/fileChange/requestApproval", { threadId: "other", turnId: "t1" });
  await tick();
  assert.deepEqual(events.map((e) => [e.event.kind, e.event.reason, e.event.text]), [
    ["waiting_input", "permission", "Approve command: rm -rf build"],
    ["waiting_input", "question", "Which branch?"],
  ]);
  assert.deepEqual(daemon.replies, []);
  assert.equal(mapServerRequest("item/fileChange/requestApproval", { threadId: "x" }).event.text, "Approve file changes");
  driver.stop();
});
