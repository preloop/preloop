import { realpathSync } from "node:fs";
// Sidecar command dispatch against a fake Codex client. No websocket.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";

import {
  PreloopCodexSidecar,
  MAX_COMMAND_RECEIPTS,
  controlAuthHeaders,
  resolveResumeSessionId,
  resolveTargetSessionId,
} from "../dist/index.js";
import { WorkspaceManager } from "../dist/workspace.js";

const baseConfig = {
  enabled: true,
  protocol: "preloop.agent_control.v1",
  runtime: "codex",
  control_ws_url: "wss://example.preloop.ai/api/v1/agents/control/ws",
  bearer_token: "agt_secret",
  runtime_principal_id: "codex-1",
  workspace_root: realpathSync(os.tmpdir()),
  observer_enabled: false,
};

function abortError() {
  const error = new Error("aborted");
  error.name = "AbortError";
  return error;
}

function makeEchoFactory(state) {
  let next = 0;
  return () => ({
    startThread(options) {
      next += 1;
      const id = `thread-${next}`;
      state.starts.push({ id, options });
      return makeThread(state, id);
    },
    resumeThread(id, options) {
      state.resumes.push({ id, options });
      return makeThread(state, id);
    },
  });
}

function makeThread(state, id) {
  return {
    id,
    async run(input) {
      state.runs += 1;
      state.texts.push(input);
      return {
        finalResponse: `ok: ${input}`,
        usage: { input_tokens: 2, output_tokens: 4 },
      };
    },
  };
}

function makeSidecar() {
  const state = { texts: [], runs: 0, starts: [], resumes: [] };
  const sidecar = new PreloopCodexSidecar(undefined, makeEchoFactory(state));
  sidecar.configure(baseConfig);
  return { sidecar, state };
}

test("send_message with start_new_session returns reply_text as command_result", async () => {
  const { sidecar, state } = makeSidecar();
  const socket = fakeSocket();
  await sidecar.handleFrame(
    socket,
    JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "m-1",
      payload: { text: "deploy the fix", start_new_session: true },
    }),
  );
  assert.equal(socket.responses.length, 1);
  assert.equal(socket.responses[0].name, "command_result");
  assert.equal(socket.responses[0].payload.reply_text, "ok: deploy the fix");
  assert.equal(socket.responses[0].payload.status, "completed");
  assert.equal(socket.responses[0].payload.session_id, "thread-1");
  assert.deepEqual(socket.responses[0].payload.metadata.usage, {
    input_tokens: 2,
    output_tokens: 4,
  });
  assert.equal(state.starts.length, 1);
  assert.equal(state.starts[0].options.workingDirectory, realpathSync(os.tmpdir()));
  assert.equal(state.runs, 1);
  sidecar.stop();
});

test("a redelivered command id replays the outcome and does not call the SDK", async () => {
  const { sidecar, state } = makeSidecar();
  const socket = fakeSocket();
  const frame = JSON.stringify({
    type: "command",
    name: "send_message",
    message_id: "ok-1",
    payload: { text: "once", start_new_session: true },
  });
  await sidecar.handleFrame(socket, frame);
  await sidecar.handleFrame(socket, frame);
  assert.equal(socket.responses.length, 2);
  assert.equal(socket.responses[0].name, "command_result");
  assert.equal(socket.responses[1].name, "command_result");
  assert.equal(socket.responses[1].payload.reply_text, "ok: once");
  assert.equal(state.runs, 1);
  assert.equal(state.starts.length, 1);
  sidecar.stop();
});

test("a second message to the same session id does not start another thread", async () => {
  const { sidecar, state } = makeSidecar();
  const first = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { text: "one", start_new_session: true },
  });
  const second = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { text: "two", target_session_id: first.session_id },
  });
  assert.equal(first.reply_text, "ok: one");
  assert.equal(second.reply_text, "ok: two");
  assert.equal(second.session_id, "thread-1");
  assert.equal(state.starts.length, 1);
  assert.equal(state.resumes.length, 0);
  assert.equal(state.runs, 2);
  sidecar.stop();
});

test("a message naming an unknown session id resumes it", async () => {
  const { sidecar, state } = makeSidecar();
  const outcome = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: {
      text: "continue",
      metadata: { session_id: "persisted-thread" },
    },
  });
  assert.equal(outcome.reply_text, "ok: continue");
  assert.equal(outcome.session_id, "persisted-thread");
  assert.equal(state.resumes.length, 1);
  assert.equal(state.resumes[0].id, "persisted-thread");
  assert.equal(state.starts.length, 0);
  sidecar.stop();
});

