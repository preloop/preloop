import { SessionRegistrar } from "./session-registration.js";
import { execFile } from "node:child_process";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { randomUUID } from "node:crypto";

import type { ControlConfig } from "./config.js";
import { selectTurnTimeoutMs } from "./flow-workspace.js";
import { ClaudeExecutable, resolveClaudeExecutable } from "./claude-binary.js";

const execFileAsync = promisify(execFile);

/**
 * Minimal structural view of the Claude Agent SDK surface the sidecar uses.
 * Declared locally so unit tests can inject a fake and the module stays
 * loadable without the SDK installed (the real factory imports it lazily).
 */
export type SdkUserMessage = {
  uuid: string;
  priority: "next";
  type: "user";
  message: { role: "user"; content: string | SdkContentBlock[] };
  parent_tool_use_id: null;
  session_id: string;
};

/** A user content block: text, or a base64 image the model can see. */
export type SdkContentBlock =
  | { type: "text"; text: string }
  | {
      type: "image";
      source: { type: "base64"; media_type: string; data: string };
    };

export type SdkMessage = {
  user_message_uuid?: string;
  user_message_uuids?: string[];
  type: string;
  subtype?: string;
  session_id?: string;
  result?: string;
  /** Set on a result message when the turn ended on an error. */
  is_error?: boolean;
  errors?: string[];
  usage?: { input_tokens?: number; output_tokens?: number };
  total_cost_usd?: number;
  /** Raw stream event, sent when `includePartialMessages` is on. */
  event?: {
    type?: string;
    index?: number;
    delta?: { type?: string; text?: string };
  };
  message?: {
    content?: Array<{
      type: string;
      text?: string;
      id?: string;
      name?: string;
      input?: unknown;
    }>;
  };
};

/** Token and cost totals from one SDK result message. */
export type TurnUsage = {
  input_tokens?: number;
  output_tokens?: number;
  total_tokens: number;
  total_cost_usd?: number;
};

export type TurnOutcome = {
  text: string;
  usage?: TurnUsage;
  interrupted?: true;
};

export type SdkQueryHandle = AsyncIterable<SdkMessage> & {
  interrupt: () => Promise<void>;
  /** Switch the model for the following turns (Agent SDK control request). */
  setModel?: (model?: string) => Promise<void>;
  /** Switch the permission mode (Agent SDK control request). */
  setPermissionMode?: (mode: string) => Promise<unknown>;
};

/** Model aliases the Claude Agent SDK accepts for `model` / `setModel`. */
export const CLAUDE_MODELS: ReadonlyArray<{ id: string; label: string }> = [
  { id: "default", label: "Default (account setting)" },
  { id: "opus", label: "Opus" },
  { id: "sonnet", label: "Sonnet" },
  { id: "haiku", label: "Haiku" },
];

/**
 * Permission modes an operator may pick remotely. `bypassPermissions` is
 * left out on purpose: a remote switch must not turn approvals off.
 */
export const CLAUDE_MODES: ReadonlyArray<{ id: string; label: string }> = [
  { id: "default", label: "Ask before edits" },
  { id: "acceptEdits", label: "Accept edits" },
  { id: "plan", label: "Plan" },
];

/** Tools that block the turn on an answer from the user. */
const WAITING_TOOLS: Record<string, "question" | "plan_approval"> = {
  AskUserQuestion: "question",
  ExitPlanMode: "plan_approval",
};

export type SessionSettings = { model?: string; mode?: string };

export type QueryFactory = (params: {
  prompt: AsyncIterable<SdkUserMessage>;
  options: Record<string, unknown>;
}) => Promise<SdkQueryHandle>;

/** Default factory: lazily import the real Agent SDK. */
export const sdkQueryFactory: QueryFactory = async ({ prompt, options }) => {
  const sdk = (await import("@anthropic-ai/claude-agent-sdk")) as {
    query: (params: {
      prompt: AsyncIterable<SdkUserMessage>;
      options: Record<string, unknown>;
    }) => SdkQueryHandle;
  };
  return sdk.query({ prompt, options });
};

/** Unbounded async FIFO used as the SDK streaming-input channel. */
class AsyncQueue<T> implements AsyncIterable<T> {
  private values: T[] = [];
  private resolvers: Array<(value: IteratorResult<T>) => void> = [];
  private closed = false;

