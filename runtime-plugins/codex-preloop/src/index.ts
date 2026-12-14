#!/usr/bin/env node
import { SidecarMaintenance, pluginVersion, pluginPath } from "./maintenance.generated.js";
import { knownCheckouts } from "./checkouts.js";

// Ported from runtime-plugins/claude-preloop/src/index.ts.
// WebSocket client, reconnect/backoff, close code 4000, heartbeat, and
// message_id dedupe stay aligned with that file. Session driving is Codex
// (src/sessions.ts); rollout presence is src/observer.ts.

// Codex CLI has no in-process plugin registry, so this runs as a long-lived
// sidecar: it owns the Agent Control WebSocket and drives Codex through
// @openai/codex-sdk for threads it starts or resumes. Interactive terminal
// sessions are observed (presence + a coarse summary) via their JSONL
// rollouts. Tool approvals stay on the hook installed at ~/.codex/hooks.json
// by `preloop agents onboard "Codex CLI"`; the sidecar never reimplements
// them and never sets approvalPolicy to "never", so its absence never
// ungoverns anything. It does not read or write config.toml or auth.json.

import { randomUUID } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

import WebSocket from "ws";

import {
  ControlConfig,
  PROTOCOL,
  RUNTIME,
  defaultConfigPath,
  defaultTranscriptDir,
  loadConfigDetailed,
  verifyConfig,
} from "./config.js";
import {
  CodexClientFactory,
  SessionManager,
  TurnOutcome,
  sdkCodexClientFactory,
} from "./sessions.js";
import { SessionActivity, TranscriptObserver } from "./observer.js";
import { AppServerDriver, AppServerEvent } from "./app-server-client.js";
import { LauncherBridge, OwnershipMode, availableModes } from "./mode.js";
import type { ControlOption } from "./mode.js";
import { FetchLike, PromptAttachment, prepareAttachments } from "./attachments.js";
import {
  HOOK_INACTIVE_ERROR,
  HookListProbe,
  appServerHookListProbe,
  checkPreloopHook,
  defaultCodexHome,
} from "./hook-trust.js";
import {
  WorkspaceError,
  resolveWorkingDirectory,
  WorkspaceManager,
  WorkspaceSpec,
} from "./workspace.js";

export {
  ControlConfig,
  loadConfig,
  loadConfigDetailed,
  verifyConfig,
  resolveSandboxMode,
} from "./config.js";
export type { ConfigSource, LoadedConfig } from "./config.js";
export { SessionManager, threadOptionsFor, clientOptionsFor } from "./sessions.js";
export type {
  CodexClient,
  CodexClientFactory,
  CodexThread,
  TurnOutcome,
} from "./sessions.js";
export { TranscriptObserver, summarizeRolloutRecords } from "./observer.js";
export type { SessionActivity } from "./observer.js";
export { LauncherBridge, defaultSocketPath, availableModes } from "./mode.js";
export type { OwnershipMode, IpcMessage, ControlOption } from "./mode.js";
export { WorkspaceManager } from "./workspace.js";
export { AppServerDriver, mapNotification } from "./app-server-client.js";
export type { AppServerEvent, AppServerTransport } from "./app-server-client.js";
export type { WorkspaceSpec } from "./workspace.js";

/** Sidecar-originated session_progress kinds, beside the daemon's. */
type ProgressEvent =
  | (AppServerEvent & { command_id?: string })
  | { kind: "prompt_queued"; command_id?: string; position: number }
  | { kind: "prompt_dequeued"; command_id?: string }
  | { kind: "model_changed"; model: string }
  | { kind: "mode_changed"; mode: string };

export type OperatorCommand = {
  message_id?: string;
  expires_at?: string;
  type?: string;
  name?: string;
  payload?: {
    required_plugin_version?: string;
    text?: string;
    message?: string;
    input_mode?: string;
    metadata?: Record<string, unknown>;
    interrupt?: boolean;
    working_directory?: string;
    target_session_id?: string;
    session_source_id?: string;
    session_reference?: string;
    runtime_session_id?: string;
    session_mode?: string;
    start_new_session?: boolean;
    cwd?: string;
    spawn_worktree?: boolean;
    model?: string;
    mode?: string;
    attachments?: PromptAttachment[];
  };
};

/** Model or mode chosen remotely for one session (or for new sessions). */
type SessionOverride = { model?: string; mode?: string };

/** Longest the capabilities frame waits for the daemon's model list. */
const MODEL_LIST_TIMEOUT_MS = 3_000;

/** Headers the Agent Control WS already accepts (Authorization: Bearer). */
export function controlAuthHeaders(token: string): { Authorization: string } {
  return { Authorization: `Bearer ${token}` };
}

/**
 * Close code the server sends when evicting a superseded WebSocket.  Must
 * match `EVICTION_CLOSE_CODE` on the server and in the Python client.
 */
const EVICTION_CLOSE_CODE = 4000;

/** Reconnect backoff bounds and heartbeat cadence (mirror the other plugins). */
const RECONNECT_BASE_DELAY_MS = 2_000;
const RECONNECT_MAX_DELAY_MS = 30_000;
const HEARTBEAT_INTERVAL_MS = 30_000;
/** Longest a merged reply delta from a TUI session waits before it is sent. */
const PROGRESS_FLUSH_MS = 250;
/**
 * Cap on retained command receipts.
 * Employee ledgers refuse new work at this size so a receipt is never evicted.
 * Ordinary sidecars keep only an in-memory map and drop the oldest receipt.
 */
export const MAX_COMMAND_RECEIPTS = 1_000;

type StoredCommandOutcome = {
  name: "command_result" | "command_error";
  payload: Record<string, unknown>;
};

