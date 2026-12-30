import os from "node:os";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import { pathToFileURL } from "node:url";

import WebSocket from "ws";

import {
  DEFAULT_APPROVAL_TIMEOUT_MS,
  DEFAULT_TURN_TIMEOUT_MS,
  PROTOCOL,
  RUNTIME,
  loadControlConfig,
  resolveConfigPath,
  verifyConfig,
  type ControlConfig,
} from "./config.js";

import {
  materializeAttachments,
  type PromptAttachment,
  type PromptPart,
} from "./attachments.js";
import { DirectoryPolicy, resolveWorkingDirectory } from "./directory.js";
import { registerWindowLock } from "./lock.js";
import { refreshModels } from "./models.js";
import {
  isPreloopMCPTool,
  isSafeReadShellCommand,
  mapOpenCodeToolName,
  normalizeToolArgs,
  applyChangedArgs,
  canReplaceArgs,
} from "./tools.js";

/**
 * Arguments OpenCode passes to the `tool.execute.before` plugin hook
 * (https://opencode.ai/docs/plugins/): the tool id plus the session and call
 * ids, and a mutable `args` bag. Throwing from the hook denies the call.
 */
export type ToolExecuteBeforeInput = {
  tool: string;
  sessionID?: string;
  callID?: string;
};

export type ToolExecuteBeforeOutput = {
  args?: Record<string, unknown>;
};

/**
 * What `tool.execute.after` may change: the text of a built-in tool, or the
 * content list of an MCP tool.
 */
export type ToolExecuteAfterOutput = {
  output?: unknown;
  content?: unknown;
};

export type ToolGateOutcome = {
  /** True when the call was allowed to run. Denials throw instead. */
  allowed: true;
  skipped?: "disabled" | "preloop-mcp-tool" | "safe-read" | "cached";
  reason?: string;
};

/**
 * Structural mirror of OpenCode's permission-ask request
 * (packages/opencode/src/permission/next.ts: PermissionNext.Request, delivered
 * to plugins through the generic `event` hook as `{ type:
 * "permission.asked", properties }`). Declared locally so the plugin keeps a
 * zero runtime dependency on the `@opencode-ai/plugin` SDK.
 *
 * NOTE: OpenCode's documented `permission.ask` plugin hook is defined in the
 * SDK types but never triggered by the permission system (anomalyco/opencode
 * issues #7006 and #9229); the supported surface is the `permission.asked`
 * bus event plus a reply through the SDK client.
 */
export type PermissionRequest = {
  id: string;
  sessionID?: string;
  /** Permission action that matched an "ask" rule, e.g. "bash". */
  permission?: string;
  /** Resource patterns the tool proposed (e.g. command prefixes). */
  patterns?: string[];
  metadata?: Record<string, unknown>;
  title?: string;
  callID?: string;
};

export type PermissionEvent = {
  type: "permission.asked" | "permission.replied";
  properties?: Partial<PermissionRequest> & { id?: string };
};

/** Reply values accepted by OpenCode's permission reply endpoint. */
export type PermissionResponse = "once" | "always" | "reject";

/**
 * Minimal structural view of the OpenCode SDK client handed to plugins. The
 * real client is generated; only the members used here are declared.
 */
/** Body accepted by OpenCode's prompt endpoints. */
export type PromptBody = {
  parts: PromptPart[];
  /** Model override for this turn (`set_model`). */
  model?: { providerID: string; modelID: string };
  /** OpenCode agent for this turn (`set_mode`), e.g. "build" or "plan". */
  agent?: string;
};

export type OpenCodeClient = {
  permission?: {
    reply: (input: {
      /** `sessionID` is required by the HTTP endpoint the sidecar uses. */
      path: { id: string; sessionID?: string };
      body: { response: PermissionResponse };
      /** OpenCode instance directory of the session (sidecar). */
      query?: { directory?: string };
    }) => Promise<unknown>;
  };
  /** Provider/model catalog (`GET /config/providers`) and config. */
  config?: {
    providers?: () => Promise<unknown>;
    get?: () => Promise<unknown>;
  };
  /** Agent list (`GET /agent`): OpenCode's modes such as build and plan. */
  app?: {
    agents?: () => Promise<unknown>;
  };
  session?: {
    /** Create a session (`POST /session`); used for start_new_session. */
    create?: (input: { body?: { title?: string }; query?: { directory?: string }; }) => Promise<unknown>;
    /**
     * Async prompt surface: enqueues the user message and resolves as soon
     * as OpenCode accepts it. Present on recent SDK builds.
     */
    chat?: (input: {
      path: { id: string };
      body: PromptBody;
      query?: { directory?: string };
    }) => Promise<unknown>;
    /**
     * Blocking prompt surface (https://opencode.ai/docs/sdk/): resolves with
     * the assistant's reply once the turn finishes.
     */
    prompt?: (input: {
      path: { id: string };
      body: PromptBody;
      query?: { directory?: string };
    }) => Promise<unknown>;
    /** Abort a running session (https://opencode.ai/docs/sdk/). */
    abort?: (input: { path: { id: string }; query?: { directory?: string }; }) => Promise<unknown>;
  };
};

type FetchLike = (
  input: string,
  init?: {
    method?: string;
    headers?: Record<string, string>;
    body?: string;
    signal?: AbortSignal;
  },
) => Promise<{
  ok: boolean;
  status: number;
  json: () => Promise<unknown>;
  arrayBuffer?: () => Promise<ArrayBuffer>;
}>;

export type PermissionDecision = {
  decision: "allow" | "deny";
  reason_code?: string;
  reason?: string;
  request_id?: string;
  /**
   * Approval scope chosen by the operator. `session` and `always` map to
   * OpenCode's "always" reply, which allows the same permission for the
   * rest of the session; `always` is additionally enforced server-side.
   */
  scope?: "once" | "session" | "always";
  /** The complete arguments to run instead, when a person changed them. */
  updated_input?: Record<string, unknown> | null;
  /** Tells the agent who changed which arguments. */
  argument_changes_note?: string | null;
  approval_outcome?: { changed_arguments?: unknown[] | null } | null;
};

export type CatalogEntry = { id: string; label: string };

type QueuedPrompt = {
  commandId: string;
  run: () => Promise<unknown>;
  resolve: (value: unknown) => void;
  reject: (error: unknown) => void;
};

/** The members of an OpenCode message part read for session_progress. */
type OpenCodePart = {
  id?: string;
  type?: string;
  text?: string;
  sessionID?: string;
  messageID?: string;
  callID?: string;
  tool?: string;
  state?: {
    status?: string;
    input?: Record<string, unknown>;
    metadata?: { exit?: unknown };
  };
};

export type OperatorCommand = {
  message_id?: string;
  type?: string;
  name?: string;
  payload?: {
    text?: string;
    message?: string;
    interrupt?: boolean;
    target_session_id?: string;
    session_reference?: string;
    runtime_session_id?: string;
    /** OpenCode's own session id (`ses_…`); the target is Preloop's UUID. */
    session_source_id?: string;
    start_new_session?: boolean;
    /** Directory for the turn; the sidecar runs the session there. */
    working_directory?: string;
    metadata?: Record<string, unknown>;
    attachments?: PromptAttachment[];
    /** `set_model`: "<providerID>/<modelID>". */
    model?: string;
    /** `set_mode`: OpenCode agent name. */
    mode?: string;
  };
};

/**
 * Close code the server sends when evicting a superseded WebSocket.  Must
 * match `EVICTION_CLOSE_CODE` on the server and in the Python client.
 */
const EVICTION_CLOSE_CODE = 4000;

const OPENCODE_SESSION_ID = /^ses_[A-Za-z0-9_-]+$/;

/** Reconnect backoff bounds and heartbeat cadence (mirror the Python client). */
const RECONNECT_BASE_DELAY_MS = 2_000;
const RECONNECT_MAX_DELAY_MS = 30_000;
const HEARTBEAT_INTERVAL_MS = 30_000;

/** Upper bound on remembered command ids / pending approval ids. */
const DEDUPE_MAX_ENTRIES = 512;

export class PreloopOpenCodePlugin {
  runtime = RUNTIME;
  private controlConfig?: ControlConfig;
  private socket?: WebSocket;
  private client?: OpenCodeClient;
  private stopped = false;
  private noteSessionEnds = new Map<string, Promise<void>>();
  private noteSessions = new Map<string, Promise<void>>();
  private pendingNoteAcks = new Map<string, string[]>();
  private noteTransforms = new Map<string, Promise<void>>();
  private reconnectAttempts = 0;
  private reconnectTimer?: ReturnType<typeof setTimeout>;
  private heartbeatTimer?: ReturnType<typeof setInterval>;

  /**
   * Dedupe for inbound Agent Control commands. The backend persists commands
   * before delivery and replays undelivered ones with their original ids on
   * reconnect, so every envelope must be applied at most once.
   */
  private seenCommandIds: Set<string>;
  private activeCommandIds = new Set<string>();
  private completedCommands = new Map<string, Record<string, unknown>>();

  /**
   * Dedupe for OpenCode permission requests: repeated `permission.asked`
   * events for the same request id must produce exactly one operator round
   * trip and one reply.
   */
  private pendingApprovals: Map<string, PermissionRequest>;

