import { SessionRegistrar } from "./session-registration.js";
// Codex session layer. The WebSocket sidecar in index.ts is ported from
// runtime-plugins/claude-preloop/src/index.ts; this file is the runtime-
// specific half and is the only place that talks to @openai/codex-sdk.
//
// `CodexClient` is the seam between the sidecar and a Codex driver. The SDK
// implementation below runs threads the sidecar owns; src/app-server-client.ts
// drives interactive TUI threads on the shared `codex app-server` daemon.

import os from "node:os";
import { randomUUID } from "node:crypto";
import { employeeClientOptionsFor } from "./employee.js";

import type { ControlConfig } from "./config.js";
import { resolveSandboxMode } from "./config.js";
import { AppServerDriver, stdioTransportFactory } from "./app-server-client.js";
import type { AppServerEvent } from "./app-server-client.js";
import { SdkThreadEvent, sdkProgressEvents } from "./sdk-progress.js";

/** Default execution deadline for a flow without a supplied limit. */
export const DEFAULT_TURN_TIMEOUT_MS = 5 * 60 * 1000;

export type CodexUsage = {
  input_tokens: number;
  cached_input_tokens: number;
  cache_write_input_tokens: number;
  output_tokens: number;
  reasoning_output_tokens: number;
};

export type CodexTurn = {
  finalResponse: string;
  usage: CodexUsage | null;
  interrupted?: true;
};

export type CodexThreadOptions = {
  workingDirectory: string;
  skipGitRepoCheck: boolean;
  sandboxMode: string;
  model?: string;
};

/** Turn input: plain text, or text plus local image paths (SDK `Input`). */
export type CodexInput =
  | string
  | ({ type: "text"; text: string } | { type: "local_image"; path: string })[];

export type CodexRunOptions = {
  signal?: AbortSignal;
  onSessionStarted?: (id: string) => Promise<void>;
  /** Progress of the streamed turn, keyed by the Codex thread id. */
  onProgress?: (threadId: string, event: AppServerEvent) => void;
};

/** One Codex thread. `id` may be null until the first turn starts. */
export interface CodexThread {
  readonly id: string | null;
  run(input: CodexInput, options?: CodexRunOptions): Promise<CodexTurn>;
}

/**
 * What the sidecar needs from a Codex driver.
 * `@openai/codex-sdk` (`Codex.startThread` / `resumeThread` / `Thread.run`)
 * is the current implementation. `codex app-server` can replace it later.
 */
export interface CodexClient {
  startThread(options: CodexThreadOptions): CodexThread;
  resumeThread(id: string, options: CodexThreadOptions): CodexThread;
}

export type CodexClientFactory = (config: ControlConfig) => CodexClient;

export type TurnOutcome = {
  reply_text: string;
  working_directory?: string;
  session_id?: string;
  usage?: CodexUsage | null;
  /** Set when the in-flight run was aborted by interrupt. */
  stopped?: boolean;
  /** Set when the line steered a TUI turn that was already running. */
  steered?: boolean;
};

export type SendMessageParams = {
  onDelivery?: (state: "queued" | "sent") => void;
  text: string;
  targetSessionId?: string;
  resumeSessionId?: string;
  metadata?: Record<string, unknown>;
  cwd?: string;
  /** Force `startThread` even when the envelope names a session. */
  startNewSession?: boolean;
  commandId?: string;
  onSessionStarted?: (id: string, cwd?: string) => void;
  /** Absolute paths of images to send with the text as image input. */
  images?: string[];
  /** Model override for this and later turns of the thread. */
  model?: string;
  /** Sandbox mode override for this and later turns of the thread. */
  sandboxMode?: string;
  /** The prompt waits behind `position` earlier turns of the same thread. */
  onQueued?: (position: number, sessionId: string | undefined) => void;
  /** A prompt reported by `onQueued` is starting its own turn now. */
  onDequeued?: (sessionId: string | undefined) => void;
  /** session_progress events of the turn (headless SDK turns). */
  onProgress?: (threadId: string, event: AppServerEvent) => void;
};

