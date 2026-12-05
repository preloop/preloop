// A remote (Talk) turn must never run while Codex would skip the Preloop
// approval hook: headless Codex runs with approval_policy "never" and drops
// untrusted hooks silently, so the turn would run shell commands ungoverned.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";

import { PreloopCodexSidecar } from "../dist/index.js";
import {
  checkPreloopHook,
  classifyHookList,
  isPreloopApprovalCommand,
} from "../dist/hook-trust.js";

const HOOK_COMMAND = "/usr/local/bin/preloop agents permission-hook --source codex_cli";

function listing(cwd, overrides = {}) {
  return {
    data: [{
      cwd,
      hooks: [{
        key: `${cwd}/hooks.json:pre_tool_use:0:0`,
        eventName: "preToolUse",
        handlerType: "command",
        command: HOOK_COMMAND,
        async: false,
        matcher: ".*",
        enabled: true,
        trustStatus: "trusted",
        ...overrides,
      }],
      warnings: [],
      errors: [],
    }],
  };
}

async function codexHome(withPreloopHook) {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), "codex-home-"));
  if (withPreloopHook) {
    await fs.writeFile(path.join(dir, "hooks.json"), JSON.stringify({
      hooks: { PreToolUse: [{ matcher: ".*", hooks: [{ type: "command", command: HOOK_COMMAND }] }] },
    }));
  }
  return dir;
}

test("only the onboarding command counts as the Preloop hook", () => {
  assert.equal(isPreloopApprovalCommand(HOOK_COMMAND), true);
  assert.equal(isPreloopApprovalCommand(`"/opt/my tools/preloop" agents permission-hook --source codex_cli`), true);
  assert.equal(isPreloopApprovalCommand("echo x; preloop agents permission-hook --source codex_cli"), false);
  assert.equal(isPreloopApprovalCommand("/bin/notpreloop agents permission-hook --source codex_cli"), false);
});

test("hooks/list classification fails closed", () => {
  const cwd = "/tmp/work";
  assert.equal(classifyHookList(listing(cwd), cwd).state, "active");
  assert.equal(classifyHookList(listing(cwd, { trustStatus: "managed" }), cwd).state, "active");
  assert.equal(classifyHookList(listing(cwd, { trustStatus: "untrusted" }), cwd).state, "inactive");
  assert.equal(classifyHookList(listing(cwd, { trustStatus: "modified" }), cwd).state, "inactive");
  assert.equal(classifyHookList(listing(cwd, { enabled: false }), cwd).state, "inactive");
  assert.equal(classifyHookList(listing(cwd, { matcher: "Read" }), cwd).state, "inactive");
  assert.equal(classifyHookList({ data: [{ cwd, hooks: [] }] }, cwd).state, "inactive");
  assert.equal(classifyHookList(null, cwd).state, "inactive");
});

test("no declared Preloop hook means approvals were not installed", async () => {
  const home = await codexHome(false);
  let probed = false;
  const result = await checkPreloopHook("/tmp", home, async () => { probed = true; });
  assert.equal(result.state, "absent");
  assert.equal(probed, false);
});

test("a failed probe of a declared hook is inactive", async () => {
  const home = await codexHome(true);
  const result = await checkPreloopHook("/tmp", home, async () => { throw new Error("spawn codex ENOENT"); });
  assert.equal(result.state, "inactive");
});

function sidecar(home, probe, state) {
  const factory = () => ({
    startThread(options) {
      state.starts.push(options);
      return { id: "thread-1", async run() { state.runs += 1; return { finalResponse: "ran", usage: null }; } };
    },
    resumeThread() { throw new Error("unexpected resume"); },
  });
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
    codex_home: home,
  });
  plugin.hookListProbe = probe;
  return plugin;
}

const newTurn = {
  type: "command",
  name: "send_message",
  message_id: "cmd-1",
  payload: { text: "run ls", start_new_session: true, session_mode: "new" },
};

test("a Talk turn is refused while the Preloop hook is untrusted", async () => {
  const home = await codexHome(true);
  const state = { starts: [], runs: 0 };
  const plugin = sidecar(home, async (cwd) => listing(cwd, { trustStatus: "untrusted" }), state);
  await assert.rejects(plugin.dispatch(newTurn), /codex_approval_hook_inactive/);
  assert.equal(state.runs, 0, "no Codex turn may start without an active approval hook");
});

test("a Talk turn runs once the Preloop hook is trusted", async () => {
  const home = await codexHome(true);
  const state = { starts: [], runs: 0 };
  const plugin = sidecar(home, async (cwd) => listing(cwd), state);
  const outcome = await plugin.dispatch(newTurn);
  assert.equal(outcome.reply_text, "ran");
  assert.equal(state.runs, 1);
});

test("an unreadable hooks.json refuses the turn instead of counting as absent", async () => {
  const home = await fs.mkdtemp(path.join(os.tmpdir(), "codex-home-"));
  await fs.mkdir(path.join(home, "hooks.json"));
  let probed = false;
  const result = await checkPreloopHook("/tmp", home, async () => { probed = true; });
  assert.equal(result.state, "inactive");
  assert.match(result.reason, /cannot read hooks.json/);
  assert.equal(probed, false);
});
