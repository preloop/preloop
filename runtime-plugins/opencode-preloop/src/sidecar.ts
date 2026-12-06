import { spawn, type ChildProcess } from "node:child_process";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { realpathSync } from "node:fs";

import {
  defaultConfigPath,
  loadControlConfig,
  verifyConfig,
  type ControlConfig,
} from "./config.js";
import { PreloopOpenCodePlugin, type OpenCodeClient } from "./index.js";
import { liveWindowLocks } from "./lock.js";
import { SidecarMaintenance } from "./maintenance.generated.js";

/** Exit code for a fatal configuration error (sysexits EX_CONFIG). */
export const EXIT_CONFIG = 78;
/** Exit code asking the supervisor to restart after an update handoff. */
export const EXIT_RESTART = 75;

export type SidecarFetch = (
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
  text?: () => Promise<string>;
  body?: ReadableStream<Uint8Array> | null;
}>;

export class SidecarConfigError extends Error {}

/** Directories one sidecar streams events for, besides its own. */
export const MAX_WATCHED_DIRECTORIES = 32;

function withTimeout<T>(promise: Promise<T>, ms: number, message: string): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  return Promise.race([
    promise,
    new Promise<never>((_resolve, reject) => {
      timer = setTimeout(() => reject(new Error(message)), ms);
    }),
  ]).finally(() => clearTimeout(timer));
}

/** Agent Control maintenance socket for the OpenCode sidecar. */
export function controlSocketPath(): string {
  return path.join(os.homedir(), ".preloop", "opencode-control.sock");
}

/**
 * Structural OpenCode client over the `opencode serve` HTTP API, matching
 * the members the plugin uses from the in-window SDK client.
 */
export function createHttpClient(
  baseUrl: string,
  fetchImpl: SidecarFetch,
): OpenCodeClient {
  const call = async (
    method: string,
    route: string,
    body?: unknown,
    query?: { directory?: string },
  ): Promise<{ data: unknown }> => {
    const url = new URL(route, baseUrl);
    // OpenCode serves one instance per directory; ?directory= selects it.
    if (query?.directory) url.searchParams.set("directory", query.directory);
    const response = await fetchImpl(url.toString(), {
      method,
      headers: { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!response.ok) {
      throw new Error(`opencode ${method} ${route} returned HTTP ${response.status}`);
    }
    if (response.status === 204) return { data: undefined };
    try {
      return { data: await response.json() };
    } catch {
      return { data: undefined };
    }
  };
  const id = (value: string): string => encodeURIComponent(value);
  return {
    session: {
      create: ({ body, query }) => call("POST", "/session", body ?? {}, query),
      prompt: ({ path: p, body, query }) =>
        call("POST", `/session/${id(p.id)}/message`, body, query),
      abort: ({ path: p, query }) =>
        call("POST", `/session/${id(p.id)}/abort`, undefined, query),
    },
    permission: {
      reply: ({ path: p, body, query }) => {
        if (!p.sessionID) {
          throw new Error("permission reply needs the session id");
        }
        return call(
          "POST",
          `/session/${id(p.sessionID)}/permissions/${id(p.id)}`,
          body,
          query,
        );
      },
    },
    config: {
      providers: () => call("GET", "/config/providers"),
      get: () => call("GET", "/config"),
    },
    app: { agents: () => call("GET", "/agent") },
  };
}

/** Parse a server-sent-events byte stream into JSON `data:` payloads. */
export async function consumeSse(
  stream: ReadableStream<Uint8Array>,
  onEvent: (event: { type: string; properties?: unknown }) => void,
): Promise<void> {
  const decoder = new TextDecoder();
  let buffer = "";
  const reader = stream.getReader();
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let index: number;
    while ((index = buffer.indexOf("\n\n")) >= 0) {
      const chunk = buffer.slice(0, index);
      buffer = buffer.slice(index + 2);
      const data = chunk
        .split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart())
        .join("\n");
      if (!data) continue;
      try {
        const parsed = JSON.parse(data) as { type?: string; properties?: unknown };
        if (typeof parsed?.type === "string") {
          onEvent({ type: parsed.type, properties: parsed.properties });
        }
      } catch {
        // ignore malformed events
      }
    }
  }
}