export class PreloopCodexSidecar {
  readonly runtime = RUNTIME;
  private controlConfig?: ControlConfig;
  private socket?: WebSocket;
  private sessions?: SessionManager;
  private maintenance = new SidecarMaintenance();
  private observer?: TranscriptObserver;
  private workspaces?: WorkspaceManager;
  private readonly workspaceByMessage = new Map<string, string>();
  private launcher: LauncherBridge;
  /** Live TUI sessions on the shared `codex app-server` daemon. */
  private appServer?: AppServerDriver;
  private pendingDeltas = new Map<
    string,
    Extract<AppServerEvent, { kind: "assistant_delta" | "status_title" }>
  >();
  private progressTimer?: ReturnType<typeof setTimeout>;
  /** Last `seq` sent per thread; viewers refetch when they see a jump. */
  private progressSeq = new Map<string, number>();
  private stopped = false;
  private reconnectAttempts = 0;
  private advertisedReachable?: string;
  private reconnectTimer?: ReturnType<typeof setTimeout>;
  private heartbeatTimer?: ReturnType<typeof setInterval>;
  private commandOutcomes = new Map<string, StoredCommandOutcome>();
  /** Bounded dedupe for a non-employee sidecar. Not written to disk. */
  private memoryOutcomes = new Map<string, StoredCommandOutcome>();
  private ledgerLoaded = false;
  /** Models reported by `model/list` (or the configured model). */
  private models: ControlOption[] = [];
  private daemonDefaultModel?: string;
  /** set_model / set_mode choices keyed by native or runtime session id. */
  private readonly overrides = new Map<string, SessionOverride>();
  /** Choices made without a session id; they apply to new sessions. */
  private defaultOverride: SessionOverride = {};
  /** Downloads prompt attachments. Replaced in tests. */
  attachmentFetch?: FetchLike;
  /** Runs Codex `hooks/list`. Replaced in tests. */
  hookListProbe?: HookListProbe;
  /** Directories whose Preloop approval hook was seen active, with time. */
  private readonly activeHookDirs = new Map<string, number>();

  /**
   * Path of the durable employee ledger, when this command needs one.
   *
   * Ordinary sidecars do not get a path: `start()` only assigns
   * `employee_state_path` for `codex_employee_scoped` configs, and an
   * explicit path or a gateway-backed employee command opts in.
   */
  private durableLedgerFile(command?: OperatorCommand): string | undefined {
    const config = this.controlConfig ?? this.verify();
    const gateway = command?.payload?.metadata?.["gateway"];
    const employeeCommand = typeof gateway === "object" && gateway !== null;
    const durable = config.codex_employee_scoped === true
      || typeof config.employee_state_path === "string"
      || employeeCommand;
    if (!durable) return undefined;
    if (config.employee_state_path) return config.employee_state_path;
    return (this.configPath ?? defaultConfigPath()) + ".employees.json";
  }

  private loadLedger(file: string): void {
    if (this.ledgerLoaded) return;
    if (fs.existsSync(file)) {
      const stored = JSON.parse(fs.readFileSync(file, "utf8"));
      const config = this.verify();
      if (stored.principal !== config.runtime_principal_id
          || stored.managedAgent !== config.managed_agent_id
          || stored.controlURL !== config.control_ws_url) {
        throw new Error("Employee ledger principal or account origin mismatch");
      }
      this.commandOutcomes = new Map(stored.outcomes);
    }
    this.ledgerLoaded = true;
  }

  private saveLedger(file: string): void {
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    const temporary = file + ".tmp";
    const config = this.verify();
    const descriptor = fs.openSync(temporary, "w", 0o600);
    try {
      fs.writeFileSync(descriptor, JSON.stringify({ principal: config.runtime_principal_id,
        managedAgent: config.managed_agent_id, controlURL: config.control_ws_url,
        outcomes: [...this.commandOutcomes] }));
      fs.fsyncSync(descriptor);
    } finally { fs.closeSync(descriptor); }
    fs.renameSync(temporary, file);
    if (process.platform !== "win32") {
      const directory = fs.openSync(path.dirname(file), "r");
      try { fs.fsyncSync(directory); } finally { fs.closeSync(directory); }
    }
  }
  private inFlightMessageIds = new Set<string>();
  private logger: (message: string) => void = () => {};

  constructor(
    private readonly configPath?: string,
    private readonly clientFactory: CodexClientFactory = sdkCodexClientFactory,
    socketPath?: string,
    workspaces?: WorkspaceManager,
    appServer?: AppServerDriver,
  ) {
    this.launcher = new LauncherBridge(socketPath);
    this.workspaces = workspaces;
    this.appServer = appServer;
    if (appServer) this.attachAppServer(appServer);
  }

  setLogger(logger: (message: string) => void): void {
    this.logger = logger;
  }

  private log(message: string): void {
    this.logger(message);
  }

  configure(config: ControlConfig): void {
    const previous = this.controlConfig;
    const changed = previous && (previous.runtime_principal_id !== config.runtime_principal_id
      || previous.managed_agent_id !== config.managed_agent_id
      || previous.control_ws_url !== config.control_ws_url);
    if (changed && this.inFlightMessageIds.size) throw new Error("Cannot replace employee identity during a running command");
    if (changed) {
      this.ledgerLoaded = false;
      this.commandOutcomes.clear();
      this.memoryOutcomes.clear();
    }
    this.controlConfig = config;
  }

  verify(): ControlConfig {
    let config = this.controlConfig;
    if (!config) {
      const loaded = loadConfigDetailed(this.configPath);
      this.log(
        `config: ${loaded.path} (${loaded.source === "control-block" ? 'nested "control" block' : loaded.source + " schema"})`,
      );
      if (loaded.source === "empty") {
        const warning =
          `preloop-control config at ${loaded.path} contains no usable control settings ` +
          '(expected flat keys or a top-level "control" object); ' +
          "the sidecar cannot connect to Agent Control. " +
          'Re-run: preloop agents onboard "Codex CLI"';
        this.log(warning);
        console.error(warning);
      }
      config = loaded.config;
    }
    verifyConfig(config);
    this.controlConfig = config;
    return config;
  }

