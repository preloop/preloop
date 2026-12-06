// Headless sidecar: attaches to (or spawns) a mock `opencode serve`, connects
// to a mock Agent Control socket, creates sessions, streams events, yields to
// a connected window, and exits non-zero on config errors. No real OpenCode
// or model provider is ever contacted.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { EventEmitter } from "node:events";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { WebSocketServer } from "ws";

process.env.PRELOOP_DISABLE_TELEMETRY = "true";
process.env.PRELOOP_OPENCODE_LOCK_DIR = fs.mkdtempSync(
  path.join(os.tmpdir(), "preloop-opencode-locks-"),
);

import { runSidecar, consumeSse, SidecarConfigError } from "../dist/sidecar.js";
import { liveWindowLocks, registerWindowLock } from "../dist/lock.js";

const distDir = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "dist");

/** Minimal stand-in for `opencode serve`'s HTTP API. */
function mockOpenCode(port = 0) {
  const requests = [];
  const streams = new Set();
  const prompts = [];
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (chunk) => (body += chunk));
    req.on("end", () => {
      const route = new URL(req.url, "http://localhost").pathname;
      requests.push({ method: req.method, url: route, body: body ? JSON.parse(body) : undefined });
      const json = (value) => {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify(value));
      };
      if (req.url === "/event") {
        res.writeHead(200, { "content-type": "text/event-stream" });
        res.write(`data: ${JSON.stringify({ type: "server.connected", properties: {} })}\n\n`);
        streams.add(res);
        res.on("close", () => streams.delete(res));
        return;
      }
      if (req.url === "/config") return json({ model: "example/model-a" });
      if (req.url === "/config/providers") {
        return json({
          providers: [{ id: "example", name: "Example", models: { "model-a": { id: "model-a", name: "A" } } }],
          default: { example: "model-a" },
        });
      }
      if (req.url === "/agent") return json([{ name: "build", mode: "primary" }, { name: "plan", mode: "primary" }]);
      if (route === "/session" && req.method === "POST") return json({ id: "ses_created" });
      if (/\/message$/.test(route)) {
        prompts.push((text) => json({ parts: [{ type: "text", text }] }));
        return;
      }
      if (/\/abort$/.test(req.url)) return json(true);
      res.writeHead(404);
      res.end();
    });
  });
  return new Promise((resolve) => {
    server.listen(port, "127.0.0.1", () => {
      resolve({
        url: `http://127.0.0.1:${server.address().port}`,
        port: server.address().port,
        requests,
        finishPrompt: (text) => prompts.shift()(text),
        emit(event) {
          for (const res of streams) res.write(`data: ${JSON.stringify(event)}\n\n`);
        },
        close() {
          for (const res of streams) res.end();
          server.closeAllConnections?.();
          return new Promise((r) => server.close(() => r()));
        },
      });
    });
  });
}

/** Mock Agent Control endpoint collecting frames from the sidecar. */
function mockControl() {
  const frames = [];
  const sockets = [];
  const wss = new WebSocketServer({ port: 0, host: "127.0.0.1" });
  wss.on("connection", (ws, req) => {
    sockets.push({ ws, auth: req.headers.authorization });
    ws.on("message", (data) => frames.push(JSON.parse(String(data))));
  });
  return new Promise((resolve) => {
    wss.on("listening", () =>
      resolve({
        url: `ws://127.0.0.1:${wss.address().port}/api/v1/agents/control/ws`,
        frames,
        sockets,
        open: () => sockets.filter((s) => s.ws.readyState === 1),
        close: () => new Promise((r) => {
          for (const s of sockets) s.ws.terminate();
          wss.close(() => r());
        }),
      }),
    );
  });
}

function writeConfig(controlUrl, extra = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "preloop-opencode-sidecar-"));
  const file = path.join(dir, "opencode.json");
  fs.writeFileSync(file, JSON.stringify({
    preloop: { control: {
      runtime: "opencode",
      control_ws_url: controlUrl,
      bearer_token: "synthetic-token",
      runtime_principal_id: "principal-1",
      ...extra,
    } },
  }));
  return { dir, file };
}

async function waitFor(predicate, timeoutMs = 3000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise((r) => setTimeout(r, 20));
  }
  throw new Error("condition not met in time");
}