test("interrupt aborts a running turn", async () => {
  let notifyStarted;
  const started = new Promise((resolve) => {
    notifyStarted = resolve;
  });
  const state = { runs: 0, aborts: 0 };
  const sidecar = new PreloopCodexSidecar(undefined, () => ({
    startThread() {
      return {
        id: "thread-live",
        run(_input, options) {
          state.runs += 1;
          notifyStarted();
          return new Promise((_resolve, reject) => {
            const fail = () => {
              state.aborts += 1;
              reject(abortError());
            };
            if (options?.signal?.aborted) {
              fail();
              return;
            }
            options?.signal?.addEventListener("abort", fail, { once: true });
          });
        },
      };
    },
    resumeThread() {
      throw new Error("unexpected resume");
    },
  }));
  sidecar.configure(baseConfig);
  const pending = sidecar.dispatch({
    type: "command",
    name: "send_message",
    message_id: "run-1",
    payload: { text: "go", start_new_session: true },
  });
  await started;
  const marker = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: {
      interrupt: true,
      target_session_id: "11111111-2222-4333-8444-555555555555",
      session_source_id: "thread-live",
    },
  });
  assert.equal(marker, "interrupted");
  const outcome = await pending;
  assert.equal(outcome.stopped, true);
  assert.equal(state.runs, 1);
  assert.equal(state.aborts, 1);
  sidecar.stop();
});

test("empty text is rejected", async () => {
  const { sidecar } = makeSidecar();
  await assert.rejects(
    () =>
      sidecar.dispatch({
        type: "command",
        name: "send_message",
        payload: { text: "   ", start_new_session: true },
      }),
    /non-empty text/,
  );
  sidecar.stop();
});

test("replay of a failed command resends the error and does not call the SDK", async () => {
  const { sidecar, state } = makeSidecar();
  const socket = fakeSocket();
  const failed = JSON.stringify({
    type: "command",
    name: "send_message",
    message_id: "fail-1",
    payload: { text: "   " },
  });
  await sidecar.handleFrame(socket, failed);
  await sidecar.handleFrame(socket, failed);
  assert.equal(socket.responses.length, 2);
  assert.equal(socket.responses[1].name, "command_error");
  assert.match(socket.responses[1].payload.error, /non-empty text/);
  assert.equal(state.runs, 0);
  sidecar.stop();
});

test("resolveTargetSessionId checks payload then metadata keys", () => {
  assert.equal(
    resolveTargetSessionId({ target_session_id: "a", session_reference: "b" }),
    "a",
  );
  assert.equal(
    resolveTargetSessionId({ metadata: { session_id: "from-meta" } }),
    "from-meta",
  );
  assert.equal(resolveTargetSessionId({ metadata: {} }), undefined);
});

test("resolveResumeSessionId prefers session_source_id when present", () => {
  assert.equal(
    resolveResumeSessionId({
      target_session_id: "preloop-uuid",
      session_source_id: "codex-native",
    }),
    "codex-native",
  );
});

test("controlAuthHeaders uses Authorization Bearer, not a query token", () => {
  assert.equal(controlAuthHeaders("agt_secret").Authorization, "Bearer agt_secret");
});

test("persistent_checkout runs in the prepared checkout and reports workspace_path", async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "preloop-codex-ws-"));
  const state = { texts: [], runs: 0, starts: [], resumes: [] };
  const gitState = { dirty: new Set() };
  const manager = new WorkspaceManager(
    { workspace_root: root },
    fakeGit(gitState),
  );
  const sidecar = new PreloopCodexSidecar(
    undefined,
    makeEchoFactory(state),
    undefined,
    manager,
  );
  sidecar.configure({ ...baseConfig, workspace_root: root });
  const socket = fakeSocket();
  const checkout = path.join(root, "example", "repo");
  await sidecar.handleFrame(
    socket,
    JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "ws-1",
      payload: {
        text: "review the change",
        start_new_session: true,
        metadata: {
          workspace: {
            mode: "persistent_checkout",
            repository_url: "https://github.com/example/repo.git",
            repository_slug: "example/repo",
            default_branch: "main",
            ref: "feature",
            sha: "a".repeat(40),
          },
        },
      },
    }),
  );
  assert.equal(state.starts.length, 1);
  assert.equal(state.starts[0].options.workingDirectory, checkout);
  assert.equal(socket.responses.length, 2);
  assert.equal(socket.responses[0].name, "command_result");
  assert.equal(socket.responses[0].payload.metadata.workspace_path, checkout);
  assert.deepEqual(socket.responses[0].payload.metadata.usage, {
    input_tokens: 2,
    output_tokens: 4,
  });
  assert.equal(socket.responses[1].type, "event");
  assert.equal(socket.responses[1].name, "session_activity");
  assert.equal(socket.responses[1].payload.workspace_path, checkout);
  assert.equal(socket.responses[1].payload.cwd, checkout);
  assert.equal(socket.responses[1].payload.runtime, "codex");
  sidecar.stop();
});

