// SessionManager routing against a fake Codex client (no SDK, no network).
import assert from "node:assert/strict";
import { test } from "node:test";

import { SessionManager, threadOptionsFor } from "../dist/sessions.js";

const baseConfig = {
  runtime: "codex",
  control_ws_url: "wss://example.preloop.ai/api/v1/agents/control/ws",
  bearer_token: "agt_secret",
  runtime_principal_id: "codex-1",
  workspace_root: "/tmp/workspace",
  codex_model: "gpt-test",
};

function makeFakeFactory(state) {
  return () => ({
    startThread(options) {
      const id = `thread-${state.threads.length + 1}`;
      const thread = makeThread(state, id, options);
      state.starts.push({ id, options });
      return thread;
    },
    resumeThread(id, options) {
      state.resumes.push({ id, options });
      return makeThread(state, id, options);
    },
  });
}

function makeThread(state, id, options) {
  const thread = {
    id,
    options,
    runs: 0,
    async run(input, runOptions) {
      thread.runs += 1;
      state.runs.push({ id, input, options });
      if (runOptions?.signal?.aborted) {
        throw abortError();
      }
      return {
        finalResponse: `echo: ${input}`,
        usage: { input_tokens: 3, output_tokens: 5, cached_input_tokens: 0, cache_write_input_tokens: 0, reasoning_output_tokens: 1 },
      };
    },
  };
  state.threads.push(thread);
  return thread;
}

function abortError() {
  const error = new Error("aborted");
  error.name = "AbortError";
  return error;
}

function makeManager(config = baseConfig) {
  const state = { threads: [], starts: [], resumes: [], runs: [] };
  const manager = new SessionManager(config, makeFakeFactory(state));
  return { manager, state };
}

test("start_new_session starts a thread in workspace_root and returns the reply", async () => {
  const { manager, state } = makeManager();
  const outcome = await manager.sendMessage({
    text: "hello",
    startNewSession: true,
  });
  assert.equal(outcome.reply_text, "echo: hello");
  assert.equal(outcome.session_id, "thread-1");
  assert.equal(outcome.usage.output_tokens, 5);
  assert.equal(state.starts.length, 1);
  assert.equal(state.starts[0].options.workingDirectory, "/tmp/workspace");
  assert.equal(state.starts[0].options.sandboxMode, "workspace-write");
  assert.equal(state.starts[0].options.skipGitRepoCheck, true);
  assert.equal(state.starts[0].options.model, "gpt-test");
  assert.equal(state.starts[0].options.approvalPolicy, undefined);
  manager.stop();
});

test("a second message to the same session id runs on the same thread", async () => {
  const { manager, state } = makeManager();
  const first = await manager.sendMessage({ text: "one", startNewSession: true });
  const second = await manager.sendMessage({
    text: "two",
    targetSessionId: first.session_id,
  });
  assert.equal(second.reply_text, "echo: two");
  assert.equal(second.session_id, first.session_id);
  assert.equal(state.starts.length, 1);
  assert.equal(state.resumes.length, 0);
  assert.equal(state.runs.length, 2);
  manager.stop();
});

test("an unknown session id is resumed", async () => {
  const { manager, state } = makeManager();
  const outcome = await manager.sendMessage({
    text: "resume me",
    targetSessionId: "persisted-abc",
  });
  assert.equal(outcome.reply_text, "echo: resume me");
  assert.equal(outcome.session_id, "persisted-abc");
  assert.equal(state.starts.length, 0);
  assert.equal(state.resumes.length, 1);
  assert.equal(state.resumes[0].id, "persisted-abc");
  assert.equal(state.resumes[0].options.workingDirectory, "/tmp/workspace");
  manager.stop();
});

test("cwd overrides workspace_root", async () => {
  const { manager, state } = makeManager();
  await manager.sendMessage({
    text: "there",
    startNewSession: true,
    cwd: "/tmp/other",
  });
  assert.equal(state.starts[0].options.workingDirectory, "/tmp/other");
  manager.stop();
});

test("danger-full-access is refused unless codex_allow_full_access is set", () => {
  assert.throws(
    () =>
      threadOptionsFor({
        ...baseConfig,
        codex_sandbox_mode: "danger-full-access",
      }),
    /codex_allow_full_access/,
  );
  const allowed = threadOptionsFor({
    ...baseConfig,
    codex_sandbox_mode: "danger-full-access",
    codex_allow_full_access: true,
  });
  assert.equal(allowed.sandboxMode, "danger-full-access");
  const readOnly = threadOptionsFor({
    ...baseConfig,
    codex_sandbox_mode: "read-only",
  });
  assert.equal(readOnly.sandboxMode, "read-only");
});