/** Talk has no implicit deadline. Flows keep their budget and any host cap. */
function turnTimeoutMs(config: ControlConfig, metadata?: Record<string, unknown>): number {
  const limits = metadata?.run_limits as Record<string, unknown> | undefined;
  const seconds = limits?.timeout_seconds ?? limits?.max_duration_seconds ?? metadata?.timeout_seconds;
  const configured = config.turn_timeout_ms;
  const hostLimit = typeof configured === "number" && Number.isFinite(configured) && configured > 0
    ? configured : undefined;
  if (typeof seconds === "number" && Number.isFinite(seconds) && seconds > 0) {
    return Math.min(seconds * 1000, hostLimit ?? Infinity, 24 * 60 * 60 * 1000);
  }
  const isFlow = metadata?.source === "flow_execution" || limits ||
    config.codex_employee_scoped;
  return hostLimit ?? (isFlow ? DEFAULT_TURN_TIMEOUT_MS : 0);
}

type OwnedThread = {
  key: string;
  thread: CodexThread;
  controller?: AbortController;
  /** The SDK can still be cancelling after the operator's deadline expires. */
  activeRun?: Promise<void>;
  lastActivity: number;
  cwd?: string;
  registrar: SessionRegistrar;
  /** Prior turn on this thread. The next turn waits so two runs cannot overlap. */
  tail?: Promise<void>;
  /** Turns accepted for this thread and not finished yet (running + queued). */
  depth: number;
  client: CodexClient;
  options: CodexThreadOptions;
};

/** Options passed to `new Codex(...)`. Approval policy is intentionally absent. */
export function clientOptionsFor(
  config: ControlConfig,
): { codexPathOverride?: string; apiKey?: string; baseUrl?: string; env?: Record<string, string>; config?: Record<string, unknown> } {
  if (config.codex_employee_scoped) return employeeClientOptionsFor(config);
  return {
    env: {
      ...Object.fromEntries(Object.entries(process.env).filter((entry): entry is [string, string] => typeof entry[1] === "string")),
      ...(config.codex_home ? { CODEX_HOME: config.codex_home } : {}),
      PRELOOP_CONTROL_OWNED: "1",
    },
    ...(config.codex_path ? { codexPathOverride: config.codex_path } : {}),
    ...(config.codex_gateway_api_key ? { apiKey: config.codex_gateway_api_key } : {}),
    ...(config.codex_gateway_base_url ? { baseUrl: config.codex_gateway_base_url } : {}),
  };
}

export function threadOptionsFor(
  config: ControlConfig,
  cwd?: string,
): CodexThreadOptions {
  const options: CodexThreadOptions = {
    workingDirectory: cwd ?? config.workspace_root ?? os.homedir(),
    skipGitRepoCheck: true,
    sandboxMode: resolveSandboxMode(config),
  };
  if (config.codex_model && config.codex_model.trim() !== "") {
    options.model = config.codex_model;
  }
  return options;
}

type LoadableClient = CodexClient & {
  load?: () => Promise<CodexClient>;
};

/** Default factory: lazily import `@openai/codex-sdk`. */
export const sdkCodexClientFactory: CodexClientFactory = (config) => {
  let client: CodexClient | undefined;
  let pending: Promise<CodexClient> | undefined;
  const holder: LoadableClient = {
    startThread(options) {
      if (!client) {
        throw new Error("Codex SDK client is not loaded");
      }
      return client.startThread(options);
    },
    resumeThread(id, options) {
      if (!client) {
        throw new Error("Codex SDK client is not loaded");
      }
      return client.resumeThread(id, options);
    },
    load() {
      pending ??= (async () => {
        if (client) {
          return client;
        }
        const sdk = (await import("@openai/codex-sdk")) as {
          Codex: new (options?: ReturnType<typeof clientOptionsFor>) => {
            startThread(options?: Record<string, unknown>): SdkThread;
            resumeThread(
              id: string,
              options?: Record<string, unknown>,
            ): SdkThread;
          };
        };
        const codex = new sdk.Codex(clientOptionsFor(config));
        client = {
          startThread(options) {
            return wrapThread(codex.startThread(toSdkThreadOptions(options)));
          },
          resumeThread(id, options) {
            return wrapThread(
              codex.resumeThread(id, toSdkThreadOptions(options)),
            );
          },
        };
        return client;
      })();
      return pending;
    },
  };
  return holder;
};