test("clone_less keeps workingDirectory on workspace_root", async () => {
  const { sidecar, state } = makeSidecar();
  const socket = fakeSocket();
  await sidecar.handleFrame(
    socket,
    JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "ws-clone-less",
      payload: {
        text: "review the diff",
        start_new_session: true,
        metadata: { workspace: { mode: "clone_less" } },
      },
    }),
  );
  assert.equal(state.starts.length, 1);
  assert.equal(state.starts[0].options.workingDirectory, realpathSync(os.tmpdir()));
  assert.equal(socket.responses.length, 1);
  assert.equal(socket.responses[0].name, "command_result");
  assert.equal(socket.responses[0].payload.metadata.workspace_path, undefined);
  sidecar.stop();
});

test("spawn_worktree on a persistent checkout is command_error and does not run git", async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "preloop-codex-ws-"));
  const state = { texts: [], runs: 0, starts: [], resumes: [] };
  const gitState = { dirty: new Set(), calls: 0 };
  const manager = new WorkspaceManager(
    { workspace_root: root },
    async (args, options) => {
      gitState.calls += 1;
      return fakeGit(gitState)(args, options);
    },
  );
  const sidecar = new PreloopCodexSidecar(
    undefined,
    makeEchoFactory(state),
    undefined,
    manager,
  );
  sidecar.configure({ ...baseConfig, workspace_root: root });
  const socket = fakeSocket();
  await sidecar.handleFrame(
    socket,
    JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "ws-worktree",
      payload: {
        text: "review the change",
        start_new_session: true,
        spawn_worktree: true,
        metadata: {
          workspace: {
            mode: "persistent_checkout",
            repository_url: "https://github.com/example/repo.git",
            repository_slug: "example/repo",
            default_branch: "main",
            sha: "a".repeat(40),
          },
        },
      },
    }),
  );
  assert.equal(socket.responses.length, 1);
  assert.equal(socket.responses[0].name, "command_error");
  assert.match(socket.responses[0].payload.error, /does not create git worktrees/);
  assert.equal(state.starts.length, 0);
  assert.equal(gitState.calls, 0);
  sidecar.stop();
});

test("spawn_worktree without a persistent checkout is command_error", async () => {
  const { sidecar, state } = makeSidecar();
  const socket = fakeSocket();
  await sidecar.handleFrame(
    socket,
    JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "ws-worktree-clone-less",
      payload: {
        text: "review the diff",
        start_new_session: true,
        metadata: {
          workspace: { mode: "clone_less" },
          spawn_worktree: true,
        },
      },
    }),
  );
  assert.equal(socket.responses.length, 1);
  assert.equal(socket.responses[0].name, "command_error");
  assert.match(socket.responses[0].payload.error, /does not create git worktrees/);
  assert.equal(state.starts.length, 0);
  sidecar.stop();
});

test("a dirty persistent checkout fails as command_error and does not start a thread", async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "preloop-codex-ws-"));
  const checkout = path.join(root, "example", "repo");
  await fs.mkdir(path.join(checkout, ".git"), { recursive: true });
  const state = { texts: [], runs: 0, starts: [], resumes: [] };
  const manager = new WorkspaceManager(
    { workspace_root: root },
    fakeGit({ dirty: new Set([checkout]) }),
  );
  const sidecar = new PreloopCodexSidecar(
    undefined,
    makeEchoFactory(state),
    undefined,
    manager,
  );
  sidecar.configure({ ...baseConfig, workspace_root: root });
  const socket = fakeSocket();
  await sidecar.handleFrame(
    socket,
    JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "ws-dirty",
      payload: {
        text: "review the change",
        start_new_session: true,
        metadata: {
          workspace: {
            mode: "persistent_checkout",
            repository_url: "https://github.com/example/repo.git",
            repository_slug: "example/repo",
            default_branch: "main",
            sha: "a".repeat(40),
          },
        },
      },
    }),
  );
  assert.equal(socket.responses.length, 1);
  assert.equal(socket.responses[0].name, "command_error");
  assert.match(socket.responses[0].payload.error, /uncommitted changes/);
  assert.equal(state.starts.length, 0);
  sidecar.stop();
});