  push(value: T): void {
    if (this.closed) {
      throw new Error("queue is closed");
    }
    const resolver = this.resolvers.shift();
    if (resolver) {
      resolver({ value, done: false });
    } else {
      this.values.push(value);
    }
  }

  close(): void {
    this.closed = true;
    for (const resolver of this.resolvers.splice(0)) {
      resolver({ value: undefined as never, done: true });
    }
  }

  [Symbol.asyncIterator](): AsyncIterator<T> {
    return {
      next: (): Promise<IteratorResult<T>> => {
        if (this.values.length > 0) {
          return Promise.resolve({ value: this.values.shift()!, done: false });
        }
        if (this.closed) {
          return Promise.resolve({ value: undefined as never, done: true });
        }
        return new Promise((resolve) => this.resolvers.push(resolve));
      },
    };
  }
}

export type TurnProgress = {
  kind: "assistant" | "tool" | "summary";
  summary: string;
  call_id?: string;
  tool_name?: string;
};

/**
 * Live progress of an owned session's turn, forwarded to Talk viewers as
 * `session_progress`. Reply text arrives per stream delta; the stored reply
 * still comes from the result message.
 */
export type LiveProgress =
  | { kind: "turn_started"; turn_id: string; command_id?: string }
  | {
      kind: "turn_completed";
      turn_id: string;
      status: "completed" | "failed" | "interrupted";
      final_text?: string;
      command_id?: string;
    }
  | {
      kind: "assistant_delta";
      turn_id: string;
      item_id: string;
      delta: string;
      command_id?: string;
    }
  | { kind: "prompt_queued"; command_id?: string; position: number }
  | { kind: "prompt_dequeued"; command_id?: string }
  | { kind: "model_changed"; model: string; command_id?: string }
  | { kind: "mode_changed"; mode: string; command_id?: string }
  | {
      kind: "waiting_input";
      reason: "question" | "plan_approval" | "permission";
      text: string;
      command_id?: string;
    };

export type LiveProgressListener = (
  sessionId: string,
  event: LiveProgress,
) => void;

type TurnWaiter = {
  uuid: string;
  /** Command this turn answers; scopes its live progress on the server. */
  commandId?: string;
  onProgress?: (event: TurnProgress) => void;
  progressCount: number;
  resolve: (outcome: TurnOutcome) => void;
  reject: (error: Error) => void;
  settled: boolean;
  interruptRequested?: boolean;
  /** Sent while another turn ran; reported as dequeued when it reaches the head. */
  queued?: boolean;
  timer?: ReturnType<typeof setTimeout>;
};

/** Default execution deadline for a flow without a supplied limit. */
export const DEFAULT_TURN_TIMEOUT_MS = 5 * 60 * 1000;

/** One SDK-owned Claude Code session (started or resumed by the sidecar). */
class OwnedSession {
  readonly input = new AsyncQueue<SdkUserMessage>();
  /** Claude Code session id, learned from the init message. */
  sessionId?: string;
  handle?: SdkQueryHandle;
  lastActivity = Date.now();
  private turnWaiters: TurnWaiter[] = [];
  private turnText: string[] = [];
  private streamedText = "";
  private ended = false;
  /** Aborting it makes the SDK kill the Claude Code child process. */
  readonly abort = new AbortController();

  /** Live turn bookkeeping for `onLive`; ids only need to be unique per session. */
  private liveTurn = 0;
  private liveTurnOpen = false;
  private liveMessage = 0;
  private liveCommandId?: string;
  /** Model / mode to apply once the running turn ends. */
  private pendingSettings: SessionSettings = {};

  constructor(
    readonly key: string,
    private registrar: SessionRegistrar,
    readonly cwd?: string,
    private onLive?: LiveProgressListener,
    private onSessionStarted?: (id: string, cwd?: string) => void,
    private stopOnTimeout = false,
  ) {}

  private emitLive(event: LiveProgress, raw = false): void {
    if (!this.onLive || !this.sessionId) return;
    // The server routes a command turn by its command (the session the
    // operator opened); the native id alone may name another session.
    const commandId = raw ? undefined : this.liveCommandId;
    try {
      this.onLive(
        this.sessionId,
        commandId ? { ...event, command_id: commandId } : event,
      );
    } catch {
      // Live progress is best effort; the turn itself must not fail.
    }
  }