  /**
   * Decisions per native tool call, keyed on `<sessionID>:<callID>`. A call
   * can reach the plugin twice: through `tool.execute.before` (every call)
   * and through `permission.asked` (only when OpenCode's own config says
   * "ask"). Whichever path arrives first performs the round trip; the other
   * reuses the (possibly still pending) decision so one tool call is never
   * escalated to the operator twice.
   */
  private toolDecisions: Map<string, Promise<PermissionDecision>>;
  /** What to tell the agent about a changed call, until its result is ready. */
  private changeNotes = new Map<string, string>();

  /** Working directory reported to Preloop (OpenCode's project directory). */
  private workingDirectory?: string;

  private logger?: (message: string) => void;

  /**
   * Sidecar mode: the plugin drives a headless `opencode serve` and may
   * create sessions. In-window it only steers existing sessions.
   */
  private sidecarMode = false;

  /** Models (`provider/model`) and modes (agents) offered by OpenCode. */
  private models: CatalogEntry[] = [];
  private modes: CatalogEntry[] = [];
  private defaultModel: string | null = null;
  /** Per-session overrides applied to the next turn (set_model/set_mode). */
  private sessionModel = new Map<string, string>();
  private sessionMode = new Map<string, string>();
  private lastModel: string | null = null;
  private lastMode: string | null = null;

  /** Sessions with a running turn, from OpenCode events or a blocking prompt. */
  private busySessions = new Set<string>();
  private blockingTurns = new Set<string>();
  private recentIdleStatus = new Set<string>();
  private interruptedTurns = new Set<string>();
  /** True once OpenCode events reach the plugin (busy tracking is live). */
  private observingEvents = false;
  /** FIFO of operator prompts waiting for the running turn, per session. */
  private promptQueues = new Map<string, QueuedPrompt[]>();
  /** Resolvers waiting for a session's next idle, with its final text. */
  private idleWaiters = new Map<string, Array<(result: { reply: string; interrupted: boolean }) => void>>();
  private assistantMessages = new Set<string>();
  private assistantParts = new Map<string, Map<string, string>>();
  /** OpenCode session id -> instance directory the sidecar addresses it in. */
  private sessionDirectories = new Map<string, string>();
  /**
   * Sidecar hook: resolves once the events of a directory's OpenCode
   * instance are streamed into handleOpenCodeEvent. OpenCode publishes a
   * session's events only on its own directory's /event stream.
   */
  watchDirectory?: (directory: string) => Promise<void>;
  /**
   * Command whose turn a session is running. The server files a Talk
   * turn's progress under the command's session, not the `ses_` id.
   */
  private turnCommands = new Map<string, string>();
  /** Running turn id per session, for session_progress turn_id. */
  private turnIds = new Map<string, string>();
  /** Characters of each text part already sent as assistant_delta. */
  /** Tool calls already reported with tool_start. */
  private toolsStarted = new Set<string>();
  private progressSeq = new Map<string, number>();

  /**
   * Whether this instance bridges `permission.asked` itself. The sidecar
   * turns it off: the plugin loaded inside its `opencode serve` child does
   * the bridging (sharing the tool-gate decision cache), so the sidecar
   * only reports `waiting_input`.
   */
  bridgePermissions = true;

  /**
   * Sidecar supervision hooks (update drain / required-version check).
   * `intercept` consumes non-command frames; `gate` throws to refuse a
   * command; `onActivity` reports in-flight commands plus running turns.
   */
  hooks: {
    intercept?: (command: OperatorCommand & { payload?: Record<string, unknown> }) => boolean;
    gate?: (command: OperatorCommand) => void;
    onActivity?: (active: number) => void;
  } = {};
  private inFlightCommands = 0;

  private reportActivity(): void {
    this.hooks.onActivity?.(this.inFlightCommands + this.busySessions.size);
  }

  constructor(
    private readonly configPath?: string,
    private readonly fetchImpl?: FetchLike,
  ) {
    this.seenCommandIds = new Set<string>();
    this.pendingApprovals = new Map<string, PermissionRequest>();
    this.toolDecisions = new Map<string, Promise<PermissionDecision>>();
  }

  setLogger(logger: (message: string) => void): void {
    this.logger = logger;
  }

  setWorkingDirectory(directory?: string): void {
    this.workingDirectory =
      typeof directory === "string" && directory.trim() !== ""
        ? directory
        : undefined;
  }

  setOpenCodeClient(client: OpenCodeClient): void {
    this.client = client;
  }

  setSidecarMode(enabled: boolean): void {
    this.sidecarMode = enabled;
  }

  /** True while the plugin wants a connection (not stopped or evicted). */
  isActive(): boolean {
    return !this.stopped;
  }

  private log(message: string): void {
    if (this.logger) {
      this.logger(message);
    }
  }

  configure(config: ControlConfig): void {
    this.controlConfig = config;
  }

  loadConfig(): ControlConfig {
    this.controlConfig = loadControlConfig(this.configPath);
    return this.controlConfig;
  }

  verify(): void {
    verifyConfig(this.loadConfig());
  }

  async start(client?: OpenCodeClient): Promise<void> {
    this.stopped = false;
    if (client) {
      this.client = client;
    }
    // Resolve config once up front so a bad config surfaces to the caller
    // instead of being retried forever.
    this.controlConfig = this.controlConfig ?? this.loadConfig();
    this.connect();
  }

  private connect(): void {
    if (this.stopped) {
      return;
    }
    const config = this.controlConfig ?? this.loadConfig();
    const wsUrl = new URL(config.control_ws_url!);
    // Node's global WebSocket cannot set headers, but the `ws` package can.
    // The durable bearer token is therefore sent as `Authorization: Bearer`
    // on the HTTP upgrade — the scheme Agent Control already prefers — so it
    // never appears in proxy/access-log query strings. The URL is loggable;
    // the token itself must never be logged.

    let socket: WebSocket;
    try {
      socket = new WebSocket(wsUrl, {
        headers: { authorization: `Bearer ${config.bearer_token!}` },
      });
    } catch (error) {
      this.log(
        `Preloop Agent Control connect failed: ${
          error instanceof Error ? error.message : String(error)
        }`,
      );
      this.scheduleReconnect();
      return;
    }
    this.socket = socket;

    socket.addEventListener("open", () => {
      this.reconnectAttempts = 0;
      socket.send(JSON.stringify(this.presenceMessage(config)));
      this.startHeartbeat(config);
      void this.refreshCatalog().then((changed) => {
        if (changed && this.socket === socket) this.publishSessionMode();
      });
      // Best-effort model-list refresh: fetch the current gateway models
      // and patch the local OpenCode config so the model picker reflects
      // console edits without a full restart.  This is the only refresh
      // trigger: it covers plugin start as well as every reconnect.
      void refreshModels(
        config,
        resolveConfigPath(this.configPath),
        this.fetchImpl as Parameters<typeof refreshModels>[2],
        (message) => this.log(`model refresh: ${message}`),
      );
    });

    socket.addEventListener("message", (event) => {
      void this.handleFrame(socket, String(event.data));
    });

    const onClose = (event: {
      code?: number;
      reason?: string | Buffer;
    }): void => {
      this.stopHeartbeat();
      if (this.socket === socket) {
        this.socket = undefined;
      }
      if (event.code === EVICTION_CLOSE_CODE) {
        this.log(
          `Agent Control: evicted by server (${String(event.reason || "superseded by newer connection")}); will not reconnect`,
        );
        this.stopped = true;
        return;
      }
      this.scheduleReconnect();
    };
    socket.addEventListener("close", onClose);
    socket.addEventListener("error", () => {
      // 'error' is followed by 'close' in the WS lifecycle; log and let
      // onClose drive the reconnect so we don't schedule twice.
      this.log("Preloop Agent Control websocket error");
    });
  }

  /**
   * Steering capabilities actually available through the connected SDK
   * client. Advertised truthfully in presence so the console never offers an
   * operator a control the plugin cannot perform.
   */
  private steeringCapabilities(config: ControlConfig): {
    text: boolean;
    interrupt: boolean;
  } {
    if (!this.remoteControlEnabled(config)) {
      return { text: false, interrupt: false };
    }
    const session = this.client?.session;
    return {
      text:
        typeof session?.chat === "function" ||
        typeof session?.prompt === "function",
      interrupt: typeof session?.abort === "function",
    };
  }

  /** Whether new sessions can be created (sidecar with session.create). */
  private canStartSessions(config: ControlConfig): boolean {
    return (
      this.sidecarMode &&
      this.remoteControlEnabled(config) &&
      typeof this.client?.session?.create === "function"
    );
  }

  /**
   * Capability ids from the shared vocabulary, limited to what this plugin
   * really performs with the current client and config.
   */
  capabilityIds(config: ControlConfig): string[] {
    const steering = this.steeringCapabilities(config);
    const ids: string[] = [];
    if (steering.text) {
      ids.push(
        "send_text_prompt",
        "target_existing_session",
        "queue_prompt",
        "attachments_image",
        "attachments_file",
      );
      if (this.canStartSessions(config)) ids.push("start_new_session");
      if (this.models.length > 0) ids.push("set_model");
      if (this.modes.length > 0) ids.push("set_mode");
    }
    if (steering.interrupt) ids.push("interrupt");
    if (this.toolApprovalEnabled(config)) {
      ids.push("approval_scope_session", "approval_scope_always");
    }
    return ids;
  }

  currentModel(sessionId?: string): string | null {
    return (
      (sessionId ? this.sessionModel.get(sessionId) : undefined) ??
      this.lastModel ??
      this.defaultModel
    );
  }

  private currentSessionMode(): string {
    return this.sidecarMode ? "remote" : "local";
  }

