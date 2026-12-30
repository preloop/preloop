#!/usr/bin/env node

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";

import {
  OperatorNotes,
  type NoteContext,
  type NoteInput,
  type NoteEnd,
  type NoteCall,
  type NoteFetch,
} from "./notes.js";

import { refreshModels, type GatewayModel } from "./models.js";

type ControlConfig = {
  enabled?: boolean;
  protocol?: string;
  runtime?: string;
  control_ws_url?: string;
  bearer_token?: string;
  runtime_principal_id?: string;
  runtime_principal_name?: string;
  session_reference?: string;
  /** Gate the native-tool approval hook. Defaults to enabled. */
  tool_approval_enabled?: boolean;
  /**
   * When the permission-check endpoint is unreachable, allow the tool to run
   * instead of blocking. Defaults to false (fail closed / block on error).
   */
  tool_approval_fail_open?: boolean;
  /** Workflow wait budget (30..86400 seconds); HTTP adds 15 seconds headroom. */
  tool_approval_timeout_seconds?: number;
  /** Override for the permission-check endpoint (derived from the WS URL otherwise). */
  permission_check_url?: string;
};

// Mirror of OpenClaw's `before_tool_call` plugin hook contract
// (src/plugins/types.ts: PluginHookBeforeToolCallEvent / PluginHookToolContext /
// PluginHookBeforeToolCallResult). Declared locally so the plugin keeps a zero
// runtime dependency on the OpenClaw SDK.
type BeforeToolCallEvent = {
  toolName: string;
  params: Record<string, unknown>;
  runId?: string;
  toolCallId?: string;
};

type ToolHookContext = {
  agentId?: string;
  sessionKey?: string;
  sessionId?: string;
  runId?: string;
  toolName: string;
  toolCallId?: string;
};

type BeforeToolCallResult = {
  params?: Record<string, unknown>;
  block?: boolean;
  blockReason?: string;
};

type PermissionDecision = {
  decision: "allow" | "deny";
  reason?: string;
  request_id?: string;
  updated_input?: Record<string, unknown> | null;
  approval_outcome?: { changed_arguments?: unknown[] | null } | null;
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
}>;

// Cover the supported policy workflow range, including rule-selected workflows
// whose timeout is not known before the blocking response arrives.
const MAX_APPROVAL_WAIT_SECONDS = 86_400;
const PERMISSION_HTTP_HEADROOM_SECONDS = 15;

type OpenClawRuntime = {
  sendPrompt?: (
    message: string,
    metadata?: Record<string, unknown>,
  ) => Promise<unknown>;
  sendVoiceTranscript?: (
    transcript: string,
    metadata?: Record<string, unknown>,
  ) => Promise<unknown>;
  interrupt?: (metadata?: Record<string, unknown>) => Promise<unknown>;
  subagent?: {
    run: (params: {
      sessionKey: string;
      message: string;
      deliver?: boolean;
      idempotencyKey?: string;
    }) => Promise<unknown>;
  };
};

type OperatorCommand = {
  message_id?: string;
  type?: string;
  name?: string;
  managed_agent_id?: string;
  payload?: {
    request_id?: string;
    managed_agent_id?: string;
    text?: string;
    message?: string;
    input_mode?: string;
    metadata?: Record<string, unknown>;
    voice?: Record<string, unknown>;
    interrupt?: boolean;
    target_session_id?: string;
    session_reference?: string;
    runtime_session_id?: string;
  };
};

/**
 * Close code the server sends when evicting a superseded WebSocket.  Must
 * match `EVICTION_CLOSE_CODE` on the server and in the Python client.
 */
const EVICTION_CLOSE_CODE = 4000;

/** Reconnect backoff bounds and heartbeat cadence (mirror the Python client). */
const RECONNECT_BASE_DELAY_MS = 2_000;
const RECONNECT_MAX_DELAY_MS = 30_000;
const HEARTBEAT_INTERVAL_MS = 30_000;

export class PreloopOpenClawPlugin {
  runtime = "openclaw";
  private controlConfig?: ControlConfig;
  private notes?: OperatorNotes;
  private socket?: WebSocket;
  private openclawRuntime?: OpenClawRuntime;
  private stopped = false;
  private reconnectAttempts = 0;
  private reconnectTimer?: ReturnType<typeof setTimeout>;
  private heartbeatTimer?: ReturnType<typeof setInterval>;
  private logger?: (message: string) => void;

