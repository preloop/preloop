// The headless sidecar runs a remote turn in the requested working directory
// and streams that directory's OpenCode events (OpenCode publishes a
// session's events only on /event?directory=<its directory>), so the turn
// reports session_progress. Event shapes follow opencode serve 1.19.
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";

import { WebSocketServer } from "ws";

process.env.PRELOOP_DISABLE_TELEMETRY = "true";
process.env.PRELOOP_OPENCODE_LOCK_DIR = fs.mkdtempSync(path.join(os.tmpdir(), "preloop-opencode-locks-"));

import { runSidecar } from "../dist/sidecar.js";

function mockOpenCode() {
  const requests = [];
  const streams = new Map();
  let pendingPrompt;
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (chunk) => (body += chunk));
    req.on("end", () => {
      const url = new URL(req.url, "http://localhost");
      const directory = url.searchParams.get("directory") ?? "";
      requests.push({ method: req.method, path: url.pathname, directory, body: body ? JSON.parse(body) : undefined });
      const json = (value) => {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify(value));
      };
      if (url.pathname === "/event") {
        res.writeHead(200, { "content-type": "text/event-stream" });
        res.write(`data: ${JSON.stringify({ type: "server.connected", properties: {} })}\n\n`);
        const set = streams.get(directory) ?? new Set();
        set.add(res);
        streams.set(directory, set);
        res.on("close", () => set.delete(res));
        return;
      }
      if (url.pathname === "/config") return json({ model: "example/model-a" });
      if (url.pathname === "/config/providers") return json({ providers: [], default: {} });
      if (url.pathname === "/agent") return json([{ name: "build", mode: "primary" }]);
      if (url.pathname === "/session" && req.method === "POST") return json({ id: "ses_dir", directory });
      if (/\/message$/.test(url.pathname)) {
        pendingPrompt = (text) => json({ parts: [{ type: "text", text }] });
        return;
      }
      if (/\/abort$/.test(url.pathname)) return json(true);
      res.writeHead(404);
      res.end();
    });
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve({
      url: `http://127.0.0.1:${server.address().port}`,
      requests,
      complete: (text) => pendingPrompt(text),
      emit(directory, type, properties) {
        for (const res of streams.get(directory) ?? []) res.write(`data: ${JSON.stringify({ type, properties })}\n\n`);
      },
      close() {
        for (const set of streams.values()) for (const res of set) res.end();
        server.closeAllConnections?.();
        return new Promise((r) => server.close(() => r()));
      },
    }));
  });
}

function mockControl() {
  const frames = [];
  const sockets = [];
  const wss = new WebSocketServer({ port: 0, host: "127.0.0.1" });
  wss.on("connection", (ws) => {
    sockets.push(ws);
    ws.on("message", (data) => frames.push(JSON.parse(String(data))));
  });
  return new Promise((resolve) => wss.on("listening", () => resolve({
    url: `ws://127.0.0.1:${wss.address().port}/api/v1/agents/control/ws`,
    frames,
    send: (frame) => sockets[0].send(JSON.stringify(frame)),
    close: () => new Promise((r) => {
      for (const ws of sockets) ws.terminate();
      wss.close(() => r());
    }),
  })));
}

async function waitFor(predicate, timeoutMs = 3000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((r) => setTimeout(r, 20));
  }
  throw new Error("condition not met in time");
}

async function setup() {
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "preloop-opencode-dirs-")));
  const serverDir = path.join(root, "server");
  const project = path.join(root, "project");
  const other = path.join(root, "other");
  for (const dir of [serverDir, project, other]) fs.mkdirSync(dir);
  const runnerConfig = path.join(root, "runner.json");
  fs.writeFileSync(runnerConfig, JSON.stringify({
    authorized_directories: [{ path: project, mode: "write", harnesses: ["opencode"] }],
  }));
  const opencode = await mockOpenCode();
  const control = await mockControl();
  const file = path.join(root, "opencode.json");
  fs.writeFileSync(file, JSON.stringify({ preloop: { control: {
    runtime: "opencode",
    control_ws_url: control.url,
    bearer_token: "synthetic-token",
    runtime_principal_id: "principal-1",
    runner_config_path: runnerConfig,
  } } }));
  const handle = await runSidecar({
    configPath: file, serverUrl: opencode.url, workdir: serverDir,
    maintenance: false, lockPollMs: 50, log: () => {},
  });
  await waitFor(() => control.frames.some((f) => f.type === "presence"));
  return {
    root, project, other, runnerConfig, opencode, control, handle,
    async close() {
      handle.stop();
      await control.close();
      await opencode.close();
      fs.rmSync(root, { recursive: true, force: true });
    },
  };
}

const progress = (frames) => frames.filter((f) => f.name === "session_progress").map((f) => f.payload);

