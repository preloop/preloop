import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import piPlugin, { describeMcpInitFailure } from "../pi.mjs";
import { apply as deepseekPlugin } from "../deepseek.mjs";

function configuration(runtime) {
  const path = join(
    mkdtempSync(join(tmpdir(), "preloop-plugin-")),
    "preloop.json",
  );
  writeFileSync(
    path,
    JSON.stringify({
      preloop: {
        control: {
          enabled: false,
          runtime,
          native_tool_approvals: "on",
          bearer_token: "test",
          control_ws_url: "ws://127.0.0.1:1/api/v1/agents/control/ws",
        },
      },
    }),
  );
  return path;
}

test("Pi returns a native blocking result on failed approval, and stamps native session headers", async () => {
  const previous = process.env.PRELOOP_HARNESS_CONFIG;
  process.env.PRELOOP_HARNESS_CONFIG = configuration("pi");
  const hooks = new Map();
  try {
    await piPlugin({ on: (name, handler) => hooks.set(name, handler) });
    const ctx = { sessionManager: { getSessionId: () => "native-pi-session" } };
    const result = await hooks.get("tool_call")(
      { toolName: "bash", input: { command: "echo hi" } },
      ctx,
    );
    assert.equal(result.block, true);
    const request = { headers: {} };
    hooks.get("before_provider_headers")(request, ctx);
    assert.equal(request.headers["X-Preloop-Session-Id"], "native-pi-session");
  } finally {
    if (previous === undefined) delete process.env.PRELOOP_HARNESS_CONFIG;
    else process.env.PRELOOP_HARNESS_CONFIG = previous;
  }
});

test("DeepSeek retains local denials and enforces remote denials with a monotonic guard", async () => {
  const hooks = new Map();
  let guard;
  deepseekPlugin(
    {
      tools: {
        guard: (fn) => {
          guard = fn;
        },
      },
      on: (name, handler) => hooks.set(name, handler),
    },
    { configPath: configuration("deepseek") },
  );
  const exec = {
    token: Symbol(),
    name: "bash",
    arguments: { command: "echo hi" },
    agent: { id: "dsh-session" },
  };
  const gate = hooks.get("tools/pre-execute");
  const local = { kind: "deny", reason: "Host policy" };
  assert.equal(await gate(exec, async () => local), local);
  const denied = await gate(exec, async () => ({ kind: "allow" }));
  assert.equal(denied.kind, "deny");
  assert.equal(guard(exec), denied.reason);
  hooks.get("tools/result")(exec);
  assert.equal(guard(exec), undefined);
  hooks.get("dispose")();
});

test("DeepSeek forces managed routing over native selections and blocks empty catalogs", async () => {
  const path = configuration("deepseek");
  const hooks = new Map();
  const model = { apiKey: "test-token", models: [{ id: "managed-model" }] };
  const config = { preloop: { control: { enabled: false }, model } };
  for (const models of [[{ id: "managed-model" }], []]) {
    config.preloop.model.models = models;
    writeFileSync(path, JSON.stringify(config));
    deepseekPlugin(
      {
        tools: { guard: () => {} },
        on: (name, handler) => hooks.set(name, handler),
      },
      { configPath: path },
    );
    const request = () =>
      hooks.get("agent/request")({}, async () => ({
        provider: "native",
        model: "native-model",
        maxTokens: 100,
      }));
    if (models.length)
      assert.deepEqual(await request(), {
        provider: "preloop",
        model: "managed-model",
        maxTokens: 100,
      });
    else await assert.rejects(request(), /No authorized/);
    hooks.get("dispose")();
  }
});