  /** Map one SDK stream event to live reply progress. */
  private streamEvent(message: SdkMessage): void {
    const event = message.event;
    if (!event) return;
    if (!this.liveTurnOpen) {
      this.liveCommandId = this.turnWaiters[0]?.commandId;
      this.liveTurnOpen = true;
      this.liveTurn += 1;
      this.liveMessage = 0;
      this.emitLive({ kind: "turn_started", turn_id: `turn-${this.liveTurn}` });
    }
    if (event.type === "message_start") {
      this.liveMessage += 1;
      return;
    }
    if (
      event.type === "content_block_delta" &&
      event.delta?.type === "text_delta" &&
      event.delta.text
    ) {
      this.streamedText += event.delta.text;
      this.emitLive({
        kind: "assistant_delta",
        turn_id: `turn-${this.liveTurn}`,
        item_id: `turn-${this.liveTurn}:${this.liveMessage}:${event.index ?? 0}`,
        delta: event.delta.text,
      });
    }
  }

  private endLiveTurn(status: "completed" | "failed" | "interrupted", finalText?: string): void {
    if (!this.liveTurnOpen) return;
    this.liveTurnOpen = false;
    this.emitLive({
      kind: "turn_completed",
      turn_id: `turn-${this.liveTurn}`,
      status,
      // The contract's turn_completed carries the reply for push and recaps.
      ...(finalText ? { final_text: finalText } : {}),
    });
  }

  /** Consume SDK messages, resolving one waiter per completed turn. */
  async run(handle: SdkQueryHandle): Promise<void> {
    this.handle = handle;
    try {
      for await (const message of handle) {
        this.lastActivity = Date.now();
        if (message.type === "system" && message.subtype === "init") {
          this.sessionId = message.session_id ?? this.sessionId;
          if (this.sessionId) this.onSessionStarted?.(this.sessionId, this.cwd);
          // Never block the message stream on the registration request.
          void this.registrar.register(this.sessionId, this.cwd);
          continue;
        }
        if (message.type === "stream_event") {
          this.streamEvent(message);
          continue;
        }
        if (message.type === "assistant") {
          for (const block of message.message?.content ?? []) {
            if (block.type === "text" && block.text) {
              this.turnText.push(block.text);
              this.progress({
                kind: "assistant",
                summary: block.text.slice(0, 1000),
              });
            } else if (block.type === "tool_use" && block.id && block.name) {
              const reason = WAITING_TOOLS[block.name];
              if (reason) {
                this.emitLive({
                  kind: "waiting_input",
                  reason,
                  text: waitingText(block.input).slice(0, 2000),
                });
              }
              this.progress({
                kind: "tool",
                summary: `Tool: ${block.name.slice(0, 100)}`,
                call_id: block.id,
                tool_name: block.name.slice(0, 100),
              });
            }
          }
          continue;
        }
        if (message.type === "result") {
          // A response can consume several prompts, or answer a background
          // task with no user prompt at all. Never consume a FIFO waiter.
          const ids = new Set(message.user_message_uuids ??
            (message.user_message_uuid ? [message.user_message_uuid] : []));
          const answered = this.turnWaiters.filter(item => ids.has(item.uuid));
          if (!answered.length) continue;
          const failed = resultIsError(message);
          const interrupted = failed && (answered.some((waiter) => waiter.interruptRequested)
            || /^\[ede_diagnostic\] result_type=user(?:\s|$)/.test(message.result ?? ""));
          const reply = interrupted
            ? this.streamedText || this.turnText.join("\n").trim()
            : message.result ?? this.turnText.join("\n").trim();
          this.turnText = [];
          this.streamedText = "";
          this.endLiveTurn(interrupted ? "interrupted" : failed ? "failed" : "completed", reply);
          for (const waiter of answered) {
            this.removeWaiter(waiter);
            if (waiter.settled) continue;
            waiter.settled = true;
            clearTimeout(waiter.timer);
            if (interrupted) {
              waiter.resolve({ text: reply, interrupted: true });
            } else if (failed) {
              waiter.reject(new Error(`Claude Code turn failed: ${resultErrorText(message)}`));
            } else {
              const usage = readTurnUsage(message);
              waiter.resolve(usage ? { text: reply, usage } : { text: reply });
            }
          }
          if (!this.turnWaiters.length) {
            await this.applyPendingSettings().catch(() => {
              // A failed deferred switch keeps the current settings.
            });
          }
        }
      }
    } catch (error) {
      if (!this.abort.signal.aborted) {
        this.endError =
          error instanceof Error ? error : new Error(String(error));
      }
    } finally {
      this.endLiveTurn("failed");
      this.ended = true;
      const error = this.endError
        ? new Error(`Claude Code session ended: ${this.endError.message}`)
        : new Error("Claude Code session ended");
      for (const waiter of this.turnWaiters.splice(0)) {
        if (!waiter.settled) {
          waiter.settled = true;
          clearTimeout(waiter.timer);
          waiter.reject(error);
        }
      }
    }
  }

