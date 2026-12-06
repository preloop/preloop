import { realpathSync } from "node:fs";
// Sidecar command dispatch: routing, voice-as-text, interrupt, target keys.
import os from "node:os";
// dispatch() lazily builds its SessionManager from the configured config and
// injected query factory, so no websocket is needed here.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  PreloopClaudeSidecar,
  controlAuthHeaders,
  resolveResumeSessionId,
  resolveTargetSessionId,
} from "../dist/index.js";

const baseConfig = {
  enabled: true,
  protocol: "preloop.agent_control.v1",
  runtime: "claude_code",
  control_ws_url: "wss://example.preloop.ai/api/v1/agents/control/ws",
  bearer_token: "agt_secret",
  runtime_principal_id: "claude-code-1",
  observer_enabled: false,
  workspace_root: realpathSync(os.tmpdir()),
};

function makeEchoFactory(state) {
  return async ({ prompt }) => ({
    async interrupt() {
      state.interrupts += 1;
    },
    async *[Symbol.asyncIterator]() {
      yield { type: "system", subtype: "init", session_id: "session-1" };
      for await (const userMessage of prompt) {
        state.texts.push(userMessage.message.content);
        yield {
          type: "result", user_message_uuids: [userMessage.uuid],
          subtype: "success",
          session_id: "session-1",
          result: `ok: ${userMessage.message.content}`,
        };
      }
    },
  });
}

function makeSidecar() {
  const state = { texts: [], interrupts: 0 };
  const sidecar = new PreloopClaudeSidecar(undefined, makeEchoFactory(state));
  sidecar.configure(baseConfig);
  return { sidecar, state };
}

test("non-command envelopes are ignored", async () => {
  const { sidecar } = makeSidecar();
  const result = await sidecar.dispatch({ type: "status", name: "heartbeat" });
  assert.equal(result, undefined);
});

test("send_message text is delivered and reply text returned", async () => {
  const { sidecar, state } = makeSidecar();
  const result = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    message_id: "m-1",
    payload: { text: "deploy the fix" },
  });
  assert.equal(result, "ok: deploy the fix");
  assert.deepEqual(state.texts, ["deploy the fix"]);
  sidecar.stop();
});

test("start_new_session ignores a prior session id so the model is applied", async () => {
  const opened = [];
  const factory = async ({ prompt, options }) => {
    opened.push(options);
    return {
      async interrupt() {},
      async *[Symbol.asyncIterator]() {
        yield { type: "system", subtype: "init", session_id: "fresh-1" };
        for await (const userMessage of prompt) {
          yield {
            type: "result", user_message_uuids: [userMessage.uuid],
            subtype: "success",
            result: `ok: ${userMessage.message.content}`,
            usage: { input_tokens: 1, output_tokens: 1 },
            total_cost_usd: 0.0001,
          };
        }
      },
    };
  };
  const sidecar = new PreloopClaudeSidecar(undefined, factory);
  sidecar.configure(baseConfig);
  const reply = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    message_id: "flow-1",
    payload: {
      text: "dream",
      start_new_session: true,
      runtime_session_id: "should-not-resume",
      metadata: { model: "anthropic/claude-opus-5-5" },
    },
  });
  assert.equal(reply, "ok: dream");
  assert.equal(opened.length, 1);
  assert.equal(opened[0].model, "anthropic/claude-opus-5-5");
  assert.equal("resume" in opened[0], false);
  sidecar.stop();
});

test("voice transcripts are delivered as auditable text turns", async () => {
  const { sidecar, state } = makeSidecar();
  const result = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { input_mode: "voice_transcript", message: "spoken words" },
  });
  assert.equal(result, "ok: spoken words");
  assert.deepEqual(state.texts, ["spoken words"]);
  sidecar.stop();
});

test("empty text is rejected", async () => {
  const { sidecar } = makeSidecar();
  await assert.rejects(
    () =>
      sidecar.dispatch({
        type: "command",
        name: "send_message",
        payload: { text: "   " },
      }),
    /non-empty text/,
  );
  sidecar.stop();
});

