// Working directory for a remote OpenCode turn. Same rules as the Codex
// sidecar (runtime-plugins/codex-preloop/src/workspace.ts): absolute, real,
// not the filesystem root, the home directory or a credential directory,
// and authorized for writing by ~/.preloop/runner.json, else inside
// workspace_root. Keep the two copies in step.

import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";

export class WorkingDirectoryError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "WorkingDirectoryError";
  }
}

export type DirectoryPolicy = {
  workspace_root?: string;
  runner_config_path?: string;
};

const TALK_SECRET_HOME_DIRS = [
  ".ssh",
  ".gnupg",
  ".aws",
  ".azure",
  ".kube",
  ".docker",
  ".terraform.d",
  ".preloop",
  ".claude",
  ".codex",
  ".copilot",
  ".cursor",
  path.join(".config", "gcloud"),
  path.join(".config", "rclone"),
  path.join(".config", "gh"),
  path.join(".config", "github-copilot"),
  path.join(".local", "share", "keyrings"),
  path.join("Library", "Keychains"),
];

function talkWithin(parent: string, child: string): boolean {
  const relative = path.relative(parent, child);
  return relative === "" || (!relative.startsWith("..") && !path.isAbsolute(relative));
}

/**
 * Refuse the filesystem root, the home directory (or anything containing it)
 * and credential directories, matching the flow workspace policy.
 */
async function refuseUnsafeTalkDirectory(dir: string): Promise<void> {
  if (path.dirname(dir) === dir) throw new WorkingDirectoryError("The filesystem root cannot be a working directory");
  const homeDir = os.homedir();
  const home = await fs.realpath(homeDir).catch(() => path.resolve(homeDir));
  if (talkWithin(dir, home)) {
    throw new WorkingDirectoryError("The home directory, or a directory that contains it, cannot be a working directory");
  }
  for (const rel of TALK_SECRET_HOME_DIRS) {
    const secretPath = path.join(home, rel);
    const secret = await fs.realpath(secretPath).catch(() => secretPath);
    if (talkWithin(dir, secret) || talkWithin(secret, dir)) {
      throw new WorkingDirectoryError(`~/${rel} holds credentials and cannot be a working directory or contain one`);
    }
  }
}

/** Resolve a Talk directory inside the host owner's configured workspace. */
export async function resolveWorkingDirectory(config: DirectoryPolicy, directory?: string, sessionCwd?: string): Promise<string | undefined> {
  if (!directory) return sessionCwd;
  if (directory === "~" || directory.startsWith("~/")) directory = path.join(os.homedir(), directory.slice(2));
  if (!path.isAbsolute(directory)) throw new WorkingDirectoryError("Working directory must be absolute");
  if (directory === sessionCwd) return sessionCwd;
  let resolved: string;
  try {
    resolved = await fs.realpath(directory);
  } catch {
    throw new WorkingDirectoryError("Working directory does not exist");
  }
  if (resolved === sessionCwd) return sessionCwd;
  await refuseUnsafeTalkDirectory(resolved);
  const configPath = config.runner_config_path ?? path.join(os.homedir(), ".preloop", "runner.json");
  let runner: { authorized_directories?: { path?: string; mode?: string; harnesses?: string[] | string }[] } | undefined;
  try {
    runner = JSON.parse(await fs.readFile(configPath, "utf8"));
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw new WorkingDirectoryError("Cannot read authorized directories");
    if (config.runner_config_path) throw new WorkingDirectoryError("Authorized directory configuration is missing");
  }
  if (runner) {
    const entry = runner.authorized_directories?.find(item => item.path === resolved);
    if (!entry || entry.mode !== "write") throw new WorkingDirectoryError("Working directory is not authorized and writable; use preloop runner dirs add <path>");
    if (Array.isArray(entry.harnesses) && entry.harnesses.length && !entry.harnesses.includes("opencode")) throw new WorkingDirectoryError("Working directory is not authorized for this harness");
    if (!(await fs.stat(resolved)).isDirectory()) throw new WorkingDirectoryError("Working directory is not a directory");
    return resolved;
  }
  let root: string;
  try {
    root = await fs.realpath(config.workspace_root ?? os.homedir());
  } catch {
    throw new WorkingDirectoryError("The configured workspace_root does not exist");
  }
  const relative = path.relative(root, resolved);
  if (relative === ".." || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
    throw new WorkingDirectoryError("Working directory is outside the authorized workspace_root");
  }
  if (!(await fs.stat(resolved)).isDirectory()) throw new WorkingDirectoryError("Working directory is not a directory");
  return resolved;
}