  presenceMessage(config: ControlConfig): Record<string, unknown> {
    const steering = this.steeringCapabilities(config);
    return {
      type: "presence",
      name: "capabilities",
      message_id: randomUUID(),
      payload: {
        status: "online",
        protocol: PROTOCOL,
        runtime: this.runtime,
        capabilities: {
          // OpenCode sessions are addressed by their native session id. The
          // in-window plugin steers existing sessions; the sidecar can also
          // create new ones.
          new_session: this.canStartSessions(config),
          // Each command reports the OpenCode session it runs in
          // (`command_session`), so the server files it on that session.
          command_session: true,
          existing_session: true,
          text: steering.text,
          voice: false,
          interrupt: steering.interrupt,
          tool_approval: this.toolApprovalEnabled(config),
        },
        capability_ids: this.capabilityIds(config),
        models: this.reportedModels(),
        modes: this.modes,
        current_model: this.currentModel(),
        current_mode: this.lastMode,
        session_mode: this.currentSessionMode(),
        runtime_principal_id: config.runtime_principal_id,
        runtime_principal_name: config.runtime_principal_name,
      },
    };
  }

  /** Report the active model and its provider before the broader catalog. */
  private reportedModels(): CatalogEntry[] {
    const current = this.currentModel();
    const priority = [...new Set([current, this.defaultModel].filter(
      (model): model is string => Boolean(model),
    ))];
    const providers = new Set(priority.map((model) => model.split("/")[0]));
    return [
      ...priority.map((id) => this.models.find((model) => model.id === id) ?? { id, label: id }),
      ...this.models.filter((model) => !priority.includes(model.id) && providers.has(model.id.split("/")[0]!)),
      ...this.models.filter((model) => !providers.has(model.id.split("/")[0]!)),
    ];
  }

  /** Repeat models/modes/current_model on a `session_mode` presence frame. */
  publishSessionMode(): void {
    const socket = this.socket;
    if (!socket) return;
    this.sendStatus(socket, {
      type: "presence",
      name: "session_mode",
      message_id: randomUUID(),
      payload: {
        session_mode: this.currentSessionMode(),
        models: this.reportedModels(),
        modes: this.modes,
        current_model: this.currentModel(),
        current_mode: this.lastMode,
      },
    });
  }

  /**
   * Load OpenCode's provider/model list and agents through the client.
   * Returns true when the catalog changed. Failures keep the old catalog.
   */
  async refreshCatalog(): Promise<boolean> {
    const before = JSON.stringify([
      this.models,
      this.modes,
      this.defaultModel,
    ]);
    const unwrap = (value: unknown): unknown =>
      value && typeof value === "object" && "data" in value
        ? (value as { data: unknown }).data
        : value;
    try {
      const configClient = this.client?.config;
      if (configClient?.providers) {
        const data = unwrap(await configClient.providers()) as
          | {
              providers?: Array<{
                id?: string;
                name?: string;
                models?: Record<string, { id?: string; name?: string }>;
              }>;
              default?: Record<string, string>;
            }
          | undefined;
        const models: CatalogEntry[] = [];
        for (const provider of data?.providers ?? []) {
          if (!provider?.id) continue;
          for (const [key, model] of Object.entries(provider.models ?? {})) {
            const modelId = model?.id ?? key;
            models.push({
              id: `${provider.id}/${modelId}`,
              label: `${provider.name ?? provider.id}: ${model?.name ?? modelId}`,
            });
          }
        }
        this.models = models;
        const defaults = data?.default ?? {};
        const firstDefault = Object.entries(defaults)[0];
        if (firstDefault) {
          this.defaultModel = `${firstDefault[0]}/${firstDefault[1]}`;
        }
      }
      if (configClient?.get) {
        const config = unwrap(await configClient.get()) as
          | { model?: string }
          | undefined;
        if (typeof config?.model === "string" && config.model.includes("/")) {
          this.defaultModel = config.model;
        }
      }
      const app = this.client?.app;
      if (app?.agents) {
        const list = unwrap(await app.agents()) as
          | Array<{ name?: string; mode?: string; hidden?: boolean; description?: string }>
          | undefined;
        this.modes = (Array.isArray(list) ? list : [])
          .filter(
            (agent) =>
              typeof agent?.name === "string" &&
              agent.mode !== "subagent" &&
              agent.hidden !== true,
          )
          .map((agent) => ({
            id: agent.name!,
            label: agent.name!.charAt(0).toUpperCase() + agent.name!.slice(1),
          }));
      }
    } catch (error) {
      this.log(
        `OpenCode catalog refresh failed: ${
          error instanceof Error ? error.message : String(error)
        }`,
      );
    }
    return (
      JSON.stringify([this.models, this.modes, this.defaultModel]) !== before
    );
  }

  /** `{ query: { directory } }` for a session the sidecar placed. */
  private directoryQuery(sessionId?: string): { query?: { directory: string } } {
    const directory = sessionId ? this.sessionDirectories.get(sessionId) : undefined;
    return directory ? { query: { directory } } : {};
  }

  /** Validate a turn's working directory (sidecar only) and watch it. */
  private async turnDirectory(
    payload: NonNullable<OperatorCommand["payload"]>,
    sessionId?: string,
  ): Promise<string | undefined> {
    if (!this.sidecarMode) return undefined;
    const config = (this.controlConfig ?? {}) as ControlConfig & DirectoryPolicy;
    const sessionDirectory = sessionId && this.sessionDirectories.get(sessionId);
    const requested = payload.working_directory
      ?? (sessionId ? sessionDirectory : config.workspace_root ?? this.workingDirectory ?? os.homedir());
    const directory = await resolveWorkingDirectory(
      {
        workspace_root: config.workspace_root ?? this.workingDirectory,
        runner_config_path: config.runner_config_path,
      },
      requested,
      sessionDirectory || undefined,
    );
    if (sessionDirectory && directory !== sessionDirectory) {
      throw new Error("An OpenCode session keeps its original working directory");
    }
    if (directory) await this.watchDirectory?.(directory);
    return directory;
  }

  /** Tell the server which OpenCode session a command runs in. */
  private reportCommandSession(commandId: string, sessionId: string): void {
    const socket = this.socket;
    if (!socket || !commandId) return;
    const directory = this.sessionDirectories.get(sessionId) ?? this.workingDirectory;
    this.sendStatus(socket, {
      type: "event",
      name: "command_session",
      message_id: randomUUID(),
      payload: {
        command_id: commandId,
        native_session_id: sessionId,
        ...(directory ? { working_directory: directory } : {}),
      },
    });
  }

  /** Emit one `session_progress` event for a session. */
  emitProgress(
    sessionId: string,
    kind: string,
    fields: Record<string, unknown> = {},
  ): void {
    const socket = this.socket;
    if (!socket) return;
    const commandId = this.turnCommands.get(sessionId);
    if (commandId && !("command_id" in fields) && kind !== "prompt_queued" && kind !== "prompt_dequeued") {
      fields = { ...fields, command_id: commandId };
    }
    const seq = (this.progressSeq.get(sessionId) ?? 0) + 1;
    this.progressSeq.set(sessionId, seq);
    this.sendStatus(socket, {
      type: "event",
      name: "session_progress",
      message_id: randomUUID(),
      payload: {
        kind,
        ...fields,
        session_source_id: sessionId,
        runtime: this.runtime,
        seq,
      },
    });
  }

  /** Test seam: attach a socket without opening a WebSocket. */
  attachSocketForTest(socket: unknown): void {
    this.socket = socket as WebSocket;
  }

  /**
   * Process one inbound control frame. Exposed for tests.
   *
   * Emission mirrors the openclaw plugin exactly: a `command_result` frame on
   * success (which the backend also accepts as the command ack) and a
   * `command_error` frame on failure. Replayed `message_id`s are acknowledged
   * as completed duplicates without re-executing.
   */
  async handleFrame(socket: WebSocket, data: string): Promise<void> {
    let command: OperatorCommand;
    try {
      command = JSON.parse(data) as OperatorCommand;
    } catch (error) {
      this.sendStatus(socket, {
        type: "status",
        name: "command_error",
        payload: {
          status: "failed",
          error: `invalid_json: ${
            error instanceof Error ? error.message : String(error)
          }`,
        },
      });
      return;
    }
    if (command.type !== "command" && this.hooks.intercept?.(command)) {
      return;
    }
    const outcome = this.handleCommand(command);
    const commandId = command.message_id;
    if (command.type === "command" && commandId) {
      this.sendStatus(socket, {
        type: "status",
        name: "command_ack",
        payload: { command_id: commandId },
      });
    }
    if (outcome.duplicate) {
      if (commandId && this.activeCommandIds.has(commandId)) return;
      // A reconnect can lose the original result. Replay the reply with
      // the original command id so the server can store it once.
      this.sendStatus(socket, {
        type: "status",
        name: "command_result",
        message_id: command.message_id,
        payload: {
          command_id: command.message_id,
          status: "completed",
          ...(commandId ? this.completedCommands.get(commandId) : undefined),
          duplicate: true,
        },
      });
      return;
    }
    if (commandId) this.activeCommandIds.add(commandId);
    void Promise.resolve(outcome.result)
      .then((result) => {
        const payload = {
          command_id: commandId,
          status: typeof result === "object" && result !== null && "interrupted" in result
            && result.interrupted === true ? "interrupted" : "completed",
          result,
          reply_text: this.resultToText(result),
        };
        if (commandId && this.seenCommandIds.has(commandId)) {
          this.completedCommands.set(commandId, payload);
        }
        this.sendStatus(this.socket ?? socket, {
          type: "status",
          name: "command_result",
          message_id: commandId,
          payload,
        });
      })
      .catch((error: unknown) => {
        this.sendStatus(socket, {
          type: "status",
          name: "command_error",
          message_id: command.message_id,
          payload: {
            command_id: command.message_id,
            status: "failed",
            error: error instanceof Error ? error.message : String(error),
          },
        });
      })
      .finally(() => {
        if (commandId) this.activeCommandIds.delete(commandId);
      });
  }