test("interrupt payload interrupts the owned session", async () => {
  const { sidecar, state } = makeSidecar();
  await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { text: "start work" },
  });
  const result = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { interrupt: true, target_session_id: "session-1" },
  });
  assert.equal(result, "interrupted");
  assert.equal(state.interrupts, 1);
  sidecar.stop();
});

test("interrupting an unowned (TUI) session fails honestly", async () => {
  const { sidecar } = makeSidecar();
  await assert.rejects(
    () =>
      sidecar.dispatch({
        type: "command",
        name: "send_message",
        payload: { interrupt: true, target_session_id: "tui-session" },
      }),
    /owned by the sidecar/,
  );
  sidecar.stop();
});

test("resolveTargetSessionId checks payload then metadata keys", () => {
  assert.equal(
    resolveTargetSessionId({ target_session_id: "a", session_reference: "b" }),
    "a",
  );
  assert.equal(resolveTargetSessionId({ session_reference: "b" }), "b");
  assert.equal(
    resolveTargetSessionId({ metadata: { runtime_session_id: "c" } }),
    "c",
  );
  assert.equal(resolveTargetSessionId({ metadata: {} }), undefined);
  assert.equal(resolveTargetSessionId({ target_session_id: "  " }), undefined);
});

test("resolveResumeSessionId prefers session_source_id when present", () => {
  assert.equal(
    resolveResumeSessionId({
      target_session_id: "preloop-uuid",
      session_source_id: "claude-native",
    }),
    "claude-native",
  );
  assert.equal(
    resolveResumeSessionId({ target_session_id: "preloop-uuid" }),
    "preloop-uuid",
  );
  assert.equal(
    resolveResumeSessionId({
      metadata: { session_source_id: "from-meta" },
    }),
    "from-meta",
  );
});

test("controlAuthHeaders uses Authorization Bearer, not a query token", () => {
  const headers = controlAuthHeaders("agt_secret");
  assert.equal(headers.Authorization, "Bearer agt_secret");
});

function fakeSocket({ open = true } = {}) {
  const sent = [];
  return {
    sent,
    get responses() { return sent.filter(frame => frame.name !== "command_ack"); },
    OPEN: 1,
    readyState: open ? 1 : 3,
    send(data) {
      if (!open) {
        throw new Error("WebSocket is not open: readyState 3 (CLOSED)");
      }
      sent.push(JSON.parse(data));
    },
    close() {},
  };
}

test("sendOn is a no-op when the socket is not OPEN", async () => {
  const { sidecar } = makeSidecar();
  const socket = fakeSocket({ open: false });
  await sidecar.handleFrame(
    socket,
    JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "closed-1",
      payload: { text: "should not throw" },
    }),
  );
  assert.deepEqual(socket.sent, []);
  sidecar.stop();
});

