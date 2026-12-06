#!/usr/bin/env node
import { SidecarMaintenance, pluginVersion, pluginPath } from "./maintenance.generated.js";
import { knownCheckouts } from "./checkouts.js";

// Preloop Agent Control sidecar for Claude Code.
//
// Claude Code has no in-process plugin registry (unlike Hermes/OpenClaw), so
// this runs as a long-lived sidecar daemon: it owns the Agent Control
// WebSocket and drives Claude Code through the Agent SDK for sessions it
// starts/resumes, while interactive terminal sessions are observed (presence
// + telemetry) via their JSONL transcripts. Tool approvals stay on the
// existing PreToolUse hook path installed by `preloop agents onboard
// --approvals`; the sidecar never reimplements them, so its absence never
// ungoverns anything.
//
// Design memo: factory/roadmap/claude-code-remote-control.md §4 (issue #131).

import { randomUUID } from "node:crypto";
import fs from "node:fs";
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
  FetchLike,
  PromptAttachment,
  prepareAttachments,
  withAttachmentPaths,
} from "./attachments.js";
import os from "node:os";
import {
  CLAUDE_MODELS,
  CLAUDE_MODES,
  QueryFactory,
  SessionManager,
  TurnUsage,
  sdkQueryFactory,
} from "./sessions.js";
import { SessionProgressForwarder } from "./progress.js";
import { SessionActivity, TranscriptObserver } from "./observer.js";
import { LauncherBridge, OwnershipMode } from "./mode.js";
import { GitRunner, resolveWorkingDirectory, WorkspaceManager, WorkspaceSpec } from "./workspace.js";
import {
  FLOW_WORKSPACE_MODE,
  FlowWorkspaceSpec,
  flowModel,
  resolveFlowWorkspace,
} from "./flow-workspace.js";

export {
  ControlConfig,
  loadConfig,
  loadConfigDetailed,
  verifyConfig,
} from "./config.js";
export type { ConfigSource, LoadedConfig } from "./config.js";
export { SessionManager } from "./sessions.js";
export { WorkspaceManager } from "./workspace.js";
export {
  resolveFlowWorkspace,
  selectTurnTimeoutMs,
  flowModel,
} from "./flow-workspace.js";
export type { WorkspaceSpec } from "./workspace.js";
export type {
  QueryFactory,
  SdkQueryHandle,
  SdkMessage,
  SdkUserMessage,
} from "./sessions.js";
export { TranscriptObserver } from "./observer.js";
export type { SessionActivity } from "./observer.js";
export { LauncherBridge, defaultSocketPath } from "./mode.js";
export type { OwnershipMode, IpcMessage } from "./mode.js";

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
    start_new_session?: boolean;
    working_directory?: string;
    target_session_id?: string;
    session_source_id?: string;
    session_reference?: string;
    runtime_session_id?: string;
    spawn_worktree?: boolean;
    model?: string;
    mode?: string;
    attachments?: PromptAttachment[];
  };
};

/** Remote-control features this sidecar really implements. */
export const CAPABILITY_IDS = [
  "send_text_prompt",
  "send_voice_transcript",
  "target_existing_session",
  "start_new_session",
  "interrupt",
  "request_takeover",
  "release",
  "queue_prompt",
  "set_model",
  "set_mode",
  "attachments_image",
  "attachments_file",
] as const;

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
/** Bound on the message_id dedupe memory. */
const DEDUPE_CAPACITY = 1_000;

type StoredCommandOutcome = {
  name: "command_result" | "command_error";
  payload: Record<string, unknown>;
};

export class PreloopClaudeSidecar {
  readonly runtime = RUNTIME;
  private controlConfig?: ControlConfig;
  private socket?: WebSocket;
  private sessions?: SessionManager;
  private maintenance = new SidecarMaintenance();
  private readonly progress = new SessionProgressForwarder(
    (payload) =>
      this.sendEnvelope({
        type: "event",
        name: "session_progress",
        message_id: randomUUID(),
        payload,
      }),
    RUNTIME,
  );
  private workspaces?: WorkspaceManager;
  /** Git runner for the flow-workspace dirty check. Tests replace it. */
  flowWorkspaceGit?: GitRunner;
  /** HTTP client for attachment downloads. Tests replace it. */
  attachmentFetch?: FetchLike;
  private readonly workspaceByMessage = new Map<string, string>();
  private observer?: TranscriptObserver;
  private launcher = new LauncherBridge();
  private stopped = false;
  private reconnectAttempts = 0;
  private reconnectTimer?: ReturnType<typeof setTimeout>;
  private heartbeatTimer?: ReturnType<typeof setInterval>;
  private commandOutcomes = new Map<string, StoredCommandOutcome>();
  /** Outcomes that finished while no socket could deliver them. */
  private undeliveredOutcomes = new Set<string>();
  private turnUsageByMessage = new Map<string, TurnUsage>();
  private inFlightMessageIds = new Set<string>();
  private logger: (message: string) => void = () => {};