type SdkThread = {
  readonly id: string | null;
  run(
    input: CodexInput,
    options?: { signal?: AbortSignal },
  ): Promise<{ finalResponse: string; usage: CodexUsage | null }>;
  runStreamed?(input: CodexInput, options?: { signal?: AbortSignal }): Promise<{ events: AsyncIterable<{
    type: string; thread_id?: string; item?: {type: string; text?: string};
    usage?: CodexUsage; error?: {message: string};
  }> }>;

};

function toSdkThreadOptions(
  options: CodexThreadOptions,
): Record<string, unknown> {
  // Do not set approvalPolicy. Codex's own approval behaviour, including
  // the hook at ~/.codex/hooks.json, stays in force.
  const sdkOptions: Record<string, unknown> = {
    workingDirectory: options.workingDirectory,
    skipGitRepoCheck: options.skipGitRepoCheck,
    sandboxMode: options.sandboxMode,
  };
  if (options.model) {
    sdkOptions.model = options.model;
  }
  return sdkOptions;
}

/** Adapt an SDK thread; exported for tests. */
export function wrapThread(thread: SdkThread): CodexThread {
  return {
    get id() {
      return thread.id;
    },
    async run(input, options) {
      if (!thread.runStreamed || !options?.onSessionStarted) return thread.run(input, options);
      const { events } = await thread.runStreamed(input, { signal: options.signal });
      let finalResponse = "";
      let usage: CodexUsage | null = null;
      const assistantItems = new Map<string, string>();
      // exec has no turn id; one per run keeps a turn's events together.
      const turnId = randomUUID();
      const progress = (event: SdkThreadEvent) => {
        const id = thread.id;
        if (!id || !options.onProgress) return;
        for (const mapped of sdkProgressEvents(event, turnId)) options.onProgress(id, mapped);
      };
      try {
        for await (const event of events) {
          if (event.type === "thread.started" && event.thread_id) await options.onSessionStarted(event.thread_id);
          const sdkEvent: SdkThreadEvent = event;
          if (sdkEvent.item?.type === "agent_message" && sdkEvent.item.text) {
            const item = sdkEvent.item;
            const key = item.id ?? "";
            const previous = assistantItems.get(key) ?? "";
            const text = sdkEvent.item.text;
            assistantItems.set(key, text);
            if (event.type === "item.completed") finalResponse = text;
            progress({ ...sdkEvent, item: { ...item, text: text.slice(previous.length) } });
          } else if (event.type === "turn.failed") {
            if (!options.signal?.aborted) progress(sdkEvent);
            throw new Error(event.error?.message ?? "Codex turn failed");
          } else {
            progress(sdkEvent);
            if (event.type === "turn.completed") usage = event.usage ?? null;
          }
        }
      } catch (error) {
        if (!options.signal?.aborted) throw error;
      }
      if (options.signal?.aborted) {
        const partial = [...assistantItems.values()].join("\n");
        if (thread.id) {
          options.onProgress?.(thread.id, {
            kind: "turn_completed", turn_id: turnId, status: "interrupted", duration_ms: null,
            final_text: partial,
          });
        }
        return { finalResponse: partial, usage, interrupted: true };
      }
      return { finalResponse, usage };
    },
  };
}

/**
 * Load the real SDK client. The sync `CodexClient` surface is what
 * `SessionManager` calls; this awaits the dynamic import once.
 */
export async function ensureSdkClient(
  factory: CodexClientFactory,
  config: ControlConfig,
): Promise<CodexClient> {
  const created = factory(config) as LoadableClient;
  if (typeof created.load === "function") {
    return created.load();
  }
  return created;
}

/**
 * Owned Talk threads use private app-server turns for token streaming.
 * Fall back to the SDK only if app-server cannot initialize, before any turn.
 */