  /**
   * Most recently fetched gateway model list, updated by
   * {@link refreshGatewayModels}.
   *
   * Nothing inside the plugin reads this yet, and that is deliberate:
   * OpenClaw's hook API has no runtime model-catalog mutation surface, so
   * the list is staged here for the catalog-update hook to consume once it
   * exists.  Callers embedding the plugin can read it today.
   */
  lastGatewayModels: GatewayModel[] = [];

  constructor(
    private readonly configPath?: string,
    private readonly fetchImpl?: FetchLike,
  ) {}

  setLogger(logger: (message: string) => void): void {
    this.logger = logger;
  }

  private log(message: string): void {
    if (this.logger) {
      this.logger(message);
    }
  }

  configure(config: ControlConfig): void {
    this.controlConfig = config;
    this.notes = undefined;
  }

  private noteCarrier(): OperatorNotes | undefined {
    const config = this.controlConfig ?? this.loadConfig();
    if (
      config.enabled === false ||
      (!config.control_ws_url && !config.permission_check_url) ||
      !config.bearer_token
    )
      return undefined;
    if (!this.notes) {
      this.notes = new OperatorNotes(
        this.permissionCheckUrl(config),
        config.bearer_token,
        (this.fetchImpl ?? fetch) as NoteFetch,
      );
    }
    return this.notes;
  }

  async notePrompt(
    ctx: NoteContext,
  ): Promise<{ prependContext: string } | undefined> {
    try {
      return await this.noteCarrier()?.build(ctx);
    } catch {
      return undefined;
    }
  }

  async noteInput(event: NoteInput, ctx: NoteContext): Promise<void> {
    try {
      await this.noteCarrier()?.input(event, ctx);
    } catch {
      /* fail open */
    }
  }

  async noteCallStarted(event: NoteCall, ctx: NoteContext): Promise<void> {
    try {
      await this.noteCarrier()?.started(event, ctx);
    } catch {
      /* fail open */
    }
  }

  async noteCallEnded(event: NoteCall, ctx: NoteContext): Promise<void> {
    try {
      await this.noteCarrier()?.completed(event, ctx);
    } catch {
      /* fail open */
    }
  }

  async noteTurnEnded(ctx: NoteContext): Promise<void> {
    try {
      await this.noteCarrier()?.turnEnded(ctx);
    } catch {
      /* fail open */
    }
  }

  async noteEnded(event: NoteEnd): Promise<void> {
    try {
      await this.noteCarrier()?.ended(event);
    } catch {
      /* fail open */
    }
  }

  loadConfig(): ControlConfig {
    const resolvedPath = this.configPath ?? defaultConfigPath();
    const raw = JSON.parse(fs.readFileSync(resolvedPath, "utf8"));
    const config =
      raw.plugins?.entries?.["preloop-plugin"]?.config ??
      raw.plugins?.entries?.["openclaw-plugin"]?.config ??
      raw.plugins?.entries?.["@preloop-ai/openclaw-plugin"]?.config ??
      raw.plugins?.entries?.["@preloop/openclaw-plugin"]?.config ??
      raw.preloop?.control ??
      raw.control ??
      raw;
    this.controlConfig = config;
    return config;
  }

  verify(): void {
    const config = this.loadConfig();
    this.validateApprovalSettings(config);
    this.permissionCheckTimeoutSeconds(config);
    if (config.runtime !== this.runtime) {
      throw new Error(
        `Expected OpenClaw runtime config, got ${String(config.runtime)}`,
      );
    }
    for (const key of [
      "control_ws_url",
      "bearer_token",
      "runtime_principal_id",
    ]) {
      if (!config[key as keyof ControlConfig]) {
        throw new Error(`preloop.control.${key} is required`);
      }
    }
  }

  async start(openclawRuntime?: OpenClawRuntime): Promise<void> {
    this.stopped = false;
    this.openclawRuntime = openclawRuntime;
    // Resolve config once up front so a bad config surfaces to the caller
    // (register() logs it) instead of being retried forever.
    this.controlConfig = this.controlConfig ?? this.loadConfig();
    this.connect();
  }