function fakeGit(state) {
  return async (args, options) => {
    const command = gitSubcommand(args);
    if (command === "clone") {
      const dest = path.resolve(options.cwd ?? "", args[args.length - 1]);
      await fs.mkdir(path.join(dest, ".git"), { recursive: true });
      return { stdout: "", stderr: "", code: 0 };
    }
    if (command === "status") {
      const dirty = state.dirty.has(options.cwd);
      return { stdout: dirty ? " M README.md\n" : "", stderr: "", code: 0 };
    }
    if (command === "config" && args.includes("--get")) {
      return { stdout: "", stderr: "", code: 1 };
    }
    return { stdout: "", stderr: "", code: 0 };
  };
}

function gitSubcommand(args) {
  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index];
    if (arg === "-c" || arg === "-C") {
      index += 1;
      continue;
    }
    if (arg === "--") {
      break;
    }
    if (arg.startsWith("-")) {
      continue;
    }
    return arg;
  }
  return args[0];
}

function fakeSocket({ open = true } = {}) {
  const sent = [];
  return {
    sent,
    get responses() { return sent.filter(frame => frame.name !== "command_ack"); },
    OPEN: 1,
    readyState: open ? 1 : 3,
    send(data) {
      sent.push(JSON.parse(data));
    },
  };
}

test("durable employee receipt replays after sidecar restart without effects", async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), "preloop-employee-"));
  try {
    const config = { ...baseConfig, employee_state_path: path.join(directory, "state.json") };
    const state = { starts: [], resumes: [], runs: 0, texts: [] };
    const command = {type: "command", name: "send_message", message_id: "durable-example",
      payload: {text: "review", start_new_session: true}};
    const replies = [];
    const socket = {OPEN: 1, readyState: 1, send: value => replies.push(JSON.parse(value))};
    const first = new PreloopCodexSidecar(undefined, makeEchoFactory(state));
    first.configure(config);
    await first.handleFrame(socket, JSON.stringify(command));
    const restarted = new PreloopCodexSidecar(undefined, makeEchoFactory(state));
    restarted.configure(config);
    await restarted.handleFrame(socket, JSON.stringify(command));
    assert.equal(state.runs, 1);
    const results = replies.filter(frame => frame.name === "command_result");
    assert.equal(results.length, 2);
    assert.equal(results[0].payload.native_session_id, results[1].payload.native_session_id);
    const stored = await fs.readFile(config.employee_state_path, "utf8");
    assert.equal(stored.includes(config.bearer_token), false);
  } finally { await fs.rm(directory, {recursive: true, force: true}); }
});

test("receipt ledger refuses the same principal under another managed identity or origin", async () => {
 const directory = await fs.mkdtemp(path.join(os.tmpdir(), "preloop-receipt-scope-"));
 try {
  const config = {...baseConfig, managed_agent_id:"owned-agent", employee_state_path:path.join(directory,"ledger.json")};
  const state = {starts:[], resumes:[], runs:0, texts:[]};
  const command = JSON.stringify({type:"command", name:"send_message", message_id:"scoped-receipt", payload:{text:"synthetic", start_new_session:true}});
  const first = new PreloopCodexSidecar(undefined, makeEchoFactory(state));
  first.configure(config);
  await first.handleFrame(fakeSocket(),command);
  for (const override of [{managed_agent_id:"other-agent"},{control_ws_url:"wss://foreign.example.com/api/v1/agents/control/ws"}]) {
   const changed = new PreloopCodexSidecar(undefined, makeEchoFactory(state));
   changed.configure({...config,...override});
   await assert.rejects(changed.handleFrame(fakeSocket(),command),/account origin mismatch/);
  }
  assert.equal(state.runs,1);
 } finally {await fs.rm(directory,{recursive:true,force:true});}
});


