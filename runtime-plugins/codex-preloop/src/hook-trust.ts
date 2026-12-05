// Guard for the Preloop approval hook on turns the sidecar starts.
//
// Codex runs a hook from ~/.codex/hooks.json only after the user has trusted
// its current hash (Codex `/hooks`). An interactive session asks; a headless
// one (`codex exec`, which the SDK drives, and the app-server daemon) skips
// an untrusted hook without a word and runs with approval_policy "never".
// A Talk-started turn would then run shell commands with no approval
// request at all. The sidecar therefore asks Codex, through `hooks/list`,
// whether the Preloop PreToolUse hook is active for the turn's directory and
// refuses the turn when the hook is installed but not active. Trust hashes
// belong to Codex: the sidecar never computes or writes one.

import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

/** `active`: trusted and enabled. `absent`: approvals were never installed. */
export type HookTrustState = "active" | "absent" | "inactive";

export interface HookTrustResult {
  state: HookTrustState;
  /** Why the hook is inactive, for the refusal message. */
  reason?: string;
}

export type HookListProbe = (cwd: string) => Promise<unknown>;

export const HOOK_INACTIVE_ERROR =
  "codex_approval_hook_inactive: the Preloop approval hook is installed but " +
  "Codex will not run it, so a remote turn could run commands without an " +
  "approval request. Open Codex in this directory, run /hooks and trust the " +
  "Preloop hook, then send the prompt again.";

const PRELOOP_HOOK_SUFFIX = " agents permission-hook --source codex_cli";
const PRELOOP_HOOK_MARKER = "agents permission-hook";

/** The command onboarding writes, not shell text merely mentioning it. */
export function isPreloopApprovalCommand(command: unknown): boolean {
  if (typeof command !== "string") return false;
  let text = command.replace(/ --hook-event PreToolUse$/, "");
  if (!text.endsWith(PRELOOP_HOOK_SUFFIX)) return false;
  let executable = text.slice(0, -PRELOOP_HOOK_SUFFIX.length);
  if (/[\r\n;&|`$<>%!^]/.test(executable)) return false;
  const quote = executable[0];
  if (quote === '"' || quote === "'") {
    if (executable.length < 2 || !executable.endsWith(quote)) return false;
    executable = executable.slice(1, -1);
    if (executable.includes(quote)) return false;
  } else if (/[ \t"']/.test(executable)) {
    return false;
  }
  text = executable.replace(/\\/g, "/");
  const base = text.slice(text.lastIndexOf("/") + 1);
  return base === "preloop" || base === "preloop.exe";
}

/**
 * True when the user-level hooks.json declares a Preloop permission hook.
 * Only a missing file means "not declared"; any other read error throws, so
 * an unreadable file is never taken for "approvals not installed".
 */
export function preloopHookDeclared(codexHome: string): boolean {
  try {
    return fs.readFileSync(path.join(codexHome, "hooks.json"), "utf8")
      .includes(PRELOOP_HOOK_MARKER);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw error;
  }
}

/**
 * Classify a `hooks/list` result. Fails closed: anything unreadable counts
 * as no active hook.
 */
export function classifyHookList(result: unknown, cwd: string): HookTrustResult {
  const data = (result as { data?: unknown } | null)?.data;
  if (!Array.isArray(data)) return { state: "inactive", reason: "hooks/list returned no data" };
  const entry = data.find((item) => typeof item?.cwd === "string" &&
    path.resolve(item.cwd) === path.resolve(cwd)) ?? (data.length === 1 ? data[0] : undefined);
  const hooks: unknown[] = Array.isArray(entry?.hooks) ? entry.hooks : [];
  let reason = "Codex does not list the Preloop hook (hooks disabled?)";
  for (const raw of hooks) {
    const hook = raw as Record<string, unknown>;
    if (!isPreloopApprovalCommand(hook.command)) continue;
    if (String(hook.eventName ?? "").toLowerCase() !== "pretooluse") continue;
    const matcher = hook.matcher;
    if (typeof matcher === "string" && !["", "*", ".*"].includes(matcher)) continue;
    if (hook.handlerType !== "command" || hook.async === true) continue;
    if (hook.enabled !== true) {
      reason = "the Preloop hook is disabled";
      continue;
    }
    if (hook.trustStatus === "trusted" || hook.trustStatus === "managed") {
      return { state: "active" };
    }
    reason = `the Preloop hook is ${String(hook.trustStatus ?? "untrusted")}`;
  }
  return { state: "inactive", reason };
}

/** Run `codex app-server` once and return the `hooks/list` result for cwd. */
export function appServerHookListProbe(
  codexPath = "codex",
  codexHome?: string,
  timeoutMs = 15_000,
): HookListProbe {
  return (cwd) => new Promise((resolve, reject) => {
    const env = { ...process.env, ...(codexHome ? { CODEX_HOME: codexHome } : {}) };
    const child = spawn(codexPath, ["app-server"], { cwd, env, stdio: ["pipe", "pipe", "ignore"] });
    let buffer = "";
    let settled = false;
    const finish = (error: Error | undefined, value?: unknown) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      child.stdin.end();
      child.kill();
      if (error) reject(error);
      else resolve(value);
    };
    const timer = setTimeout(() => finish(new Error("hooks/list timed out")), timeoutMs);
    const send = (message: object) => child.stdin.write(JSON.stringify(message) + "\n");
    child.on("error", (error) => finish(error));
    child.on("exit", () => finish(new Error("codex app-server exited before hooks/list")));
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk: string) => {
      buffer += chunk;
      let newline: number;
      while ((newline = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, newline);
        buffer = buffer.slice(newline + 1);
        let message: { id?: number; result?: unknown; error?: { message?: string } };
        try { message = JSON.parse(line); } catch { continue; }
        if (message.error && (message.id === 1 || message.id === 2)) {
          finish(new Error(message.error.message ?? "hooks/list failed"));
        } else if (message.id === 1) {
          send({ method: "initialized" });
          send({ id: 2, method: "hooks/list", params: { cwds: [cwd] } });
        } else if (message.id === 2) {
          finish(undefined, message.result);
        }
      }
    });
    send({ id: 1, method: "initialize",
      params: { clientInfo: { name: "preloop-codex-hook-check", version: "1" } } });
  });
}

/** Default Codex home: $CODEX_HOME, else ~/.codex. */
export function defaultCodexHome(): string {
  return process.env.CODEX_HOME || path.join(os.homedir(), ".codex");
}

/**
 * Check the Preloop hook for a turn in cwd. No declared hook means the user
 * did not install approvals, so there is nothing to guard. A declared hook
 * that Codex does not report as trusted and enabled, or a failed probe,
 * is inactive.
 */
export async function checkPreloopHook(
  cwd: string,
  codexHome: string,
  probe: HookListProbe,
): Promise<HookTrustResult> {
  try {
    if (!preloopHookDeclared(codexHome)) return { state: "absent" };
  } catch (error) {
    return { state: "inactive", reason: `cannot read hooks.json: ${(error as Error).message}` };
  }
  try {
    return classifyHookList(await probe(cwd), cwd);
  } catch (error) {
    return { state: "inactive", reason: `hooks/list failed: ${(error as Error).message}` };
  }
}