  /** Drop a waiter; a queued prompt that reaches the head is dequeued. */
  private removeWaiter(waiter: TurnWaiter): void {
    const index = this.turnWaiters.indexOf(waiter);
    if (index < 0) return;
    this.turnWaiters.splice(index, 1);
    const head = this.turnWaiters[0];
    if (index === 0 && head?.queued) {
      head.queued = false;
      this.emitLive({ kind: "prompt_dequeued", command_id: head.commandId }, true);
    }
  }

  /**
   * Change the model or permission mode. Applied now when idle, otherwise
   * after the running turn so that turn keeps the settings it started with.
   */
  async updateSettings(settings: SessionSettings): Promise<"applied" | "deferred"> {
    this.pendingSettings = { ...this.pendingSettings, ...settings };
    if (this.turnWaiters.length && this.handle) return "deferred";
    await this.applyPendingSettings();
    return "applied";
  }

  private async applyPendingSettings(): Promise<void> {
    const { model, mode } = this.pendingSettings;
    this.pendingSettings = {};
    const handle = this.handle;
    if (!handle) return;
    if (model !== undefined) {
      if (!handle.setModel) throw new Error("this Claude Agent SDK cannot switch models");
      await handle.setModel(model === "default" ? undefined : model);
      this.emitLive({ kind: "model_changed", model }, true);
    }
    if (mode !== undefined) {
      if (!handle.setPermissionMode) throw new Error("this Claude Agent SDK cannot switch modes");
      await handle.setPermissionMode(mode);
      this.emitLive({ kind: "mode_changed", mode }, true);
    }
  }

  private progress(event: TurnProgress): void {
    const waiter = this.turnWaiters[0];
    if (waiter && !waiter.settled && waiter.progressCount++ < 200) {
      waiter.onProgress?.(event);
    }
  }

  private endError?: Error;

  /** Stop the session for good: the SDK kills the Claude Code child. */
  terminate(): void {
    this.ended = true;
    this.input.close();
    this.abort.abort();
  }

  hasPendingTurn(): boolean {
    return this.turnWaiters.length > 0;
  }

  isLive(): boolean {
    return !this.ended;
  }

  /** Queue an operator turn and resolve with the assistant reply. */
  send(
    text: string | SdkContentBlock[],
    timeoutMs: number,
    onProgress?: (event: TurnProgress) => void,
    commandId?: string,
  ): Promise<TurnOutcome> {
    if (this.ended) {
      return Promise.reject(new Error("Claude Code session ended"));
    }
    const uuid = randomUUID();
    const reply = new Promise<TurnOutcome>((resolve, reject) => {
      const waiter: TurnWaiter = {
        uuid,
        resolve,
        reject,
        settled: false,
        onProgress,
        progressCount: 0,
        commandId,
      };
      if (timeoutMs > 0) {
        waiter.timer = setTimeout(() => {
          if (!waiter.settled) {
            waiter.settled = true;
            this.removeWaiter(waiter);
            reject(new Error(`Claude Code turn timed out after ${timeoutMs}ms`));
            if (this.stopOnTimeout) {
              this.terminate();
            } else if (!this.turnWaiters.length) {
              this.endLiveTurn("failed");
              this.turnText = [];
              this.streamedText = "";
              void this.interrupt().catch(() => {});
            }
          }
        }, timeoutMs);
      }
      if (this.turnWaiters.length) {
        // A turn is running: the SDK streams this prompt in after it.
        waiter.queued = true;
        this.emitLive(
          { kind: "prompt_queued", command_id: commandId, position: this.turnWaiters.length },
          true,
        );
      }
      this.turnWaiters.push(waiter);
    });
    this.input.push({
      uuid,
      priority: "next",
      type: "user",
      message: { role: "user", content: text },
      parent_tool_use_id: null,
      session_id: this.sessionId ?? "",
    });
    return reply;
  }

