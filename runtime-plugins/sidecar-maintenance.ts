// Compiled into both npm sidecars. The maintenance socket is separate from the
// single-client launcher socket so an update cannot steal the interactive PTY.
import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import { createRequire } from "node:module";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createInterface } from "node:readline";

export const pluginVersion: string = createRequire(import.meta.url)("../package.json").version;
export const pluginPath = fs.realpathSync(fileURLToPath(new URL("./index.js", import.meta.url)));
type Sessions = [string, string | null][];

export class SidecarMaintenance {
  active = 0;
  private owner?: net.Socket | "self";
  private server?: net.Server;
  private checking = false;
  private lastCheck = 0;
  private retry?: NodeJS.Timeout;
  private launcherAttached: () => boolean = () => false;
  private snapshot = "";
  private identity = "";

  get draining(): boolean { return this.owner !== undefined; }

  async listen(socketPath: string, config: {
    control_ws_url?: string; managed_agent_id?: string; runtime_principal_id?: string;
  }, privateSessions: () => Sessions, restore: (sessions: Sessions) => void, launcherAttached: () => boolean): Promise<void> {
    fs.mkdirSync(path.dirname(socketPath), { recursive: true, mode: 0o700 });
    const address = socketPath + ".update";
    this.launcherAttached = launcherAttached;
    this.snapshot = address + ".sessions";
    this.identity = createHash("sha256").update(JSON.stringify([
      config.control_ws_url, config.managed_agent_id, config.runtime_principal_id,
    ])).digest("hex");
    if (fs.existsSync(address)) {
      await new Promise<void>((resolve, reject) => {
        const probe = net.createConnection(address);
        probe.once("connect", () => {
          probe.destroy();
          reject(new Error("Another sidecar is already listening"));
        });
        probe.once("error", (err: NodeJS.ErrnoException) => {
          if (err.code !== "ECONNREFUSED" && err.code !== "ENOENT") return reject(err);
          fs.rmSync(address, { force: true });
          resolve();
        });
      });
    }
    this.server = net.createServer(socket => {
      socket.on("error", () => socket.destroy());
      const lines = createInterface({ input: socket });
      lines.on("line", (cmd: string) => {
        try {
          const launcherAttached = this.launcherAttached();
          if (cmd === "drain") {
            if (this.owner && this.owner !== socket) throw new Error("Another update is draining");
            if (!launcherAttached) {
              this.owner = socket;
              if (this.active === 0) this.checkpoint(privateSessions());
            }
          } else if (cmd !== "status") {
            throw new Error("Unknown maintenance command");
          }
          socket.write(JSON.stringify({ version: pluginVersion, plugin_path: pluginPath, supervisor: process.ppid,
            pid: process.pid, active: this.active, launcher_attached: launcherAttached }) + "\n");
        } catch (err) {
          socket.end(JSON.stringify({ error: String(err) }) + "\n");
        }
      });
      socket.on("close", () => {
        if (this.owner === socket) {
          this.owner = undefined;
          fs.rmSync(this.snapshot, { force: true });
        }
      });
    });
    await new Promise<void>((resolve, reject) => {
      this.server!.once("error", reject);
      this.server!.listen(address, () => resolve());
    });
    fs.chmodSync(address, 0o600);
    try {
      const saved = JSON.parse(fs.readFileSync(this.snapshot, "utf8"));
      if (saved.identity === this.identity) restore(saved.sessions);
      fs.unlinkSync(this.snapshot);
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== "ENOENT") throw err;
    }
  }

  private checkpoint(sessions: Sessions): void {
    const tmp = this.snapshot + "." + process.pid;
    fs.writeFileSync(tmp, JSON.stringify({ identity: this.identity, sessions }), { mode: 0o600 });
    fs.renameSync(tmp, this.snapshot);
  }

  // The supervisor resolves the executable again on exit 75. Keep serving if
  // installation fails or an active turn outlasts this drain window.
  checkRequired(runtime: string, required: string, sessions: () => Sessions,
    restart: () => void, log: (message: string) => void): void {
    const cli = process.env.PRELOOP_SIDECAR_CLI;
    if (!cli || required === pluginVersion || !/^\d+\.\d+\.\d+$/.test(required)
        || this.checking || Date.now() - this.lastCheck < 60_000) return;
    this.checking = true;
    this.lastCheck = Date.now();
    execFile(cli, ["update", "runtime-package", runtime, pluginVersion, required],
      { timeout: 180_000 }, (err, stdout) => {
        this.checking = false;
        if (err) { log("Plugin update failed. Run preloop update."); return; }
        if (stdout.trim() !== "restart" || !this.server) return;
        const retryLater = () => {
          this.retry = setTimeout(() => this.checkRequired(runtime, required, sessions, restart, log), 60_000);
          this.retry.unref();
        };
        if (this.owner || this.launcherAttached()) { retryLater(); return; }
        this.owner = "self";
        const deadline = Date.now() + 30_000;
        const drain = () => {
          if (this.launcherAttached()) { this.owner = undefined; retryLater(); return; }
          if (!this.active) {
            try { this.checkpoint(sessions()); restart(); }
            catch (error) { this.owner = undefined; log(String(error)); retryLater(); }
          } else if (Date.now() >= deadline) {
            log(`Plugin restart deferred: ${this.active} active turns. Retrying later.`);
            this.owner = undefined;
            retryLater();
          } else {
            this.retry = setTimeout(drain, 250);
          }
        };
        drain();
      });
  }

  stop(): void {
    clearTimeout(this.retry);
    this.server?.close();
    this.server = undefined;
  }
}