  private sendStatus(socket: WebSocket, frame: Record<string, unknown>): void {
    try {
      socket.send(JSON.stringify(frame));
    } catch (error) {
      this.log(
        `Failed to send status frame: ${
          error instanceof Error ? error.message : String(error)
        }`,
      );
    }
  }

  private scheduleReconnect(): void {
    if (this.stopped || this.reconnectTimer) {
      return;
    }
    const delay = Math.min(
      RECONNECT_MAX_DELAY_MS,
      RECONNECT_BASE_DELAY_MS * 2 ** this.reconnectAttempts,
    );
    this.reconnectAttempts += 1;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = undefined;
      this.connect();
    }, delay);
    // Don't keep the process alive solely for the reconnect timer.
    (this.reconnectTimer as { unref?: () => void }).unref?.();
  }

  private startHeartbeat(config: ControlConfig): void {
    this.stopHeartbeat();
    this.heartbeatTimer = setInterval(() => {
      if (!this.socket || this.socket.readyState !== WebSocket.OPEN) {
        return;
      }
      this.socket.send(
        JSON.stringify({
          type: "status",
          name: "heartbeat",
          message_id: randomUUID(),
          payload: {
            status: "online",
            runtime_principal_id: config.runtime_principal_id,
          },
        }),
      );
    }, HEARTBEAT_INTERVAL_MS);
    (this.heartbeatTimer as { unref?: () => void }).unref?.();
  }

  private stopHeartbeat(): void {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = undefined;
    }
  }

  stop(): void {
    this.stopped = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = undefined;
    }
    this.stopHeartbeat();
    this.socket?.close();
    this.socket = undefined;
  }

  toolApprovalEnabled(config?: ControlConfig): boolean {
    const resolved = config ?? this.controlConfig;
    return resolved?.tool_approval_enabled !== false;
  }

  toolApprovalFailOpen(config?: ControlConfig): boolean {
    const resolved = config ?? this.controlConfig;
    return resolved?.tool_approval_fail_open === true;
  }

  /**
   * Whether `tool.execute.before` gating is active. Requires the general
   * `tool_approval_enabled` switch and `native_tool_approvals` not being
   * `"off"` (unset means on, so a hand-installed plugin gates by default).
   */
  nativeToolApprovalsEnabled(config?: ControlConfig): boolean {
    const resolved = config ?? this.controlConfig;
    if (!this.toolApprovalEnabled(resolved)) {
      return false;
    }
    const value = resolved?.native_tool_approvals;
    return !(typeof value === "string" && value.trim().toLowerCase() === "off");
  }

  safeReadAutoAllowEnabled(config?: ControlConfig): boolean {
    const resolved = config ?? this.controlConfig;
    return resolved?.safe_read_auto_allow !== false;
  }

  approvalTimeoutMs(config?: ControlConfig): number {
    const resolved = config ?? this.controlConfig;
    const value = resolved?.approval_timeout_ms;
    return typeof value === "number" && value > 0
      ? value
      : DEFAULT_APPROVAL_TIMEOUT_MS;
  }

  /**
   * Derive the permission endpoint from the control URL, retaining its path prefix.
   */
  permissionCheckUrl(config: ControlConfig): string {
    if (config.permission_check_url) {
      return config.permission_check_url;
    }
    const wsUrl = new URL(config.control_ws_url!);
    wsUrl.protocol = wsUrl.protocol === "wss:" ? "https:" : "http:";
    wsUrl.pathname = wsUrl.pathname.endsWith("/control/ws")
      ? wsUrl.pathname.slice(0, -"control/ws".length) + "permission-check"
      : "/api/v1/agents/permission-check";
    wsUrl.search = "";
    wsUrl.hash = "";
    return wsUrl.toString();
  }

  /**
   * Apply one inbound Agent Control command at most once.
   *
   * Returns `{ duplicate: true }` when `message_id` was already applied (the
   * backend replays undelivered commands on reconnect), otherwise the result
   * promise from {@link dispatch}.
   *
   * The id is remembered only while the dispatch is in flight and after it
   * succeeds; a failed turn (chat/prompt unavailable, remote control
   * disabled, ...) forgets the id so a backend replay re-executes instead of
   * being acked as a completed duplicate.
   */
  handleCommand(command: OperatorCommand): {
    duplicate: boolean;
    result?: unknown;
  } {
    const messageId =
      typeof command.message_id === "string" && command.message_id.trim() !== ""
        ? command.message_id
        : randomUUID();
    if (this.seenCommandIds.has(messageId)) {
      return { duplicate: true };
    }
    // Reserve the id synchronously so concurrent deliveries of the same
    // command cannot double-execute while the first dispatch is pending.
    this.seenCommandIds.add(messageId);
    while (this.seenCommandIds.size > DEDUPE_MAX_ENTRIES) {
      const oldest = this.seenCommandIds.values().next().value;
      if (oldest === undefined) {
        break;
      }
      if (oldest === messageId) {
        break;
      }
      this.seenCommandIds.delete(oldest);
      this.completedCommands.delete(oldest);
    }
    return {
      duplicate: false,
      result: Promise.resolve(this.dispatch(command, messageId)).catch((error) => {
        // Release the reservation so reconnect replays of the same
        // message_id re-execute instead of being dropped as duplicates.
        this.seenCommandIds.delete(messageId);
        throw error;
      }),
    };
  }

  async dispatch(
    command: OperatorCommand,
    commandId: string = command.message_id ?? randomUUID(),
  ): Promise<unknown> {
    if (command.type !== "command") {
      return undefined;
    }
    const payload = command.payload ?? {};
    const isStop =
      command.name === "stop" ||
      command.name === "interrupt" ||
      payload.interrupt === true;
    const isSetting =
      command.name === "set_model" || command.name === "set_mode";
    if (!isStop && !isSetting && command.name !== "send_message") {
      return undefined;
    }
    if (!this.remoteControlEnabled()) {
      throw new Error(
        "Preloop remote control is disabled (preloop.control.remote_control_enabled)",
      );
    }
    if (isStop) {
      return this.abortSession(payload);
    }
    this.hooks.gate?.(command);
    this.inFlightCommands += 1;
    this.reportActivity();
    try {
      return await this.dispatchSteering(command, commandId);
    } finally {
      this.inFlightCommands -= 1;
      this.reportActivity();
    }
  }

  private async dispatchSteering(
    command: OperatorCommand,
    commandId: string,
  ): Promise<unknown> {
    const payload = command.payload ?? {};
    if (command.name === "set_model") {
      return this.setModel(payload);
    }
    if (command.name === "set_mode") {
      return this.setMode(payload);
    }
    const text = payload.text ?? payload.message ?? "";
    const attachments = Array.isArray(payload.attachments)
      ? payload.attachments
      : [];
    if (!text.trim() && attachments.length === 0) {
      throw new Error("send_message requires non-empty text");
    }
    return this.sendOperatorTurn(text, payload, commandId);
  }

  /**
   * `set_model`: remember `<provider>/<model>` for the session; it is sent
   * with the next prompt, so a running turn keeps its model.
   */
  private setModel(
    payload: NonNullable<OperatorCommand["payload"]>,
  ): Record<string, unknown> {
    const model = typeof payload.model === "string" ? payload.model.trim() : "";
    const slash = model.indexOf("/");
    if (slash <= 0 || slash === model.length - 1) {
      throw new Error('set_model requires a model id like "provider/model"');
    }
    if (this.models.length > 0 && !this.models.some((m) => m.id === model)) {
      throw new Error(`unknown model ${model}`);
    }
    const sessionId = this.resolveSessionId(payload);
    this.sessionModel.set(sessionId, model);
    this.lastModel = model;
    this.emitProgress(sessionId, "model_changed", { model });
    this.publishSessionMode();
    return { model, runtime_session_id: sessionId };
  }

  /** `set_mode`: switch the OpenCode agent (e.g. build, plan) for next turns. */
  private setMode(
    payload: NonNullable<OperatorCommand["payload"]>,
  ): Record<string, unknown> {
    const mode = typeof payload.mode === "string" ? payload.mode.trim() : "";
    if (!mode) {
      throw new Error("set_mode requires a mode");
    }
    if (this.modes.length > 0 && !this.modes.some((m) => m.id === mode)) {
      throw new Error(`unknown mode ${mode}`);
    }
    const sessionId = this.resolveSessionId(payload);
    this.sessionMode.set(sessionId, mode);
    this.lastMode = mode;
    this.emitProgress(sessionId, "mode_changed", { mode });
    this.publishSessionMode();
    return { mode, runtime_session_id: sessionId };
  }

  private promptBody(sessionId: string, parts: PromptPart[]): PromptBody {
    const body: PromptBody = { parts };
    const model = this.sessionModel.get(sessionId);
    if (model) {
      const slash = model.indexOf("/");
      body.model = {
        providerID: model.slice(0, slash),
        modelID: model.slice(slash + 1),
      };
    }
    const mode = this.sessionMode.get(sessionId);
    if (mode) body.agent = mode;
    return body;
  }

  private async buildPromptParts(
    text: string,
    attachments: PromptAttachment[],
    directory?: string,
  ): Promise<PromptPart[]> {
    if (attachments.length === 0) {
      return [{ type: "text", text }];
    }
    const config = this.controlConfig ?? this.loadConfig();
    const { parts, notes } = await materializeAttachments(attachments, {
      fetchImpl: this.fetchImpl ?? (fetch as unknown as FetchLike),
      bearerToken: config.bearer_token ?? "",
      workspace: directory ?? this.workingDirectory ?? process.cwd(),
      baseUrl: this.permissionCheckUrl(config),
    });
    const fullText = [text.trim(), ...notes].filter(Boolean).join("\n\n");
    return [
      ...(fullText ? [{ type: "text" as const, text: fullText }] : []),
      ...parts,
    ];
  }

  isSessionBusy(sessionId: string): boolean {
    return this.busySessions.has(sessionId);
  }

  /** Number of operator prompts waiting for a session. */
  queuedPrompts(sessionId: string): number {
    return this.promptQueues.get(sessionId)?.length ?? 0;
  }

  private waitForIdle(sessionId: string): Promise<{ reply: string; interrupted: boolean }> {
    return new Promise((resolve) => {
      const waiters = this.idleWaiters.get(sessionId) ?? [];
      waiters.push(resolve);
      this.idleWaiters.set(sessionId, waiters);
    });
  }

  /** Start the next queued prompt once the session is idle. */
  private drainQueue(sessionId: string): void {
    if (this.busySessions.has(sessionId)) return;
    const queue = this.promptQueues.get(sessionId);
    const next = queue?.shift();
    if (!next) return;
    if (queue && queue.length === 0) this.promptQueues.delete(sessionId);
    this.emitProgress(sessionId, "prompt_dequeued", {
      command_id: next.commandId,
    });
    next.run().then(next.resolve, next.reject);
  }

  /**
   * Forward an operator turn into the targeted OpenCode session.
   *
   * Prefers the async `session.chat` surface (resolves once OpenCode accepts
   * the user message); falls back to the documented blocking
   * `session.prompt` (https://opencode.ai/docs/sdk/), bounded by
   * `turn_timeout_ms` so a hung session cannot stall the command ack forever.
   */
  private async sendOperatorTurn(
    text: string,
    payload: NonNullable<OperatorCommand["payload"]>,
    commandId: string,
  ): Promise<unknown> {
    const session = this.client?.session;
    if (!session?.chat && !session?.prompt) {
      throw new Error(
        "OpenCode SDK client.session.chat / client.session.prompt is not available",
      );
    }
    const sessionId = await this.resolveOrCreateSession(payload, text);
    this.reportCommandSession(commandId, sessionId);
    const parts = await this.buildPromptParts(
      text,
      Array.isArray(payload.attachments) ? payload.attachments : [],
      this.sessionDirectories.get(sessionId),
    );
    const queue = this.promptQueues.get(sessionId) ?? [];
    if (!this.busySessions.has(sessionId) && queue.length === 0) {
      this.turnCommands.set(sessionId, commandId);
      return this.runTurn(sessionId, parts);
    }
    // A turn is running: never reject and never downgrade the prompt to a
    // note. Queue it FIFO and run it after the current turn; its
    // command_result is sent when its own turn completes.
    return new Promise((resolve, reject) => {
      queue.push({
        commandId,
        run: () => {
          this.turnCommands.set(sessionId, commandId);
          return this.runTurn(sessionId, parts);
        },
        resolve,
        reject,
      });
      this.promptQueues.set(sessionId, queue);
      this.emitProgress(sessionId, "prompt_queued", {
        command_id: commandId,
        position: queue.length,
      });
    });
  }

  /** Hold the queue until OpenCode finishes the turn and return its reply. */
  private async runTurn(sessionId: string, parts: PromptPart[]): Promise<unknown> {
    const body = this.promptBody(sessionId, parts);
    const session = this.client!.session!;
    const input = { path: { id: sessionId }, body, ...this.directoryQuery(sessionId) };
    const blocking = session.prompt && (this.sidecarMode || !session.chat);
    const track = blocking || this.sidecarMode || this.observingEvents;
    if (!track && session.chat) return session.chat(input);

    const turnId = randomUUID();
    this.busySessions.add(sessionId);
    this.turnIds.set(sessionId, turnId);
    this.reportActivity();
    this.emitProgress(sessionId, "turn_started", { turn_id: turnId });
    if (blocking) this.blockingTurns.add(sessionId);
    try {
      if (blocking) {
        const response = await this.withTurnTimeout(session.prompt!(input));
        const interrupted = this.interruptedTurns.has(sessionId);
        const text = this.extractText(response) || this.assistantText(sessionId);
        this.markIdle(sessionId, text);
        return { reply_text: text, ...(interrupted ? { interrupted: true } : {}) };
      }
      const idle = this.waitForIdle(sessionId);
      const text = await this.withTurnTimeout(Promise.all([session.chat!(input), idle]).then(([, reply]) => reply));
      return { reply_text: text.reply, ...(text.interrupted ? { interrupted: true } : {}) };
    } catch (error) {
      const interrupted = this.interruptedTurns.has(sessionId);
      const reply = this.assistantText(sessionId);
      if (this.turnIds.get(sessionId) === turnId) this.markIdle(sessionId, reply, "failed");
      if (interrupted) return { reply_text: reply, interrupted: true };
      throw error;
    }
  }

  private extractText(result: unknown): string {
    const record = (
      result && typeof result === "object" && "data" in result
        ? (result as { data: unknown }).data
        : result
    ) as { parts?: Array<{ type?: string; text?: string }> } | undefined;
    if (Array.isArray(record?.parts)) {
      return record.parts
        .filter((part) => part?.type === "text" && typeof part.text === "string")
        .map((part) => part.text)
        .join("");
    }
    return this.resultToText(result);
  }

  private assistantText(sessionId: string): string {
    return [...(this.assistantParts.get(sessionId)?.values() ?? [])].join("");
  }

  /** A turn finished: report it, wake waiters, start the next queued prompt. */
  private markIdle(sessionId: string, finalText?: string, status = "completed"): void {
    const wasBusy = this.busySessions.delete(sessionId);
    this.blockingTurns.delete(sessionId);
    const interrupted = this.interruptedTurns.delete(sessionId);
    this.reportActivity();
    const text = finalText ?? this.assistantText(sessionId);
    this.assistantParts.delete(sessionId);
    const turnId = this.turnIds.get(sessionId);
    this.turnIds.delete(sessionId);
    if (wasBusy) {
      this.emitProgress(sessionId, "turn_completed", {
        final_text: text,
        status: interrupted ? "interrupted" : status,
        ...(turnId ? { turn_id: turnId } : {}),
      });
    }
    this.turnCommands.delete(sessionId);
    const waiters = this.idleWaiters.get(sessionId);
    this.idleWaiters.delete(sessionId);
    for (const waiter of waiters ?? []) waiter({ reply: text, interrupted });
    this.drainQueue(sessionId);
  }

  /** Store each assistant part and emit only the new suffix. */
  private updateAssistantPart(sessionId: string, partId: string, text: string, append = false): void {
    if (!this.busySessions.has(sessionId)) return;
    const parts = this.assistantParts.get(sessionId) ?? new Map<string, string>();
    const previous = parts.get(partId) ?? "";
    const next = append ? previous + text : text;
    if (next.length <= previous.length) return;
    parts.set(partId, next);
    this.assistantParts.set(sessionId, parts);
    this.emitProgress(sessionId, "assistant_delta", {
      turn_id: this.turnIds.get(sessionId), item_id: partId, delta: next.slice(previous.length),
    });
  }

  /** tool_start once a tool runs, tool_end when it completes or fails. */
  private reportToolPart(sessionId: string, part: OpenCodePart): void {
    const callId = part.callID ?? part.id;
    const status = part.state?.status;
    if (!callId || !status) return;
    const turnId = this.turnIds.get(sessionId);
    const toolName = part.tool ?? "tool";
    const input = part.state?.input ?? {};
    const started = this.toolsStarted.has(callId);
    if (!started && (status === "running" || status === "completed" || status === "error")) {
      this.toolsStarted.add(callId);
      this.trimProgressState();
      const command = typeof input.command === "string"
        ? input.command
        : typeof input.filePath === "string" ? input.filePath : "";
      this.emitProgress(sessionId, "tool_start", {
        turn_id: turnId, call_id: callId, tool_name: toolName, command,
      });
    }
    if (status === "completed" || status === "error") {
      const exit = part.state?.metadata?.exit;
      this.emitProgress(sessionId, "tool_end", {
        turn_id: turnId, call_id: callId, tool_name: toolName,
        exit_code: typeof exit === "number" ? exit : null,
        status: status === "error" ? "failed" : "completed",
      });
    }
  }

  private trimProgressState(): void {
    while (this.toolsStarted.size > DEDUPE_MAX_ENTRIES) {
      const oldest = this.toolsStarted.values().next().value;
      if (oldest === undefined) break;
      this.toolsStarted.delete(oldest);
    }
  }

  /**
   * Feed one OpenCode bus event (plugin `event` hook or the sidecar's
   * `/event` stream). Tracks busy/idle for prompt queueing, the last
   * assistant text for `turn_completed`, and reports `waiting_input` when
   * the agent blocks on a permission or a question.
   */
  async handleOpenCodeEvent(event: {
    type: string;
    properties?: unknown;
  }): Promise<void> {
    // Events reach the plugin, so busy/idle tracking is live from here on.
    this.observingEvents = true;
    const props = (event.properties ?? {}) as Record<string, unknown>;
    switch (event.type) {
      case "session.status": {
        const sessionId = props.sessionID as string | undefined;
        const status = (props.status as { type?: string } | undefined)?.type;
        if (!sessionId) return;
        if (status === "busy") {
          this.recentIdleStatus.delete(sessionId);
          this.busySessions.add(sessionId);
          if (!this.turnIds.has(sessionId)) {
            const turnId = randomUUID();
            this.turnIds.set(sessionId, turnId);
            this.emitProgress(sessionId, "turn_started", { turn_id: turnId });
          }
          this.reportActivity();
        } else if (status === "idle" && !this.blockingTurns.has(sessionId)) {
          // Current OpenCode also emits the legacy session.idle event.
          this.recentIdleStatus.add(sessionId);
          this.markIdle(sessionId);
        }
        return;
      }
      case "session.idle": {
        const sessionId = props.sessionID as string | undefined;
        if (sessionId && !this.recentIdleStatus.delete(sessionId)
          && !this.blockingTurns.has(sessionId)) this.markIdle(sessionId);
        return;
      }
      case "message.updated": {
        const info = props.info as
          | { id?: string; role?: string }
          | undefined;
        if (info?.id && info.role === "assistant") {
          this.assistantMessages.add(info.id);
          while (this.assistantMessages.size > DEDUPE_MAX_ENTRIES) {
            const oldest = this.assistantMessages.values().next().value;
            if (oldest === undefined) break;
            this.assistantMessages.delete(oldest);
          }
        }
        return;
      }
      case "message.part.updated": {
        const part = props.part as OpenCodePart | undefined;
        if (
          part?.type === "text" &&
          typeof part.text === "string" &&
          part.sessionID &&
          part.messageID &&
          this.assistantMessages.has(part.messageID)
        ) {
          this.updateAssistantPart(part.sessionID, part.id ?? part.messageID, part.text);
        } else if (part?.type === "tool" && part.sessionID) {
          this.reportToolPart(part.sessionID, part);
        }
        return;
      }
      case "message.part.delta": {
        // Token deltas (OpenCode 1.x); the final part.updated then only
        // sends what these did not.
        const sessionId = props.sessionID as string | undefined;
        const partId = props.partID as string | undefined;
        const messageId = props.messageID as string | undefined;
        const delta = props.delta;
        if (
          sessionId && partId && messageId && props.field === "text" &&
          typeof delta === "string" && delta &&
          this.assistantMessages.has(messageId)
        ) {
          this.updateAssistantPart(sessionId, partId, delta, true);
        }
        return;
      }
      case "permission.asked":
      case "permission.updated": {
        const request = props as Partial<PermissionRequest>;
        if (request.sessionID) {
          this.emitProgress(request.sessionID, "waiting_input", {
            reason: "permission",
            text:
              request.title ??
              [request.permission, ...(request.patterns ?? [])]
                .filter(Boolean)
                .join(" "),
          });
        }
        if (event.type === "permission.asked" && this.bridgePermissions) {
          await this.handlePermissionAsked({
            ...request,
            id: request.id ?? "",
          });
        }
        return;
      }
      case "permission.replied":
        this.handlePermissionReplied({
          type: "permission.replied",
          properties: props as PermissionEvent["properties"],
        });
        return;
      case "question.asked": {
        const sessionId = props.sessionID as string | undefined;
        const questions = props.questions as
          | Array<{ question?: string }>
          | undefined;
        if (sessionId) {
          this.emitProgress(sessionId, "waiting_input", {
            reason: "question",
            text: (questions ?? [])
              .map((q) => q?.question)
              .filter(Boolean)
              .join("\n"),
          });
        }
        return;
      }
      case "session.deleted": {
        const sessionID = (props.info as { id?: string } | undefined)?.id;
        if (sessionID) await this.endNoteSession(sessionID);
        return;
      }
      default:
        return;
    }
  }

  /**
   * Resolve the target session; in sidecar mode a prompt without a target
   * starts a new OpenCode session.
   */
  private async resolveOrCreateSession(
    payload: NonNullable<OperatorCommand["payload"]>,
    firstPrompt: string,
  ): Promise<string> {
    const session = this.client?.session;
    const canCreate = this.sidecarMode && Boolean(session?.create);
    let existing: string | undefined;
    if (!(canCreate && payload.start_new_session === true)) {
      try {
        existing = this.resolveSessionId(payload);
      } catch (error) {
        if (!canCreate) throw error;
      }
    }
    const directory = await this.turnDirectory(payload, existing);
    if (existing) {
      if (directory) this.sessionDirectories.set(existing, directory);
      return existing;
    }
    const title = firstPrompt.trim().split(/\r?\n/, 1)[0]?.slice(0, 100);
    const created = (await session!.create!({
      body: title ? { title } : {},
      ...(directory ? { query: { directory } } : {}),
    })) as { id?: string; data?: { id?: string } } | undefined;
    const id = created?.data?.id ?? created?.id;
    if (!id) throw new Error("OpenCode did not return a session id");
    if (directory) this.sessionDirectories.set(id, directory);
    return id;
  }

  /** Map stop/interrupt commands onto OpenCode's `session.abort` API. */
  private async abortSession(
    payload: NonNullable<OperatorCommand["payload"]>,
  ): Promise<"interrupted"> {
    const sessionId = this.resolveSessionId(payload);
    const session = this.client?.session;
    if (!session?.abort) {
      throw new Error("OpenCode SDK client.session.abort is not available");
    }
    if (this.busySessions.has(sessionId)) this.interruptedTurns.add(sessionId);
    try {
      await session.abort({ path: { id: sessionId }, ...this.directoryQuery(sessionId) });
    } catch (error) {
      this.interruptedTurns.delete(sessionId);
      throw error;
    }
    return "interrupted";
  }

  private withTurnTimeout<T>(promise: Promise<T>): Promise<T> {
    const timeoutMs = this.turnTimeoutMs();
    let timer: ReturnType<typeof setTimeout> | undefined;
    return Promise.race([
      promise,
      new Promise<never>((_, reject) => {
        timer = setTimeout(
          () =>
            reject(
              new Error(
                `OpenCode turn timed out after ${timeoutMs}ms; ` +
                  "the session may still be running",
              ),
            ),
          timeoutMs,
        );
      }),
    ]).finally(() => {
      if (timer !== undefined) {
        clearTimeout(timer);
      }
    });
  }

  remoteControlEnabled(config?: ControlConfig): boolean {
    const resolved = config ?? this.controlConfig;
    return resolved?.remote_control_enabled !== false;
  }

  turnTimeoutMs(config?: ControlConfig): number {
    const resolved = config ?? this.controlConfig;
    const value = resolved?.turn_timeout_ms;
    return typeof value === "number" && value > 0
      ? value
      : DEFAULT_TURN_TIMEOUT_MS;
  }

  private resultToText(result: unknown): string {
    if (typeof result === "string") return result;
    if (result && typeof result === "object") {
      const record = result as Record<string, unknown>;
      for (const key of ["reply_text", "text", "message", "output"]) {
        const value = record[key];
        if (typeof value === "string" && value.trim()) {
          return value;
        }
      }
    }
    return "";
  }

  resolveSessionId(payload: NonNullable<OperatorCommand["payload"]>): string {
    // Only OpenCode session ids (`ses_…`) address a session. The server's
    // target is Preloop's UUID, and onboarding writes session_reference as
    // the config file path, so neither may reach /session/<id>.
    const configured = this.controlConfig?.session_reference;
    for (const candidate of [
      payload.session_source_id,
      payload.metadata?.["session_source_id"],
      payload.target_session_id,
      payload.session_reference,
      payload.runtime_session_id,
      configured,
    ]) {
      if (typeof candidate === "string" && OPENCODE_SESSION_ID.test(candidate.trim())) {
        return candidate.trim();
      }
    }
    throw new Error(
      "no target session specified and no preloop.control.session_reference configured",
    );
  }

  /**
   * Bridge an OpenCode `permission.asked` event to Preloop's approval system.
   *
   * Repeated events for the same request id are collapsed into a single
   * round trip (and a single reply). The decision is applied by replying
   * `"once"` (approved) or `"reject"` (denied) through the SDK client —
   * OpenCode holds tool execution open until a reply arrives, so awaiting
   * the remote operator here genuinely blocks the tool call.
   *
   * Returns the reply that was sent, or why nothing was sent.
   */
  async handlePermissionAsked(request: PermissionRequest): Promise<{
    replied: boolean;
    response?: PermissionResponse;
    skipped?: "disabled" | "duplicate" | "missing-id" | "no-reply-channel";
    reason?: string;
  }> {
    const config = this.controlConfig ?? this.loadConfig();
    if (!this.toolApprovalEnabled(config)) {
      return { replied: false, skipped: "disabled" };
    }
    if (!request.id || request.id.trim() === "") {
      // Not a duplicate — there is nothing to dedupe on. Log loudly so a
      // silently-dropped escalation is visible.
      this.log(
        "Preloop approval skipped: permission.asked event carried no request id",
      );
      return {
        replied: false,
        skipped: "missing-id",
        reason: "permission.asked event had no request id",
      };
    }
    if (this.pendingApprovals.has(request.id)) {
      return { replied: false, skipped: "duplicate" };
    }
    this.pendingApprovals.set(request.id, request);
    while (this.pendingApprovals.size > DEDUPE_MAX_ENTRIES) {
      const oldest = this.pendingApprovals.keys().next().value;
      if (oldest === undefined || oldest === request.id) {
        break;
      }
      this.pendingApprovals.delete(oldest);
    }

    try {
      // Reuse the decision the tool.execute.before gate already obtained for
      // this call (or share its in-flight round trip); otherwise this ask is
      // the first sighting of the call and performs the round trip itself.
      const callKey = this.toolDecisionKey(request.sessionID, request.callID);
      let pending = callKey ? this.toolDecisions.get(callKey) : undefined;
      if (!pending) {
        pending = this.requestOperatorDecision(request);
        if (callKey) {
          this.rememberToolDecision(callKey, pending);
        }
      }
      const decision = await pending;
      let response: PermissionResponse;
      if (decision.decision === "deny") {
        response = "reject";
      } else if (decision.scope === "session" || decision.scope === "always") {
        // OpenCode's "always" allows this permission for the rest of the
        // session; a server-side "always" rule covers later sessions.
        response = "always";
      } else {
        response = "once";
      }

      const reply = this.client?.permission?.reply;
      if (!reply) {
        this.log(
          `Preloop decision "${decision.decision}" for ${request.id} could not be applied: no SDK reply channel`,
        );
        return { replied: false, skipped: "no-reply-channel", response };
      }
      await reply({
        path: request.sessionID
          ? { id: request.id, sessionID: request.sessionID }
          : { id: request.id },
        body: { response },
        ...this.directoryQuery(request.sessionID),
      });
      return { replied: true, response, reason: decision.reason };
    } finally {
      // The round trip has settled (replied, rejected for lack of a reply
      // channel, or errored): forget the reservation so the map cannot leak
      // entries. Late duplicate asks after settlement re-escalate rather
      // than being silently dropped.
      this.pendingApprovals.delete(request.id);
    }
  }

  /**
   * Observe a locally-settled permission request (operator answered in the
   * TUI or another client). Clears the dedupe entry so late plugin activity
   * cannot double-reply, and forgets the request.
   */
  handlePermissionReplied(event: PermissionEvent): void {
    const id = event.properties?.id;
    if (id) {
      this.pendingApprovals.delete(id);
    }
  }

  buildPermissionRequestBody(
    request: PermissionRequest,
    cwd: string,
  ): Record<string, unknown> {
    const config = this.controlConfig ?? this.loadConfig();
    const sessionId =
      request.sessionID ??
      config.session_reference ??
      request.callID ??
      undefined;
    const body: Record<string, unknown> = {
      source: this.runtime,
      tool_name: request.permission ?? "tool",
      tool_input: {
        patterns: request.patterns ?? [],
        title: request.title ?? null,
        metadata: request.metadata ?? {},
      },
      session_id: sessionId,
      cwd,
    };
    const reasoning = request.title ?? request.patterns?.join(", ");
    if (reasoning) {
      body.agent_reasoning = reasoning;
    }
    return body;
  }

  // ---------------------------------------------------------------------
  // Native tool-call gate (`tool.execute.before`)

  private toolDecisionKey(
    sessionID: string | undefined,
    callID: string | undefined,
  ): string | undefined {
    const call = typeof callID === "string" ? callID.trim() : "";
    if (call === "") {
      return undefined;
    }
    const session = typeof sessionID === "string" ? sessionID.trim() : "";
    return `${session}:${call}`;
  }

  private rememberToolDecision(
    key: string,
    decision: Promise<PermissionDecision>,
  ): void {
    this.toolDecisions.set(key, decision);
    while (this.toolDecisions.size > DEDUPE_MAX_ENTRIES) {
      const oldest = this.toolDecisions.keys().next().value;
      if (oldest === undefined || oldest === key) {
        break;
      }
      this.toolDecisions.delete(oldest);
    }
  }

  /** Test seam: the decision cached for one native tool call, if any. */
  cachedToolDecision(
    sessionID: string | undefined,
    callID: string | undefined,
  ): Promise<PermissionDecision> | undefined {
    const key = this.toolDecisionKey(sessionID, callID);
    return key ? this.toolDecisions.get(key) : undefined;
  }

  buildToolExecuteRequestBody(
    input: ToolExecuteBeforeInput,
    args: Record<string, unknown>,
  ): Record<string, unknown> {
    const config = this.controlConfig ?? this.loadConfig();
    const toolInput = normalizeToolArgs(args);
    const body: Record<string, unknown> = {
      source: this.runtime,
      tool_name: mapOpenCodeToolName(input.tool),
      tool_input: toolInput,
      session_id:
        input.sessionID ??
        config.session_reference ??
        input.callID ??
        undefined,
      cwd: this.workingDirectory ?? process.cwd(),
    };
    if (canReplaceArgs(input.tool, args)) {
      body.accepts_updated_input = true;
    }
    const description = toolInput["description"];
    if (typeof description === "string" && description.trim() !== "") {
      body.agent_reasoning = description;
    }
    return body;
  }

  /**
   * Gate one native tool call before OpenCode executes it.
   *
   * Runs for every call regardless of OpenCode's own `permission` config (a
   * user with everything set to `"allow"` never raises `permission.asked`, so
   * this hook is the only place the call can be intercepted). The decision
   * comes from Preloop: account tool rules decide first, and unmatched calls
   * are escalated to a human approver. Read-only tools (`read`, `glob`,
   * `grep`, `list`) go through only when the backend says so; the one local
   * shortcut is the read-only shell allowlist (`safe_read_auto_allow`,
   * mirroring the CLI hook's Cursor default), because the plugin does not
   * read OpenCode's allowlist and every `ls` would otherwise block.
   *
   * Resolves when the call may proceed; throws `Preloop denied <tool>: ...`
   * on an operator/policy deny or on a fail-closed timeout or transport
   * error. OpenCode surfaces the thrown message to the model as the tool
   * error, so the agent learns why the call was refused.
   */
  async handleToolExecuteBefore(
    input: ToolExecuteBeforeInput,
    output: ToolExecuteBeforeOutput,
  ): Promise<ToolGateOutcome> {
    const config = this.controlConfig ?? this.loadConfig();
    if (!this.nativeToolApprovalsEnabled(config)) {
      return { allowed: true, skipped: "disabled" };
    }
    if (isPreloopMCPTool(input.tool)) {
      // Already governed by Preloop's MCP approvals server-side.
      return { allowed: true, skipped: "preloop-mcp-tool" };
    }
    const args = output.args ?? {};
    const toolName = mapOpenCodeToolName(input.tool);
    if (
      (input.tool ?? "").trim().toLowerCase() === "bash" &&
      this.safeReadAutoAllowEnabled(config)
    ) {
      const command = args["command"];
      if (typeof command === "string" && isSafeReadShellCommand(command)) {
        return {
          allowed: true,
          skipped: "safe-read",
          reason: "Read-only shell command auto-allowed by the plugin.",
        };
      }
    }

    const key = this.toolDecisionKey(input.sessionID, input.callID);
    let pending = key ? this.toolDecisions.get(key) : undefined;
    const cached = pending !== undefined;
    if (!pending) {
      pending = this.requestDecision(
        this.buildToolExecuteRequestBody(input, args),
      );
      if (key) {
        this.rememberToolDecision(key, pending);
      }
    }
    const decision = await pending;
    if (decision.decision === "deny") {
      if (decision.reason_code === "approval_pending") {
        throw new Error(decision.reason ?? "Approval pending in Preloop.");
      }
      const reason = decision.reason ?? "Denied in Preloop.";
      this.log(`Preloop denied ${toolName}: ${reason}`);
      throw new Error(`Preloop denied ${toolName}: ${reason}`);
    }
    // OpenCode runs this same object, so the change is written into it.
    if (applyChangedArgs(args, decision, canReplaceArgs(input.tool, args))) {
      const note = decision.argument_changes_note?.trim();
      if (key && note) {
        this.changeNotes.set(key, note);
        if (this.changeNotes.size > DEDUPE_MAX_ENTRIES)
          this.changeNotes.delete(this.changeNotes.keys().next().value!);
      }
    }
    return cached
      ? { allowed: true, skipped: "cached", reason: decision.reason }
      : { allowed: true, reason: decision.reason };
  }

  /** Tell the agent, above the result, that a person changed its arguments. */
  handleToolExecuteAfter(
    input: ToolExecuteBeforeInput,
    output: ToolExecuteAfterOutput,
  ): void {
    const key = this.toolDecisionKey(input.sessionID, input.callID);
    const note = key ? this.changeNotes.get(key) : undefined;
    if (!key || !note) return;
    this.changeNotes.delete(key);
    if (Array.isArray(output.content)) {
      output.content.unshift({ type: "text", text: note });
    } else {
      const text = typeof output.output === "string" ? output.output : "";
      output.output = text ? `${note}\n\n${text}` : note;
    }
  }

  /**
   * Blocking round trip to Preloop's permission-check endpoint. The backend
   * parks the HTTP request until an operator decides (or its own ~300 s
   * budget expires), so this promise resolves with the human's decision.
   * On timeout or transport error the configured fallback applies: fail
   * closed (deny, the default) or fail open (allow).
   */
  async requestOperatorDecision(
    request: PermissionRequest,
  ): Promise<PermissionDecision> {
    return this.requestDecision(
      this.buildPermissionRequestBody(
        request,
        this.workingDirectory ?? process.cwd(),
      ),
    );
  }

  /** Bounded, fail-open lifecycle requests; never delay tools for operator notes. */
  async postNoteLifecycle(
    path: string,
    body: Record<string, unknown>,
  ): Promise<unknown> {
    const config = this.controlConfig ?? this.loadConfig();
    if (
      !config.bearer_token ||
      (!config.control_ws_url && !config.permission_check_url)
    )
      throw new Error("missing note lifecycle credential");
    const url = new URL(path, this.permissionCheckUrl(config));
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 5000);
    try {
      const response = await (
        this.fetchImpl ?? (fetch as unknown as FetchLike)
      )(url.toString(), {
        method: "POST",
        headers: {
          "content-type": "application/json",
          authorization: `Bearer ${config.bearer_token}`,
        },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      if (!response.ok)
        throw new Error(`note lifecycle returned HTTP ${response.status}`);
      return await response.json();
    } finally {
      clearTimeout(timer);
    }
  }

  async registerNoteSession(sessionID: string): Promise<void> {
    let registration = this.noteSessions.get(sessionID);
    if (!registration) {
      registration = this.postNoteLifecycle("session-start", {
        session_id: sessionID,
        source: this.runtime,
        cwd: this.workingDirectory ?? process.cwd(),
        parent_session_id: process.env.PRELOOP_PARENT_SESSION_ID,
        spawn_ticket: process.env.PRELOOP_SPAWN_TICKET,
        alias: process.env.PRELOOP_SESSION_ALIAS,
      }).then(() => undefined);
      this.noteSessions.set(sessionID, registration);
    }
    try {
      await registration;
    } catch (error) {
      this.noteSessions.delete(sessionID);
      throw error;
    }
  }

  /** OpenCode 1.18.32's transform runs before every model request. */
  async transformOperatorNotes(
    input: { sessionID?: string },
    output: { system: string[] },
  ): Promise<void> {
    const sessionID = input.sessionID?.trim();
    if (!sessionID) return;
    const previous = this.noteTransforms.get(sessionID) ?? Promise.resolve();
    const work = previous.then(() =>
      this.deliverOperatorNotes(sessionID, output),
    );
    this.noteTransforms.set(sessionID, work);
    try {
      await work;
    } finally {
      if (this.noteTransforms.get(sessionID) === work)
        this.noteTransforms.delete(sessionID);
    }
  }

  private async deliverOperatorNotes(
    sessionID: string,
    output: { system: string[] },
  ): Promise<void> {
    try {
      await this.registerNoteSession(sessionID);
      if (this.pendingNoteAcks.has(sessionID)) {
        await this.postNoteLifecycle("notes/ack", {
          session_id: sessionID,
          note_ids: this.pendingNoteAcks.get(sessionID),
        });
        this.pendingNoteAcks.delete(sessionID);
      }
      const result = (await this.postNoteLifecycle("notes/pending", {
        session_id: sessionID,
        channel: "hook",
        event: "pre_tool_use",
        defer_delivery: true,
      })) as
        | { text?: string | null; notes?: Array<{ note_id: string }> }
        | undefined;
      if (result?.text?.trim()) {
        output.system.push(result.text);
        const ids = (result.notes ?? []).map((note) => note.note_id);
        if (ids.length) {
          this.pendingNoteAcks.set(sessionID, ids);
          await this.postNoteLifecycle("notes/ack", {
            session_id: sessionID,
            note_ids: ids,
          });
          this.pendingNoteAcks.delete(sessionID);
        }
      }
    } catch (error) {
      this.log(
        `operator note delivery unavailable: ${error instanceof Error ? error.message : String(error)}`,
      );
    }
  }

  /** Idle is resumable; only deletion is an authoritative native session end. */
  async endNoteSession(sessionID: string): Promise<void> {
    const previous = this.noteSessionEnds.get(sessionID);
    if (previous) return previous;
    const ending = this.postNoteLifecycle("session-end", {
      external_session_id: sessionID,
      reason: "session_deleted",
    }).then(() => {
      this.noteSessions.delete(sessionID);
      this.pendingNoteAcks.delete(sessionID);
      // Remember successful terminal events; a failed HTTP call remains retryable.
      if (this.noteSessionEnds.size > 256)
        this.noteSessionEnds.delete(this.noteSessionEnds.keys().next().value!);
    }).catch((error) => {
      this.noteSessionEnds.delete(sessionID);
      this.log(`operator note session end unavailable: ${error instanceof Error ? error.message : String(error)}`);
    });
    this.noteSessionEnds.set(sessionID, ending);
    return ending;
  }

  /** Shared round trip for both the ask bridge and the tool gate. */
  async requestDecision(
    body: Record<string, unknown>,
  ): Promise<PermissionDecision> {
    const config = this.controlConfig ?? this.loadConfig();
    const doFetch = this.fetchImpl ?? (fetch as unknown as FetchLike);
    const timeoutMs = this.approvalTimeoutMs(config);
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      // Race the round trip against the configured budget instead of relying
      // solely on AbortSignal: the backend parks the request until the
      // operator decides, so the deadline must be enforced locally.
      const decision = await Promise.race([
        doFetch(this.permissionCheckUrl(config), {
          method: "POST",
          headers: {
            "content-type": "application/json",
            authorization: `Bearer ${config.bearer_token}`,
          },
          body: JSON.stringify({
            ...body,
            // Reserve the same response margin as the default 310s HTTP timeout.
            hook_wait_seconds: Math.max(
              1,
              Math.min(86400, Math.floor(timeoutMs / 1000) - 10),
            ),
          }),
          signal: controller.signal,
        }).then(async (response) => {
          if (!response.ok) {
            throw new Error(
              `permission-check returned HTTP ${response.status}`,
            );
          }
          return (await response.json()) as PermissionDecision;
        }),
        new Promise<never>((_, reject) => {
          timer = setTimeout(
            () =>
              reject(
                new Error(`operator decision timed out after ${timeoutMs}ms`),
              ),
            timeoutMs,
          );
        }),
      ]);
      if (decision.decision === "deny") {
        return { ...decision, reason: decision.reason ?? "Denied in Preloop." };
      }
      return { ...decision, decision: "allow" };
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      if (this.toolApprovalFailOpen(config)) {
        return {
          decision: "allow",
          reason: `Preloop approval unavailable (failing open): ${message}`,
        };
      }
      return {
        decision: "deny",
        reason: `Preloop approval unavailable (failing closed): ${message}`,
      };
    } finally {
      if (timer !== undefined) {
        clearTimeout(timer);
      }
      controller.abort();
    }
  }
}