  async interrupt(): Promise<void> {
    if (!this.handle) {
      throw new Error("session has no active SDK handle");
    }
    const active = this.turnWaiters[0];
    if (active) active.interruptRequested = true;
    try {
      await this.handle.interrupt();
    } catch (error) {
      if (active) active.interruptRequested = false;
      throw error;
    }
  }

  close(): void {
    this.input.close();
  }
}

/** Short text of an AskUserQuestion / ExitPlanMode input for the operator. */
function waitingText(input: unknown): string {
  if (!input || typeof input !== "object") return "";
  const value = input as Record<string, unknown>;
  if (typeof value.plan === "string") return value.plan;
  if (Array.isArray(value.questions)) {
    return value.questions
      .map((item) =>
        item && typeof item === "object" && typeof (item as { question?: unknown }).question === "string"
          ? (item as { question: string }).question
          : "",
      )
      .filter(Boolean)
      .join("\n");
  }
  if (typeof value.question === "string") return value.question;
  return "";
}

export type SessionManagerOptions = {
  /** Line logger; defaults to stderr. */
  log?: (line: string) => void;
  /** Which Claude Code binary to run; tests replace it. */
  resolveExecutable?: () => Promise<ClaudeExecutable>;
  /** Live reply progress of owned sessions (Talk streaming). */
  onLiveProgress?: LiveProgressListener;
};

function finiteNonNegative(value: unknown): number | undefined {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) {
    return undefined;
  }
  return value;
}

/** Token and cost fields a flow execution can settle from one result. */
export function readTurnUsage(message: SdkMessage): TurnUsage | undefined {
  const input = finiteNonNegative(message.usage?.input_tokens);
  const output = finiteNonNegative(message.usage?.output_tokens);
  const cost = finiteNonNegative(message.total_cost_usd);
  if (input === undefined && output === undefined && cost === undefined) {
    return undefined;
  }
  const usage: TurnUsage = { total_tokens: (input ?? 0) + (output ?? 0) };
  if (input !== undefined) {
    usage.input_tokens = input;
  }
  if (output !== undefined) {
    usage.output_tokens = output;
  }
  if (cost !== undefined) {
    usage.total_cost_usd = cost;
  }
  return usage;
}

/** A result message that ended its turn on an error. */
function resultIsError(message: SdkMessage): boolean {
  return (
    message.is_error === true ||
    (typeof message.subtype === "string" && message.subtype.startsWith("error"))
  );
}

function resultErrorText(message: SdkMessage): string {
  const text =
    (typeof message.result === "string" && message.result.trim()) ||
    (Array.isArray(message.errors) && message.errors.join("; ")) ||
    message.subtype ||
    "unknown error";
  return text.slice(0, 2000);
}

export type SendMessageParams = {
  onProgress?: (event: TurnProgress) => void;
  onSessionStarted?: (id: string, cwd?: string) => void;
  /** Envelope id of the command this turn answers. */
  commandId?: string;
  text: string;
  /** Image blocks sent with the text (attachments). */
  images?: SdkContentBlock[];
  targetSessionId?: string;
  /** Native Claude session id for SDK `resume` when the envelope has it. */
  resumeSessionId?: string;
  metadata?: Record<string, unknown>;
  /** Create a git worktree for a phone-started parallel session (G9). */
  spawnWorktree?: boolean;
  cwd?: string;
  /** Model for a new session. The host default applies when absent. */
  model?: string;
};

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Flow execution a new session runs for. Exported to the Claude Code child
 * as PRELOOP_FLOW_EXECUTION_ID so the Preloop permission hook can apply that
 * flow's approval policy to this session only.
 */
export function flowExecutionId(
  metadata: Record<string, unknown> | undefined,
): string | undefined {
  if (metadata?.["source"] !== "flow_execution") {
    return undefined;
  }
  const value = metadata["flow_execution_id"];
  return typeof value === "string" && UUID_PATTERN.test(value)
    ? value
    : undefined;
}