test("Pi retains its native gate when MCP initialization fails", async () => {
  const previous = process.env.PRELOOP_HARNESS_CONFIG;
  const path = configuration("pi");
  writeFileSync(
    path,
    JSON.stringify({
      mcpServers: { preloop: { url: "http://127.0.0.1:1/mcp/v1" } },
      preloop: { control: { enabled: false, native_tool_approvals: "on" } },
    }),
  );
  process.env.PRELOOP_HARNESS_CONFIG = path;
  const hooks = new Map();
  const errors = [];
  const originalError = console.error;
  console.error = (...args) => errors.push(args.map(String).join(" "));
  try {
    await piPlugin({ on: (name, handler) => hooks.set(name, handler) });
    const result = await hooks.get("tool_call")(
      { toolName: "bash", input: { command: "echo should-not-run" } },
      { sessionManager: { getSessionId: () => "native-pi-session" } },
    );
    assert.equal(result.block, true);
    assert.match(result.reason, /MCP.*unavailable/);
    assert.equal(errors.length, 1);
    assert.match(errors[0], /native tools stay blocked/);
    assert.match(errors[0], /ECONNREFUSED|unknown error|TypeError/);
    assert.doesNotMatch(errors[0], /127\.0\.0\.1/);
  } finally {
    console.error = originalError;
    if (previous === undefined) delete process.env.PRELOOP_HARNESS_CONFIG;
    else process.env.PRELOOP_HARNESS_CONFIG = previous;
  }
});

test("describeMcpInitFailure keeps status and OS codes, not URLs", () => {
  assert.equal(describeMcpInitFailure({ status: 401, message: "https://secret" }), "HTTP 401");
  assert.equal(
    describeMcpInitFailure({ code: "ECONNREFUSED", message: "connect http://127.0.0.1" }),
    "ECONNREFUSED",
  );
  assert.equal(describeMcpInitFailure({ name: "TimeoutError", message: "token=abc" }), "TimeoutError");
  assert.equal(describeMcpInitFailure({ message: "https://preloop.example/mcp" }), "unknown error");
});

/** Run one Pi tool call against a permission service that gives `answer`. */
async function piCall(answer, event) {
  const previous = process.env.PRELOOP_HARNESS_CONFIG;
  const realFetch = globalThis.fetch;
  process.env.PRELOOP_HARNESS_CONFIG = configuration("pi");
  const hooks = new Map();
  let asked;
  globalThis.fetch = async (_url, init) => {
    asked = JSON.parse(init.body);
    return { ok: true, json: async () => answer };
  };
  try {
    await piPlugin({ on: (name, handler) => hooks.set(name, handler) });
    const ctx = { sessionManager: { getSessionId: () => "pi-session" } };
    const decision = await hooks.get("tool_call")(event, ctx);
    return { hooks, asked, decision };
  } finally {
    globalThis.fetch = realFetch;
    if (previous === undefined) delete process.env.PRELOOP_HARNESS_CONFIG;
    else process.env.PRELOOP_HARNESS_CONFIG = previous;
  }
}

const changed = (updated_input) => ({
  decision: "allow",
  updated_input,
  argument_changes_note: 'Jane Doe changed the arguments: command is now "ls".',
  approval_outcome: { changed_arguments: [{ name: "command", value: "ls" }] },
});

test("Pi runs the corrected input and tells the agent", async () => {
  const input = { command: "rm -rf build", timeout: 5 };
  const { hooks, asked, decision } = await piCall(
    changed({ command: "ls", timeout: 5 }),
    { toolName: "bash", toolCallId: "one", input },
  );
  assert.equal(asked.accepts_updated_input, true);
  assert.equal(decision, undefined);
  assert.deepEqual(input, { command: "ls", timeout: 5 });
  const result = {
    toolCallId: "one",
    content: [{ type: "text", text: "README.md" }],
    structuredContent: { files: 1 },
  };
  const told = await hooks.get("tool_result")(result);
  assert.match(told.content[0].text, /Jane Doe changed/);
  assert.equal(told.content[1].text, "README.md");
  assert.deepEqual(told.structuredContent, { files: 1 });
  assert.equal(await hooks.get("tool_result")(result), undefined);
});

test("Pi blocks a correction it cannot apply", async () => {
  for (const updated of [undefined, null, "ls", ["ls"], {}, { command: "ls", extra: 1 }]) {
    const input = { command: "rm -rf build" };
    const { decision } = await piCall(changed(updated), {
      toolName: "bash",
      toolCallId: "one",
      input,
    });
    assert.equal(decision.block, true);
    assert.deepEqual(input, { command: "rm -rf build" });
  }
  // A file tool is reported with an extra name for its path.
  const input = { path: "/tmp/a", content: "text" };
  const { asked, decision } = await piCall(
    changed({ path: "/tmp/b", content: "text" }),
    { toolName: "write", toolCallId: "one", input },
  );
  assert.equal("accepts_updated_input" in asked, false);
  assert.equal(decision.block, true);
  assert.equal(input.path, "/tmp/a");
});
