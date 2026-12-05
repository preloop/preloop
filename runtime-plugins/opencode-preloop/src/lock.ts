import fs from "node:fs";
import os from "node:os";
import path from "node:path";

/**
 * Connection ownership between OpenCode windows and the headless sidecar.
 *
 * Both connect to Agent Control as the same runtime principal, and the
 * server evicts the older socket, so they must not run side by side. The
 * window wins: every window plugin writes `<lockDir>/<pid>.json` while it is
 * connected, and the sidecar keeps its own socket closed while any live
 * window lock exists (stale files from crashed windows are removed by pid
 * check). Steering a session the user has open in a window should go
 * through that window, which renders the turn live.
 */
export function lockDir(): string {
  return (
    process.env.PRELOOP_OPENCODE_LOCK_DIR ??
    path.join(os.homedir(), ".preloop", "opencode-windows")
  );
}

function pidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "EPERM";
  }
}

/** Register this process as a connected window; returns a release fn. */
export function registerWindowLock(pid: number = process.pid): () => void {
  const dir = lockDir();
  const file = path.join(dir, `${pid}.json`);
  try {
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(
      file,
      JSON.stringify({ pid, started_at: new Date().toISOString() }),
    );
  } catch {
    return () => {};
  }
  const release = (): void => {
    try {
      fs.unlinkSync(file);
    } catch {
      // already gone
    }
  };
  process.once("exit", release);
  return release;
}

/** Pids of live window plugins; stale lock files are removed. */
export function liveWindowLocks(): number[] {
  let entries: string[];
  try {
    entries = fs.readdirSync(lockDir());
  } catch {
    return [];
  }
  const live: number[] = [];
  for (const entry of entries) {
    const match = /^(\d+)\.json$/.exec(entry);
    if (!match) continue;
    const pid = Number(match[1]);
    if (pid !== process.pid && pidAlive(pid)) {
      live.push(pid);
    } else if (pid !== process.pid) {
      try {
        fs.unlinkSync(path.join(lockDir(), entry));
      } catch {
        // ignore
      }
    }
  }
  return live;
}