/**
 * Registry of sidecar-owned Claude Code sessions.
 *
 * Routing per the design memo (claude-code-remote-control.md §4):
 * - target names an owned live session -> push into its streaming input;
 * - target names a persisted-but-idle session -> resume it via the SDK;
 * - no target -> start a new session in the configured workspace.
 *
 * Interactive TUI sessions become steerable after an explicit takeover:
 * `preloop claude` exits local mode and this manager resumes the same
 * Claude session id through the Agent SDK.
 */
export class SessionManager {
  // Idle native sessions handed over by the previous service process.
  restored = new Map<string, string | null>();

  private sessions = new Map<string, OwnedSession>();
  private opening = new Map<string, Promise<OwnedSession>>();
  private registrar: SessionRegistrar;
  /** Settings for idle (not yet resumed) sessions, by native id. */
  private settings = new Map<string, SessionSettings>();
  /** Settings for the next new session when no session is targeted. */
  private nextSettings: SessionSettings = {};
  /** Model last selected remotely; reported as current_model. */
  currentModel: string | null = null;
  /** Permission mode last selected remotely; reported as current_mode. */
  currentMode: string | null = null;

  private readonly log: (line: string) => void;
  private readonly resolveExecutable: () => Promise<ClaudeExecutable>;
  private readonly onLiveProgress?: LiveProgressListener;
  private executable?: Promise<ClaudeExecutable>;

  constructor(
    private readonly config: ControlConfig,
    private readonly queryFactory: QueryFactory = sdkQueryFactory,
    options: SessionManagerOptions = {},
  ) {
    this.registrar = new SessionRegistrar(config, "claude_code");
    this.onLiveProgress = options.onLiveProgress;
    this.log =
      options.log ?? ((line: string) => process.stderr.write(`${line}\n`));
    this.resolveExecutable =
      options.resolveExecutable ??
      (queryFactory === sdkQueryFactory
        ? () => resolveClaudeExecutable(config)
        : async () =>
            config.claude_executable
              ? { path: config.claude_executable, source: "config" as const }
              : { source: "bundled" as const });
  }

  /** The Claude Code binary owned sessions run, resolved once. */
  claudeExecutable(): Promise<ClaudeExecutable> {
    // A bad claude_executable fails every turn with its reason instead of
    // silently running another binary; it is resolved again next time.
    this.executable ??= this.resolveExecutable().then(
      (executable) => {
        this.log(
          `claude binary=${executable.path ?? "bundled"} version=${executable.version ?? "unknown"} source=${executable.source}`,
        );
        if (executable.warning) {
          this.log(`warning: ${executable.warning}`);
        }
        return executable;
      },
      (error: unknown) => {
        this.executable = undefined;
        throw error;
      },
    );
    return this.executable;
  }

  private findBySessionId(sessionId: string): OwnedSession | undefined {
    for (const session of this.sessions.values()) {
      if (
        (session.sessionId === sessionId || session.key === sessionId) &&
        session.isLive()
      ) {
        return session;
      }
    }
    return undefined;
  }

  private sdkOptions(
    resumeSessionId?: string,
    cwd?: string,
    model?: string,
    executable?: ClaudeExecutable,
    abortController?: AbortController,
    executionId?: string,
    mode?: string,
  ): Record<string, unknown> {
    const options: Record<string, unknown> = {
      cwd: cwd ?? this.config.workspace_root ?? os.homedir(),
      // Load filesystem settings so the Preloop PreToolUse approval hook
      // installed by `preloop agents onboard --approvals` fires inside owned
      // sessions exactly as it does in the founder's terminal. Approvals are
      // delegated to that hook, NOT reimplemented here.
      settingSources: ["user", "project", "local"],
      // Stream events carry the reply as it is written, so Talk can show it
      // live. Whole assistant messages and the result still arrive as before.
      includePartialMessages: true,
    };
    if (this.config.permission_mode) {
      options.permissionMode = this.config.permission_mode;
    }
    if (mode) {
      options.permissionMode = mode;
    }
    if (resumeSessionId) {
      options.resume = resumeSessionId;
    }
    if (model && model !== "default") {
      options.model = model;
    }
    if (executable?.path) {
      options.pathToClaudeCodeExecutable = executable.path;
    }
    if (abortController) {
      options.abortController = abortController;
    }
    const env: Record<string, string | undefined> = { ...process.env };
    env.PRELOOP_CONTROL_OWNED = "1";
    delete env.PRELOOP_FLOW_EXECUTION_ID;
    if (executionId) {
      env.PRELOOP_FLOW_EXECUTION_ID = executionId;
    }
    options.env = env;
    return options;
  }