test("ordinary sidecar evicts in memory and does not stop at the receipt cap", async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), "codex-ordinary-receipts-"));
  try {
    const configPath = path.join(directory, "preloop-control.json");
    const state = { texts: [], runs: 0, starts: [], resumes: [] };
    const sidecar = new PreloopCodexSidecar(configPath, makeEchoFactory(state));
    sidecar.configure({ ...baseConfig });
    const memory = new Map();
    for (let index = 0; index < MAX_COMMAND_RECEIPTS; index += 1) {
      memory.set(`old-${index}`, {
        name: "command_result",
        payload: { status: "completed", reply_text: `old-${index}` },
      });
    }
    sidecar.memoryOutcomes = memory;
    const socket = fakeSocket();
    await sidecar.handleFrame(socket, JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "fresh",
      payload: { text: "still runs", start_new_session: true },
    }));
    assert.equal(socket.sent.at(-1).name, "command_result");
    assert.equal(state.runs, 1);
    assert.equal(sidecar.memoryOutcomes.has("old-0"), false);
    assert.equal(sidecar.memoryOutcomes.has("fresh"), true);
    await sidecar.handleFrame(socket, JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "old-1",
    }));
    assert.equal(socket.sent.at(-1).name, "command_result");
    assert.equal(socket.sent.at(-1).payload.reply_text, "old-1");
    assert.equal(state.runs, 1);
    await assert.rejects(fs.access(configPath + ".employees.json"));
    assert.equal(sidecar.controlConfig.employee_state_path, undefined);
  } finally {
    await fs.rm(directory, { recursive: true, force: true });
  }
});

test("full durable receipt ledger rejects new work and preserves replay after restart", async () => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), "codex-full-ledger-"));
  const ledger = path.join(directory, "ledger.json");
  const config = {...baseConfig, managed_agent_id: "owned-agent", employee_state_path: ledger};
  const outcomes = Array.from({length: MAX_COMMAND_RECEIPTS}, (_, index) => [
    `receipt-${index}`,
    {name: "command_result", payload: {status: "completed", reply_text: `original-${index}`}},
  ]);
  const original = JSON.stringify({principal: config.runtime_principal_id,
    managedAgent: config.managed_agent_id, controlURL: config.control_ws_url, outcomes});
  await fs.writeFile(ledger, original);
  const state = {texts: [], runs: 0, starts: [], resumes: []};
  try {
    for (let restart = 0; restart < 2; restart += 1) {
      const sidecar = new PreloopCodexSidecar(undefined, makeEchoFactory(state));
      sidecar.configure(config);
      const socket = fakeSocket();
      await sidecar.handleFrame(socket, JSON.stringify({type: "command", name: "send_message",
        message_id: "new-command", payload: {text: "must not execute", start_new_session: true}}));
      assert.equal(socket.responses[0].name, "command_error");
      assert.match(socket.responses[0].payload.error, /ledger is full/);
      for (const id of ["receipt-0", `receipt-${MAX_COMMAND_RECEIPTS - 1}`]) {
        await sidecar.handleFrame(socket, JSON.stringify({type: "command", name: "send_message", message_id: id}));
        assert.equal(socket.sent.at(-1).name, "command_result");
        assert.equal(socket.sent.at(-1).payload.reply_text, `original-${id.slice(8)}`);
      }
      assert.equal(await fs.readFile(ledger, "utf8"), original);
    }
    assert.equal(state.runs, 0);
    assert.equal(state.starts.length, 0);
  } finally { await fs.rm(directory, {recursive: true, force: true}); }
});

test("presence lists owned threads as reachable", async () => {
  const { sidecar } = makeSidecar();
  const early = [];
  sidecar.sendEnvelope = (envelope) => early.push(envelope);
  assert.deepEqual(sidecar.reachableSessionIds(), []);
  await sidecar.handleFrame(
    fakeSocket(),
    JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "m-reach",
      payload: { text: "go", start_new_session: true },
    }),
  );
  assert.deepEqual(sidecar.reachableSessionIds(), ["thread-1"]);
  // Opening the thread republishes presence without waiting for a heartbeat.
  const presence = early.filter(frame => frame.type === "presence");
  assert.equal(presence.length, 1);
  assert.deepEqual(presence[0].payload.reachable_session_ids, ["thread-1"]);

  const sent = [];
  sidecar.sendEnvelope = (envelope) => sent.push(envelope);
  sidecar.launcher.notifyStatus = () => {};
  sidecar.broadcastMode();
  assert.equal(sent[0].name, "session_mode");
  assert.deepEqual(sent[0].payload.reachable_session_ids, ["thread-1"]);
  sidecar.stop();
});