  constructor(
    private readonly configPath?: string,
    private readonly queryFactory: QueryFactory = sdkQueryFactory,
  ) {}

  setLogger(logger: (message: string) => void): void {
    this.logger = logger;
  }

  private log(message: string): void {
    this.logger(message);
  }

  configure(config: ControlConfig): void {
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
        // The whole bug pattern of this saga is silent idling. A config that
        // yields nothing usable must be LOUD, on stderr, before verifyConfig
        // fails with a narrower message.
        const warning =
          `preloop-control config at ${loaded.path} contains no usable control settings ` +
          '(expected flat keys or a top-level "control" object); ' +
          "the sidecar cannot connect to Agent Control. " +
          'Re-run: preloop agents onboard "Claude Code"';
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
    if (config.enabled === false) {
      throw new Error("preloop-control is disabled (enabled=false)");
    }
    this.sessions ??= new SessionManager(config, this.queryFactory, {
      log: (line) => this.log(`Claude sidecar: ${line}`),
      onLiveProgress: (sessionId, event) => this.progress.push(sessionId, event),
    });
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
    this.progress.stop();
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

    // The URL is loggable (the bearer token travels in a header, never in
    // the URL). The token itself must never be logged.
    // Log origin + pathname only: control_ws_url is user-supplied and could
    // embed credentials in its query string; those must never reach the log.
    this.log(`Agent Control: connecting to ${wsUrl.origin}${wsUrl.pathname}`);
    let socket: WebSocket;
    try {
      socket = new WebSocket(wsUrl, {
        headers: controlAuthHeaders(config.bearer_token!),
      });
    } catch (error) {
      this.log(`Preloop Agent Control connect failed: ${errorMessage(error)}`);
      this.scheduleReconnect();
      return;
    }
    this.socket = socket;

    socket.on("open", () => {
      this.log("Agent Control: connected; announcing capabilities");
      this.reconnectAttempts = 0;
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
      this.replayCommandOutcomes(socket);
    });
    this.wireSocket(socket);
  }

  /** The `capabilities` presence payload. Exposed for tests. */
  capabilitiesPayload(config: ControlConfig = this.verify()): Record<string, unknown> {
    return {
          status: "online",
          protocol: PROTOCOL,
          runtime: this.runtime,
          version: pluginVersion,
          plugin_path: pluginPath,
          default_directory: config.workspace_root,
          capability_ids: [...CAPABILITY_IDS],
          ...this.modelPresence(),
          capabilities: {
            start_directory: true,
            command_session: true,
            followup_prompts: true,
            prompt_delivery: "streaming",
            new_session: true,
            existing_session: true,
            text: true,
            voice: true,
            interrupt: true,
            takeover: true,
            release: true,
            worktree: true,
            // Delegated to the PreToolUse permission hook, not the sidecar.
            tool_approval: true,
          },
          session_mode: this.currentMode(),
          owned_session_ids: this.sessions?.ownedSessionIds() ?? [],
          reachable_session_ids: this.reachableSessionIds(),
          queued_count: 0,
          runtime_principal_id: config.runtime_principal_id,
          runtime_principal_name: config.runtime_principal_name,
    };
  }

  /** models / modes / current_model for presence frames. */
  private modelPresence(): Record<string, unknown> {
    return {
      models: CLAUDE_MODELS.map((item) => ({ ...item })),
      modes: CLAUDE_MODES.map((item) => ({ ...item })),
      current_model: this.sessions?.currentModel ?? null,
      current_mode: this.sessions?.currentMode ?? null,
    };
  }