test("a remote turn runs in its working directory and streams that directory's progress", async () => {
  const t = await setup();
  try {
    t.control.send({ type: "command", name: "send_message", message_id: "cmd-1",
      payload: { text: "list files", start_new_session: true, working_directory: t.project } });
    await waitFor(() => t.opencode.requests.some((r) => r.path === "/session/ses_dir/message"));
    const events = t.opencode.requests.findIndex((r) => r.path === "/event" && r.directory === t.project);
    const create = t.opencode.requests.findIndex((r) => r.path === "/session" && r.method === "POST");
    assert.ok(events >= 0, "the project's event stream is opened");
    assert.ok(events < create, "the stream is open before the session is created");
    assert.equal(t.opencode.requests[create].directory, t.project);
    // The command is bound to the session it runs in before its turn streams.
    const bound = t.control.frames.find((f) => f.name === "command_session");
    assert.deepEqual(bound?.payload, { command_id: "cmd-1", native_session_id: "ses_dir", working_directory: t.project });
    const prompt = t.opencode.requests.find((r) => r.path === "/session/ses_dir/message");
    assert.equal(prompt.directory, t.project);

    const P = t.project;
    t.opencode.emit(P, "session.status", { sessionID: "ses_dir", status: { type: "busy" } });
    t.opencode.emit(P, "message.updated", { info: { id: "msg_a", role: "assistant", sessionID: "ses_dir" } });
    t.opencode.emit(P, "message.part.updated", { part: { id: "prt_t", type: "tool", callID: "call_1", tool: "bash",
      sessionID: "ses_dir", messageID: "msg_a", state: { status: "pending", input: {} } } });
    t.opencode.emit(P, "message.part.updated", { part: { id: "prt_t", type: "tool", callID: "call_1", tool: "bash",
      sessionID: "ses_dir", messageID: "msg_a", state: { status: "running", input: { command: "ls" } } } });
    t.opencode.emit(P, "message.part.updated", { part: { id: "prt_t", type: "tool", callID: "call_1", tool: "bash",
      sessionID: "ses_dir", messageID: "msg_a", state: { status: "completed", input: { command: "ls" }, metadata: { exit: 0 } } } });
    t.opencode.emit(P, "message.part.updated", { part: { id: "prt_x", type: "text", text: "",
      sessionID: "ses_dir", messageID: "msg_a" } });
    t.opencode.emit(P, "message.part.delta", { sessionID: "ses_dir", messageID: "msg_a", partID: "prt_x", field: "text", delta: "two " });
    t.opencode.emit(P, "message.part.delta", { sessionID: "ses_dir", messageID: "msg_a", partID: "prt_x", field: "text", delta: "files" });
    t.opencode.emit(P, "message.part.updated", { part: { id: "prt_x", type: "text", text: "two files",
      sessionID: "ses_dir", messageID: "msg_a" } });
    t.opencode.emit(P, "session.status", { sessionID: "ses_dir", status: { type: "idle" } });
    t.opencode.emit(P, "session.idle", { sessionID: "ses_dir" });
    await waitFor(() => progress(t.control.frames).filter((p) => p.kind === "assistant_delta").length === 2);
    t.opencode.complete("two files");
    await waitFor(() => t.control.frames.some((f) => f.name === "command_result"));
    assert.equal(t.control.frames.find((f) => f.name === "command_result").payload.reply_text, "two files");

    const events2 = progress(t.control.frames).filter((p) => p.session_source_id === "ses_dir");
    assert.deepEqual(events2.map((p) => p.kind),
      ["turn_started", "tool_start", "tool_end", "assistant_delta", "assistant_delta", "turn_completed"]);
    // The server files a Talk turn's progress under the command's session.
    assert.ok(events2.every((p) => p.command_id === "cmd-1"));
    const turnId = events2[0].turn_id;
    assert.ok(turnId);
    assert.ok(events2.every((p) => p.turn_id === turnId));
    assert.equal(events2[1].command, "ls");
    assert.equal(events2[2].exit_code, 0);
    assert.equal(events2.filter((p) => p.kind === "assistant_delta").map((p) => p.delta).join(""), "two files");
    assert.equal(events2.at(-1).final_text, "two files");
    const seqs = events2.map((p) => p.seq);
    assert.deepEqual(seqs, [...seqs].sort((a, b) => a - b));

    // A follow-up keeps the session's cwd even if its authorization changed.
    fs.writeFileSync(t.runnerConfig, JSON.stringify({ authorized_directories: [] }));
    t.control.send({ type: "command", name: "send_message", message_id: "follow-up",
      payload: { text: "continue", session_source_id: "ses_dir", working_directory: t.project } });
    await waitFor(() => t.opencode.requests.filter((r) => r.path === "/session/ses_dir/message").length === 2);
    t.opencode.complete("continued");
    await waitFor(() => t.control.frames.some((f) => f.name === "command_result" && f.message_id === "follow-up"));

    // Interrupt and approvals address the same directory's instance.
    t.control.send({ type: "command", name: "send_message", message_id: "cmd-2",
      payload: { interrupt: true, session_source_id: "ses_dir" } });
    await waitFor(() => t.opencode.requests.some((r) => r.path === "/session/ses_dir/abort"));
    assert.equal(t.opencode.requests.find((r) => r.path === "/session/ses_dir/abort").directory, t.project);
  } finally {
    await t.close();
  }
});

test("an unauthorized working directory is refused before any session exists", async () => {
  const t = await setup();
  try {
    t.control.send({ type: "command", name: "send_message", message_id: "cmd-1",
      payload: { text: "hi", start_new_session: true, working_directory: t.other } });
    await waitFor(() => t.control.frames.some((f) => f.name === "command_error" || f.type === "command_error"
      || (f.name === "command_result" && f.payload?.status === "failed")));
    assert.ok(!t.opencode.requests.some((r) => r.path === "/session" && r.method === "POST"));
    assert.ok(!t.opencode.requests.some((r) => r.path === "/event" && r.directory === t.other));
  } finally {
    await t.close();
  }
});

test("a new OpenCode session validates the default directory before creation", async () => {
  const t = await setup();
  try {
    t.control.send({ type: "command", name: "send_message", message_id: "invalid-default",
      payload: { text: "hello", start_new_session: true } });
    await waitFor(() => t.control.frames.some((f) => f.name === "command_error"));
    assert.match(t.control.frames.find((f) => f.name === "command_error").payload.error, /not authorized/);
    assert.ok(!t.opencode.requests.some((r) => r.method === "POST"));
  } finally { await t.close(); }
});