  private async open(
    resumeSessionId?: string,
    cwd?: string,
    model?: string,
    executionId?: string,
    onSessionStarted?: (id: string, cwd?: string) => void,
    mode?: string,
  ): Promise<OwnedSession> {
    const session = new OwnedSession(
      resumeSessionId ?? randomUUID(),
      this.registrar,
      cwd ?? this.config.workspace_root ?? os.homedir(),
      this.onLiveProgress,
      onSessionStarted,
      Boolean(executionId),
    );
    const executable = await this.claudeExecutable();
    const handle = await this.queryFactory({
      prompt: session.input,
      options: this.sdkOptions(
        resumeSessionId,
        cwd,
        model,
        executable,
        session.abort,
        executionId,
        mode,
      ),
    });
    void session.run(handle).finally(() => {
      if (this.sessions.get(session.key) === session) this.sessions.delete(session.key);
    });
    this.sessions.set(session.key, session);
    return session;
  }

  private async openForPrompt(params: SendMessageParams, resume?: string): Promise<OwnedSession> {
    let cwd = (resume && this.restored.get(resume)) || params.cwd;
    if (params.spawnWorktree) {
      cwd = await createGitWorktree(cwd ?? this.config.workspace_root ?? process.cwd());
    }
    const saved = (resume && this.settings.get(resume)) || this.nextSettings;
    if (!resume) this.nextSettings = {};
    else this.settings.delete(resume);
    return this.open(
      resume,
      cwd,
      params.model ?? saved.model,
      flowExecutionId(params.metadata),
      params.onSessionStarted,
      saved.mode,
    );
  }

  /** Deliver an operator message; returns the assistant reply text. */
  async sendMessage(params: SendMessageParams): Promise<string> {
    return (await this.completeTurn(params)).text;
  }

  /** Deliver one turn and return its text plus any SDK usage totals. */
  async completeTurn(params: SendMessageParams): Promise<TurnOutcome> {
    const target = params.targetSessionId;
    const resume = params.resumeSessionId ?? target;
    let session = target ? this.findBySessionId(target) : undefined;
    if (!session && resume && resume !== target) {
      session = this.findBySessionId(resume);
    }
    if (!session) {
      const pending = resume && this.opening.get(resume);
      if (pending) {
        session = await pending;
      } else {
        const opening = this.openForPrompt(params, resume);
        if (resume) this.opening.set(resume, opening);
        try {
          session = await opening;
        } finally {
          if (resume) this.opening.delete(resume);
        }
      }
    }
    if (resume) this.restored.delete(resume);
    const timeoutMs = selectTurnTimeoutMs(
      this.config,
      params.metadata,
      params.metadata?.source === "flow_execution" ? DEFAULT_TURN_TIMEOUT_MS : 0,
    );
    const executable = await this.claudeExecutable();
    const binary = `${executable.path ?? "bundled"} version=${executable.version ?? "unknown"}`;
    const started = Date.now();
    const owned = session;
    const label = () => owned.sessionId ?? "starting";
    const modelLabel = params.model ?? "default";
    const executionLabel = flowExecutionId(params.metadata) ?? "-";
    const action = session.hasPendingTurn() ? "follow-up prompt" : "turn start";
    this.log(
      `${action} session=${label()} model=${modelLabel} execution_id=${executionLabel} binary=${binary} timeout_ms=${timeoutMs}`,
    );
    const content: string | SdkContentBlock[] = params.images?.length
      ? [{ type: "text", text: params.text }, ...params.images]
      : params.text;
    try {
      const reply = await session.send(
        content,
        timeoutMs,
        params.onProgress,
        params.commandId,
      );
      if (!reply.interrupted) {
        params.onProgress?.({
          kind: "summary",
          summary: `Turn completed in ${Date.now() - started}ms; tokens: ${reply.usage?.total_tokens ?? "unknown"}`,
        });
      }
      this.log(
        `turn end session=${label()} outcome=${reply.interrupted ? "interrupted" : "completed"} duration_ms=${Date.now() - started} model=${modelLabel} execution_id=${executionLabel} binary=${binary}`,
      );
      return reply;
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      const outcome = /timed out/.test(message) ? "timeout" : "failed";
      params.onProgress?.({
        kind: "summary",
        summary: `Turn ${outcome} after ${Date.now() - started}ms`,
      });
      this.log(
        `turn error session=${label()} outcome=${outcome} duration_ms=${Date.now() - started} model=${modelLabel} execution_id=${executionLabel} binary=${binary} error=${JSON.stringify(message.slice(0, 500))}`,
      );
      if (!owned.isLive() && this.sessions.get(owned.key) === owned) {
        this.sessions.delete(owned.key);
      }
      throw error;
    }
  }