  private wireSocket(socket: WebSocket): void {
    socket.on("message", (data) => {
      void this.handleFrame(socket, websocketDataToString(data));
    });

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
      this.log(`Preloop Agent Control websocket error: ${errorMessage(error)}`);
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
      this.maintenance.checkRequired("claude", command.payload.required_plugin_version,
        () => this.sessions?.snapshot() ?? [], () => process.exit(75), message => this.log(message));
      return;
    }
    // Redelivered commands (reconnect replay) must not run twice. Dedupe
    // only after a terminal success/error, and replay that stored outcome
    // instead of a bare "duplicate" so a failed command is never silently
    // converted into already-handled.
    if (command.message_id && this.commandOutcomes.has(command.message_id)) {
      const outcome = this.commandOutcomes.get(command.message_id)!;
      this.deliverOutcome(socket, command.message_id, outcome);
      return;
    }
    if (command.message_id && this.inFlightMessageIds.has(command.message_id)) {
      return;
    }
    if (command.message_id) {
      this.inFlightMessageIds.add(command.message_id);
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
      const usage = command.message_id
        ? this.turnUsageByMessage.get(command.message_id)
        : undefined;
      if (command.message_id) {
        this.turnUsageByMessage.delete(command.message_id);
      }
      const interrupted = typeof result === "object" && result !== null && "interrupted" in result
        && result.interrupted === true && "text" in result && typeof result.text === "string";
      const payload: Record<string, unknown> = {
        command_id: command.message_id,
        ...this.commandIdentities.get(command.message_id ?? ""),
        status: interrupted ? "interrupted" : "completed",
        result,
        reply_text: interrupted ? result.text : typeof result === "string" ? result : "",
      };
      if (
        usage &&
        (usage.total_tokens > 0 || usage.total_cost_usd !== undefined)
      ) {
        payload.usage = usage;
      }
      if (workspacePath) {
        payload.metadata = { workspace_path: workspacePath };
      }
      if (command.message_id) this.commandIdentities.delete(command.message_id);
      const completed = { name: "command_result" as const, payload };
      this.rememberOutcome(command.message_id, completed);
      this.deliverOutcome(socket, command.message_id, completed);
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
      const payload = {
        command_id: command.message_id,
        ...this.commandIdentities.get(command.message_id ?? ""),
        status: "failed",
        error: errorMessage(error),
      };
      if (command.message_id) this.commandIdentities.delete(command.message_id);
      const failed = { name: "command_error" as const, payload };
      this.rememberOutcome(command.message_id, failed);
      this.deliverOutcome(socket, command.message_id, failed);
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
    const before = this.reachableSessionIds().join("\n");
    try {
      return await this.runCommand(command);
    } finally {
      this.maintenance.active--;
      if (this.reachableSessionIds().join("\n") !== before) {
        this.publishPresence();
      }
    }
  }