  async start(): Promise<void> {
    this.stopped = false;
    this.log(
      `sidecar starting (pid ${process.pid}, config ${this.configPath ?? defaultConfigPath()})`,
    );
    const config = this.verify();
    // Only employee sidecars keep a durable receipt file. An ordinary
    // sidecar that always received one would stop forever at the cap.
    if (config.codex_employee_scoped) {
      config.employee_state_path ??= (this.configPath ?? defaultConfigPath()) + ".employees.json";
    }
    if (config.enabled === false) {
      throw new Error("preloop-control is disabled (enabled=false)");
    }
    this.sessions ??= new SessionManager(config, this.clientFactory);
    this.launcher.setLogger((message) => this.log(message));
    this.launcher.onLauncherReleased(() => {
      void this.sessions?.release();
    });
    await this.maintenance.listen(this.launcher.socketPath, config,
      () => this.sessions?.snapshot() ?? [],
      saved => { this.sessions!.restored = new Map(saved); }, () => this.launcher.hasLauncher());
    await this.launcher.listen(() => !this.maintenance.draining);

    this.log("launcher control socket listening");
    if (config.observer_enabled !== false) {
      this.observer = new TranscriptObserver(
        config.transcript_dir ?? defaultTranscriptDir(),
        (activity) => this.sendSessionActivity(activity),
        config.observer_poll_ms,
      );
      this.observer.start();
    }
    if (config.codex_app_server_enabled !== false) {
      this.appServer ??= new AppServerDriver({
        codexPath: config.codex_path,
        codexHome: config.codex_home,
        pollMs: config.codex_app_server_poll_ms,
        log: (message) => this.log(message),
      });
      this.attachAppServer(this.appServer);
      this.appServer.start();
    }
    this.connect();
  }