function streamingClient(config: ControlConfig, sdk: CodexClient): CodexClient {
  const thread = (options: CodexThreadOptions, resumeId?: string): CodexThread => {
    let id = resumeId ?? null;
    return {
      get id() { return id; },
      async run(input, runOptions) {
        const driver = new AppServerDriver({
          owned: true,
          transportFactory: stdioTransportFactory(
            config.codex_path, config.codex_home, options.workingDirectory, true,
          ),
        });
        let client: CodexClient = driver;
        try {
          await driver.ready();
        } catch {
          driver.stop();
          client = sdk;
        }
        const native = id ? client.resumeThread(id, options) : client.startThread(options);
        try {
          return await native.run(input, {
            ...runOptions,
            onSessionStarted: async (startedId) => {
              id = startedId;
              await runOptions?.onSessionStarted?.(startedId);
            },
          });
        } finally {
          id = native.id ?? id;
        }
      },
    };
  };
  return {
    startThread: (options) => thread(options),
    resumeThread: (id, options) => thread(options, id),
  };
}

export class SessionManager {
  // Idle native sessions handed over by the previous service process.
  restored = new Map<string, string | null>();

  private sessions = new Map<string, OwnedThread>();
  private opening = new Map<string, Promise<OwnedThread>>();
  private registrar: SessionRegistrar;
  private commandSessions = new Map<string, OwnedThread>();
  private client?: CodexClient;
  private clientPromise?: Promise<CodexClient>;

  constructor(
    private readonly config: ControlConfig,
    private readonly clientFactory: CodexClientFactory = sdkCodexClientFactory,
  ) { this.registrar = new SessionRegistrar(config, "codex"); }

  private async clientOrLoad(): Promise<CodexClient> {
    if (this.client) {
      return this.client;
    }
    this.clientPromise ??= ensureSdkClient(this.clientFactory, this.config);
    this.client = await this.clientPromise;
    return this.client;
  }

  private find(sessionId: string): OwnedThread | undefined {
    const direct = this.sessions.get(sessionId);
    if (direct) {
      return direct;
    }
    for (const session of this.sessions.values()) {
      if (session.thread.id === sessionId || session.key === sessionId) {
        return session;
      }
    }
    return undefined;
  }

  private remember(session: OwnedThread): void {
    const id = session.thread.id;
    if (id && id !== session.key) {
      this.sessions.delete(session.key);
      session.key = id;
    }
    this.sessions.set(session.key, session);
  }

  private async openThread(params: SendMessageParams, resumeId?: string): Promise<OwnedThread> {
    const gateway = params.metadata?.["gateway"] as Record<string, string> | undefined;
    const taskConfig = gateway ? {
      ...this.config, codex_employee_scoped: true,
      codex_employee_mcp_enabled: params.metadata?.["mcp_enabled"] === true,
      codex_employee_api_url: gateway.api_url,
      codex_gateway_api_key: gateway.api_key,
      codex_gateway_base_url: gateway.base_url, codex_model: gateway.model,
    } : this.config;
    const sdk = gateway ? await ensureSdkClient(this.clientFactory, taskConfig) : await this.clientOrLoad();
    const streamTalk = this.clientFactory === sdkCodexClientFactory
      && taskConfig.codex_app_server_enabled !== false && !taskConfig.codex_employee_scoped
      && !taskConfig.codex_gateway_api_key && !taskConfig.codex_gateway_base_url
      && params.metadata?.source !== "flow_execution" && !gateway;
    const client = streamTalk ? streamingClient(taskConfig, sdk) : sdk;
    const cwd = (resumeId && this.restored.get(resumeId)) || params.cwd;
    const options = threadOptionsFor(taskConfig, cwd);
    if (params.model) options.model = params.model;
    if (params.sandboxMode) options.sandboxMode = params.sandboxMode;
    const thread = resumeId
      ? client.resumeThread(resumeId, options)
      : client.startThread(options);
    const session: OwnedThread = {
      key: thread.id ?? resumeId ?? `pending-${randomUUID()}`,
      thread,
      lastActivity: Date.now(),
      cwd: options.workingDirectory,
      depth: 0,
      client,
      options,
      registrar: taskConfig.codex_employee_scoped
        ? new SessionRegistrar({control_ws_url: taskConfig.control_ws_url, bearer_token: taskConfig.codex_gateway_api_key}, "codex")
        : this.registrar,
    };
    this.remember(session);
    await session.registrar.register(thread.id ?? undefined, options.workingDirectory);
    return session;
  }