function fakeAppServer(reachable = ["tui-thread"]) {
  const calls = { turns: [], interrupts: [] };
  const driver = {
    calls,
    listeners: {},
    setListeners(listeners) { Object.assign(driver.listeners, listeners); },
    reachableThreadIds: () => [...reachable],
    isReachable: (id) => !!id && reachable.includes(id),
    async sendTurn(threadId, text) {
      calls.turns.push({ threadId, text });
      return { finalResponse: `tui: ${text}`, usage: null, turnId: "turn-1", steered: false };
    },
    async interrupt(threadId) { calls.interrupts.push(threadId); },
    stop() {},
  };
  return driver;
}

test("send_message for a reachable TUI thread uses the app-server client, not the SDK", async () => {
  const state = { texts: [], runs: 0, starts: [], resumes: [] };
  const appServer = fakeAppServer();
  const sidecar = new PreloopCodexSidecar(undefined, makeEchoFactory(state), undefined, undefined, appServer);
  sidecar.configure(baseConfig);
  const outcome = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    message_id: "m-tui",
    payload: { text: "run the tests", session_source_id: "tui-thread", runtime_session_id: "rs-1" },
  });
  assert.deepEqual(appServer.calls.turns, [{ threadId: "tui-thread", text: "run the tests" }]);
  assert.equal(outcome.reply_text, "tui: run the tests");
  assert.equal(outcome.session_id, "tui-thread");
  assert.equal(state.resumes.length, 0, "a live TUI thread is never resumed through the SDK");
  assert.equal(state.starts.length, 0);

  await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { interrupt: true, session_mode: "existing", session_source_id: "tui-thread" },
  });
  assert.deepEqual(appServer.calls.interrupts, ["tui-thread"]);

  // start_new_session still goes to the SDK.
  await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { text: "fresh", start_new_session: true, session_source_id: "tui-thread" },
  });
  assert.equal(state.starts.length, 1);
  assert.equal(appServer.calls.turns.length, 1);
  sidecar.stop();
});

test("presence lists loaded app-server TUI threads as reachable and forwards their progress", async () => {
  const appServer = fakeAppServer(["tui-thread"]);
  const sidecar = new PreloopCodexSidecar(undefined, makeEchoFactory({ texts: [], runs: 0, starts: [], resumes: [] }), undefined, undefined, appServer);
  sidecar.configure(baseConfig);
  assert.deepEqual(sidecar.reachableSessionIds(), ["tui-thread"]);
  const sent = [];
  sidecar.sendEnvelope = (envelope) => sent.push(envelope);
  sidecar.launcher.notifyStatus = () => {};
  appServer.listeners.onReachableChanged(["tui-thread"]);
  assert.equal(sent[0].name, "session_mode");
  assert.deepEqual(sent[0].payload.reachable_session_ids, ["tui-thread"]);
  appServer.listeners.onEvent("tui-thread", { kind: "assistant_delta", turn_id: "t1", item_id: "m1", delta: "Hi" });
  appServer.listeners.onEvent("tui-thread", { kind: "assistant_delta", turn_id: "t1", item_id: "m1", delta: " there" });
  assert.equal(sent.length, 1, "per-token deltas are merged, not sent one by one");
  appServer.listeners.onEvent("tui-thread", { kind: "tool_start", turn_id: "t1", call_id: "c1", tool_name: "exec_command", command: "ls" });
  assert.equal(sent[1].type, "event");
  assert.equal(sent[1].name, "session_progress");
  assert.equal(sent[1].payload.session_source_id, "tui-thread");
  assert.equal(sent[1].payload.kind, "assistant_delta");
  assert.equal(sent[1].payload.delta, "Hi there");
  assert.equal(sent[2].payload.kind, "tool_start", "order is kept: the delta flushes before the tool row");
  appServer.listeners.onEvent("tui-thread", { kind: "assistant_delta", turn_id: "t1", item_id: "m2", delta: "Done" });
  await new Promise((resolve) => setTimeout(resolve, 300));
  assert.equal(sent[3].payload.delta, "Done", "a lone delta is flushed by the timer");
  assert.deepEqual(
    sent.slice(1).map((envelope) => envelope.payload.seq),
    [1, 2, 3],
    "each thread numbers its progress events so a viewer can see a gap",
  );
  appServer.listeners.onEvent("other-thread", { kind: "turn_started", turn_id: "t9" });
  assert.equal(sent[4].payload.seq, 1, "the counter is per thread");
  sidecar.stop();
});