test("interrupt aborts a running turn and the outcome is stopped", async () => {
  let notifyStarted;
  const started = new Promise((resolve) => {
    notifyStarted = resolve;
  });
  const state = { runs: 0 };
  const factory = () => ({
    startThread() {
      return {
        id: "thread-live",
        run(_input, options) {
          state.runs += 1;
          notifyStarted();
          return new Promise((_resolve, reject) => {
            const fail = () => reject(abortError());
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
  });
  const manager = new SessionManager(baseConfig, factory);
  const pending = manager.sendMessage({ text: "go", startNewSession: true });
  await started;
  await manager.interrupt("thread-live");
  const outcome = await pending;
  assert.equal(outcome.stopped, true);
  assert.equal(outcome.reply_text, "");
  assert.equal(outcome.session_id, "thread-live");
  assert.equal(state.runs, 1);
  manager.stop();
});

test("a second turn waits until the in-flight run finishes", async () => {
  let releaseFirst;
  const gate = new Promise((resolve) => {
    releaseFirst = resolve;
  });
  let runs = 0;
  const factory = () => ({
    startThread() {
      return {
        id: "thread-serial",
        async run(input) {
          runs += 1;
          if (runs === 1) {
            await gate;
          }
          return { finalResponse: `echo: ${input}`, usage: null };
        },
      };
    },
    resumeThread() {
      throw new Error("unexpected resume");
    },
  });
  const manager = new SessionManager(baseConfig, factory);
  const first = manager.sendMessage({ text: "one", startNewSession: true });
  await new Promise((resolve) => setTimeout(resolve, 20));
  const delivery = [];
  const second = manager.sendMessage({
    onDelivery: state => delivery.push(state),
    text: "two",
    targetSessionId: "thread-serial",
  });
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(runs, 1);
  assert.deepEqual(delivery, ["queued"]);
  const third = manager.sendMessage({ text: "three", targetSessionId: "thread-serial" });
  releaseFirst();
  assert.equal((await first).reply_text, "echo: one");
  assert.equal((await second).reply_text, "echo: two");
  assert.equal((await third).reply_text, "echo: three");
  assert.equal(runs, 3);
  assert.deepEqual(delivery, ["queued", "sent"]);
  manager.stop();
});

test("interrupt with no running turn reports the honest limitation", async () => {
  const { manager } = makeManager();
  await assert.rejects(
    () => manager.interrupt("some-tui-session"),
    /owned by the sidecar/,
  );
  manager.stop();
});

test("a hung turn rejects after turn_timeout_ms", async () => {
  const factory = () => ({
    startThread() {
      return {
        id: "thread-hung",
        run() {
          return new Promise(() => {});
        },
      };
    },
    resumeThread() {
      throw new Error("unexpected resume");
    },
  });
  const manager = new SessionManager(
    { ...baseConfig, turn_timeout_ms: 40 },
    factory,
  );
  await assert.rejects(
    () => manager.sendMessage({ text: "never", startNewSession: true }),
    /timed out after 40ms/,
  );
  manager.stop();
});

test("employee exact-command interrupt never aborts another task", async () => {
  const controllers = new Map();
  let next = 0;
  const manager = new SessionManager(baseConfig, () => ({
    startThread() {
      const id = `owned-${++next}`;
      return { id, run: (_text, options) => new Promise((_resolve, reject) => {
        controllers.set(id, options.signal);
        options.signal.addEventListener("abort", () => reject(abortError()));
      })};
    }, resumeThread() { throw new Error("unexpected resume"); },
  }));
  const first = manager.sendMessage({text:"first", commandId:"command-one", startNewSession:true});
  const second = manager.sendMessage({text:"second", commandId:"command-two", startNewSession:true});
  while (controllers.size < 2) await new Promise(resolve => setTimeout(resolve, 1));
  await manager.interrupt(undefined, "command-one");
  assert.equal((await first).stopped, true);
  assert.equal(controllers.get("owned-2").aborted, false);
  await assert.rejects(manager.interrupt(undefined, "forged-command"), /owned/);
  await manager.interrupt(undefined, "command-two");
  await second;
});

test("employee execution uses scoped gateway and bounded prompt", async () => {
  const configs = [];
  const state = { threads: [], starts: [], resumes: [], runs: [] };
  const manager = new SessionManager(baseConfig, config => {
    configs.push(config);
    return makeFakeFactory(state)();
  });
  await manager.sendMessage({text:"hello", startNewSession:true, metadata:{
    gateway:{api_key:"scoped-example", base_url:"https://example.com/openai/v1", model:"openai/example"},
    run_limits:{max_history_chars:100, timeout_seconds:10},
  }});
  assert.equal(configs[0].codex_gateway_api_key, "scoped-example");
  assert.equal(state.starts[0].options.model, "openai/example");
  await assert.rejects(manager.sendMessage({text:"too much context", startNewSession:true,
    metadata:{run_limits:{max_history_chars:2}}}), /context limit/);
});

test("spawn env registers an SDK session and records the final alias", async () => {
  const fs = await import("node:fs/promises");
  const os = await import("node:os");
  const path = await import("node:path");
  const home = await fs.mkdtemp(path.join(os.tmpdir(), "preloop-1552-"));
  const original = { home: process.env.HOME, alias: process.env.PRELOOP_SESSION_ALIAS, parent: process.env.PRELOOP_PARENT_SESSION_ID, fetch: globalThis.fetch };
  const requests = [];
  process.env.HOME = home;
  process.env.PRELOOP_SESSION_ALIAS = "brief";
  process.env.PRELOOP_PARENT_SESSION_ID = "11111111-2222-3333-4444-555555555555";
  globalThis.fetch = async (url, options) => {
    requests.push({url: String(url), body: JSON.parse(options.body)});
    return new Response(JSON.stringify({runtime_session_id:"99999999-2222-3333-4444-555555555555", alias:"brief-2", parent_session_id:process.env.PRELOOP_PARENT_SESSION_ID}), {status:200});
  };
  await fs.mkdir(path.join(home, ".preloop/sessions"), {recursive:true});
  await fs.writeFile(path.join(home, ".preloop/sessions/thread-1.json"), JSON.stringify({runtime_session_id:"99999999-2222-3333-4444-555555555555",alias:"brief-2",title_sent:true}));
  const { manager } = makeManager();
  try {
    await manager.sendMessage({text:"hello"});
    assert.equal(requests.length, 1);
    assert.equal(requests[0].body.alias, "brief");
    assert.equal(requests[0].body.parent_session_id, process.env.PRELOOP_PARENT_SESSION_ID);
    const file = JSON.parse(await fs.readFile(path.join(home, ".preloop/sessions/thread-1.json"), "utf8"));
    assert.equal(file.alias, "brief-2");
    assert.equal(file.title_sent, true, "preserve the hook first-prompt marker");
  } finally {
    manager.stop(); globalThis.fetch = original.fetch;
    for (const [key, value] of [["HOME", original.home], ["PRELOOP_SESSION_ALIAS", original.alias], ["PRELOOP_PARENT_SESSION_ID", original.parent]]) { if (value === undefined) delete process.env[key]; else process.env[key] = value; }
    await fs.rm(home, {recursive:true, force:true});
  }
});

test("registers a lazy native id before the first turn completes", async () => {
  const original = {alias:process.env.PRELOOP_SESSION_ALIAS, fetch:globalThis.fetch};
  process.env.PRELOOP_SESSION_ALIAS = "brief-lazy";
  let calls = 0;
  globalThis.fetch = async () => {calls++; return new Response(JSON.stringify({runtime_session_id:"99999999-2222-3333-4444-555555555555",alias:"brief-lazy"}));};
  let release;
  const gate = new Promise(resolve => {release = resolve;});
  let acknowledgeStart;
  const started = new Promise(resolve => {acknowledgeStart=resolve;});
  let id = null;
  const thread = {get id(){return id;}, async run(_text, options){id="lazy-native"; await options.onSessionStarted?.(id); acknowledgeStart(); await gate; return {finalResponse:"done",usage:null};}};
  const manager = new SessionManager(baseConfig, () => ({startThread:()=>thread, resumeThread:()=>thread}));
  const running = manager.sendMessage({text:"hello"});
  try {
    await started;
    assert.equal(calls,1,"alias must be registered while the worker is still running");
  } finally {
    release(); await running; manager.stop(); globalThis.fetch=original.fetch;
    if(original.alias===undefined) delete process.env.PRELOOP_SESSION_ALIAS; else process.env.PRELOOP_SESSION_ALIAS=original.alias;
  }
});

test("execution-scoped workers register with the execution credential", async () => {
  const original = {alias:process.env.PRELOOP_SESSION_ALIAS, fetch:globalThis.fetch};
  process.env.PRELOOP_SESSION_ALIAS = "brief-execution";
  let authorization;
  globalThis.fetch = async (_url, options) => {
    authorization = options.headers.Authorization;
    return new Response(JSON.stringify({runtime_session_id:"99999999-2222-3333-4444-555555555555",alias:"brief-execution"}));
  };
  const {manager} = makeManager();
  try {
    await manager.sendMessage({text:"hello", startNewSession:true, metadata:{gateway:{api_url:"https://example.preloop.ai",base_url:"https://example.preloop.ai/openai/v1",api_key:"flow_synthetic",model:"gpt-test"}}});
    assert.equal(authorization,"Bearer flow_synthetic");
  } finally {
    manager.stop(); globalThis.fetch=original.fetch;
    if(original.alias===undefined) delete process.env.PRELOOP_SESSION_ALIAS; else process.env.PRELOOP_SESSION_ALIAS=original.alias;
  }
});

test("a pre-start thread never exposes its temporary identity", async () => {
  let entered;
  const started = new Promise(resolve => { entered = resolve; });
  const thread = {id: null, run(_text, options) {
    return new Promise((_resolve, reject) => {
      options.signal.addEventListener("abort", () => {
        const error = new Error("aborted"); error.name = "AbortError"; reject(error);
      }, {once: true});
      entered();
    });
  }};
  const manager = new SessionManager(baseConfig, () => ({startThread: () => thread, resumeThread: () => thread}));
  const running = manager.sendMessage({text: "Example", startNewSession: true});
  try {
    await started;
    assert.deepEqual(manager.ownedSessionIds(), []);
    assert.equal(await manager.release(), undefined);
    assert.equal((await running).session_id, undefined);
  } finally {
    manager.stop();
    await running;
  }
});

test("releasing an established thread cannot orphan another starting thread", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response("{}", {status: 200});
  let count = 0;
  const signals = [];
  const rejecters = [];
  const manager = new SessionManager(baseConfig, () => ({
    startThread() {
      if (++count === 1) return {id: "established-example", async run() {return {finalResponse: "done", usage: null};}};
      return {id: null, run(_text, options) {
        signals.push(options.signal);
        return new Promise((_resolve, reject) => {
          rejecters.push(reject);
          options.signal.addEventListener("abort", () => {
            const error = new Error("aborted"); error.name = "AbortError"; reject(error);
          }, {once: true});
        });
      }};
    },
    resumeThread() {throw new Error("unexpected resume");},
  }));
  const pending = [];
  try {
    await manager.sendMessage({text: "First", startNewSession: true});
    pending.push(manager.sendMessage({text: "Second", startNewSession: true}));
    await new Promise(setImmediate);
    await manager.release("established-example");
    pending.push(manager.sendMessage({text: "Third", startNewSession: true}));
    await new Promise(setImmediate);
    assert.equal(signals.length, 2);
    manager.stop();
    assert.ok(signals.every(signal => signal.aborted), "shutdown must reach both starting threads");
  } finally {
    manager.stop();
    for (const reject of rejecters) reject(new Error("test cleanup"));
    await Promise.allSettled(pending);
    globalThis.fetch = originalFetch;
  }
});

test("two overlapping resumes run on the same native thread in order", async () => {
  const { manager, state } = makeManager();
  try {
    const turns = ["first", "second"].map(text => manager.sendMessage({
      text, targetSessionId: "runtime-row", resumeSessionId: "native-thread",
    }));
    const replies = await Promise.all(turns);
    assert.deepEqual(replies.map(turn => turn.session_id), ["native-thread", "native-thread"]);
    assert.deepEqual(state.runs.map(run => run.input), ["first", "second"]);
    assert.equal(state.resumes.length, 1);
    assert.equal(state.starts.length, 0);
  } finally { manager.stop(); }
});

test("a timed out Codex run cannot overlap its follow-up during cancellation", async () => {
  const runs = [];
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const thread = { id: "native-chat", async run(text) {
    runs.push(text);
    if (text === "first") await gate;
    return {finalResponse: "done"};
  }};
  const manager = new SessionManager({ ...baseConfig, turn_timeout_ms: 40 }, () => ({
    startThread: () => thread, resumeThread: () => thread,
  }));
  try {
    await assert.rejects(manager.sendMessage({text: "first"}), /timed out/);
    const followup = manager.sendMessage({text: "second", targetSessionId: thread.id});
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(runs, ["first"]);
    release();
    assert.equal((await followup).session_id, thread.id);
    assert.deepEqual(runs, ["first", "second"]);
  } finally { release(); manager.stop(); }
});

for (const [kind, metadata] of [
  ["Talk", undefined],
  ["Talk on a shared agent", { gateway: { base_url: "https://gateway.example.com" } }],
  ["a flow with a ten-minute budget", { source: "flow_execution", timeout_seconds: 600 }],
  ["an employee turn with a ten-minute budget", { run_limits: { timeout_seconds: 600 } }],
]) {
  test(`${kind} can finish after five minutes on the original Codex thread`, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const thread = {
      id: "long-thread",
      async run(input, { signal }) {
        t.mock.timers.tick(300_001);
        assert.equal(signal.aborted, false);
        return { finalResponse: "done", usage: null };
      },
    };
    const manager = new SessionManager(baseConfig, () => ({ startThread: () => thread }));
    try {
      assert.equal((await manager.sendMessage({ text: "run", metadata })).reply_text, "done");
      assert.deepEqual(manager.ownedSessionIds(), ["long-thread"]);
    } finally {
      manager.stop();
    }
  });
}