  private connect(): void {
    if (this.stopped) {
      return;
    }
    const config = this.controlConfig ?? this.loadConfig();
    const wsUrl = new URL(config.control_ws_url!);
    // Note: Node's global WebSocket has no header option, so the durable
    // bearer token is passed as a query param. The backend accepts this form.
    wsUrl.searchParams.set("token", config.bearer_token!);

    let socket: WebSocket;
    try {
      socket = new WebSocket(wsUrl);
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
      socket.send(
        JSON.stringify({
          type: "presence",
          name: "capabilities",
          message_id: randomUUID(),
          payload: {
            status: "online",
            protocol: "preloop.agent_control.v1",
            runtime: this.runtime,
            capabilities: this.capabilities(config),
            runtime_principal_id: config.runtime_principal_id,
            runtime_principal_name: config.runtime_principal_name,
          },
        }),
      );
      this.startHeartbeat(config);
    });

    socket.addEventListener("message", async (event) => {
      let command: OperatorCommand;
      try {
        command = JSON.parse(String(event.data)) as OperatorCommand;
      } catch (error) {
        // Malformed frame: report it rather than throwing an unhandled
        // rejection out of the async listener.
        socket.send(
          JSON.stringify({
            type: "status",
            name: "command_error",
            payload: {
              status: "failed",
              error: `invalid_json: ${
                error instanceof Error ? error.message : String(error)
              }`,
            },
          }),
        );
        return;
      }
      if (command.type === "command" && command.name === DESKTOP_INSTALL_COMMAND) {
        socket.send(JSON.stringify(await this.desktopInstallEnvelope(command)));
        return;
      }
      try {
        const result = await this.dispatch(this.openclawRuntime, command);
        socket.send(
          JSON.stringify({
            type: "status",
            name: "command_result",
            message_id: command.message_id,
            payload: {
              command_id: command.message_id,
              status: "completed",
              result,
              reply_text: this.resultToText(result),
            },
          }),
        );
      } catch (error) {
        socket.send(
          JSON.stringify({
            type: "status",
            name: "command_error",
            message_id: command.message_id,
            payload: {
              command_id: command.message_id,
              status: "failed",
              error: error instanceof Error ? error.message : String(error),
            },
          }),
        );
      }
    });