test("reconnect replays only outcomes that missed delivery", async () => {
  const opened = [];
  const factory = async ({ prompt }) => {
    opened.push(true);
    return {
      async interrupt() {},
      async *[Symbol.asyncIterator]() {
        yield { type: "system", subtype: "init", session_id: "s-1" };
        for await (const userMessage of prompt) {
          yield {
            type: "result", user_message_uuids: [userMessage.uuid],
            subtype: "success",
            result: `ok: ${userMessage.message.content}`,
            usage: { input_tokens: 4, output_tokens: 2 },
            total_cost_usd: 0.002,
          };
        }
      },
    };
  };
  const sidecar = new PreloopClaudeSidecar(undefined, factory);
  sidecar.configure(baseConfig);
  const closed = fakeSocket({ open: false });
  await sidecar.handleFrame(
    closed,
    JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "missed-1",
      payload: { text: "while offline" },
    }),
  );
  assert.deepEqual(closed.sent, []);
  assert.equal(opened.length, 1);

  // A second completed command delivered on a live socket must not be
  // replayed later just because it sits in the dedupe map.
  const live = fakeSocket();
  sidecar.socket = live;
  await sidecar.handleFrame(
    live,
    JSON.stringify({
      type: "command",
      name: "send_message",
      message_id: "live-1",
      payload: { text: "while online" },
    }),
  );
  // Presence frames (the reachable session list) may ride along.
  const frames = live.responses.filter((frame) => frame.name !== "session_mode" && frame.name !== "command_session");
  assert.equal(frames.length, 2);
  assert.equal(frames[0].name, "command_progress");
  assert.equal(frames[0].payload.command_id, "live-1");
  assert.match(frames[0].payload.summary, /tokens: 6/);
  assert.equal(frames[1].name, "command_result");
  assert.equal(frames[1].payload.reply_text, "ok: while online");

  const reconnected = fakeSocket();
  sidecar.replayCommandOutcomes(reconnected);
  assert.equal(reconnected.sent.length, 1);
  assert.equal(reconnected.sent[0].name, "command_result");
  assert.equal(reconnected.sent[0].message_id, "missed-1");
  assert.equal(reconnected.sent[0].payload.reply_text, "ok: while offline");
  assert.equal(reconnected.sent[0].payload.usage.total_tokens, 6);
  sidecar.stop();
});

test("replay of a failed command resends the error, not a bare duplicate", async () => {
  const { sidecar, state } = makeSidecar();
  const socket = fakeSocket();
  const failed = JSON.stringify({
    type: "command",
    name: "send_message",
    message_id: "fail-1",
    payload: { text: "   " },
  });
  await sidecar.handleFrame(socket, failed);
  assert.equal(socket.responses.length, 1);
  assert.equal(socket.responses[0].name, "command_error");
  assert.match(socket.responses[0].payload.error, /non-empty text/);
  await sidecar.handleFrame(socket, failed);
  assert.equal(socket.responses.length, 2);
  assert.equal(socket.responses[1].name, "command_error");
  assert.match(socket.responses[1].payload.error, /non-empty text/);
  assert.notEqual(socket.responses[1].payload.status, "duplicate");
  assert.deepEqual(state.texts, []);
  sidecar.stop();
});

test("replay of a completed command resends the stored result", async () => {
  const { sidecar, state } = makeSidecar();
  const socket = fakeSocket();
  const completed = JSON.stringify({
    type: "command",
    name: "send_message",
    message_id: "ok-1",
    payload: { text: "once" },
  });
  await sidecar.handleFrame(socket, completed);
  await sidecar.handleFrame(socket, completed);
  assert.equal(socket.responses.length, 2);
  assert.equal(socket.responses[0].name, "command_result");
  assert.equal(socket.responses[1].name, "command_result");
  assert.equal(socket.responses[1].payload.result, "ok: once");
  assert.deepEqual(state.texts, ["once"]);
  sidecar.stop();
});

test("stop() clears sessions so a later dispatch recreates the manager", async () => {
  const { sidecar, state } = makeSidecar();
  await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { text: "first" },
  });
  sidecar.stop();
  const result = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { text: "after-stop" },
  });
  assert.equal(result, "ok: after-stop");
  assert.deepEqual(state.texts, ["first", "after-stop"]);
  sidecar.stop();
});