  stop(): void {
    this.stopped = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = undefined;
    }
    this.stopHeartbeat();
    this.observer?.stop();
    this.observer = undefined;
    this.sessions?.stop();
    this.sessions = undefined;
    this.appServer?.stop();
    if (this.progressTimer) clearTimeout(this.progressTimer);
    this.progressTimer = undefined;
    this.pendingDeltas.clear();
    this.maintenance.stop();
    this.launcher.stop();
    this.socket?.close();
    this.socket = undefined;
  }

  private connect(): void {
    if (this.stopped) {
      return;
    }
    const config = this.controlConfig!;
    const wsUrl = new URL(config.control_ws_url!);
    // Node's global WebSocket cannot set headers. The `ws` package can, so
    // the durable bearer token is sent as Authorization: Bearer on the HTTP
    // upgrade. That is the scheme Agent Control already prefers; the token
    // stays out of the URL and out of access-log query strings.

    // Log origin + pathname only: control_ws_url is user-supplied and could
    // embed credentials in its query string; those must never reach the log.
    this.log(`Agent Control: connecting to ${wsUrl.origin}${wsUrl.pathname}`);
    let socket: WebSocket;
    try {
      socket = new WebSocket(wsUrl, {
        headers: controlAuthHeaders(config.bearer_token!),
      });
    } catch (error) {
      this.log(
        `Preloop Agent Control connect failed: ${errorMessage(error)}`,
      );
      this.scheduleReconnect();
      return;
    }
    this.socket = socket;

    socket.on("open", () => {
      this.log("Agent Control: connected; announcing capabilities");
      this.reconnectAttempts = 0;
      void this.refreshModels(MODEL_LIST_TIMEOUT_MS).then(() => {
        if (this.socket !== socket) return;
        this.sendEnvelope({
          type: "presence",
          name: "capabilities",
          message_id: randomUUID(),
          payload: this.capabilitiesPayload(config),
        });
        this.startHeartbeat(config);
        void knownCheckouts(config, this.observer?.recentDirectories()).then(checkouts => {
          if (this.socket !== socket || socket.readyState !== WebSocket.OPEN) return;
          this.sendEnvelope({ type: "presence", name: "checkout_inventory", payload: { checkouts, version: pluginVersion, plugin_path: pluginPath } });
        });
      });
    });

    socket.on("message", (data) => {
      void this.handleFrame(socket, websocketDataToString(data));
    });
    this.wireClose(socket);
  }

  /**
   * Capability ids this sidecar really implements. `set_model` needs a
   * model list (from the daemon or the config).
   */
  capabilityIds(): string[] {
    const ids = [
      "send_text_prompt",
      "send_voice_transcript",
      "target_existing_session",
      "start_new_session",
      "interrupt",
      "request_takeover",
      "release",
      "queue_prompt",
      "set_mode",
      "attachments_image",
      "attachments_file",
      // Tool approvals go through Preloop (the ~/.codex/hooks.json hook), and
      // the server enforces session and always scope on its side.
      "approval_scope_session",
      "approval_scope_always",
    ];
    if (this.models.length > 0) ids.splice(8, 0, "set_model");
    return ids;
  }

  /** Selectable modes (Codex sandbox modes allowed by this config). */
  modes(): ControlOption[] {
    return availableModes((this.controlConfig ?? this.verify()).codex_allow_full_access === true);
  }

  /** Model new turns use when no session override is set. */
  currentModel(sessionId?: string): string | null {
    const override = sessionId ? this.overrides.get(sessionId) : undefined;
    return override?.model
      ?? this.defaultOverride.model
      ?? (this.controlConfig?.codex_model?.trim() || undefined)
      ?? this.daemonDefaultModel
      ?? null;
  }

  /** Mode (sandbox) last selected remotely, for the session or the default. */
  currentAgentMode(sessionId?: string): string | null {
    const override = sessionId ? this.overrides.get(sessionId) : undefined;
    return override?.mode ?? this.defaultOverride.mode ?? null;
  }

  /** Load the model list from the daemon, else fall back to the config. */
  async refreshModels(timeoutMs = MODEL_LIST_TIMEOUT_MS): Promise<ControlOption[]> {
    let models: ControlOption[] = [];
    if (this.appServer && typeof this.appServer.listModels === "function") {
      let timer: ReturnType<typeof setTimeout> | undefined;
      try {
        const listed = await Promise.race([
          this.appServer.listModels(),
          new Promise<never>((_, reject) => {
            timer = setTimeout(() => reject(new Error("model/list timed out")), timeoutMs);
          }),
        ]);
        models = listed.models;
        this.daemonDefaultModel = listed.defaultModel;
      } catch (error) {
        this.log(`codex app-server model list unavailable: ${errorMessage(error)}`);
      } finally {
        if (timer) clearTimeout(timer);
      }
    }
    const configured = this.controlConfig?.codex_model?.trim();
    if (configured && !models.some((model) => model.id === configured)) {
      models.unshift({ id: configured, label: configured });
    }
    this.models = models;
    return models;
  }

  capabilitiesPayload(config: ControlConfig): Record<string, unknown> {
    return {
          status: "online",
          protocol: PROTOCOL,
          runtime: this.runtime,
          version: pluginVersion,
          plugin_path: pluginPath,
          default_directory: config.workspace_root,
          capabilities: {
            // Same names the Claude sidecar advertises, minus `worktree`
            // (this sidecar does not create git worktrees).
            start_directory: true,
            command_session: true,
            followup_prompts: true,
            prompt_delivery: "queued",
            new_session: true,
            existing_session: true,
            text: true,
            voice: true,
            interrupt: true,
            takeover: true,
            release: true,
            // Delegated to the ~/.codex/hooks.json approval hook, not us.
            tool_approval: true,
          },
          capability_ids: this.capabilityIds(),
          models: this.models,
          modes: this.modes(),
          current_model: this.currentModel(),
          current_mode: this.currentAgentMode(),
          session_mode: this.currentMode(),
          owned_session_ids: this.sessions?.ownedSessionIds() ?? [],
          reachable_session_ids: this.reachableSessionIds(),
          daemon_thread_ids: this.daemonThreadIds(),
          queued_count: 0,
          runtime_principal_id: config.runtime_principal_id,
          runtime_principal_name: config.runtime_principal_name,
    };
  }

  private wireClose(socket: WebSocket): void {
    socket.on("close", (code, reason) => {
      this.log(`Agent Control: connection closed (code ${code})`);
      this.stopHeartbeat();
      if (this.socket === socket) {
        this.socket = undefined;
      }
      if (code === EVICTION_CLOSE_CODE) {
        const detail = reason
          ? reason.toString()
          : "superseded by newer connection";
        this.log(
          `Agent Control: evicted by server (${detail}); will not reconnect`,
        );
        this.stopped = true;
        return;
      }
      this.scheduleReconnect();
    });
    socket.on("error", (error) => {
      // 'error' is followed by 'close'; log and let close drive reconnect.
      this.log(
        `Preloop Agent Control websocket error: ${errorMessage(error)}`,
      );
    });
  }

  /** Process one inbound control frame. Exposed for tests. */
  async handleFrame(socket: WebSocket, data: string): Promise<void> {
    let command: OperatorCommand;
    try {
      command = JSON.parse(data) as OperatorCommand;
    } catch (error) {
      this.sendOn(socket, {
        type: "status",
        name: "command_error",
        payload: {
          status: "failed",
          error: `invalid_json: ${errorMessage(error)}`,
        },
      });
      return;
    }
    if (command.type !== "command" && command.payload?.required_plugin_version &&
        ["connected", "capabilities", "capabilities_ack"].includes(command.name ?? "")) {
      this.maintenance.checkRequired("codex", command.payload.required_plugin_version,
        () => this.sessions?.snapshot() ?? [], () => process.exit(75), message => this.log(message));
      return;
    }
    const ledgerFile = this.durableLedgerFile(command);
    if (ledgerFile) this.loadLedger(ledgerFile);
    // Redelivered commands (reconnect replay) must not run twice. Dedupe
    // only after a terminal success/error, and replay that stored outcome
    // instead of a bare "duplicate" so a failed command is never silently
    // converted into already-handled.
    if (command.message_id && this.inFlightMessageIds.has(command.message_id)) return;
    const replayed = command.message_id
      ? this.commandOutcomes.get(command.message_id) ?? this.memoryOutcomes.get(command.message_id)
      : undefined;
    if (replayed) {
      this.sendOn(socket, {
        type: "status",
        name: replayed.name,
        message_id: command.message_id,
        payload: replayed.payload,
      });
      return;
    }
    if (
      ledgerFile
      && this.commandOutcomes.size >= MAX_COMMAND_RECEIPTS
    ) {
      this.sendOn(socket, {
        type: "status",
        name: "command_error",
        message_id: command.message_id,
        payload: {
          command_id: command.message_id,
          status: "failed",
          error: "Employee receipt ledger is full; provision a new employee before sending new commands.",
        },
      });
      return;
    }
    if (command.message_id) {
      this.inFlightMessageIds.add(command.message_id);
      this.rememberOutcome(command.message_id, { name: "command_error", payload: {
        command_id: command.message_id, status: "failed",
        error: "Worker restarted during task; effects may have occurred. Review before retry.",
      }}, ledgerFile);
    }
    if (command.type === "command" && command.message_id) {
      this.sendOn(socket, {
        type: "status", name: "command_ack",
        payload: { command_id: command.message_id },
      });
    }
    try {
      const result = await this.dispatch(command);
      const workspacePath = command.message_id
        ? this.workspaceByMessage.get(command.message_id)
        : undefined;
      if (command.message_id) {
        this.workspaceByMessage.delete(command.message_id);
      }
      const payload = commandResultPayload(
        command.message_id,
        result,
        workspacePath,
      );
      this.rememberOutcome(command.message_id, {
        name: "command_result",
        payload,
      }, ledgerFile);
      this.sendOn(socket, {
        type: "status",
        name: "command_result",
        message_id: command.message_id,
        payload,
      });
      if (workspacePath) {
        this.sendOn(socket, {
          type: "event",
          name: "session_activity",
          message_id: randomUUID(),
          payload: {
            workspace_path: workspacePath,
            cwd: workspacePath,
            last_event_at: new Date().toISOString(),
            runtime: this.runtime,
          },
        });
      }
    } catch (error) {
      if (command.message_id) {
        this.workspaceByMessage.delete(command.message_id);
      }
      const payload = {
        command_id: command.message_id,
        status: "failed",
        error: errorMessage(error),
      };
      this.rememberOutcome(command.message_id, {
        name: "command_error",
        payload,
      }, ledgerFile);
      this.sendOn(socket, {
        type: "status",
        name: "command_error",
        message_id: command.message_id,
        payload,
      });
    } finally {
      if (command.message_id) {
        this.inFlightMessageIds.delete(command.message_id);
      }
    }
  }

  /** Execute one operator command envelope. Exposed for tests. */
  async dispatch(command: OperatorCommand): Promise<unknown> {
    // A command can open or close an SDK session. Republish the reachable
    // list right away instead of waiting for the next heartbeat, so the
    // server does not route a session this sidecar just opened as a
    // terminal it cannot type into.
    if (this.maintenance.draining && command.type === "command" && !command.payload?.interrupt) {
      throw new Error("Sidecar is draining for an update. Retry this turn shortly.");
    }
    this.maintenance.active++;
    const before = this.presenceKey();
    try {
      return await this.runCommand(command);
    } finally {
      this.maintenance.active--;
      const after = this.presenceKey();
      if (after !== before && after !== this.advertisedReachable) {
        this.publishPresence();
      }
    }
  }

  private async runCommand(command: OperatorCommand): Promise<unknown> {
    if (command.type !== "command") {
      return undefined;
    }
    if (!this.sessions) {
      this.sessions = new SessionManager(this.verify(), this.clientFactory);
    }
    if (command.expires_at && Date.parse(command.expires_at) <= Date.now()) {
      throw new Error("Command expired before the harness turn started; send a new prompt");
    }
    const payload = command.payload ?? {};
    const targetSessionId = resolveTargetSessionId(payload);
    const resumeSessionId = resolveResumeSessionId(payload);

    // The server binds a live terminal delivery to one *native* thread.
    // target_session_id is a Preloop UUID and must never select the thread.
    let daemonThread: string | undefined;
    if (Object.hasOwn(payload.metadata ?? {}, "daemon_thread_id")) {
      const id = payload.metadata?.["daemon_thread_id"];
      if (command.name !== "send_message" || typeof id !== "string" ||
          !id.trim() || id !== id.trim() || id !== payload.session_source_id ||
          payload.start_new_session || payload.spawn_worktree ||
          payload.metadata?.["spawn_worktree"] ||
          (payload.session_mode !== undefined && payload.session_mode !== "existing")) {
        throw new Error("Invalid Codex daemon thread target for an existing session");
      }
      await this.requireLiveDaemonThread(id);
      daemonThread = id;
    }

    if (command.name === "request_takeover") {
      return this.takeOver(targetSessionId ?? resumeSessionId);
    }
    if (command.name === "release") {
      return this.releaseToLocal(targetSessionId ?? resumeSessionId);
    }
    if (command.name === "set_model" || command.name === "set_mode") {
      return this.applySessionSetting(command.name, payload);
    }
    if (command.name !== "send_message") {
      return undefined;
    }

    if (payload.interrupt) {
      const targetCommandId = payload.metadata?.["target_command_id"];
      if (payload.session_mode === "existing" && !targetSessionId && !resumeSessionId && typeof targetCommandId !== "string") {
        throw new Error("Existing-session interrupt requires an owned command or session");
      }
      const liveThread = daemonThread ?? this.appServerThread(targetSessionId, resumeSessionId);
      if (liveThread) {
        await this.appServer!.interrupt(liveThread);
        return "interrupted";
      }
      // session_source_id (the Codex thread id) before the Preloop UUID.
      await this.sessions.interrupt(resumeSessionId ?? targetSessionId,
        typeof targetCommandId === "string" ? targetCommandId : undefined);
      return "interrupted";
    }

    let text = payload.text ?? payload.message ?? "";
    const hasAttachments = Array.isArray(payload.attachments) && payload.attachments.length > 0;
    const override = this.overrideFor(targetSessionId, resumeSessionId);
    const liveThread = payload.start_new_session === true
      ? undefined
      : daemonThread ?? this.appServerThread(targetSessionId, resumeSessionId);
    if (liveThread) {
      // A TUI on the shared daemon: type into it. Never resume it through
      // the SDK (that would fork the user's session) and never take over.
      // A line sent while a turn runs is steered into that turn (never
      // rejected, never queued); model and mode wait for the next turn.
      if (!text.trim() && !hasAttachments) {
        throw new Error("send_message requires non-empty text");
      }
      const config = this.verify();
      const liveCwd = this.appServer!.threadCwd?.(liveThread) ?? config.workspace_root ?? os.homedir();
      await this.requireApprovalHook(liveCwd);
      const prepared = await prepareAttachments(payload.attachments, text,
        liveCwd,
        config.bearer_token, config.control_ws_url, this.attachmentFetch);
      if (daemonThread) {
        // Approval checks and attachment downloads may outlive the TUI.
        await this.requireLiveDaemonThread(daemonThread);
        const cwd = this.appServer!.threadCwd?.(daemonThread) ?? config.workspace_root ?? os.homedir();
        if (cwd !== liveCwd) throw new Error("Codex daemon thread changed directory during delivery");
      }
      const turnOptions = {
        ...(override.model ? { model: override.model } : {}),
        ...(override.mode ? { sandboxMode: override.mode } : {}),
        ...(prepared.images.length ? { images: prepared.images } : {}),
      };
      const turn = Object.keys(turnOptions).length
        ? await this.appServer!.sendTurn(liveThread, prepared.text, undefined, turnOptions)
        : await this.appServer!.sendTurn(liveThread, prepared.text);
      return {
        reply_text: turn.finalResponse,
        session_id: liveThread,
        usage: turn.usage,
        ...(turn.interrupted ? { stopped: true } : {}),
        ...(turn.steered ? { steered: true } : {}),
      } satisfies TurnOutcome;
    }

    const nativeTarget = payload.start_new_session === true ? undefined : resumeSessionId ?? targetSessionId;
    if (this.launcher.mode === "local" && payload.start_new_session !== true &&
        !(nativeTarget && this.sessions.ownedSessionIds().includes(nativeTarget))) {
      await this.takeOver(nativeTarget);
    }

    if (!text.trim() && !hasAttachments) {
      throw new Error("send_message requires non-empty text");
    }
    const messageId = command.message_id;
    let workspacePath: string | undefined;
    const workspace = payload.metadata?.["workspace"];
    const spawnWorktree = Boolean(
      payload.spawn_worktree ?? payload.metadata?.["spawn_worktree"],
    );
    const config = this.verify();
    const sessionCwd = nativeTarget ? this.sessions.sessionCwd(nativeTarget) : undefined;
    let cwd = await resolveWorkingDirectory(config, payload.working_directory, sessionCwd);
    if (sessionCwd && cwd !== sessionCwd) {
      throw new Error("A Codex session keeps its original working directory");
    }
    if (workspace && typeof workspace === "object") {
      const spec = workspace as WorkspaceSpec;
      if (spec.mode === "persistent_checkout") {
        const config = this.verify();
        this.workspaces ??= new WorkspaceManager(config);
        cwd = await this.workspaces.prepare(spec, spawnWorktree);
        workspacePath = cwd;
        if (messageId) {
          this.workspaceByMessage.set(messageId, cwd);
        }
      }
    }
    if (spawnWorktree && workspacePath === undefined) {
      throw new WorkspaceError(
        "the Codex sidecar does not create git worktrees",
      );
    }
    if (!cwd && !nativeTarget) {
      cwd = await resolveWorkingDirectory(config, config.workspace_root ?? os.homedir());
    }
    await this.requireApprovalHook(cwd ?? config.workspace_root ?? os.homedir());
    const prepared = await prepareAttachments(payload.attachments, text,
      cwd ?? config.workspace_root ?? os.homedir(), config.bearer_token,
      config.control_ws_url, this.attachmentFetch);
    text = prepared.text;
    const preparedCheckout = workspacePath !== undefined;
    if (preparedCheckout && cwd) {
      this.workspaces?.hold(cwd);
    }
    try {
      return await this.sessions.sendMessage({
        text,
        onDelivery: state => this.sendEnvelope({ type: "event", name: "prompt_delivery", payload: { command_id: command.message_id, state } }),
        commandId: command.message_id,
        onSessionStarted: (id, directory) => {
          this.sendEnvelope({ type: "event", name: "command_session", payload: { command_id: command.message_id, native_session_id: id, working_directory: directory } });
          this.publishPresence(id);
        },
        targetSessionId,
        resumeSessionId,
        metadata: payload.metadata,
        cwd,
        startNewSession: payload.start_new_session === true,
        ...(prepared.images.length ? { images: prepared.images } : {}),
        ...(override.model ? { model: override.model } : {}),
        ...(override.mode ? { sandboxMode: override.mode } : {}),
        onQueued: (position, sessionId) => {
          const id = sessionId ?? resumeSessionId ?? targetSessionId;
          if (id) this.sendSessionProgress(id, { kind: "prompt_queued", command_id: command.message_id, position });
        },
        onDequeued: (sessionId) => {
          const id = sessionId ?? resumeSessionId ?? targetSessionId;
          if (id) this.sendSessionProgress(id, { kind: "prompt_dequeued", command_id: command.message_id });
        },
        // The server files a command turn's progress under the command's
        // session (the one the operator opened), not under the thread id.
        onProgress: (threadId, event) => this.sendSessionProgress(threadId,
          command.message_id ? { ...event, command_id: command.message_id } : event),
      });
    } finally {
      if (preparedCheckout && cwd) {
        this.workspaces?.release(cwd);
      }
    }
  }

  /**
   * Refuse a turn when the Preloop approval hook is installed but Codex
   * would skip it (see hook-trust.ts). An active result is reused for a
   * minute per directory so a conversation does not start a probe per line.
   */
  private async requireApprovalHook(cwd: string): Promise<void> {
    const seen = this.activeHookDirs.get(cwd);
    if (seen !== undefined && Date.now() - seen < 60_000) return;
    const config = this.verify();
    const codexHome = config.codex_home ?? defaultCodexHome();
    this.hookListProbe ??= appServerHookListProbe(config.codex_path ?? "codex", config.codex_home);
    const result = await checkPreloopHook(cwd, codexHome, this.hookListProbe);
    if (result.state === "inactive") {
      this.activeHookDirs.delete(cwd);
      this.log(`refusing remote turn in ${cwd}: ${result.reason ?? "approval hook inactive"}`);
      throw new Error(`${HOOK_INACTIVE_ERROR} (${result.reason ?? "inactive"})`);
    }
    if (result.state === "active") this.activeHookDirs.set(cwd, Date.now());
  }

  private overrideFor(...ids: (string | undefined)[]): SessionOverride {
    const merged: SessionOverride = { ...this.defaultOverride };
    for (const id of [...ids].reverse()) {
      const override = id ? this.overrides.get(id) : undefined;
      if (override?.model) merged.model = override.model;
      if (override?.mode) merged.mode = override.mode;
    }
    return merged;
  }

  /**
   * set_model / set_mode. The choice is stored per session and applied to
   * the next turn; a running turn keeps its settings.
   */
  private applySessionSetting(
    name: "set_model" | "set_mode",
    payload: NonNullable<OperatorCommand["payload"]>,
  ): string {
    const value = (name === "set_model" ? payload.model : payload.mode)?.trim();
    if (!value) throw new Error(`${name} requires a ${name === "set_model" ? "model" : "mode"}`);
    if (name === "set_mode" && !this.modes().some((mode) => mode.id === value)) {
      throw new Error(`Unsupported mode ${JSON.stringify(value)}`);
    }
    if (name === "set_model" && this.models.length > 0 && !this.models.some((model) => model.id === value)) {
      throw new Error(`Unsupported model ${JSON.stringify(value)}`);
    }
    const key = name === "set_model" ? "model" : "mode";
    const ids = [...new Set([resolveResumeSessionId(payload), resolveTargetSessionId(payload)]
      .filter((id): id is string => typeof id === "string"))];
    if (ids.length === 0) this.defaultOverride = { ...this.defaultOverride, [key]: value };
    for (const id of ids) this.overrides.set(id, { ...this.overrides.get(id), [key]: value });
    const progressId = ids[0];
    if (progressId) {
      this.sendSessionProgress(progressId, name === "set_model"
        ? { kind: "model_changed", model: value }
        : { kind: "mode_changed", mode: value });
    }
    this.publishPresence(progressId);
    return value;
  }

  /**
   * Native session ids this sidecar can drive: sessions it owns through the
   * SDK, the launcher's session while that launcher holds it locally, and
   * interactive TUI threads loaded on the shared app-server daemon. The
   * server routes Talk for any other session of this agent as a note.
   */
  reachableSessionIds(): string[] {
    const ids = [...(this.sessions?.ownedSessionIds() ?? [])];
    const launcherId = this.launcher.lastSessionId;
    if (
      launcherId &&
      this.launcher.mode === "local" &&
      this.launcher.hasLauncher() &&
      !ids.includes(launcherId)
    ) {
      ids.push(launcherId);
    }
    for (const id of this.appServer?.reachableThreadIds() ?? []) {
      if (!ids.includes(id)) ids.push(id);
    }
    return ids;
  }

  /** Separate live terminal presence from SDK and launcher reachability. */
  private daemonThreadIds(): string[] {
    const excluded = new Set(this.sessions?.ownedSessionIds() ?? []);
    if (this.launcher.hasLauncher() && this.launcher.lastSessionId) {
      excluded.add(this.launcher.lastSessionId);
    }
    return (this.appServer?.reachableThreadIds() ?? []).filter((id) => !excluded.has(id));
  }

  private presenceKey(): string {
    // Ownership can change without altering the union of reachable IDs.
    return JSON.stringify([this.reachableSessionIds(), this.daemonThreadIds()]);
  }

  private async requireLiveDaemonThread(id: string): Promise<void> {
    const loaded = await this.appServer?.refresh();
    if (!loaded?.includes(id) || !this.daemonThreadIds().includes(id)) {
      throw new Error("The requested Codex daemon thread is no longer live");
    }
  }

  /** The daemon thread a command targets, when it is a reachable TUI. */
  private appServerThread(...candidates: (string | undefined)[]): string | undefined {
    if (!this.appServer) return undefined;
    if (candidates.some((id) => id && this.sessions?.ownedSessionIds().includes(id))) {
      return undefined;
    }
    return candidates.find((id) => this.appServer!.isReachable(id));
  }

  private attachAppServer(driver: AppServerDriver): void {
    driver.setListeners({
      onEvent: (threadId, event) => this.sendSessionProgress(threadId, event),
      onReachableChanged: () => this.broadcastMode(),
    });
  }

  /**
   * Forward one TUI event. Reply and reasoning deltas arrive per token, so
   * consecutive deltas of one item are merged and sent at most every
   * PROGRESS_FLUSH_MS; any other event of the thread flushes them first so
   * the order is kept.
   */
  private sendSessionProgress(threadId: string, event: ProgressEvent): void {
    const pending = this.pendingDeltas.get(threadId);
    if (event.kind === "assistant_delta" || event.kind === "status_title") {
      const sameItem =
        pending &&
        pending.kind === event.kind &&
        pending.turn_id === event.turn_id &&
        (event.kind !== "assistant_delta" ||
          (pending.kind === "assistant_delta" && pending.item_id === event.item_id));
      if (sameItem) {
        pending.delta += event.delta;
        return;
      }
      this.flushDeltas(threadId);
      this.pendingDeltas.set(threadId, { ...event });
      this.progressTimer ??= setTimeout(() => {
        this.progressTimer = undefined;
        for (const id of [...this.pendingDeltas.keys()]) this.flushDeltas(id);
      }, PROGRESS_FLUSH_MS);
      return;
    }
    this.flushDeltas(threadId);
    this.emitSessionProgress(threadId, event);
  }

  private flushDeltas(threadId: string): void {
    const pending = this.pendingDeltas.get(threadId);
    if (!pending) return;
    this.pendingDeltas.delete(threadId);
    this.emitSessionProgress(threadId, pending);
  }

  private emitSessionProgress(threadId: string, event: ProgressEvent): void {
    const seq = (this.progressSeq.get(threadId) ?? 0) + 1;
    this.progressSeq.set(threadId, seq);
    this.sendEnvelope({
      type: "event",
      name: "session_progress",
      message_id: randomUUID(),
      payload: {
        ...event,
        session_source_id: threadId,
        runtime: this.runtime,
        seq,
      },
    });
  }

  currentMode(): OwnershipMode {
    if (this.sessions && this.sessions.ownedSessionIds().length > 0) {
      return "remote";
    }
    return this.launcher.mode;
  }

  async takeOver(sessionId?: string): Promise<string> {
    const nativeId =
      sessionId ?? this.launcher.lastSessionId ?? this.sessions?.ownedSessionIds()[0];
    if (this.launcher.hasLauncher() && this.launcher.mode === "local") {
      this.launcher.requestSwitch();
      await waitForCondition(
        () => this.launcher.mode === "remote" || !this.launcher.hasLauncher(),
        8_000,
      );
    }
    this.launcher.mode = "remote";
    this.launcher.lastSessionId = nativeId ?? this.launcher.lastSessionId;
    this.broadcastMode();
    return nativeId ? `remote:${nativeId}` : "remote";
  }

  async releaseToLocal(sessionId?: string): Promise<string> {
    const released = await this.sessions?.release(sessionId);
    const nativeId = released ?? sessionId ?? this.launcher.lastSessionId;
    this.launcher.lastSessionId = nativeId;
    this.launcher.mode = this.launcher.hasLauncher() ? "local" : "offline";
    this.launcher.requestRelease();
    this.broadcastMode();
    return nativeId ? `local:${nativeId}` : "local";
  }

  private broadcastMode(): void {
    this.publishPresence();
    this.launcher.notifyStatus();
  }

  /** Send the session_mode presence frame, with the reachable list. */
  private publishPresence(sessionId?: string): void {
    this.advertisedReachable = this.presenceKey();
    this.sendEnvelope({
      type: "presence",
      name: "session_mode",
      message_id: randomUUID(),
      payload: {
        version: pluginVersion,
        plugin_path: pluginPath,
        session_mode: this.currentMode(),
        session_id: this.launcher.lastSessionId,
        owned_session_ids: this.sessions?.ownedSessionIds() ?? [],
        reachable_session_ids: this.reachableSessionIds(),
        daemon_thread_ids: this.daemonThreadIds(),
        models: this.models,
        modes: this.modes(),
        current_model: this.currentModel(sessionId),
        current_mode: this.currentAgentMode(sessionId),
      },
    });
  }

  private rememberOutcome(
    messageId: string | undefined,
    outcome: StoredCommandOutcome,
    ledgerFile?: string,
  ): void {
    if (!messageId) {
      return;
    }
    if (!ledgerFile) {
      if (
        !this.memoryOutcomes.has(messageId)
        && this.memoryOutcomes.size >= MAX_COMMAND_RECEIPTS
      ) {
        for (const key of this.memoryOutcomes.keys()) {
          if (!this.inFlightMessageIds.has(key)) {
            this.memoryOutcomes.delete(key);
            break;
          }
        }
      }
      this.memoryOutcomes.set(messageId, outcome);
      return;
    }
    this.commandOutcomes.set(messageId, outcome);
    this.saveLedger(ledgerFile);
  }

  private observedDirectories = new Set<string>();

  private sendSessionActivity(activity: SessionActivity): void {
    if (activity.cwd && !this.observedDirectories.has(activity.cwd)) {
      this.observedDirectories.add(activity.cwd);
      void knownCheckouts(this.verify(), [...this.observedDirectories]).then(checkouts => {
        this.sendEnvelope({ type: "presence", name: "checkout_inventory", payload: { checkouts, version: pluginVersion, plugin_path: pluginPath } });
      });
    }
    this.sendEnvelope({
      type: "event",
      name: "session_activity",
      message_id: randomUUID(),
      payload: {
        ...activity,
        runtime: this.runtime,
        owned: this.sessions
          ? this.sessions.ownedSessionIds().includes(activity.session_id)
          : false,
      },
    });
  }

  private sendEnvelope(envelope: Record<string, unknown>): void {
    if (this.socket && this.socket.readyState === this.socket.OPEN) {
      this.sendOn(this.socket, envelope);
    }
  }

  private sendOn(socket: WebSocket, envelope: Record<string, unknown>): void {
    if (socket.readyState !== socket.OPEN) {
      return;
    }
    socket.send(JSON.stringify(envelope));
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
    this.log(`Agent Control: reconnecting in ${delay}ms`);
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = undefined;
      this.connect();
    }, delay);
  }

  private startHeartbeat(config: ControlConfig): void {
    this.stopHeartbeat();
    this.heartbeatTimer = setInterval(() => {
      this.sendEnvelope({
        type: "status",
        name: "heartbeat",
        message_id: randomUUID(),
        payload: {
          version: pluginVersion,
          plugin_path: pluginPath,
          status: "online",
          runtime_principal_id: config.runtime_principal_id,
          session_mode: this.currentMode(),
          reachable_session_ids: this.reachableSessionIds(),
          daemon_thread_ids: this.daemonThreadIds(),
        },
      });
    }, HEARTBEAT_INTERVAL_MS);
  }

  private stopHeartbeat(): void {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = undefined;
    }
  }
}