test("an expired prompt never starts a harness turn", async () => {
  const { sidecar, state } = makeSidecar();
  try {
    await assert.rejects(sidecar.dispatch({ type: "command", name: "send_message", message_id: "expired-example", expires_at: "2000-01-01T00:00:00Z", payload: { text: "Example" } }), /expired/);
    assert.deepEqual(state.texts, []);
  } finally { sidecar.stop(); }
});


test("a new conversation does not take over an unrelated local terminal", async () => {
  const { sidecar } = makeSidecar();
  sidecar.launcher.mode = "local";
  let takeovers = 0;
  sidecar.takeOver = async () => { takeovers++; return "local-session"; };
  try {
    await sidecar.dispatch({ type: "command", name: "send_message", message_id: "new-example", payload: { text: "Example", start_new_session: true } });
    assert.equal(takeovers, 0);
  } finally { sidecar.stop(); }
});


test("acknowledges a received command before its turn completes", async () => {
  const { sidecar } = makeSidecar();
  const socket = fakeSocket();
  let finish;
  const gate = new Promise(resolve => { finish = resolve; });
  sidecar.dispatch = () => gate;
  const running = sidecar.handleFrame(socket, JSON.stringify({
    type: "command", name: "send_message", message_id: "pending-turn", payload: {text: "Continue"},
  }));
  try {
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(socket.sent.map(frame => frame.name), ["command_ack"]);
    assert.equal(socket.sent[0].payload.command_id, "pending-turn");
  } finally {
    finish("done");
    await running;
    sidecar.stop();
  }
});


test("an owned follow-up leaves an unrelated local launcher alone", async () => {
  const { sidecar } = makeSidecar();
  try {
    await sidecar.dispatch({type: "command", name: "send_message",
      payload: {text: "begin", start_new_session: true}});
    sidecar.launcher.mode = "local";
    sidecar.launcher.lastSessionId = "other-conversation";
    await sidecar.dispatch({type: "command", name: "send_message",
      payload: {text: "continue", target_session_id: "runtime-row", session_source_id: "thread-1"}});
    assert.equal(sidecar.launcher.mode, "local");
    assert.equal(sidecar.launcher.lastSessionId, "other-conversation");
  } finally { sidecar.stop(); }
});

test("a handed-over thread resumes in its previous directory", async () => {
  const { sidecar, state } = makeSidecar();
  const { SessionManager } = await import("../dist/sessions.js");
  sidecar.sessions = new SessionManager(baseConfig, sidecar.clientFactory);
  sidecar.sessions.restored.set("other-session", null);
  assert.equal(await sidecar.sessions.release(), undefined);
  assert.equal(sidecar.sessions.restored.has("other-session"), true);
  assert.equal(await sidecar.sessions.release("other-session"), "other-session");
  sidecar.sessions.restored.set("thread-1", "/previous-workspace");
  assert.deepEqual(sidecar.reachableSessionIds(), ["thread-1"]);
  await sidecar.dispatch({type: "command", name: "send_message",
    payload: {text: "follow up", session_source_id: "thread-1"}});
  assert.equal(state.starts.length, 0);
  assert.equal(state.resumes[0].id, "thread-1");
  assert.equal(state.resumes[0].options.workingDirectory, "/previous-workspace");
  sidecar.stop();
});

test("Codex validates the default for new Talk sessions and preserves an owned cwd", async () => {
  const { sidecar, state } = makeSidecar();
  try {
    sidecar.configure({ ...baseConfig, workspace_root: os.homedir() });
    for (const metadata of [undefined, { source: "flow_execution" }]) {
      await assert.rejects(sidecar.dispatch({
        type: "command", name: "send_message",
        payload: { start_new_session: true, text: "hello", metadata },
      }), /home directory/);
    }
    assert.deepEqual(state.starts, []);
    sidecar.sessions.restored.set("legacy-thread", os.homedir());
    const response = await sidecar.dispatch({
      type: "command", name: "send_message",
      payload: { session_source_id: "legacy-thread", text: "continue", working_directory: os.homedir() },
    });
    assert.equal(response.working_directory, os.homedir());
    assert.equal(response.reply_text, "ok: continue");
  } finally { sidecar.stop(); }
});