  /**
   * Set the model and/or permission mode of a session. A live session gets
   * it now, or after its running turn; an idle one when it is resumed; with
   * no target, the next new session.
   */
  async updateSettings(
    targetSessionId: string | undefined,
    settings: SessionSettings,
  ): Promise<{ sessionId?: string; status: "applied" | "deferred" | "stored" }> {
    if (settings.model !== undefined) this.currentModel = settings.model;
    if (settings.mode !== undefined) this.currentMode = settings.mode;
    const session = targetSessionId
      ? this.findBySessionId(targetSessionId)
      : this.mostRecentSession();
    if (session) {
      const status = await session.updateSettings(settings);
      return { sessionId: session.sessionId, status };
    }
    if (targetSessionId) {
      this.settings.set(targetSessionId, {
        ...this.settings.get(targetSessionId),
        ...settings,
      });
    } else {
      this.nextSettings = { ...this.nextSettings, ...settings };
    }
    return { sessionId: targetSessionId, status: "stored" };
  }

  /** Working directory of a live owned session. */
  sessionCwd(sessionId: string): string | undefined {
    return this.findBySessionId(sessionId)?.cwd ?? this.restored.get(sessionId) ?? undefined;
  }

  /** Close owned SDK sessions so a local `claude --resume` can take the TTY. */
  async release(targetSessionId?: string): Promise<string | undefined> {
    const session = targetSessionId
      ? (this.findBySessionId(targetSessionId) ??
        this.sessions.get(targetSessionId))
      : this.mostRecentSession();
    const sessionId = session?.sessionId;
    if (session) {
      try {
        await session.interrupt();
      } catch {
        // already idle
      }
      session.close();
      this.sessions.delete(session.key);
    }
    const released = sessionId ?? (targetSessionId && this.restored.has(targetSessionId) ? targetSessionId : undefined);
    if (released) this.restored.delete(released);
    return released;
  }

  /** Interrupt an owned session. Observed TUI sessions are not interruptible. */
  async interrupt(targetSessionId?: string): Promise<void> {
    const session = targetSessionId
      ? this.findBySessionId(targetSessionId)
      : this.mostRecentSession();
    if (!session) {
      throw new Error(
        "interrupt is only supported for sessions owned by the sidecar; " +
          "interactive terminal sessions must be interrupted locally",
      );
    }
    await session.interrupt();
  }

  private mostRecentSession(): OwnedSession | undefined {
    let latest: OwnedSession | undefined;
    for (const session of this.sessions.values()) {
      if (!session.isLive()) continue;
      if (!latest || session.lastActivity > latest.lastActivity) {
        latest = session;
      }
    }
    return latest;
  }

  ownedSessionIds(): string[] {
    return this.snapshot().map(([id]) => id);
  }

  snapshot(): [string, string | null][] {
    const ids = new Map(this.restored);
    for (const session of this.sessions.values()) {
      if (session.isLive() && session.sessionId) ids.set(session.sessionId, session.cwd ?? null);
    }
    return [...ids];
  }

  stop(): void {
    for (const session of this.sessions.values()) {
      session.terminate();
    }
    this.sessions.clear();
  }
}

/** G9: isolate a phone-started session in its own git worktree. */
export async function createGitWorktree(repoRoot: string): Promise<string> {
  const dest = path.join(
    os.tmpdir(),
    `preloop-claude-${Date.now()}-${randomUUID().slice(0, 8)}`,
  );
  await execFileAsync("git", ["worktree", "add", "--detach", dest, "HEAD"], {
    cwd: repoRoot,
  });
  return dest;
}