test("sidecar attaches to opencode serve, announces capabilities and runs a new-session turn", async () => {
  const opencode = await mockOpenCode();
  const control = await mockControl();
  const { dir, file } = writeConfig(control.url);
  const handle = await runSidecar({
    configPath: file,
    serverUrl: opencode.url,
    workdir: dir,
    maintenance: false,
    lockPollMs: 50,
    log: () => {},
  });
  try {
    await waitFor(() => control.frames.some((f) => f.type === "presence"));
    assert.equal(control.sockets[0].auth, "Bearer synthetic-token");
    const presence = control.frames.find((f) => f.name === "capabilities");
    assert.ok(presence.payload.capability_ids.includes("start_new_session"));
    assert.ok(presence.payload.capability_ids.includes("set_mode"));
    assert.deepEqual(presence.payload.models, [{ id: "example/model-a", label: "Example: A" }]);
    assert.equal(presence.payload.current_model, "example/model-a");
    assert.equal(presence.payload.session_mode, "remote");

    control.sockets[0].ws.send(JSON.stringify({
      type: "command", name: "send_message", message_id: "cmd-1", payload: { text: "hello" },
    }));
    await waitFor(() => opencode.requests.some((r) => r.url === "/session/ses_created/message"));
    assert.ok(opencode.requests.some((r) => r.method === "POST" && r.url === "/session"));
    const prompt = opencode.requests.find((r) => r.url === "/session/ses_created/message");
    assert.deepEqual(prompt.body.parts, [{ type: "text", text: "hello" }]);

    // Events from the stream drive busy/idle: a follow-up queues, idle completes.
    await waitFor(() => handle.plugin.isSessionBusy("ses_created"));
    opencode.emit({ type: "message.updated", properties: { info: { id: "m1", role: "assistant" } } });
    opencode.emit({ type: "message.part.updated",
      properties: { part: { type: "text", text: "hi there", sessionID: "ses_created", messageID: "m1" } } });
    control.sockets[0].ws.send(JSON.stringify({
      type: "command", name: "send_message", message_id: "cmd-2",
      payload: { runtime_session_id: "ses_created", text: "and then" },
    }));
    await waitFor(() => control.frames.some((f) => f.payload?.kind === "prompt_queued"));
    opencode.emit({ type: "session.idle", properties: { sessionID: "ses_created" } });
    opencode.finishPrompt("hi there");
    await waitFor(() => opencode.requests.filter((r) => r.url === "/session/ses_created/message").length === 2);
    opencode.finishPrompt("second reply");
    await waitFor(() => control.frames.some((f) => f.payload?.kind === "prompt_dequeued"));
    const completed = control.frames.find((f) => f.payload?.kind === "turn_completed");
    assert.equal(completed.payload.final_text, "hi there");

    // Permission asked on the stream: reported, but bridged by the child plugin.
    opencode.emit({ type: "permission.asked",
      properties: { id: "p1", sessionID: "ses_created", permission: "bash", patterns: ["make"] } });
    await waitFor(() => control.frames.some((f) => f.payload?.kind === "waiting_input"));
    assert.ok(!opencode.requests.some((r) => r.url.includes("/permissions/")));
  } finally {
    handle.stop();
    await control.close();
    await opencode.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("sidecar yields Agent Control to a connected window and takes it back", async () => {
  const opencode = await mockOpenCode();
  const control = await mockControl();
  const { dir, file } = writeConfig(control.url);
  const handle = await runSidecar({
    configPath: file, serverUrl: opencode.url, workdir: dir,
    maintenance: false, lockPollMs: 30, log: () => {},
  });
  try {
    await waitFor(() => control.open().length === 1);
    // A live process other than this one (the test runner parent) acts as the window.
    const release = registerWindowLock(process.ppid);
    assert.deepEqual(liveWindowLocks(), [process.ppid]);
    await waitFor(() => control.open().length === 0);
    assert.equal(handle.plugin.isActive(), false);
    release();
    await waitFor(() => control.open().length === 1, 5000);
  } finally {
    handle.stop();
    await control.close();
    await opencode.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("sidecar spawns opencode serve on 127.0.0.1 with the child marker", async () => {
  const control = await mockControl();
  const { dir, file } = writeConfig(control.url, { opencode_bin: "/opt/example/opencode" });
  let opencode;
  let spawnCall;
  const spawnImpl = (bin, args, options) => {
    spawnCall = { bin, args, options };
    const child = new EventEmitter();
    child.exitCode = null;
    child.kill = () => {
      child.exitCode = 0;
      return true;
    };
    void mockOpenCode(Number(args[args.indexOf("--port") + 1])).then((server) => (opencode = server));
    return child;
  };
  const handle = await runSidecar({
    configPath: file, workdir: dir, maintenance: false, spawnImpl, log: () => {},
    onChildExit: () => {},
  });
  try {
    assert.equal(spawnCall.bin, "/opt/example/opencode");
    assert.deepEqual(spawnCall.args.slice(0, 3), ["serve", "--hostname", "127.0.0.1"]);
    assert.equal(spawnCall.options.env.PRELOOP_OPENCODE_SIDECAR_CHILD, "1");
    assert.equal(spawnCall.options.cwd, dir);
    assert.match(handle.serverUrl, /^http:\/\/127\.0\.0\.1:\d+$/);
  } finally {
    handle.stop();
    await control.close();
    await opencode?.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("sidecar refuses a broken config with SidecarConfigError and the CLI exits 78", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "preloop-opencode-bad-"));
  const file = path.join(dir, "opencode.json");
  fs.writeFileSync(file, JSON.stringify({ preloop: { control: { runtime: "opencode", control_ws_url: "wss://example.com/x" } } }));
  try {
    await assert.rejects(runSidecar({ configPath: file, maintenance: false, log: () => {} }), SidecarConfigError);
    const env = { ...process.env, PRELOOP_DISABLE_TELEMETRY: "true" };
    delete env.PRELOOP_OPENCODE_CONTROL_CONFIG;
    for (const args of [
      [path.join(distDir, "index.js"), "run", "--config", file],
      [path.join(distDir, "cli.js"), "sidecar", "--config", file],
    ]) {
      const result = spawnSync(process.execPath, args, { env, encoding: "utf8", timeout: 10000 });
      assert.equal(result.status, 78, result.stdout + result.stderr);
      assert.match(result.stdout, /bearer_token is required/);
    }
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("consumeSse parses data frames split across chunks", async () => {
  const events = [];
  const encoder = new TextEncoder();
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(encoder.encode('data: {"type":"session.idle","prop'));
      controller.enqueue(encoder.encode('erties":{"sessionID":"s"}}\n\n: comment\n\ndata: nope\n\n'));
      controller.close();
    },
  });
  await consumeSse(stream, (event) => events.push(event));
  assert.deepEqual(events, [{ type: "session.idle", properties: { sessionID: "s" } }]);
});