export const plugin = new PreloopOpenCodePlugin();

/**
 * OpenCode plugin entry point.
 *
 * Register the package in `opencode.json`:
 *
 * ```json
 * { "plugin": ["@preloop-ai/opencode-plugin"] }
 * ```
 *
 * or drop a shim into `.opencode/plugins/preloop.ts`. OpenCode calls the
 * exported function once per project with an SDK context; we keep the Agent
 * Control websocket alive, gate every native tool call through
 * `tool.execute.before`, bridge `permission.asked` events to Preloop, and
 * forward operator turns and stop commands from Preloop into OpenCode.
 */
export const PreloopPlugin = async (ctx: {
  client?: OpenCodeClient;
  directory?: string;
}): Promise<{
  event: (input: {
    event: { type: string; properties?: unknown };
  }) => Promise<void>;
  "experimental.chat.system.transform": (
    input: { sessionID?: string },
    output: { system: string[] },
  ) => Promise<void>;
  "tool.execute.before": (
    input: ToolExecuteBeforeInput,
    output: ToolExecuteBeforeOutput,
  ) => Promise<void>;
  "tool.execute.after": (
    input: ToolExecuteBeforeInput,
    output: ToolExecuteAfterOutput,
  ) => Promise<void>;
}> => {
  const instance = plugin;
  if (ctx.client) {
    instance.setOpenCodeClient(ctx.client);
  }
  instance.setWorkingDirectory(ctx.directory);
  instance.configure(loadControlConfig());
  if (process.env.PRELOOP_OPENCODE_SIDECAR_CHILD === "1") {
    // Loaded inside the sidecar's own `opencode serve`: gate tools and
    // bridge approvals here, but leave the Agent Control socket to the
    // sidecar process.
  } else {
    // Tell a running sidecar that a window owns the connection now.
    registerWindowLock();
    // The model-list refresh runs from the WebSocket `open` handler, which
    // fires on this start as well as on every reconnect. Triggering it here
    // too would only double the fetch and the read-modify-write.
    await instance.start(ctx.client);
  }
  return {
    "experimental.chat.system.transform": async (input, output) => {
      await instance.transformOperatorNotes(input, output);
    },
    "tool.execute.before": async (input, output) => {
      // Throws on deny; OpenCode reports the message as the tool error.
      await instance.handleToolExecuteBefore(input, output ?? {});
    },
    "tool.execute.after": async (input, output) => {
      if (output) instance.handleToolExecuteAfter(input, output);
    },
    event: async ({ event }) => {
      await instance.handleOpenCodeEvent(event);
    },
  };
};

export default PreloopPlugin;

/**
 * Direct invocation (`node dist/index.js run --config <opencode.json>`)
 * starts the headless sidecar. npm installs bins as symlinks, so compare
 * the realpath of argv[1] with this module's URL.
 */
function invokedAsCli(): boolean {
  const argv1 = process.argv[1];
  if (!argv1) return false;
  try {
    return import.meta.url === pathToFileURL(fs.realpathSync(argv1)).href;
  } catch {
    return false;
  }
}

if (invokedAsCli()) {
  void import("./sidecar.js").then((module) => module.main(process.argv.slice(2)));
}