export async function findFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      const port = typeof address === "object" && address ? address.port : 0;
      server.close(() => resolve(port));
    });
  });
}

export async function waitForServer(
  baseUrl: string,
  fetchImpl: SidecarFetch,
  timeoutMs = 30_000,
): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  let lastError = "";
  while (Date.now() < deadline) {
    try {
      const response = await fetchImpl(new URL("/config", baseUrl).toString(), {
        method: "GET",
      });
      if (response.ok) return;
      lastError = `HTTP ${response.status}`;
    } catch (error) {
      lastError = error instanceof Error ? error.message : String(error);
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error(`opencode serve at ${baseUrl} not ready: ${lastError}`);
}

export type SidecarOptions = {
  configPath?: string;
  /** Attach to an already running `opencode serve` instead of spawning. */
  serverUrl?: string;
  port?: number;
  opencodeBin?: string;
  workdir?: string;
  fetchImpl?: SidecarFetch;
  spawnImpl?: typeof spawn;
  log?: (message: string) => void;
  /** How often to check for connected windows (ms). */
  lockPollMs?: number;
  /** Listen on the maintenance socket (off in tests). */
  maintenance?: boolean;
  socketPath?: string;
  onRestart?: () => void;
  /** Called when a spawned `opencode serve` exits (default: exit 1). */
  onChildExit?: () => void;
};

export type SidecarHandle = {
  plugin: PreloopOpenCodePlugin;
  serverUrl: string;
  child?: ChildProcess;
  stop: () => void;
};

type SidecarSettings = ControlConfig & {
  opencode_server_url?: string;
  opencode_server_port?: number;
  opencode_bin?: string;
  workspace_root?: string;
};

/**
 * Start the headless sidecar: resolve config, start or attach to
 * `opencode serve` on 127.0.0.1, stream its events into the plugin, and
 * keep the Agent Control socket open unless an OpenCode window owns it.
 */
export async function runSidecar(options: SidecarOptions = {}): Promise<SidecarHandle> {
  const log = options.log ?? ((message: string) => console.log(message));
  const fetchImpl = options.fetchImpl ?? (fetch as unknown as SidecarFetch);
  let config: SidecarSettings;
  try {
    config = loadControlConfig(options.configPath) as SidecarSettings;
    verifyConfig(config);
  } catch (error) {
    throw new SidecarConfigError(
      `invalid Preloop OpenCode config: ${error instanceof Error ? error.message : String(error)}`,
    );
  }
  if (config.enabled === false) {
    throw new SidecarConfigError("preloop.control.enabled is false");
  }
  if (config.remote_control_enabled === false) {
    throw new SidecarConfigError(
      "preloop.control.remote_control_enabled is false; the sidecar has nothing to do",
    );
  }

  const env = process.env;
  const workdir =
    options.workdir ?? env.PRELOOP_OPENCODE_WORKDIR ?? config.workspace_root ?? os.homedir();
  let serverUrl = options.serverUrl ?? env.PRELOOP_OPENCODE_SERVER_URL ?? config.opencode_server_url;
  let child: ChildProcess | undefined;
  if (!serverUrl) {
    const configuredPort = Number(
      options.port ?? env.PRELOOP_OPENCODE_SERVER_PORT ?? config.opencode_server_port ?? 0,
    );
    const port = configuredPort > 0 ? configuredPort : await findFreePort();
    const bin = options.opencodeBin ?? env.PRELOOP_OPENCODE_BIN ?? config.opencode_bin ?? "opencode";
    const childEnv: NodeJS.ProcessEnv = { ...env, PRELOOP_OPENCODE_SIDECAR_CHILD: "1" };
    if (options.configPath && path.resolve(options.configPath) !== defaultConfigPath()) {
      childEnv.OPENCODE_CONFIG = path.resolve(options.configPath);
    }
    log(`starting ${bin} serve on 127.0.0.1:${port} (cwd ${workdir})`);
    child = (options.spawnImpl ?? spawn)(
      bin,
      ["serve", "--hostname", "127.0.0.1", "--port", String(port)],
      { cwd: workdir, env: childEnv, stdio: ["ignore", "pipe", "pipe"] },
    );
    child.stdout?.on("data", (data: Buffer) => log(`opencode: ${String(data).trimEnd()}`));
    child.stderr?.on("data", (data: Buffer) => log(`opencode: ${String(data).trimEnd()}`));
    serverUrl = `http://127.0.0.1:${port}`;
  } else {
    log(`attaching to opencode serve at ${serverUrl}`);
  }
  const spawned = child;
  const killChild = (): void => {
    if (spawned && spawned.exitCode === null) spawned.kill("SIGTERM");
  };
  process.once("exit", killChild);
  try {
    await waitForServer(serverUrl, fetchImpl);
  } catch (error) {
    killChild();
    throw error;
  }

  const plugin = new PreloopOpenCodePlugin(options.configPath);
  plugin.setLogger(log);
  plugin.configure(config);
  plugin.setWorkingDirectory(workdir);
  plugin.setSidecarMode(true);
  // The plugin inside the spawned `opencode serve` bridges approvals; the
  // sidecar only reports waiting_input. When attaching to a server without
  // the plugin, set PRELOOP_OPENCODE_SIDECAR_BRIDGE=1.
  plugin.bridgePermissions = env.PRELOOP_OPENCODE_SIDECAR_BRIDGE === "1";
  plugin.setOpenCodeClient(createHttpClient(serverUrl, fetchImpl));
  await plugin.refreshCatalog();

  let maintenance: SidecarMaintenance | undefined;
  if (options.maintenance !== false) {
    maintenance = new SidecarMaintenance();
    const m = maintenance;
    await m.listen(options.socketPath ?? controlSocketPath(), config, () => [], () => {}, () => false);
    plugin.hooks = {
      intercept: (command) => {
        const required = command.payload?.["required_plugin_version"];
        if (
          typeof required === "string" &&
          ["connected", "capabilities", "capabilities_ack"].includes(command.name ?? "")
        ) {
          m.checkRequired("opencode", required, () => [],
            options.onRestart ?? (() => process.exit(EXIT_RESTART)), log);
          return true;
        }
        return false;
      },
      gate: () => {
        if (m.draining) {
          throw new Error("Sidecar is draining for an update. Retry this turn shortly.");
        }
      },
      onActivity: (active) => {
        m.active = active;
      },
    };
  }

  let stopped = false;
  const events = new AbortController();
  /**
   * Stream one OpenCode instance's events into the plugin, reconnecting
   * until stopped. `directory` undefined is the server's own directory.
   * `onOpen` fires each time the stream is connected.
   */
  const streamEvents = async (directory?: string, onOpen?: () => void): Promise<void> => {
    const url = new URL("/event", serverUrl);
    if (directory) url.searchParams.set("directory", directory);
    while (!stopped) {
      try {
        const response = await fetchImpl(url.toString(), {
          method: "GET",
          headers: { accept: "text/event-stream" },
          signal: events.signal,
        });
        if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`);
        onOpen?.();
        await consumeSse(response.body, (event) => {
          void plugin.handleOpenCodeEvent(event).catch((error: unknown) =>
            log(`event handling failed: ${error instanceof Error ? error.message : String(error)}`),
          );
          if (!directory && (event.type === "server.instance.disposed" || event.type === "installation.updated")) {
            void plugin.refreshCatalog().then((changed) => changed && plugin.publishSessionMode());
          }
        });
      } catch (error) {
        if (stopped) return;
        log(`opencode event stream${directory ? ` for ${directory}` : ""} ended: ${error instanceof Error ? error.message : String(error)}`);
      }
      await new Promise((resolve) => setTimeout(resolve, 1_000));
    }
  };
  const baseEventsReady = new Promise<void>((resolve) => { void streamEvents(undefined, resolve); });
  // A session in another directory publishes only on that directory's
  // stream, so each directory a remote turn uses gets its own stream,
  // opened before the session is created or prompted.
  const watched = new Map<string, Promise<void>>();
  const serverDirectory = realpathSync(workdir);
  plugin.watchDirectory = (directory: string): Promise<void> => {
    if (path.resolve(directory) === serverDirectory) {
      return withTimeout(baseEventsReady, 10_000, "opencode event stream did not open");
    }
    let ready = watched.get(directory);
    if (!ready) {
      if (watched.size >= MAX_WATCHED_DIRECTORIES) {
        return Promise.reject(new Error(
          `the OpenCode sidecar already watches ${MAX_WATCHED_DIRECTORIES} directories; restart it to use another`,
        ));
      }
      log(`watching OpenCode events for ${directory}`);
      ready = new Promise<void>((resolve) => {
        void streamEvents(directory, resolve);
      });
      watched.set(directory, ready);
    }
    return withTimeout(ready, 10_000, `opencode event stream for ${directory} did not open`);
  };

  // Window-wins connection ownership (see lock.ts).
  const syncOwnership = (): void => {
    if (stopped) return;
    const windows = liveWindowLocks();
    if (windows.length > 0 && plugin.isActive()) {
      log(`OpenCode window ${windows.join(",")} owns Agent Control; sidecar yielding`);
      plugin.stop();
    } else if (windows.length === 0 && !plugin.isActive()) {
      log("connecting to Preloop Agent Control");
      void plugin.start();
    }
  };
  plugin.stop();
  syncOwnership();
  const lockTimer = setInterval(syncOwnership, options.lockPollMs ?? 5_000);

  if (spawned) {
    spawned.once("exit", (code, signal) => {
      if (stopped) return;
      log(`opencode serve exited (code ${code}, signal ${signal}); sidecar exiting`);
      handle.stop();
      (options.onChildExit ?? (() => process.exit(1)))();
    });
  }

  const handle: SidecarHandle = {
    plugin,
    serverUrl,
    child: spawned,
    stop: () => {
      if (stopped) return;
      stopped = true;
      clearInterval(lockTimer);
      events.abort();
      plugin.stop();
      maintenance?.stop();
      killChild();
    },
  };
  return handle;
}

function parseFlags(args: string[]): {
  command: string;
  configPath?: string;
  serverUrl?: string;
  port?: number;
} {
  const [command = "run", ...rest] = args;
  const flag = (name: string): string | undefined => {
    const index = rest.indexOf(name);
    return index >= 0 ? rest[index + 1] : undefined;
  };
  const port = flag("--port");
  return {
    command,
    configPath: flag("--config"),
    serverUrl: flag("--server-url"),
    port: port ? Number(port) : undefined,
  };
}

/**
 * CLI entry: `node dist/index.js run --config <opencode.json>` (what
 * `preloop opencode sidecar run` execs) or the `preloop-opencode-plugin
 * sidecar` alias. Runs in the foreground and logs to stdout.
 */
export async function main(args: string[]): Promise<void> {
  const flags = parseFlags(args);
  const log = (message: string): void =>
    console.log(`[${new Date().toISOString()}] ${message}`);
  if (flags.command === "verify") {
    const instance = new PreloopOpenCodePlugin(flags.configPath);
    instance.verify();
    console.log("@preloop-ai/opencode-plugin verified");
    return;
  }
  if (flags.command !== "run" && flags.command !== "sidecar") {
    console.error(`Unknown command: ${flags.command}`);
    process.exit(64);
  }
  try {
    const handle = await runSidecar({
      configPath: flags.configPath,
      serverUrl: flags.serverUrl,
      port: flags.port,
      log,
    });
    const shutdown = (): void => {
      log("shutting down");
      handle.stop();
      process.exit(0);
    };
    process.once("SIGTERM", shutdown);
    process.once("SIGINT", shutdown);
  } catch (error) {
    log(error instanceof Error ? error.message : String(error));
    process.exit(error instanceof SidecarConfigError ? EXIT_CONFIG : 1);
  }
}