test("presence lists sdk-owned and launcher sessions as reachable", async () => {
  const { sidecar } = makeSidecar();
  const early = [];
  sidecar.sendEnvelope = (envelope) => early.push(envelope);
  assert.deepEqual(sidecar.reachableSessionIds(), []);
  await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { text: "start work" },
  });
  assert.deepEqual(sidecar.reachableSessionIds(), ["session-1"]);
  // Opening the session republishes presence without waiting for a heartbeat.
  assert.equal(early.length, 1);
  assert.equal(early[0].name, "session_mode");
  assert.deepEqual(early[0].payload.reachable_session_ids, ["session-1"]);

  // A launcher TUI held locally is reachable; a released one is not.
  sidecar.launcher.hasLauncher = () => true;
  sidecar.launcher.mode = "local";
  sidecar.launcher.lastSessionId = "launcher-tui";
  assert.deepEqual(sidecar.reachableSessionIds(), ["session-1", "launcher-tui"]);
  sidecar.launcher.mode = "offline";
  assert.deepEqual(sidecar.reachableSessionIds(), ["session-1"]);

  // The presence frame carries the list for the server.
  sidecar.launcher.mode = "local";
  const sent = [];
  sidecar.sendEnvelope = (envelope) => sent.push(envelope);
  sidecar.launcher.notifyStatus = () => {};
  sidecar.broadcastMode();
  assert.equal(sent[0].name, "session_mode");
  assert.deepEqual(sent[0].payload.reachable_session_ids, [
    "session-1",
    "launcher-tui",
  ]);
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
      payload: {text: "continue", target_session_id: "runtime-row", session_source_id: "session-1"}});
    assert.equal(sidecar.launcher.mode, "local");
    assert.equal(sidecar.launcher.lastSessionId, "other-conversation");
  } finally { sidecar.stop(); }
});

test("a handed-over session is reachable and resumes in its previous directory", async () => {
  const opened = [];
  const factory = makeEchoFactory({texts: [], interrupts: 0});
  const sidecar = new PreloopClaudeSidecar(undefined, async params => {
    opened.push(params.options);
    return factory(params);
  });
  sidecar.configure(baseConfig);
  const { SessionManager } = await import("../dist/sessions.js");
  sidecar.sessions = new SessionManager(baseConfig, sidecar.queryFactory);
  sidecar.sessions.restored.set("other-session", null);
  assert.equal(await sidecar.sessions.release(), undefined);
  assert.equal(sidecar.sessions.restored.has("other-session"), true);
  assert.equal(await sidecar.sessions.release("other-session"), "other-session");
  sidecar.sessions.restored.set("session-1", "/previous-workspace");
  assert.deepEqual(sidecar.reachableSessionIds(), ["session-1"]);
  await sidecar.dispatch({type: "command", name: "send_message",
    payload: {text: "follow up", session_source_id: "session-1"}});
  assert.equal(opened[0].resume, "session-1");
  assert.equal(opened[0].cwd, "/previous-workspace");
  sidecar.stop();
});

test("interrupt resolves the agent's own session id before the Preloop id", async () => {
  const { sidecar, state } = makeSidecar();
  await sidecar.dispatch({ type: "command", name: "send_message", payload: { text: "start work" } });
  const result = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: {
      interrupt: true,
      target_session_id: "11111111-2222-4333-8444-555555555555",
      session_source_id: "session-1",
    },
  });
  assert.equal(result, "interrupted");
  assert.equal(state.interrupts, 1);
  sidecar.stop();
});

test("a follow-up to an owned session is not refused over the session's own directory", async () => {
  const { sidecar, state } = makeSidecar();
  await sidecar.dispatch({ type: "command", name: "set_model", payload: { model: "sonnet" } });
  sidecar.sessions.restored.set("session-1", os.homedir());
  await sidecar.dispatch({
    type: "command", name: "send_message", payload: { text: "start", session_source_id: "session-1" },
  });
  const result = await sidecar.dispatch({
    type: "command",
    name: "send_message",
    payload: { text: "follow up", target_session_id: "session-1", working_directory: os.homedir() },
  });
  assert.equal(result, "ok: follow up");
  assert.deepEqual(state.texts, ["start", "follow up"]);
  sidecar.stop();
});

test("a new session still refuses the home directory", async () => {
  const { sidecar } = makeSidecar();
  sidecar.configure({ ...baseConfig, workspace_root: os.homedir() });
  for (const metadata of [undefined, { source: "flow_execution" }]) {
    await assert.rejects(
      sidecar.dispatch({
        type: "command", name: "send_message",
        payload: { text: "x", start_new_session: true, metadata },
      }),
      /home directory/,
    );
  }
  sidecar.stop();
});