    const onClose = (event: { code?: number; reason?: string }): void => {
      this.stopHeartbeat();
      if (this.socket === socket) {
        this.socket = undefined;
      }
      if (event.code === EVICTION_CLOSE_CODE) {
        this.log(
          `Agent Control: evicted by server (${event.reason || "superseded by newer connection"}); will not reconnect`,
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
      if (!this.socket || this.socket.readyState !== this.socket.OPEN) {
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

  permissionCheckTimeoutSeconds(config?: ControlConfig): number {
    const resolved = config ?? this.controlConfig;
    const value =
      resolved?.tool_approval_timeout_seconds === undefined
        ? MAX_APPROVAL_WAIT_SECONDS
        : resolved.tool_approval_timeout_seconds;
    if (
      !Number.isInteger(value) ||
      value < 30 ||
      value > MAX_APPROVAL_WAIT_SECONDS
    ) {
      throw new Error(
        "tool_approval_timeout_seconds must be an integer from 30 to 86400",
      );
    }
    return value + PERMISSION_HTTP_HEADROOM_SECONDS;
  }

  private validateApprovalSettings(config: ControlConfig): void {
    for (const key of [
      "tool_approval_enabled",
      "tool_approval_fail_open",
    ] as const) {
      if (config[key] !== undefined && typeof config[key] !== "boolean") {
        throw new Error(`${key} must be a boolean`);
      }
    }
  }

  /**
   * Capability object advertised on the presence envelope.
   *
   * `desktop` is `vnc` only for a loopback Preloop desktop manifest.
   * The password file and the rest of that manifest are not included.
   */
  capabilities(config?: ControlConfig): {
    new_session: boolean;
    existing_session: boolean;
    text: boolean;
    voice: boolean;
    interrupt: boolean;
    tool_approval: boolean;
    desktop: "vnc" | "none";
    desktop_display: string | null;
  } {
    const desktop = readDesktopCapability();
    return {
      new_session: true,
      existing_session: true,
      text: true,
      voice: true,
      interrupt: true,
      tool_approval: this.toolApprovalEnabled(config),
      desktop: desktop.desktop,
      desktop_display: desktop.desktop_display,
    };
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
   * Fetch the current model list from the Preloop gateway and store it
   * on {@link lastGatewayModels}.  Best-effort; swallows errors.
   *
   * OpenClaw's plugin hook API does not expose a runtime model-catalog
   * mutation method, so this helper fetches and caches the list. A
   * future OpenClaw hook that supports runtime catalog updates could
   * consume ``lastGatewayModels`` directly.
   */
  async refreshGatewayModels(): Promise<GatewayModel[]> {
    const config = this.controlConfig ?? this.loadConfig();
    this.lastGatewayModels = await refreshModels(
      config,
      this.fetchImpl,
      (message) => this.log(message),
    );
    return this.lastGatewayModels;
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
   * Gate a native OpenClaw tool call through Preloop's approval system.
   *
   * Returns a `before_tool_call` hook result: `{ block: true, blockReason }`
   * when the operator denies (or the check fails while failing closed), or
   * `undefined` to allow execution.
   *
   * Local deny is terminal. Forward allow/ask so central rules can veto or
   * require approval; the server preserves a local allow when no rule matches.
   */
  async checkToolPermission(
    event: BeforeToolCallEvent,
    ctx: ToolHookContext,
  ): Promise<BeforeToolCallResult | undefined> {
    let config: ControlConfig;
    let timeoutSeconds: number;
    let url: string;
    try {
      config = this.controlConfig ?? this.loadConfig();
      this.validateApprovalSettings(config);
      if (!this.toolApprovalEnabled(config)) return undefined;
      timeoutSeconds = this.permissionCheckTimeoutSeconds(config);
      url = this.permissionCheckUrl(config);
      const parsedUrl = new URL(url);
      if (
        !["http:", "https:"].includes(parsedUrl.protocol) ||
        parsedUrl.username ||
        parsedUrl.password
      )
        throw new Error(
          "Permission endpoint must use HTTP(S) without URL credentials",
        );
      if (
        typeof config.bearer_token !== "string" ||
        !config.bearer_token.trim() ||
        /[\r\n]/.test(config.bearer_token)
      )
        throw new Error("A valid runtime bearer credential is required");
    } catch (error) {
      return {
        block: true,
        blockReason: `Preloop approval configuration invalid: ${String(error)}`,
      };
    }
    const params = event.params ?? {};
    const cwd =
      typeof params["cwd"] === "string"
        ? (params["cwd"] as string)
        : process.cwd();
    const sessionId =
      ctx.sessionId ?? ctx.sessionKey ?? config.session_reference ?? undefined;
    const clientDecision = resolveOpenClawClientDecision(
      event.toolName,
      params,
      ctx.agentId,
    );
    // Central policy must see local allows; a local deny cannot be widened.
    if (clientDecision === "deny") {
      return {
        block: true,
        blockReason: "Denied by OpenClaw exec-approvals policy.",
      };
    }
    const requestBody: Record<string, unknown> = {
      source: "openclaw",
      hook_wait_seconds: timeoutSeconds - PERMISSION_HTTP_HEADROOM_SECONDS,
      tool_name: event.toolName,
      tool_input: params,
      session_id: sessionId,
      cwd,
      client_decision: clientDecision,
    };
    const reasoning = firstString(
      params["description"],
      params["reason"],
      params["prompt"],
    );
    if (reasoning) {
      requestBody.agent_reasoning = reasoning;
    }

    const doFetch = this.fetchImpl ?? (fetch as unknown as FetchLike);
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      timer = setTimeout(() => controller.abort(), timeoutSeconds * 1000);
      let response: Awaited<ReturnType<FetchLike>>;
      try {
        response = await doFetch(url, {
          method: "POST",
          headers: {
            "content-type": "application/json",
            authorization: `Bearer ${config.bearer_token}`,
          },
          body: JSON.stringify(requestBody),
          signal: controller.signal,
        });
      } catch (error) {
        // Only a rejection from the validated HTTP request is a transport
        // failure. JSON parsing and configuration errors stay fail-closed.
        if (this.toolApprovalFailOpen(config)) return undefined;
        throw error;
      }
      if (!response.ok) {
        if (
          response.status >= 500 &&
          response.status < 600 &&
          this.toolApprovalFailOpen(config)
        )
          return undefined;
        throw new Error(`permission-check returned HTTP ${response.status}`);
      }
      const decision = (await response.json()) as PermissionDecision | null;
      if (
        !decision ||
        typeof decision !== "object" ||
        Array.isArray(decision) ||
        (decision.decision !== "allow" && decision.decision !== "deny") ||
        (decision.reason !== undefined &&
          typeof decision.reason !== "string") ||
        ("timed_out" in decision && typeof decision.timed_out !== "boolean") ||
        ("timed_out" in decision &&
          decision.timed_out === true &&
          decision.decision !== "deny")
      ) {
        throw new Error("permission-check returned a malformed decision");
      }
      if (decision.decision === "deny") {
        return {
          block: true,
          blockReason:
            decision.reason ?? "Tool call denied by Preloop approval.",
        };
      }
      if (
        decision.updated_input != null ||
        decision.approval_outcome?.changed_arguments?.length
      ) {
        // This plugin never offers a correction: the params of a later handler
        // replace ours, and the result cannot tell the agent what ran.
        return {
          block: true,
          blockReason:
            "A person changed the arguments of this call in Preloop before approving it, and OpenClaw cannot apply the change. The original call was not approved.",
        };
      }
      // Only an explicit allow lets the tool run.
      return undefined;
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      // Fail closed: block when the approval service is unreachable.
      return {
        block: true,
        blockReason: `Preloop approval unavailable (failing closed): ${message}`,
      };
    } finally {
      clearTimeout(timer);
    }
  }

  /**
   * Answers `desktop.install` (#1566): runs `preloop desktop enable --agent
   * <id>` on this host with the CLI login it already has and reports
   * `desktop_install: {ok, error?}` on a `command_result`.
   */
  async desktopInstallEnvelope(
    command: OperatorCommand,
    run: CommandRunner = runCommand,
  ): Promise<Record<string, unknown>> {
    const messageId = command.message_id ?? randomUUID();
    const agentId =
      command.payload?.managed_agent_id ?? command.managed_agent_id ?? "";
    const result = agentId
      ? await runDesktopEnable(agentId, run)
      : { ok: false, error: "desktop_failed" };
    if (!result.ok) {
      this.log(`Agent Control: desktop.install failed (${result.error})`);
    }
    return {
      type: "status",
      name: "command_result",
      message_id: messageId,
      payload: {
        command_id: messageId,
        status: "completed",
        command: DESKTOP_INSTALL_COMMAND,
        desktop_install: result,
      },
    };
  }

  async dispatch(
    openclawRuntime: OpenClawRuntime | undefined,
    command: OperatorCommand,
  ): Promise<unknown> {
    if (command.type !== "command" || command.name !== "send_message") {
      return undefined;
    }
    const payload = command.payload ?? {};
    const message = payload.text ?? payload.message ?? "";
    const metadata = payload.metadata ?? {};

    if (payload.interrupt) {
      if (!openclawRuntime?.interrupt) {
        throw new Error("OpenClaw interrupt hook is not available");
      }
      return openclawRuntime.interrupt(metadata);
    }

    if (payload.input_mode === "voice_transcript") {
      if (openclawRuntime?.sendVoiceTranscript) {
        return openclawRuntime.sendVoiceTranscript(message, metadata);
      }
      if (openclawRuntime?.sendPrompt) {
        return openclawRuntime.sendPrompt(message, metadata);
      }
      if (openclawRuntime?.subagent?.run) {
        return openclawRuntime.subagent.run({
          sessionKey: this.resolveSessionKey(payload, metadata),
          message,
          deliver: true,
          idempotencyKey: command.message_id,
        });
      }
      throw new Error("OpenClaw voice hook is not available");
    }

    if (openclawRuntime?.sendPrompt) {
      return openclawRuntime.sendPrompt(message, metadata);
    }
    if (openclawRuntime?.subagent?.run) {
      return openclawRuntime.subagent.run({
        sessionKey: this.resolveSessionKey(payload, metadata),
        message,
        deliver: true,
        idempotencyKey: command.message_id,
      });
    }
    throw new Error("OpenClaw sendPrompt hook is not available");
  }

  private resolveSessionKey(
    payload: NonNullable<OperatorCommand["payload"]>,
    metadata: Record<string, unknown>,
  ): string {
    const configured = this.controlConfig?.session_reference;
    for (const candidate of [
      payload.target_session_id,
      payload.session_reference,
      payload.runtime_session_id,
      metadata["session_key"],
      metadata["session_id"],
      metadata["runtime_session_id"],
      metadata["session_reference"],
      configured,
    ]) {
      if (typeof candidate === "string" && candidate.trim() !== "") {
        return candidate;
      }
    }
    return "preloop-agent-control";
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
}

export {
  gatewayModelsUrl,
  fetchGatewayModels,
  type GatewayModel,
} from "./models.js";

const DESKTOP_INSTALL_COMMAND = "desktop.install";
const DESKTOP_INSTALL_ERRORS = [
  "desktop_unsupported_os",
  "desktop_unsupported_distro",
  "desktop_privilege_required",
];

/** `(argv) -> {code, output}`; tests inject a fake. */
export type CommandRunner = (
  argv: string[],
) => Promise<{ code: number; output: string }>;

const runCommand: CommandRunner = (argv) =>
  new Promise((resolve) => {
    execFile(
      argv[0],
      argv.slice(1),
      { timeout: 900_000, maxBuffer: 4 * 1024 * 1024 },
      (error, stdout, stderr) => {
        const output = `${stdout ?? ""}${stderr ?? ""}`;
        if (!error) {
          resolve({ code: 0, output });
          return;
        }
        const code = typeof error.code === "number" ? error.code : 1;
        resolve({ code, output: output || error.message });
      },
    );
  });

/**
 * Runs `preloop desktop enable --agent <id>` and maps the outcome to
 * `{ok: true}` or `{ok: false, error}` with a code from the contract.
 */
export async function runDesktopEnable(
  agentId: string,
  run: CommandRunner = runCommand,
): Promise<{ ok: boolean; error?: string }> {
  let outcome: { code: number; output: string };
  try {
    outcome = await run(["preloop", "desktop", "enable", "--agent", agentId]);
  } catch {
    return { ok: false, error: "desktop_failed" };
  }
  if (outcome.code === 0) return { ok: true };
  const error = DESKTOP_INSTALL_ERRORS.find((code) =>
    outcome.output.includes(code),
  );
  return { ok: false, error: error ?? "desktop_failed" };
}

export const plugin = new PreloopOpenClawPlugin();

export const definition = {
  id: "preloop-plugin",
  name: "Preloop",
  version: "0.1.1",
  description: "Expose OpenClaw to Preloop Agent Control.",
};

export function register(api: {
  pluginConfig?: Record<string, unknown>;
  runtime?: OpenClawRuntime;
  registrationMode?: string;
  logger?: {
    info?: (message: string) => void;
    warn?: (message: string) => void;
    error?: (message: string) => void;
  };
  on?: {
    (
      hookName: "before_prompt_build",
      handler: (
        event: { prompt: string; messages: unknown[] },
        ctx: NoteContext,
      ) => Promise<{ prependContext: string } | undefined>,
    ): void;
    (
      hookName: "llm_input",
      handler: (event: NoteInput, ctx: NoteContext) => Promise<void>,
    ): void;
    (
      hookName: "model_call_started" | "model_call_ended",
      handler: (event: NoteCall, ctx: NoteContext) => Promise<void>,
    ): void;
    (
      hookName: "agent_end",
      handler: (
        event: { runId?: string; messages: unknown[]; success: boolean },
        ctx: NoteContext,
      ) => Promise<void>,
    ): void;
    (hookName: "session_end", handler: (event: NoteEnd) => Promise<void>): void;
    (
      hookName: "gateway_start" | "gateway_stop",
      handler: () => void | Promise<void>,
    ): void;
    (
      hookName: "before_tool_call",
      handler: (
        event: BeforeToolCallEvent,
        ctx: ToolHookContext,
      ) => BeforeToolCallResult | void | Promise<BeforeToolCallResult | void>,
      opts?: { priority?: number },
    ): void;
  };
}): void {
  if (api.pluginConfig?.enabled === false) {
    const log = api.logger?.info ?? api.logger?.warn;
    log?.(
      "Preloop plugin is installed but disabled (config.enabled=false): no Agent Control channel, no tool-call hook",
    );
    return;
  }
  const instance = new PreloopOpenClawPlugin();
  if (api.logger?.warn || api.logger?.error) {
    instance.setLogger((message) =>
      (api.logger?.warn ?? api.logger?.error)?.(message),
    );
  }
  if (api.pluginConfig && Object.keys(api.pluginConfig).length > 0) {
    instance.configure(api.pluginConfig as ControlConfig);
  }
  let started = false;
  const start = (): void => {
    if (started) {
      return;
    }
    started = true;
    void instance.start(api.runtime).catch((error: unknown) => {
      started = false;
      const message = error instanceof Error ? error.message : String(error);
      api.logger?.error?.(`Preloop Agent Control failed to start: ${message}`);
    });
  };

  api.on?.("gateway_start", () => {
    start();
    // Best-effort model-list refresh on gateway start so the model
    // picker reflects console edits without a full restart.
    void instance.refreshGatewayModels();
  });
  api.on?.("gateway_stop", () => {
    started = false;
    instance.stop();
  });

  // Gate native OpenClaw tool calls through Preloop's approval system so they
  // can be approved/denied on mobile/watch. `before_tool_call` returning
  // `{ block: true, blockReason }` is terminal and stops the tool execution.
  api.on?.(
    "before_tool_call",
    async (event: BeforeToolCallEvent, ctx: ToolHookContext) => {
      try {
        return await instance.checkToolPermission(event, ctx);
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        api.logger?.error?.(`Preloop tool approval check failed: ${message}`);
        // checkToolPermission already handles its own fail-open/closed policy;
        // an error escaping here is unexpected, so block to stay safe.
        return {
          block: true,
          blockReason: `Preloop approval error: ${message}`,
        };
      }
    },
  );
  // Optional note hooks must not prevent tool governance on an older host.
  let notesReady = false;
  try {
    api.on?.("before_prompt_build", async (_event, ctx) =>
      notesReady ? instance.notePrompt(ctx) : undefined,
    );
    api.on?.("llm_input", async (event, ctx) => instance.noteInput(event, ctx));
    api.on?.("model_call_started", async (event, ctx) =>
      instance.noteCallStarted(event, ctx),
    );
    api.on?.("model_call_ended", async (event, ctx) =>
      instance.noteCallEnded(event, ctx),
    );
    api.on?.("agent_end", async (_event, ctx) => instance.noteTurnEnded(ctx));
    api.on?.("session_end", async (event) => instance.noteEnded(event));
    notesReady = true;
  } catch {
    api.logger?.warn?.(
      "OpenClaw note hooks unavailable; existing native tool governance remains installed.",
    );
  }
  if (process.argv.includes("gateway")) {
    start();
  }
  api.logger?.info?.("Preloop Agent Control plugin registered.");
}

function defaultConfigPath(): string {
  return path.join(process.env.HOME ?? ".", ".openclaw", "openclaw.json");
}

function firstString(...values: unknown[]): string | undefined {
  for (const value of values) {
    if (typeof value === "string" && value.trim() !== "") {
      return value.trim();
    }
  }
  return undefined;
}

type ExecAsk = "off" | "on-miss" | "always";
type ExecSecurity = "deny" | "allowlist" | "full";

type ExecApprovalsFile = {
  defaults?: { security?: string; ask?: string };
  agents?: Record<
    string,
    { security?: string; ask?: string; allowlist?: unknown[] }
  >;
};

/**
 * Map OpenClaw's `~/.openclaw/exec-approvals.json` policy onto the shared
 * `client_decision` field. Defaults to `"ask"` (escalate) when the file is
 * missing or the tool is not an exec-style call — matching plan §4's safe
 * choice for hooks that fire on every tool call.
 *
 * Heuristic (mirrors OpenClaw's `requiresExecApproval` defaults):
 * - `security: deny` → deny
 * - `ask: off` (or security full with ask off) → allow
 * - `ask: always` → ask
 * - `ask: on-miss` + allowlist security → ask (we cannot fully evaluate the
 *   allowlist without OpenClaw's command analyzer; escalate is safe)
 */
export function resolveOpenClawClientDecision(
  toolName: string,
  params: Record<string, unknown>,
  agentId?: string,
): "allow" | "deny" | "ask" {
  const isExecTool = isOpenClawExecTool(toolName, params);
  if (!isExecTool) {
    // Non-exec tools are not covered by exec-approvals; escalate so Preloop
    // can still gate them when the plugin is loaded.
    return "ask";
  }
  const policy = loadOpenClawExecApprovals(agentId);
  if (!policy) {
    return "ask";
  }
  if (policy.security === "deny") {
    return "deny";
  }
  if (policy.ask === "always") {
    return "ask";
  }
  if (policy.ask === "off") {
    // ask=off means OpenClaw would not prompt; honor that as allow unless
    // security is deny (already handled) or allowlist-miss (escalate).
    if (policy.security === "allowlist") {
      return "ask";
    }
    return "allow";
  }
  // ask=on-miss (default for allowlist) → escalate.
  return "ask";
}

function isOpenClawExecTool(
  toolName: string,
  params: Record<string, unknown>,
): boolean {
  const name = toolName.trim().toLowerCase();
  if (
    name === "exec" ||
    name === "bash" ||
    name === "shell" ||
    name === "system.run" ||
    name === "system_run"
  ) {
    return true;
  }
  return (
    typeof params["command"] === "string" ||
    typeof params["cmd"] === "string" ||
    Array.isArray(params["argv"])
  );
}

function loadOpenClawExecApprovals(
  agentId?: string,
): { security: ExecSecurity; ask: ExecAsk } | null {
  const filePath = path.join(
    process.env.HOME ?? ".",
    ".openclaw",
    "exec-approvals.json",
  );
  try {
    if (!fs.existsSync(filePath)) {
      return null;
    }
    const raw = JSON.parse(
      fs.readFileSync(filePath, "utf8"),
    ) as ExecApprovalsFile;
    const defaults = raw.defaults ?? {};
    const agentKey = agentId?.trim() || "main";
    const agent = raw.agents?.[agentKey] ?? raw.agents?.["*"] ?? {};
    const security = normalizeExecSecurity(agent.security ?? defaults.security);
    const ask = normalizeExecAsk(agent.ask ?? defaults.ask);
    return { security, ask };
  } catch {
    return null;
  }
}

export type DesktopCapability = {
  desktop: "vnc" | "none";
  desktop_display: string | null;
};

/**
 * Read `$PRELOOP_DESKTOP_FILE` or `~/.preloop/desktop.json`.
 *
 * A parsed object whose `vnc.host` is exactly `127.0.0.1` is a loopback VNC
 * desktop. The password file is never opened, and host, port, auth, and
 * browser are not returned.
 */
export function readDesktopCapability(
  env: NodeJS.ProcessEnv = process.env,
  homeDir: string = os.homedir(),
): DesktopCapability {
  const override = env.PRELOOP_DESKTOP_FILE?.trim();
  const filePath = override
    ? override
    : path.join(homeDir, ".preloop", "desktop.json");
  try {
    const raw: unknown = JSON.parse(fs.readFileSync(filePath, "utf8"));
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      return { desktop: "none", desktop_display: null };
    }
    const document = raw as Record<string, unknown>;
    const vnc = document.vnc;
    if (!vnc || typeof vnc !== "object" || Array.isArray(vnc)) {
      return { desktop: "none", desktop_display: null };
    }
    if ((vnc as Record<string, unknown>).host !== "127.0.0.1") {
      return { desktop: "none", desktop_display: null };
    }
    const display = document.display;
    return {
      desktop: "vnc",
      desktop_display: typeof display === "string" && display ? display : null,
    };
  } catch {
    return { desktop: "none", desktop_display: null };
  }
}

function normalizeExecSecurity(value: unknown): ExecSecurity {
  const normalized =
    typeof value === "string" ? value.trim().toLowerCase() : "";
  if (
    normalized === "deny" ||
    normalized === "allowlist" ||
    normalized === "full"
  ) {
    return normalized;
  }
  return "full";
}

function normalizeExecAsk(value: unknown): ExecAsk {
  const normalized =
    typeof value === "string" ? value.trim().toLowerCase() : "";
  if (
    normalized === "off" ||
    normalized === "on-miss" ||
    normalized === "always"
  ) {
    return normalized;
  }
  return "off";
}

function parseArgs(): {
  command: string;
  configPath?: string;
} {
  const [, , command = "verify", ...rest] = process.argv;
  const configIndex = rest.indexOf("--config");
  return {
    command,
    configPath: configIndex >= 0 ? rest[configIndex + 1] : undefined,
  };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const args = parseArgs();
  const instance = new PreloopOpenClawPlugin(args.configPath);
  if (args.command === "verify") {
    instance.verify();
    console.log("@preloop-ai/openclaw-plugin verified");
  } else if (args.command === "run") {
    void instance.start();
  } else {
    throw new Error(`Unknown command: ${args.command}`);
  }
}