  /** Deliver an operator message. Returns reply text plus optional usage. */
  async sendMessage(params: SendMessageParams): Promise<TurnOutcome> {
    const target = params.startNewSession ? undefined : params.targetSessionId;
    const resume = params.startNewSession ? undefined : params.resumeSessionId ?? target;
    const pending = resume && this.opening.get(resume);
    let session = target ? this.find(target) : undefined;
    if (pending) session = await pending;
    else if (!session && resume) session = this.find(resume);
    if (!session) {
      const opening = this.openThread(params, resume);
      if (resume) this.opening.set(resume, opening);
      try {
        session = await opening;
      } finally {
        if (resume) this.opening.delete(resume);
      }
    }
    if (resume) this.restored.delete(resume);
    const limits = params.metadata?.["run_limits"] as Record<string, number> | undefined;
    if (limits?.max_history_chars && params.text.length > limits.max_history_chars) {
      throw new Error("Employee prompt exceeds configured context limit");
    }
    const timeoutMs = turnTimeoutMs(this.config, params.metadata);
    // One run at a time per thread. A second send_message waits instead of
    // replacing session.controller (which would hide the first turn from
    // interrupt) or calling thread.run twice on a live SDK thread.
    params.onDelivery?.("queued");
    const previous = session.tail ?? Promise.resolve();
    const owned = session;
    const position = owned.depth;
    owned.depth += 1;
    if (position > 0) params.onQueued?.(position, owned.thread.id ?? undefined);
    const input: CodexInput = params.images?.length
      ? [
          { type: "text", text: params.text },
          ...params.images.map((image) => ({ type: "local_image" as const, path: image })),
        ]
      : params.text;
    const run = async () => {
      try {
        await owned.activeRun;
        if (position > 0) params.onDequeued?.(owned.thread.id ?? undefined);
        this.applyOverrides(owned, params);
        if (params.commandId) this.commandSessions.set(params.commandId, owned);
        params.onDelivery?.("sent");
        return await this.runTurn(owned, input, timeoutMs, params.onSessionStarted, params.onProgress);
      } finally {
        if (params.commandId) this.commandSessions.delete(params.commandId);
        owned.depth -= 1;
      }
    };
    const outcome = previous.then(
      run,
      run,
    );
    session.tail = outcome.then(
      () => undefined,
      () => undefined,
    );
    return outcome;
  }

  /**
   * Apply a model or sandbox change to an owned thread before its next turn.
   * SDK thread options are fixed per thread object, so a changed thread is
   * resumed by id with the new options (same rollout, same history).
   */
  private applyOverrides(session: OwnedThread, params: SendMessageParams): void {
    const model = params.model ?? session.options.model;
    const sandboxMode = params.sandboxMode ?? session.options.sandboxMode;
    if (model === session.options.model && sandboxMode === session.options.sandboxMode) return;
    const options = { ...session.options, sandboxMode, ...(model ? { model } : {}) };
    session.options = options;
    const id = session.thread.id;
    if (id) session.thread = session.client.resumeThread(id, options);
  }