function commandResultPayload(
  messageId: string | undefined,
  result: unknown,
  workspacePath?: string,
): Record<string, unknown> {
  if (isTurnOutcome(result)) {
    const payload: Record<string, unknown> = {
      command_id: messageId,
      status: result.stopped ? "interrupted" : "completed",
      result: result.reply_text,
      reply_text: result.reply_text,
      session_id: result.session_id,
      native_session_id: result.session_id,
      working_directory: result.working_directory,
    };
    const metadata: Record<string, unknown> = {};
    if (result.usage) {
      metadata.usage = result.usage;
    }
    if (workspacePath) {
      metadata.workspace_path = workspacePath;
    }
    if (Object.keys(metadata).length > 0) {
      payload.metadata = metadata;
    }
    return payload;
  }
  const payload: Record<string, unknown> = {
    command_id: messageId,
    status: "completed",
    result,
    reply_text: typeof result === "string" ? result : "",
  };
  if (workspacePath) {
    payload.metadata = { workspace_path: workspacePath };
  }
  return payload;
}

function isTurnOutcome(result: unknown): result is TurnOutcome {
  return (
    typeof result === "object" &&
    result !== null &&
    "reply_text" in result &&
    typeof (result as TurnOutcome).reply_text === "string"
  );
}

export function resolveTargetSessionId(
  payload: NonNullable<OperatorCommand["payload"]>,
): string | undefined {
  const metadata = payload.metadata ?? {};
  for (const candidate of [
    payload.target_session_id,
    payload.session_reference,
    payload.runtime_session_id,
    metadata["session_id"],
    metadata["runtime_session_id"],
    metadata["session_reference"],
  ]) {
    if (typeof candidate === "string" && candidate.trim() !== "") {
      return candidate;
    }
  }
  return undefined;
}