function liveCommand(overrides = {}) {
  return {
    type: "command", name: "send_message",
    payload: {
      text: "hello", target_session_id: "runtime-uuid", session_mode: "existing",
      session_source_id: "tui-thread", metadata: { daemon_thread_id: "tui-thread" },
      ...overrides,
    },
  };
}

function liveSidecar(loaded = ["tui-thread"]) {
  const state = { texts: [], runs: 0, starts: [], resumes: [] };
  const server = fakeAppServer(loaded);
  server.refresh = async () => [...loaded];
  const sidecar = new PreloopCodexSidecar(undefined, makeEchoFactory(state), undefined, undefined, server);
  sidecar.configure(baseConfig);
  return { sidecar, state, server };
}

test("daemon presence separates SDK and launcher threads and clears on heartbeat", async (t) => {
  const loaded = ["tui-thread", "launcher", "thread-1"];
  const { sidecar } = liveSidecar(loaded);
  const frames = [];
  sidecar.sendEnvelope = (frame) => frames.push(frame);
  await sidecar.dispatch({ type: "command", name: "send_message", payload: { start_new_session: true, text: "new" } });
  sidecar.launcher.lastSessionId = "launcher";
  sidecar.launcher.hasLauncher = () => true;
  sidecar.launcher.mode = "local";
  sidecar.launcher.notifyStatus = () => {};
  sidecar.broadcastMode();
  const caps = sidecar.capabilitiesPayload(baseConfig);
  assert.deepEqual(caps.daemon_thread_ids, ["tui-thread"]);
  assert.deepEqual(new Set(caps.reachable_session_ids), new Set(loaded));
  assert.deepEqual(frames.at(-1).payload.daemon_thread_ids, ["tui-thread"]);
  let heartbeat;
  t.mock.method(globalThis, "setInterval", (callback) => { heartbeat = callback; });
  sidecar.startHeartbeat(baseConfig);
  loaded.length = 0;
  heartbeat();
  assert.equal(frames.at(-1).name, "heartbeat");
  assert.deepEqual(frames.at(-1).payload.daemon_thread_ids, []);
  for (const id of ["launcher", "thread-1"]) {
    loaded.push(id);
    await assert.rejects(sidecar.dispatch(liveCommand({
      session_source_id: id, metadata: { daemon_thread_id: id },
    })), /daemon/);
  }
});

test("daemon-bound commands require the exact native thread, never the runtime UUID", async () => {
  const { sidecar, server, state } = liveSidecar(["runtime-uuid", "tui-thread"]);
  const result = await sidecar.dispatch(liveCommand());
  assert.equal(result.session_id, "tui-thread");
  await sidecar.dispatch(liveCommand({ interrupt: true }));
  assert.deepEqual(server.calls.interrupts, ["tui-thread"]);
  for (const change of [
    { session_source_id: undefined },
    { session_source_id: "other" },
    { metadata: { daemon_thread_id: null } },
    { metadata: { daemon_thread_id: "" } },
    { start_new_session: true },
    { session_mode: "new" },
    { spawn_worktree: true },
  ]) {
    await assert.rejects(sidecar.dispatch(liveCommand(change)), /daemon/);
  }
  assert.equal(server.calls.turns.length, 1);
  assert.equal(state.runs, 0);
});

test("daemon-bound commands fail closed when a cached thread disappears", async () => {
  const { sidecar, server, state } = liveSidecar();
  server.refresh = async () => [];
  for (const interrupt of [false, true]) {
    await assert.rejects(sidecar.dispatch(liveCommand({ interrupt })), /daemon/);
  }
  assert.deepEqual(server.calls, { turns: [], interrupts: [] });
  assert.equal(state.runs, 0);
  const offline = makeSidecar();
  await assert.rejects(offline.sidecar.dispatch(liveCommand()), /daemon/);
  assert.deepEqual(offline.state.resumes, []);
});

test("daemon-bound commands respect approval hooks and recheck after preparation", async () => {
  const { sidecar, server } = liveSidecar();
  sidecar.requireApprovalHook = async () => { throw new Error("hook inactive"); };
  await assert.rejects(sidecar.dispatch(liveCommand()), /hook inactive/);
  sidecar.requireApprovalHook = async () => { server.refresh = async () => []; };
  await assert.rejects(sidecar.dispatch(liveCommand()), /daemon/);
  assert.deepEqual(server.calls.turns, []);
});