  private async runTurn(
    session: OwnedThread,
    text: CodexInput,
    timeoutMs: number,
    onSessionStarted?: (id: string, cwd?: string) => void,
    onProgress?: (threadId: string, event: AppServerEvent) => void,
  ): Promise<TurnOutcome> {
    const registeredId = session.thread.id;
    if (registeredId) onSessionStarted?.(registeredId, session.cwd);
    const controller = new AbortController();
    session.controller = controller;
    session.lastActivity = Date.now();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let timedOut = false;
    try {
      const turn = await new Promise<CodexTurn>((resolve, reject) => {
        if (timeoutMs > 0) {
          timer = setTimeout(() => {
            timedOut = true;
            controller.abort();
            reject(
              new Error(
                `Codex turn timed out after ${timeoutMs}ms; ` +
                  "the thread may still be running",
              ),
            );
          }, timeoutMs);
        }
        const running = session.thread.run(text, { signal: controller.signal, onProgress, onSessionStarted: async id => {
          this.remember(session);
          if (id !== registeredId) onSessionStarted?.(id, session.cwd);
          await session.registrar.register(id, session.cwd);
        } });
        session.activeRun = running.then(resolve, reject);
      });
      this.remember(session);
      await session.registrar.register(session.thread.id ?? undefined, session.cwd);
      return {
        reply_text: turn.finalResponse ?? "",
        working_directory: session.cwd,
        session_id: session.thread.id ?? undefined,
        usage: turn.usage ?? null,
        ...(turn.interrupted ? { stopped: true } : {}),
      };
    } catch (error) {
      if (timedOut) {
        throw new Error(
          `Codex turn timed out after ${timeoutMs}ms; ` +
            "the thread may still be running",
        );
      }
      if (controller.signal.aborted && isAbortError(error)) {
        this.remember(session);
        return {
          reply_text: "",
          session_id: session.thread.id ?? undefined,
          stopped: true,
        };
      }
      throw error;
    } finally {
      if (timer) {
        clearTimeout(timer);
      }
      if (session.controller === controller) {
        session.controller = undefined;
      }
    }
  }

  /** Abort the in-flight run on an owned thread. */
  async interrupt(targetSessionId?: string, commandId?: string): Promise<void> {
    const commandSession = commandId ? this.commandSessions.get(commandId) : undefined;
    const target = targetSessionId ? this.find(targetSessionId) : undefined;
    const session = target ?? commandSession
      ?? (!targetSessionId && !commandId ? this.mostRecent() : undefined);
    if (!session || !session.controller) {
      throw new Error(
        "interrupt is only supported for sessions owned by the sidecar; " +
          "interactive terminal sessions must be interrupted locally",
      );
    }
    session.controller.abort();
  }

  /** Stop an owned thread so a local Codex TUI can resume it. */
  async release(targetSessionId?: string): Promise<string | undefined> {
    const session = targetSessionId
      ? this.find(targetSessionId)
      : this.mostRecent();
    const sessionId = session?.thread.id ?? undefined;
    if (session) {
      session.controller?.abort();
      this.sessions.delete(session.key);
      if (session.thread.id) {
        this.sessions.delete(session.thread.id);
      }
    }
    const released = sessionId ?? (targetSessionId && this.restored.has(targetSessionId) ? targetSessionId : undefined);
    if (released) this.restored.delete(released);
    return released;
  }

  private mostRecent(): OwnedThread | undefined {
    let latest: OwnedThread | undefined;
    for (const session of this.sessions.values()) {
      if (!latest || session.lastActivity > latest.lastActivity) {
        latest = session;
      }
    }
    return latest;
  }

  /** Working directory of an owned thread, including a restored thread. */
  sessionCwd(sessionId: string): string | undefined {
    return this.find(sessionId)?.cwd ?? this.restored.get(sessionId) ?? undefined;
  }

  ownedSessionIds(): string[] {
    return this.snapshot().map(([id]) => id);
  }

  snapshot(): [string, string | null][] {
    const ids = new Map(this.restored);
    for (const session of this.sessions.values()) {
      if (session.thread.id) ids.set(session.thread.id, session.cwd ?? null);
    }
    return [...ids];
  }

  stop(): void {
    for (const session of this.sessions.values()) {
      session.controller?.abort();
    }
    this.sessions.clear();
  }
}

function isAbortError(error: unknown): boolean {
  if (error instanceof Error) {
    return (
      error.name === "AbortError" ||
      error.message.toLowerCase().includes("abort")
    );
  }
  return false;
}