/** Native Codex thread id for resumeThread, when the envelope has it. */
export function resolveResumeSessionId(
  payload: NonNullable<OperatorCommand["payload"]>,
): string | undefined {
  const metadata = payload.metadata ?? {};
  for (const candidate of [
    payload.session_source_id,
    metadata["session_source_id"],
    resolveTargetSessionId(payload),
  ]) {
    if (typeof candidate === "string" && candidate.trim() !== "") {
      return candidate;
    }
  }
  return undefined;
}

function websocketDataToString(data: unknown): string {
  if (typeof data === "string") {
    return data;
  }
  if (Buffer.isBuffer(data)) {
    return data.toString("utf8");
  }
  if (Array.isArray(data) && data.every((part) => Buffer.isBuffer(part))) {
    return Buffer.concat(data).toString("utf8");
  }
  if (data instanceof ArrayBuffer) {
    return Buffer.from(data).toString("utf8");
  }
  return String(data);
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function waitForCondition(
  predicate: () => boolean,
  timeoutMs: number,
): Promise<void> {
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const tick = () => {
      if (predicate()) {
        resolve();
        return;
      }
      if (Date.now() - started >= timeoutMs) {
        reject(new Error("timed out waiting for launcher switch"));
        return;
      }
      setTimeout(tick, 25);
    };
    tick();
  });
}