  private async runCommand(command: OperatorCommand): Promise<unknown> {
    if (command.type !== "command") {
      return undefined;
    }
    if (!this.sessions) {
      this.sessions = new SessionManager(this.verify(), this.queryFactory, {
        log: (line) => this.log(`Claude sidecar: ${line}`),
        onLiveProgress: (sessionId, event) =>
          this.progress.push(sessionId, event),
      });
    }
    if (command.expires_at && Date.parse(command.expires_at) <= Date.now()) {
      throw new Error("Command expired before the harness turn started; send a new prompt");
    }
    const payload = command.payload ?? {};
    // A flow asks for a new session so its model is applied to a fresh
    // Claude Code process. A stray runtime session id must not resume the
    // host default instead.
    const startNew = payload.start_new_session === true;
    const targetSessionId = startNew
      ? undefined
      : resolveTargetSessionId(payload);
    const resumeSessionId = startNew
      ? undefined
      : resolveResumeSessionId(payload);

    if (command.name === "request_takeover") {
      return this.takeOver(targetSessionId ?? resumeSessionId);
    }
    if (command.name === "release") {
      return this.releaseToLocal(targetSessionId ?? resumeSessionId);
    }
    if (command.name === "set_model" || command.name === "set_mode") {
      return this.changeSettings(command.name, resumeSessionId ?? targetSessionId, payload);
    }
    if (command.name !== "send_message") {
      return undefined;
    }

    if (payload.interrupt) {
      // The server sends the Preloop session UUID as the target and the
      // agent's own id as session_source_id; the sidecar owns the latter.
      await this.sessions.interrupt(resumeSessionId ?? targetSessionId);
      return "interrupted";
    }

    const nativeTarget = resumeSessionId ?? targetSessionId;
    if (this.launcher.mode === "local" && payload.start_new_session !== true &&
        !(nativeTarget && this.sessions.ownedSessionIds().includes(nativeTarget))) {
      await this.takeOver(nativeTarget);
    }

    let text = payload.text ?? payload.message ?? "";
    const attachments = Array.isArray(payload.attachments) ? payload.attachments : [];
    if (!text.trim() && !attachments.length) {
      throw new Error("send_message requires non-empty text");
    }
    const spawnWorktree = Boolean(
      payload.spawn_worktree ?? payload.metadata?.["spawn_worktree"],
    );
    const messageId = command.message_id;
    let workspacePath: string | undefined;
    const workspace = payload.metadata?.["workspace"];
    const config = this.verify();
    const sessionCwd = nativeTarget ? this.sessions.sessionCwd(nativeTarget) : undefined;
    let cwd = await resolveWorkingDirectory(config, payload.working_directory, sessionCwd);
    if (sessionCwd && cwd !== sessionCwd) {
      throw new Error("A Claude Code session keeps its original working directory");
    }
    if (workspace && typeof workspace === "object") {
      const spec = workspace as WorkspaceSpec;
      if ((spec as FlowWorkspaceSpec).mode === FLOW_WORKSPACE_MODE) {
        cwd = await resolveFlowWorkspace(
          workspace as FlowWorkspaceSpec,
          this.verify(),
          { git: this.flowWorkspaceGit },
        );
      } else if (spec.mode === "persistent_checkout") {
        const config = this.verify();
        this.workspaces ??= new WorkspaceManager(config);
        cwd = await this.workspaces.prepare(spec, spawnWorktree);
        workspacePath = cwd;
        if (messageId) {
          this.workspaceByMessage.set(messageId, cwd);
        }
      }
    }
    if (!cwd && !nativeTarget && payload.metadata?.source !== "flow_execution") {
      cwd = await resolveWorkingDirectory(config, config.workspace_root ?? os.homedir());
    }
    const preparedCheckout = workspacePath !== undefined;
    if (preparedCheckout && cwd) {
      this.workspaces?.hold(cwd);
    }
    let images: Awaited<ReturnType<typeof prepareAttachments>>["images"] = [];
    if (attachments.length) {
      const config = this.verify();
      const prepared = await prepareAttachments(attachments, {
        controlWsUrl: config.control_ws_url!,
        bearerToken: config.bearer_token!,
        workspace:
          cwd ??
          (nativeTarget && this.sessions.sessionCwd(nativeTarget)) ??
          config.workspace_root ??
          os.homedir(),
        fetch: this.attachmentFetch,
      });
      images = prepared.images;
      text = withAttachmentPaths(text, prepared.files);
    }
    try {
      const turn = await this.sessions.completeTurn({
        text,
        images,
        commandId: messageId,
        onSessionStarted: (id, directory) => {
          if (!messageId) return;
          const identity = { native_session_id: id, working_directory: directory };
          this.commandIdentities.set(messageId, identity);
          this.sendEnvelope({ type: "event", name: "command_session", payload: { command_id: messageId, ...identity } });
        },
        onProgress: messageId
          ? (event) =>
              this.sendEnvelope({
                type: "event",
                name: "command_progress",
                message_id: randomUUID(),
                payload: { command_id: messageId, ...event },
              })
          : undefined,
        targetSessionId,
        resumeSessionId,
        metadata: payload.metadata,
        spawnWorktree: spawnWorktree && !preparedCheckout,
        cwd,
        model: flowModel(payload.metadata),
      });
      if (messageId && turn.usage) {
        this.turnUsageByMessage.set(messageId, turn.usage);
      }
      return turn.interrupted ? turn : turn.text;
    } finally {
      if (preparedCheckout && cwd) {
        this.workspaces?.release(cwd);
      }
    }
  }