function parseArgs(): { command: string; configPath?: string } {
  const [, , command = "verify", ...rest] = process.argv;
  const configIndex = rest.indexOf("--config");
  return {
    command,
    configPath: configIndex >= 0 ? rest[configIndex + 1] : undefined,
  };
}

// Detect direct CLI invocation. npm installs the bin as a SYMLINK
// (bin/preloop-codex-plugin -> .../dist/index.js) and Node resolves
// import.meta.url to the realpath of the entry module, while process.argv[1]
// keeps the symlink path. A naive string comparison therefore fails for every
// npm-installed bin and the sidecar would exit 0 without ever listening.
// Realpath argv[1] and compare file URLs instead.
function invokedAsCli(): boolean {
  const argv1 = process.argv[1];
  if (!argv1) {
    return false;
  }
  try {
    return import.meta.url === pathToFileURL(fs.realpathSync(argv1)).href;
  } catch {
    return false;
  }
}

if (invokedAsCli()) {
  const args = parseArgs();
  const sidecar = new PreloopCodexSidecar(args.configPath);
  sidecar.setLogger((message) =>
    console.error(`[${new Date().toISOString()}] ${message}`),
  );
  if (args.command === "verify") {
    try {
      sidecar.verify();
      console.log("@preloop-ai/codex-plugin verified");
    } catch (error: unknown) {
      console.error(errorMessage(error));
      process.exitCode = 1;
    }
  } else if (args.command === "run") {
    void sidecar.start().catch((error: unknown) => {
      console.error(
        `@preloop-ai/codex-plugin failed to start: ${errorMessage(error)}`,
      );
      process.exitCode = 1;
    });
  } else {
    console.error(`Unknown command: ${args.command}`);
    process.exitCode = 1;
  }
}