  private async changeSettings(
    name: "set_model" | "set_mode",
    sessionId: string | undefined,
    payload: NonNullable<OperatorCommand["payload"]>,
  ): Promise<string> {
    const field = name === "set_model" ? "model" : "mode";
    const value = payload[field];
    const allowed = (name === "set_model" ? CLAUDE_MODELS : CLAUDE_MODES).map((item) => item.id);
    if (typeof value !== "string" || !value.trim()) {
      throw new Error(`${name} requires a ${field}`);
    }
    // Full model ids (claude-...) are accepted too; modes must be listed.
    if (!allowed.includes(value) && !(field === "model" && /^claude-[a-z0-9.-]+$/i.test(value))) {
      throw new Error(`unsupported ${field}: ${value}`);
    }
    const outcome = await this.sessions!.updateSettings(sessionId, { [field]: value });
    if (outcome.status === "stored" && outcome.sessionId) {
      this.progress.push(
        outcome.sessionId,
        field === "model"
          ? { kind: "model_changed", model: value }
          : { kind: "mode_changed", mode: value },
      );
    }
    this.publishPresence();
    return `${field}:${value}:${outcome.status}`;
  }

  /**
   * Native session ids this sidecar can drive: sessions it owns through the
   * SDK, plus the launcher's session while that launcher holds it locally.
   * The server routes Talk for any other session of this agent (a plain
   * terminal session) as a note, because resuming it here would fork it.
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
    return ids;
  }

  currentMode(): OwnershipMode {
    if (this.sessions && this.sessions.ownedSessionIds().length > 0) {
      return "remote";
    }
    return this.launcher.mode;
  }

  async takeOver(sessionId?: string): Promise<string> {
    const nativeId =
      sessionId ??
      this.launcher.lastSessionId ??
      this.sessions?.ownedSessionIds()[0];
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
  private publishPresence(): void {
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
        ...this.modelPresence(),
      },
    });
  }

  private rememberOutcome(
    messageId: string | undefined,
    outcome: StoredCommandOutcome,
  ): void {
    if (!messageId) {
      return;
    }
    this.commandOutcomes.set(messageId, outcome);
    if (this.commandOutcomes.size > DEDUPE_CAPACITY) {
      const oldest = this.commandOutcomes.keys().next().value;
      if (oldest !== undefined) {
        this.commandOutcomes.delete(oldest);
      }
    }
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

  private commandIdentities = new Map<string, { native_session_id: string; working_directory?: string }>();

  private sendEnvelope(envelope: Record<string, unknown>): void {
    if (this.socket && this.socket.readyState === this.socket.OPEN) {
      this.sendOn(this.socket, envelope);
    }
  }

  /** Send a stored command outcome on the socket that can still deliver it. */
  deliverOutcome(
    socket: WebSocket,
    messageId: string | undefined,
    outcome: StoredCommandOutcome,
  ): boolean {
    const live = socket.readyState === socket.OPEN ? socket : this.socket;
    if (!live || live.readyState !== live.OPEN) {
      if (messageId) {
        this.undeliveredOutcomes.add(messageId);
      }
      return false;
    }
    this.sendOn(live, {
      type: "status",
      name: outcome.name,
      message_id: messageId,
      payload: outcome.payload,
    });
    if (messageId) {
      this.undeliveredOutcomes.delete(messageId);
    }
    return true;
  }

  /**
   * Replay outcomes that finished while the control socket was down.
   *
   * Only undelivered ids are resent so a reconnect does not re-emit the
   * whole dedupe map as account realtime events.
   */
  replayCommandOutcomes(socket: WebSocket): void {
    for (const messageId of [...this.undeliveredOutcomes]) {
      const outcome = this.commandOutcomes.get(messageId);
      if (!outcome) {
        this.undeliveredOutcomes.delete(messageId);
        continue;
      }
      this.deliverOutcome(socket, messageId, outcome);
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

/** Native Claude session id for Agent SDK resume, when the envelope has it. */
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
// (bin/preloop-claude-plugin -> .../dist/index.js) and Node resolves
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
  const sidecar = new PreloopClaudeSidecar(args.configPath);
  // Timestamped stderr: launchd/the launcher redirect stderr to
  // ~/.preloop/logs/claude-sidecar.log, and a log line without a time is
  // useless when correlating with launcher runs.
  sidecar.setLogger((message) =>
    console.error(`[${new Date().toISOString()}] ${message}`),
  );
  if (args.command === "verify") {
    sidecar.verify();
    console.log("@preloop-ai/claude-plugin verified");
  } else if (args.command === "run") {
    void sidecar.start().catch((error: unknown) => {
      console.error(
        `@preloop-ai/claude-plugin failed to start: ${errorMessage(error)}`,
      );
      process.exitCode = 1;
    });
  } else {
    throw new Error(`Unknown command: ${args.command}`);
  }
}
